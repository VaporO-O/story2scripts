"""Versioned screenplay evidence. Novel facts and hypothetical changes never share this store."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import json

from .plot_state import screenplay_hash
from .plot_extraction import extract_plot_events
from .logic_engine import reason_story
from .screenplay import Screenplay
from .task_context import ContextManager, EvidenceItem, Task


@dataclass(frozen=True)
class SceneNote:
    scene_id: str
    fingerprint: str
    summary: str
    participants: frozenset[str]
    props: frozenset[str]
    present: bool


def _note(scene) -> SceneNote:
    # Keep verified draft content as draft evidence, never promote it into novel facts.
    content = " ".join(e.text for e in scene.elements if e.type == "action")
    return SceneNote(
        scene.id,
        sha256(scene.model_dump_json().encode()).hexdigest(),
        f"{scene.summary[:100]} {content[-140:]}".strip(),
        frozenset(scene.characters_present + scene.characters),
        frozenset(scene.props),
        scene.timeline_mode == "present",
    )


class DraftMemory:
    def __init__(self, script: Screenplay):
        self.version = screenplay_hash(script)
        self.notes = tuple(_note(s) for s in script.scenes)
        self._positions = {n.scene_id: i for i, n in enumerate(self.notes)}
        self.changed = set()
        self.invalidated = set()
        self._views = {}
        self._transitions = None

    def update(self, script: Screenplay):
        """Recompute from the first changed scene. Old source and old derived views stay isolated."""
        version = screenplay_hash(script)
        if version == self.version:
            return
        fresh = tuple(_note(s) for s in script.scenes)
        previous = {n.scene_id: n for n in self.notes}
        current = {n.scene_id: n for n in fresh}
        self.changed.update(
            k for k in previous.keys() | current.keys() if previous.get(k) != current.get(k)
        )
        first = next(
            (i for i, (a, b) in enumerate(zip(self.notes, fresh)) if a != b),
            min(len(self.notes), len(fresh)),
        )
        if first == len(fresh) == len(self.notes):
            first = 0  # globals or plot state changed
        self.invalidated.update(n.scene_id for n in (*self.notes[first:], *fresh[first:]))
        self.notes = self.notes[:first] + fresh[first:]
        self._positions = {n.scene_id: i for i, n in enumerate(self.notes)}
        self.version = version
        self._views.clear()
        self._transitions = None

    def _effects(self, script):
        if self._transitions is None:
            # Rule-only replay is deterministic, even inside a hybrid Agent run.
            ledger = extract_plot_events(script, plot_mode="local")
            changes = script.plot_state.changes if script.plot_state else ()
            proof = reason_story(script, ledger.logic, changes)
            names = {e.id: e.name for e in ledger.logic.entities}
            transitions = []
            for step in proof.steps:
                idx = self._positions.get(step.scene_id, -1)
                if idx < 0 or step.status != "applied" or not self.notes[idx].present:
                    continue
                for fact in step.effects:
                    values = [
                        names.get(x, x)
                        for x in (fact.subject, fact.predicate, fact.target, fact.value)
                    ]
                    transitions.append(
                        (idx, fact.key(), json.dumps([step.scene_id, *values], ensure_ascii=False))
                    )
            self._transitions = tuple(transitions)
        return self._transitions

    def view(self, script, target, task: Task, goal=""):
        # Recompute a private snapshot if a specialist has reverted an edit or
        # opened another branch, without publishing the speculative version.
        if screenplay_hash(script) != self.version:
            return DraftMemory(script).view(script, target, task, goal)
        cursor = self._positions[target.id]
        key = (self.version, target.id, task, goal)
        if key in self._views:
            return self._views[key]
        current = self.notes[cursor]
        if not current.present:
            cursor = min(cursor, self._positions.get(target.event_time_scene_id, 0))
        prior = self.notes[:cursor]
        pool = []
        for i, note in enumerate(prior):
            if not note.present:
                continue
            shared = bool(note.props & current.props or note.participants & current.participants)
            kind = "dependency" if shared else "recent" if i >= cursor - 2 else "summary"
            pool.append(EvidenceItem(note.scene_id, kind, note.summary, i, self.version))
        state = script.plot_state
        facts = {}
        if cursor:
            for idx, fact_key, text in self._effects(script):
                if idx < cursor:
                    facts[fact_key] = (idx, text)
        if state:
            for f in state.facts:
                idx = self._positions.get(f.valid_from_scene_id, -1)
                if 0 <= idx < cursor and self.notes[idx].present:
                    k = (f.subject, f.predicate, f.target)
                    if k not in facts or idx >= facts[k][0]:
                        facts[k] = (idx, f.model_dump_json())
        for i, (idx, text) in enumerate(facts.values()):
            pool.append(EvidenceItem(f"fact-{i}", "fact", text, idx, self.version))
        query = " ".join([goal, target.summary, target.conflict, *target.props])
        selection = ContextManager(task, query, version=self.version).select(
            pool, before=cursor, capacity=2800, limit=7, chronological=True
        )
        # Keep current-scene constraints intact even if optional history is trimmed.
        constraints = []
        if state:
            constraints = [
                c.model_dump(mode="json")
                for c in state.changes
                if c.effective_scene_id == target.id
            ]
            if state.logic:
                constraints.extend(
                    e.model_dump(mode="json", exclude_defaults=True)
                    for s in state.logic.scenes
                    if s.scene_id == target.id
                    for e in s.events
                )
        view = {
            "history": [{"source": n.key, "kind": n.kind, "text": n.text} for n in selection.items],
            "constraints": constraints,
        }
        self._views[key] = view
        return view

    def receipt(self):
        return {
            "version": self.version,
            "changed": sorted(self.changed),
            "invalidated": sorted(self.invalidated),
        }


_active: ContextVar[DraftMemory | None] = ContextVar("draft_memory", default=None)


@contextmanager
def draft_scope(script: Screenplay, *, reuse: bool = False):
    current = _active.get()
    if reuse and current is not None and current.version == screenplay_hash(script):
        yield current
        return
    memory = DraftMemory(script)
    token = _active.set(memory)
    try:
        yield memory
    finally:
        _active.reset(token)


def record_edit(script):
    memory = _active.get()
    if memory is not None:
        memory.update(script)


def scene_context(script, target, task: Task, goal=""):
    memory = _active.get() or DraftMemory(script)
    view = memory.view(script, target, task, goal)
    names = set(target.characters + target.characters_present)
    names.update(e.character for e in target.elements if e.type == "dialogue")
    candidates = json.dumps(view, ensure_ascii=False)
    roster = [
        {"id": c.id, "name": c.name}
        for c in script.characters
        if c.id in names or c.name in candidates or c.name in target.summary
    ]
    return {
        "title": script.title,
        "genre": script.genre,
        "adaptation_type": script.adaptation_type,
        "characters": roster,
        "global_state": {"locations": [target.location], "characters": roster},
        "plot_state": view["constraints"],
        "history": view["history"],
    }
