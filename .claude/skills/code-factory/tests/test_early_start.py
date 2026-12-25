"""The design, tests and code are drafted from the recommended answers while the user answers and approves."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

import pytest
from factory import CONFIG, DECISIONS, PLAN, common, load, new_job, ok, refused, run, write, write_tests
from test_clear_requirements import GOOD

DRAFT = ".factory/draft/j"
OPEN = (GOOD.replace("DECISION: ACCEPT", "DECISION: NEEDS-INFO")
        + "\n## Questions\n### Functional\n1. **High** Which greeting?\n   - A. Hello (Recommended)\n")


def draft_run(root: Path, *args: str) -> Any:
    return run(root / DRAFT, *args)


def draft_next(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(ok(draft_run(root, "next", "j")))
    return data


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """The user is reading intake's questions."""
    new_job(tmp_path, "needs-info", kind=None, services=[])
    write(tmp_path, ".factory/docs/j/brief.md", "greet\n")
    write(tmp_path, ".factory/docs/j/plan.md", PLAN)
    write(tmp_path, ".factory/docs/j/requirements.md", OPEN)
    write(tmp_path, "README.md", "readme\n")
    write(tmp_path, "CLAUDE.md", "rules\n")
    return tmp_path


def design(root: Path) -> None:
    """The draft's spec writer is done."""
    d = root / DRAFT
    write(d, ".factory/docs/j/design.md", "SPEC: j\n\n" + "\n".join(CONFIG["kinds"]["backend"]["spec_headings"])
          + "\nSTART api: uv run main.py\n"
          "LOAD: {\"method\": \"GET\", \"path\": \"/\", \"per_second\": 5}\n\n"
          "## Failure Modes\n- **FM-1**: empty name\n")
    write(d, ".factory/docs/j/briefing.md", "b\n")
    write(d, ".factory/docs/j/workplan.md", "WORKPLAN: j\n\n### Task: api\n### Task: tests\n\n## Test fixtures\n\n"
          + "\n".join(CONFIG["workplan_headings"]) + "\n")
    write(d, "docs/DESIGN.md", DECISIONS)
    write(d, "AGENTS.md", "a\n")
    write(d, "CLAUDE.md", "@AGENTS.md\nrules\n")


def written(root: Path) -> None:
    d = root / DRAFT
    write_tests(d, "example", "edge", "risk")
    write(d, ".factory/docs/j/tests.md", "STATUS: READY\n")
    write(d, ".factory/TEST_MAP.md", "# Test map\n\n## j\n\n| Requirement | Feature | Tests |\n|---|---|---|\n"
          "| FR-1 | greeting | `test_example_x`, `test_edge_x` |\n| FM-1 | greeting | `test_risk_x` |\n")
    write(d, ".factory/jobs/j/workspace/app/main.py", "X = 1\n")
    write(d, ".factory/jobs/j/workspace/.venv/x.txt", "x\n")
    write(d, ".factory/docs/j/build-api.md", "STATUS: READY\n")


def drafted(root: Path) -> None:
    ok(run(root, "draft", "j"))
    design(root)
    ok(draft_run(root, "advance", "j", "tests"))
    written(root)


def answer(root: Path, requirements: str = GOOD) -> None:
    """The user answered and intake wrote the final requirements."""
    write(root, ".factory/docs/j/requirements.md", requirements)
    write(root, "docs/DESIGN.md", DECISIONS.replace("One process.", "Greeting."))
    write(root, "a.txt", "defaults\n")
    ok(run(root, "answer", "j", "--file", str(root / "a.txt")))
    ok(run(root, "advance", "j", "approve-plan"))


def test_example_the_draft_starts_while_the_user_answers(ws: Path) -> None:
    out = json.loads(ok(run(ws, "next", "j")))
    assert out["action"] == "ask-user" and "draft j" in out["draft"]
    ok(run(ws, "draft", "j"))
    step = draft_next(ws)
    assert step["subagent_type"] == "cf-spec-writer"
    assert "DRAFT" in step["prompt"] and str(ws / DRAFT) in step["prompt"]
    assert load(ws)["stage"] == "needs-info"  # the job itself still waits for the user
    assert not (ws / ".factory/docs/j/design.md").exists()


