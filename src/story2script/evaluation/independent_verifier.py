"""External, deterministic acceptance. No planner, Agent status, scores or self-verdict."""

from __future__ import annotations

import re

from pydantic import ValidationError

from ..logic_engine import reason_story
from ..plot_extraction import extract_plot_events
from ..screenplay import Screenplay
from .novel_cases import Task


def audit_task(
    original: Screenplay, candidate: Screenplay, task: Task, plot=None
) -> dict[str, bool]:
    """Executable contracts for the controlled editing tasks, not a creative quality judge."""
    try:
        draft = Screenplay.model_validate(candidate.model_dump())
    except (ValidationError, AttributeError):
        return {"schema": False}
    checks = {
        "schema": True,
        "metadata": original.model_dump(exclude={"scenes"}) == draft.model_dump(exclude={"scenes"}),
        "scene_order": [s.id for s in original.scenes] == [s.id for s in draft.scenes],
    }
    if task.route == "inspect":
        checks["unchanged"] = original == draft
        checks["impact"] = (
            plot is not None
            and plot.valid is True
            and set(plot.affected_scene_ids) == set(task.affected)
        )
        return checks
    scenes = {scene.id: scene for scene in draft.scenes}
    # Rebuild from the actual draft without trusting result.plot or a supplied ledger.
    if draft.plot_state is None:
        ledger = extract_plot_events(draft, plot_mode="local")
        checks["continuity"] = reason_story(draft, ledger.logic, ()).valid
    for prior in original.scenes:
        sid = prior.id
        new = scenes.get(sid)
        if sid not in task.checks or not new:
            checks[f"{sid}.protected"] = prior == new
            continue
        # These tasks only add camera notes or obstacles. Keep the original actions
        # as separate, ordered beats: a copy in summary/metadata does not count.
        actions = [e.text.strip() for e in new.elements if e.type == "action"]
        old = [e.text.strip() for e in prior.elements if e.type == "action"]
        remaining = iter(actions)
        checks[f"{sid}.events"] = all(text in remaining for text in old)
        checks[f"{sid}.identity"] = all(
            getattr(prior, k) == getattr(new, k)
            for k in (
                "source_chapter",
                "characters_present",
                "timeline_mode",
                "event_time_scene_id",
            )
        )
        if "camera" in task.checks[sid]:
            original_hints = {h.strip() for h in prior.camera_hints}
            checks[f"{sid}.camera"] = any(
                h.strip() not in original_hints
                and re.search(r"镜头|近景|全景|特写|远景|景别|中景|跟拍|俯拍|仰拍|推镜|运镜", h)
                for h in new.camera_hints
            )
            if "conflict" not in task.checks[sid]:
                checks[f"{sid}.unchanged_body"] = new.elements == prior.elements
        if "conflict" in task.checks[sid]:
            checks[f"{sid}.conflict"] = (
                bool(new.conflict.strip())
                and new.conflict.strip() != prior.conflict.strip()
                and any(a and a not in old for a in actions)
            )
    return checks
