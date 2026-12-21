"""Offline, fixed-answer request replay. Measures coverage and sizing, not literary quality."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from ..converter import DemoConverter
from ..llm_client import LLMClient
from ..parser import parse_chapters
from ..plot_extraction import extract_plot_events
from ..plot_models import PlotPlanRequest
from ..plot_revision import create_plan, generate_revision
from ..yaml_export import screenplay_to_yaml
from .reporting import write_json

SAMPLE = Path(__file__).resolve().parents[3] / "examples" / "低智商犯罪(example).txt"
WINDOWS = (8192, 16384, 32768, 131072)


class Replay(LLMClient):
    """Use the production request builder and context checks without sending text."""

    def __init__(self, window, script):
        super().__init__(
            client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))),
            load_dotenv=False,
            overrides={
                "AI_MODEL": "offline",
                "AI_CONTEXT_WINDOW": str(window),
                "AI_MAX_TOKENS": str(min(8192, window // 4)),
                "AI_CONTEXT_MARGIN": "256",
                "AI_TOKEN_ENCODING": "",
                "AI_WIRE_API": "chat",
                "AI_TEMPERATURE": "0.3",
            },
        )
        self.scenes = {s.id: s for s in script.scenes}
        self.ledger = {s.scene_id: s for s in extract_plot_events(script).logic.scenes}
        self.sizes = []
        self.checked = []
        self.audits = 0

    def complete_json(self, prompt, *, use_cache, prompt_id):
        body = self.generation_request(prompt)[1]
        self.context_window.check(body)
        self.sizes.append(self.context_window.count(body))
        ctx = json.loads(prompt.split("上下文 JSON：", 1)[1])
        event = {"id": "exit-fang", "actor": "character-10", "kind": "exit"}
        action = "方超离场。"
        if prompt_id == "plot.strategy":
            response = {"target_event": event, "strategy": "让方超在场末离场，核对后续行动。"}
        elif prompt_id == "plot.rewrite":
            response = self.scenes[ctx["scene"]["id"]].model_dump(mode="json")
            response["elements"].append({"type": "action", "text": action})
        elif prompt_id == "plot.scene_review":
            sid = ctx["scene"]["id"]
            ledger = self.ledger[sid].model_dump(mode="json")
            if sid == "scene-11":
                n = len(ledger["coverage"])
                event["evidence"] = [{"scene_id": sid, "element_index": n, "quote": action}]
                ledger["events"].append(event)
                ledger["coverage"].append(
                    {"element_index": n, "event_ids": [event["id"]], "explanation": "离场动作"}
                )
            response = {"scene_id": sid, "logic": ledger, "issues": [], "facts": []}
        elif prompt_id == "plot.audit":
            self.audits += 1
            self.checked.extend(ctx["required_scene_ids"])
            response = {"scanned_scene_ids": ctx["required_scene_ids"], "issues": []}
        else:
            raise AssertionError(prompt_id)
        return json.dumps(response, ensure_ascii=False)


def measure(window, script):
    request = PlotPlanRequest(
        yaml_text=screenplay_to_yaml(script),
        scene_id="scene-11",
        character_id="character-10",
        instruction="让方超在本场结束时离场。",
        operation="exit",
    )
    client = Replay(window, script)
    row = {"window": window, "input_limit": client.context_window.input_limit}
    try:
        plan = create_plan(request, client=client)
        revision = generate_revision(plan.plan_id, plan.plan_id, client=client)
        expected = [s.id for s in script.scenes[10:]]
        row.update(
            complete=(
                revision.status == "candidate"
                and revision.reasoning.valid
                and revision.scanned_scene_ids == client.checked == expected
            ),
            reviewed=len(revision.scanned_scene_ids),
            audited=len(client.checked),
            audit_batches=client.audits,
            estimate=plan.estimated_calls,
        )
    except ValueError as exc:
        row.update(complete=False, error=str(exc))
    finally:
        client.client.close()
    return dict(row, requests=len(client.sizes), peak=max(client.sizes, default=0))


def run(output):
    text = SAMPLE.read_text(encoding="utf-8-sig")
    script = DemoConverter().convert(parse_chapters(text), title="低智商犯罪")
    with (
        TemporaryDirectory() as root,
        patch.dict(
            os.environ,
            {
                "STORY2SCRIPT_JOBS_DB": str(Path(root) / "plot.db"),
            },
        ),
    ):
        rows = [measure(window, script) for window in WINDOWS]
    report = {
        "sample": SAMPLE.name,
        "mode": "offline_replay",
        "scenes": len(script.scenes),
        "required": len(script.scenes) - 10,
        "results": rows,
    }
    write_json(output, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(any(not row["complete"] for row in rows))