def test_example_an_approved_plan_takes_the_draft_over(ws: Path) -> None:
    drafted(ws)
    assert draft_next(ws)["action"] == "wait-approval"
    refused(draft_run(ws, "advance", "j", "build"), "approve")
    assert not (ws / "app").exists() and not (ws / "tests").exists()
    answer(ws)
    ok(run(ws, "approve", "j"))
    job = load(ws)
    assert job["stage"] == "tests"
    assert (ws / "tests/test_app.py").exists() and not (ws / "app").exists()
    assert not list((ws / ".factory/jobs/j/workspace").rglob(".venv"))
    log = (ws / "docs/DESIGN.md").read_text(encoding="utf-8")
    assert "Greeting" in log and "One process" in log
    assert json.loads(ok(run(ws, "next", "j")))["action"] == "run"
    ok(run(ws, "advance", "j", "build"))
    assert load(ws)["stage"] == "gate"
    assert (ws / "app/main.py").exists()
    assert "confirmed" in load(ws)["red_phase"]


def test_example_a_changed_answer_updates_only_what_it_touches(ws: Path) -> None:
    drafted(ws)
    write(ws, ".factory/docs/j/plan.md", PLAN.replace("\n### Risks", "| 4 | Leave | Says bye | 1 | FR-2 |\n\n### Risks"))
    answer(ws, GOOD.replace("**FR-1**", "**FR-2**: bye\n  - Works when: a\n  - Fails safely when: b\n"
                            "  - Edge cases: c\n- **FR-1**", 1))
    ok(run(ws, "approve", "j"))
    step = json.loads(ok(run(ws, "next", "j")))
    assert (step["stage"], step["subagent_type"]) == ("spec", "cf-spec-writer")
    assert "DRAFT UPDATE" in step["prompt"]
    changes = (ws / ".factory/docs/j/draft-changes.md").read_text(encoding="utf-8")
    assert "FR-2" in changes and "FR-1" not in changes
    p = ws / ".factory/docs/j/design.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nGoodbye.\n", encoding="utf-8")
    ok(run(ws, "advance", "j", "tests"))
    out = json.loads(ok(run(ws, "next", "j")))
    assert [a["subagent_type"] for a in out["agents"]] == ["cf-test-writer", "cf-backend-builder"]
    assert all("DRAFT UPDATE" in a["prompt"] and "design-changes.diff" in a["prompt"] for a in out["agents"])
    assert (ws / ".factory/jobs/j/workspace/app/main.py").exists()  # updated, not written again


def test_edge_a_change_that_leaves_the_design_as_it_is_keeps_the_written(ws: Path) -> None:
    drafted(ws)
    answer(ws, GOOD.replace("60 seconds", "90 seconds"))
    ok(run(ws, "approve", "j"))
    assert load(ws)["stage"] == "spec"
    ok(run(ws, "advance", "j", "tests"))
    assert json.loads(ok(run(ws, "next", "j")))["action"] == "run"


def test_risk_question_marks_and_spaces_are_not_a_change(ws: Path) -> None:
    write(ws, ".factory/docs/j/requirements.md", OPEN.replace("Works when: ", "Works when:  (Q1, Q3) ", 1))
    drafted(ws)
    answer(ws)
    ok(run(ws, "approve", "j"))
    assert load(ws)["stage"] == "tests"


@pytest.mark.parametrize(("drafted_as", "same"), [
    ("- NFR-1: p95 under 200 ms (proposed)", True),
    ("- NFR-1: p95 under 200 ms (the latency number is proposed)", True),
    ("- NFR-1: p95 under 100 ms (proposed)", False),
])
def test_risk_a_removed_proposed_mark_is_not_a_change(tmp_path: Path, drafted_as: str, same: bool) -> None:
    import draft
    old = write(tmp_path, "old.md", GOOD.replace("- NFR-1: p95 under 200 ms", drafted_as))
    assert (draft.changes(old, write(tmp_path, "new.md", GOOD)) == "") is same


def test_risk_an_answer_that_reshapes_the_app_drops_the_draft(ws: Path) -> None:
    drafted(ws)
    answer(ws, GOOD.replace("SERVICES: api:python", "SERVICES: api:python, worker:python"))
    assert "dropped" in ok(run(ws, "approve", "j"))
    assert load(ws)["stage"] == "spec"
    assert not (ws / ".factory/docs/j/design.md").exists()


def test_risk_approval_waits_for_the_draft_agents(ws: Path) -> None:
    drafted(ws)
    (ws / DRAFT / ".factory/docs/j/build-api.md").unlink()
    answer(ws)
    refused(run(ws, "approve", "j"), "build-api.md", "--drop-draft")
    assert load(ws)["stage"] == "approve-plan"
    ok(run(ws, "approve", "j", "--drop-draft"))
    assert load(ws)["stage"] == "spec"


