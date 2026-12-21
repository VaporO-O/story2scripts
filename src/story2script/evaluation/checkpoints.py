"""Versioned checkpoints for conversion and review comparisons."""

import json
from pathlib import Path

from .models import CaseReport, EvalFailure
from .reporting import write_json

CHECKPOINT_VERSION = "2"


def _checkpoint_case_payload(case: CaseReport) -> dict:
    payload = case.model_dump(mode="json")
    payload["source_text"] = case.source_text
    for name, row in case.variants.items():
        payload["variants"][name]["screenplay"] = (
            row.screenplay.model_dump(mode="json") if row.screenplay is not None else None
        )
    return payload


def _write_checkpoint(
    path: Path,
    config: dict,
    cases: list[CaseReport],
    failures: list[EvalFailure],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "checkpoint_version": CHECKPOINT_VERSION,
        "config": config,
        "cases": [_checkpoint_case_payload(case) for case in cases],
        "failures": [failure.model_dump(mode="json") for failure in failures],
    }
    write_json(path, payload)


def _load_checkpoint(
    path: Path, expected_config: dict
) -> tuple[list[CaseReport], list[EvalFailure]]:
    config, cases, failures = _read_checkpoint(path)
    if config != expected_config:
        raise ValueError("评测 checkpoint 配置与本次运行不一致，不能恢复。")
    return cases, failures


def _read_checkpoint(path: Path) -> tuple[dict, list[CaseReport], list[EvalFailure]]:
    if not path.is_file():
        raise ValueError(f"找不到评测 checkpoint：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"评测 checkpoint 无法读取：{path}") from exc
    if payload.get("checkpoint_version") != CHECKPOINT_VERSION:
        raise ValueError(f"评测 checkpoint 版本不受支持：{path}")
    config = payload.get("config")
    if not isinstance(config, dict):
        raise ValueError(f"评测 checkpoint 缺少运行配置：{path}")
    try:
        cases = [CaseReport.model_validate(item) for item in payload.get("cases", [])]
        failures = [EvalFailure.model_validate(item) for item in payload.get("failures", [])]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"评测 checkpoint 内容无效：{path}") from exc
    return config, cases, failures


def _shared_checkpoint_config(config: dict) -> dict:
    return {key: value for key, value in config.items() if key != "datasets"}
