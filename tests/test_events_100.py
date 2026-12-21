import pytest

from story2script.evaluation.__main__ import _parser
from story2script.evaluation.benchmark import plan
from story2script.evaluation.novel_cases import (
    DEFAULT_DATASET,
    EXAMPLES_DIR,
    Dataset,
    extraction_script,
    load_cases,
)

EXPANDED = DEFAULT_DATASET.with_name("events-100.json")


def test_events_100_fixtures_and_paired_plan():
    data = Dataset.model_validate_json(EXPANDED.read_bytes())
    original = Dataset.model_validate_json(DEFAULT_DATASET.read_bytes())
    assert data.events[:14] == original.events
    assert len(data.events) == 100
    assert sum(len(case.expected) for case in data.events) == 97
    assert sum(not case.expected for case in data.events) == 21
    assert sum(any(c.adaptation for c in case.clips) for case in data.events) == 23
    for case in data.events:
        assert all(clip.start < clip.end <= data.length for clip in case.clips)

    args = _parser().parse_args(
        ["benchmark", "--suite", "events", "--mode", "ai", "--repeats", "3"]
    )
    jobs = plan(data, args)
    assert len(jobs) == 900
    assert {(suite, case.id, rep, variant) for suite, case, rep, variant in jobs} == {
        ("events", case.id, rep, variant)
        for case in data.events
        for rep in range(1, 4)
        for variant in ("local", "llm", "hybrid")
    }


def test_events_100_unique_actions_with_full_novel():
    novel = EXAMPLES_DIR / "低智商犯罪.txt"
    if not novel.is_file():
        pytest.skip("Full novel is a local fixture")
    data, source = load_cases(EXPANDED, novel)
    actions = {extraction_script(case, source).scenes[0].elements[0].text for case in data.events}
    assert len(actions) == len(data.events)