@pytest.mark.parametrize(("old", "new", "word"), [
    ("Which greeting?", 'Overrides the brief: "greet". Which?', "overrides the brief"),
    ("DECISION: NEEDS-INFO", "DECISION: NEEDS-INFO\nDRAFT: no - storage is open", "storage is open"),
])
def test_risk_some_questions_must_be_answered_first(ws: Path, old: str, new: str, word: str) -> None:
    write(ws, ".factory/docs/j/requirements.md", OPEN.replace(old, new))
    refused(run(ws, "draft", "j"), word)
    assert "draft" not in json.loads(ok(run(ws, "next", "j")))


def test_edge_a_user_edit_of_claude_md_is_kept(ws: Path) -> None:
    drafted(ws)
    write(ws, "CLAUDE.md", "@AGENTS.md\nmy own edit\n")
    answer(ws)
    ok(run(ws, "approve", "j"))
    assert "my own edit" in (ws / "CLAUDE.md").read_text(encoding="utf-8")


def test_edge_the_two_halves_of_the_tests_are_joined_when_the_draft_is_taken_over(ws: Path) -> None:
    drafted(ws)
    d = ws / DRAFT
    (d / ".factory/docs/j/tests.md").unlink()
    (d / ".factory/TEST_MAP.md").unlink()
    head = "STATUS: READY\n\n## Map\n\n| Requirement | Feature | Tests |\n|---|---|---|\n"
    write(d, ".factory/docs/j/tests-happy.md", head + "| FR-1 | greeting | `test_example_x` |\n")
    answer(ws)
    refused(run(ws, "approve", "j"), "tests-negative.md")
    write(d, ".factory/docs/j/tests-negative.md",
          head + "| FR-1 | greeting | `test_edge_x` |\n| FM-1 | greeting | `test_risk_x` |\n")
    ok(run(ws, "approve", "j"))
    ok(run(ws, "advance", "j", "build"))
    assert common.map_rows(ws, "j")["FR-1"] == ["test_example_x", "test_edge_x"]


def test_risk_the_timeline_tells_waiting_for_the_user_from_waiting_for_the_draft(ws: Path) -> None:
    drafted(ws)
    report = ws / DRAFT / ".factory/docs/j/build-api.md"
    report.unlink()
    answer(ws)
    refused(run(ws, "approve", "j"), "approval is noted")
    noted = load(ws)["approved_at"]
    refused(run(ws, "approve", "j"), "build-api.md")
    assert load(ws)["approved_at"] == noted  # the first time counts
    write(ws, f"{DRAFT}/.factory/docs/j/build-api.md", "STATUS: READY\n")
    done = dt.datetime.fromisoformat(noted) + dt.timedelta(minutes=7)
    os.utime(report, (done.timestamp(), done.timestamp()))
    ok(run(ws, "approve", "j"))
    job = load(ws)
    steps = [(e["from"], e["to"]) for e in job["history"]]
    assert steps[-3:] == [("approve-plan", "draft"), ("draft", "spec"), ("spec", "tests")]
    assert job["history"][-3]["at"] == noted and "approved_at" not in job
    assert job["draft_times"]["ready"] == done.isoformat()  # the last report, not the end of the design
    text = (ws / ".factory/docs/j/progress.md").read_text(encoding="utf-8")
    assert "**Draft (design, tests and code):**" in text and f"to {done:%H:%M:%S}" in text


def test_edge_a_changed_answer_forgets_the_noted_approval(ws: Path) -> None:
    drafted(ws)
    (ws / DRAFT / ".factory/docs/j/build-api.md").unlink()
    answer(ws)
    refused(run(ws, "approve", "j"), "approval is noted")
    answer(ws)
    assert "approved_at" not in load(ws)


def test_edge_an_existing_repo_has_no_draft(tmp_path: Path) -> None:
    new_job(tmp_path, "approve-plan", layout="existing")
    write(tmp_path, ".factory/docs/j/requirements.md", GOOD)
    refused(run(tmp_path, "draft", "j"), "new project")


def test_edge_the_draft_job_is_not_listed_as_a_job(ws: Path) -> None:
    ok(run(ws, "draft", "j"))
    assert ok(run(ws, "status")).count("needs-info") == 1
    assert common.docs_dir(ws, "j").exists()
