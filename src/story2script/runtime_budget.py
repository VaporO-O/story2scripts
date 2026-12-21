"""Shared per-task accounting at the generation and embedding transport boundary."""

from __future__ import annotations

import json
import time
from decimal import Decimal
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator


class BudgetLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    max_calls: int | None = Field(None, ge=0)
    max_tokens: int | None = Field(None, ge=0)
    timeout_seconds: float | None = Field(None, gt=0)
    # A single user-supplied ceiling rate across models, input and output.
    price_per_million: float | None = Field(None, gt=0)
    max_cost: float | None = Field(None, ge=0)

    @model_validator(mode="after")
    def validate_price(self):
        if self.max_cost is not None and self.price_per_million is None:
            raise ValueError("设置金额上限需要提供每百万 token 的预算单价")
        return self

    def remaining_seconds(self, elapsed: float) -> float | None:
        if self.timeout_seconds is None:
            return None
        return max(0.0, self.timeout_seconds - elapsed)

    def calls_exhausted(self, calls: int) -> bool:
        return self.max_calls is not None and calls >= self.max_calls

    @property
    def token_limit(self) -> int | None:
        if self.max_cost is None:
            return self.max_tokens
        cost_tokens = int(
            Decimal(str(self.max_cost)) * 1_000_000 / Decimal(str(self.price_per_million))
        )
        return min(cost_tokens, self.max_tokens) if self.max_tokens is not None else cost_tokens


class UsageReport(BaseModel):
    limits: BudgetLimits
    calls: int = 0
    embedding_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_calls: int = 0
    estimated_cost: float | None = None
    elapsed_ms: int = 0
    stopped_by: str = ""


class BudgetExceeded(RuntimeError):
    """A stop signal, distinct from recoverable validation and model failures."""


_active: ContextVar[RunBudget | None] = ContextVar("active_budget", default=None)


class RunBudget:
    def __init__(self, limits: BudgetLimits):
        self.usage = UsageReport(limits=limits)
        self.started = time.monotonic()
        self.lock = Lock()
        self.reserved = 0

    @contextmanager
    def activate(self):
        token = _active.set(self)
        try:
            yield
        finally:
            _active.reset(token)

    def stop(self, reason: str):
        self.usage.stopped_by = reason
        raise BudgetExceeded(f"已停止，{reason} 预算不足。")

    def check(self):
        usage = self.usage
        if usage.stopped_by:
            self.stop(usage.stopped_by)
        elapsed = time.monotonic() - self.started
        remaining = usage.limits.remaining_seconds(elapsed)
        if remaining == 0:
            self.stop("timeout_seconds")
        cap = usage.limits.token_limit
        if cap is not None and usage.input_tokens + usage.output_tokens > cap:
            self.stop(self.token_reason())
        return remaining

    def token_reason(self):
        limits = self.usage.limits
        return "max_tokens" if limits.token_limit == limits.max_tokens else "max_cost"

    def reserve(self, body, embedding, estimate):
        with self.lock:
            remaining_time = self.check()
            u = self.usage
            if u.limits.calls_exhausted(u.calls):
                self.stop("max_calls")
            cap = u.limits.token_limit
            reserve = estimate
            capped = False
            if cap is not None:
                left = cap - u.input_tokens - u.output_tokens - self.reserved - estimate
                if left < (0 if embedding else 1):
                    self.stop(self.token_reason())
                if not embedding:
                    key = "max_tokens" if "messages" in body else "max_output_tokens"
                    capped = key not in body or left < body[key]
                    body[key] = min(left, body.get(key, left))
                    reserve += body[key]
            self.reserved += reserve
            u.calls += 1
            u.embedding_calls += int(embedding)
            return reserve, remaining_time, capped

    def settle(self, reserve, estimate, response, embedding, capped):
        truncated = False
        try:
            payload = response.json()
            raw = payload.get("usage") or {}
            inputs = raw.get("prompt_tokens", raw.get("input_tokens"))
            outputs = 0 if embedding else raw.get("completion_tokens", raw.get("output_tokens"))
            total = raw.get("total_tokens")
            if isinstance(total, int):
                if inputs is None and isinstance(outputs, int):
                    inputs = total - outputs
                elif outputs is None and isinstance(inputs, int):
                    outputs = total - inputs
            if capped:
                details = payload.get("incomplete_details") or {}
                choice = (payload.get("choices") or [{}])[0]
                truncated = (
                    details.get("reason") == "max_output_tokens"
                    or choice.get("finish_reason") == "length"
                )
        except (ValueError, AttributeError, TypeError, KeyError):
            inputs = outputs = None
        with self.lock:
            u = self.usage
            self.reserved -= reserve
            if not all(isinstance(n, int) and n >= 0 for n in (inputs, outputs)):
                u.estimated_calls += 1
                inputs = estimate
                outputs = 0 if embedding or response is None else len(response.content)
            u.input_tokens += inputs
            u.output_tokens += outputs
            if truncated:
                self.stop(self.token_reason())

    def report(self):
        u = self.usage
        u.elapsed_ms = int((time.monotonic() - self.started) * 1000)
        if u.limits.price_per_million:
            u.estimated_cost = (u.input_tokens + u.output_tokens) * u.limits.price_per_million / 1e6
        return u


def token_budget_active():
    budget = _active.get()
    return budget is not None and budget.usage.limits.token_limit is not None


def check_budget():
    budget = _active.get()
    if budget:
        budget.check()


def budgeted_post(client, url, *, headers, json_body):
    budget = _active.get()
    if budget is None:
        return client.post(url, headers=headers, json=json_body)
    body = dict(json_body)
    embedding = url.endswith("/embeddings")
    # Conservative UTF-8 byte estimate including the request envelope.
    estimate = len(json.dumps(body, ensure_ascii=False).encode("utf-8")) + 32
    reserve, remaining, capped = budget.reserve(body, embedding, estimate)
    response = None
    try:
        kwargs = {}
        if remaining is not None:
            timeout = getattr(client, "timeout", None)
            if isinstance(timeout, httpx.Timeout):
                phases = {
                    name: min(remaining, value) if value is not None else remaining
                    for name, value in timeout.as_dict().items()
                }
                kwargs["timeout"] = httpx.Timeout(**phases)
            else:
                kwargs["timeout"] = remaining
        response = client.post(url, headers=headers, json=body, **kwargs)
    finally:
        budget.settle(reserve, estimate, response, embedding, capped)
        budget.check()
    return response
