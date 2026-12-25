"""Section F: later cycles are cheaper. rescan, edits in place, models by size, reviews of the diff only."""

from __future__ import annotations

from pathlib import Path

import pytest
from factory import (
    CONFIG,
    PLAN,
    SKILL,
    common,
    entry,
    finished,
    git,
    load,
    new_job,
    next_action,
    ok,
    refused,
    run,
    set_job,
    write,
)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    finished(tmp_path, gate_entries=0)
    return tmp_path


# ---------------------------------------------------------------- rescan (F1)

def rescan(ws: Path) -> None:
    write(ws, "app/main.py", "X = 2\n")
    ok(run(ws, "rescan", "j"))


def test_example_rescan_shows_the_agent_what_changed(ws: Path) -> None:
    git(ws, "init", "-q")
    git(ws, "add", "app")
    git(ws, "commit", "-q", "-m", "Raise X to two")
    note = write(ws, "note.txt", "We decided X is two.\n")
    write(ws, "app/main.py", "X = 2\n")
    ok(run(ws, "rescan", "j", "--file", str(note)))
    out = next_action(ws)
    assert out["stage"] == "rescan"
    assert out["subagent_type"] == "cf-spec-writer"
    diff = next(Path(w.rstrip(".,")) for w in out["prompt"].split() if w.rstrip(".,").endswith(".diff"))
    text = diff.read_text(encoding="utf-8")
    assert "-X = 1" in text and "+X = 2" in text
    assert "Raise X to two" in text
    assert "feedback-1.md" in out["prompt"]


def test_example_rescan_goes_to_the_gate_after_the_records_are_updated(ws: Path) -> None:
    rescan(ws)
    p = ws / ".factory/docs/j/requirements.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nnew text\n", encoding="utf-8")
    refused(run(ws, "advance", "j", "gate"), "HISTORY.md")
    entry(ws)
    ok(run(ws, "advance", "j", "gate"))
    assert common.changed_docs(ws, load(ws)) == []  # the updated requirements are the approved ones now


def test_edge_rescan_updates_the_records_before_the_arbiter_judges_the_tests(ws: Path) -> None:
    p = ws / "tests/test_app.py"
    p.write_text(p.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")
    ok(run(ws, "rescan", "j"))
    assert next_action(ws)["subagent_type"] == "cf-spec-writer"
    entry(ws)
    ok(run(ws, "advance", "j", "gate"))
    assert next_action(ws)["subagent_type"] == "cf-arbiter"


def test_edge_rescan_without_changes_or_note_is_refused(ws: Path) -> None:
    refused(run(ws, "rescan", "j"), "nothing changed")


def test_edge_rescan_needs_a_done_job(ws: Path) -> None:
    set_job(ws, stage="build")
    refused(run(ws, "rescan", "j"), "build")


# ---------------------------------------------------------------- edits in place (F2) and size (F3)

def followup(ws: Path) -> None:
    ok(run(ws, "followup", "j", "--file", str(write(ws, "req.txt", "Also say goodbye.\n"))))


def test_example_followup_keeps_the_design_to_edit(ws: Path) -> None:
    followup(ws)
    assert (ws / ".factory/docs/j/design.md").exists()
    assert (ws / ".factory/docs/j/history/v1/design.md").exists()


def test_risk_design_without_a_changes_section_is_refused(ws: Path) -> None:
    followup(ws)
    write(ws, ".factory/docs/j/design.md", "SPEC: j\n" + "\n".join(CONFIG["kinds"]["backend"]["spec_headings"]) + "\n")
    set_job(ws, stage="spec")
    refused(run(ws, "advance", "j", "tests"), "## Changes in v2")


REQ = ("DECISION: ACCEPT\nTITLE: j\nKIND: backend\nDIFFICULTY: hard\nDOMAIN: cli\nSERVICES: api:python\n"
       "STORAGE: none\nDEPLOY: local\n"
       "TEST_LIMITS: 40 cases, 60 seconds, load check yes\n{size}\n"
       "## Brief trace\n| Brief | By |\n|---|---|\n| greet | FR-1 |\n\n"
       "## Requirements\n### Functional\n- FR-1: greets\n  - Works when: a\n  - Fails safely when: b\n"
       "  - Edge cases: c\n\n{changes}\n")


def plan(ws: Path, size: str, changes: str = "## Changes in v2\n- x\n") -> None:
    followup(ws)
    write(ws, ".factory/docs/j/plan.md", PLAN)
    write(ws, ".factory/docs/j/requirements.md", REQ.format(size=size, changes=changes))


@pytest.mark.parametrize(("size", "changes", "word"), [
    ("", "## Changes in v2\n- x\n", "SIZE"),
    ("SIZE: huge\n", "## Changes in v2\n- x\n", "SIZE"),
    ("SIZE: small\n", "", "## Changes in v2"),
])
def test_risk_change_request_needs_its_size_and_changes(ws: Path, size: str, changes: str, word: str) -> None:
    plan(ws, size, changes)
    refused(run(ws, "advance", "j", "approve-plan"), word)


@pytest.mark.parametrize(("size", "model"), [("small", "sonnet"), ("large", "opus")])
def test_example_the_size_picks_the_model(ws: Path, size: str, model: str) -> None:
    plan(ws, f"SIZE: {size}\n")
    ok(run(ws, "advance", "j", "approve-plan"))
    ok(run(ws, "approve", "j"))
    assert next_action(ws)["model"] == model


def test_edge_first_version_needs_no_size(tmp_path: Path) -> None:
    new_job(tmp_path, "intake", difficulty=None)
    write(tmp_path, ".factory/docs/j/plan.md", PLAN)
    write(tmp_path, ".factory/docs/j/requirements.md", REQ.format(size="", changes=""))
    ok(run(tmp_path, "advance", "j", "approve-plan"))


# ---------------------------------------------------------------- review of the diff only (F4)

def test_example_second_review_reads_only_the_diff(ws: Path) -> None:
    write(ws, ".factory/docs/j/rounds/1/review.md", "VERDICT: CHANGES\n")
    write(ws, "app/main.py", "X = 3\n")
    set_job(ws, stage="review", round=2, reviewed_version=1)
    out = next_action(ws)
    assert out["model"] == "sonnet"
    for part in ("only", ".diff", str(Path("rounds/1/review.md")), "checks.md"):
        assert part in out["prompt"]


@pytest.mark.parametrize("values", [{"round": 1}, {"round": 2, "reviewed_version": None},
                                    {"round": 2, "version": 2, "reviewed_version": 1}])
def test_edge_first_review_of_a_version_is_a_full_one(ws: Path, values: dict[str, int | None]) -> None:
    set_job(ws, **{"stage": "review", **values})
    out = next_action(ws)
    assert out["model"] == "opus"
    assert ".diff" not in out["prompt"]


def test_example_a_finished_review_is_remembered(ws: Path) -> None:
    set_job(ws, stage="review", reviewed_version=None)
    write(ws, ".factory/docs/j/rounds/1/review.md", "VERDICT: CHANGES\n")
    ok(run(ws, "advance", "j", "build"))
    assert load(ws)["reviewed_version"] == 1


# ---------------------------------------------------------------- shared rules (F5)

def test_example_every_prompt_names_the_shared_rules(ws: Path) -> None:
    assert (SKILL / "agent-rules.md").exists()
    for stage in ("intake", "spec", "tests", "review", "report"):
        set_job(ws, stage=stage)
        assert str(SKILL / "agent-rules.md") in next_action(ws)["prompt"]
