"""Section J: small jobs on a finished app (fix, review, docs) without intake, plan or spec."""

from __future__ import annotations

from pathlib import Path

import pytest
from factory import CONFIG, common, entry, finished, load, next_action, ok, refused, run, set_job, write

TEST = "tests/test_app.py"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    finished(tmp_path)
    write(tmp_path, ".factory/request.txt", "Greeting is wrong\n")
    return tmp_path


def start(ws: Path, cmd: str, *extra: str) -> None:
    ok(run(ws, cmd, "j", "--file", str(ws / ".factory/request.txt"), *extra))


def add_test(ws: Path) -> None:
    p = ws / TEST
    p.write_text(p.read_text(encoding="utf-8") + "\n# a failing test\n", encoding="utf-8")


def fixed(ws: Path) -> None:
    """The builder wrote a test, fixed the code and reported."""
    add_test(ws)
    write(ws, "app/main.py", "X = 2\n")
    entry(ws)
    write(ws, f".factory/docs/j/rounds/{load(ws)['round']}/fix.md", "STATUS: READY\n")


# ---------------------------------------------------------------- fix

def test_example_fix_goes_straight_to_one_builder(ws: Path) -> None:
    start(ws, "fix")
    out = next_action(ws)
    assert (out["stage"], out["action"], out["subagent_type"]) == ("fix", "spawn", "cf-backend-builder")
    for part in ("FIX", "feedback-1.md", "fix.md", "HISTORY.md"):
        assert part in out["prompt"]


def test_example_fixed_tests_are_reviewed_by_the_arbiter_before_the_gate(ws: Path) -> None:
    start(ws, "fix")
    fixed(ws)
    ok(run(ws, "advance", "j", "gate"))
    assert next_action(ws)["subagent_type"] == "cf-arbiter"


def test_risk_fix_without_a_new_test_is_refused(ws: Path) -> None:
    start(ws, "fix")
    fixed(ws)
    (ws / TEST).write_bytes((ws / ".factory/jobs/j/baseline-tests" / TEST).read_bytes())
    refused(run(ws, "advance", "j", "gate"), "test")


def test_risk_fix_without_a_report_or_log_entry_is_refused(ws: Path) -> None:
    start(ws, "fix")
    refused(run(ws, "advance", "j", "gate"), "fix.md")
    add_test(ws)
    write(ws, ".factory/docs/j/rounds/2/fix.md", "STATUS: READY\n")
    refused(run(ws, "advance", "j", "gate"), "HISTORY.md")


def test_example_failed_gate_sends_the_fix_back_to_the_same_builder(ws: Path) -> None:
    start(ws, "fix")
    set_job(ws, stage="gate")
    write(ws, ".factory/docs/j/rounds/2/checks.md", "GATE: FAIL\n")
    ok(run(ws, "advance", "j", "build"))
    out = next_action(ws)
    assert out["stage"] == "fix"
    assert str(Path("rounds/2/checks.md")) in out["prompt"]


def test_example_reviewed_fix_is_done_without_a_report_stage(ws: Path) -> None:
    start(ws, "fix")
    set_job(ws, stage="review")
    write(ws, ".factory/docs/j/rounds/2/review.md", "VERDICT: PASS\n" + "\n".join(CONFIG["review_headings"]) + "\n")
    out = next_action(ws)
    assert "RECHECK" in out["prompt"]
    assert out["on_pass"] == "final"
    write(ws, ".factory/docs/j/rounds/2/breaks.json",
          '[{"file": "app/main.py", "old": "X = 1", "new": "X = 2", "test": "test_risk_x"}]')
    ok(run(ws, "advance", "j", "final"))
    assert next_action(ws)["on_pass"] == "done"
    write(ws, ".factory/docs/j/rounds/2/final.md",
          f"FINAL: PASS\nSOURCE_SHA: {common.source_sha(ws, load(ws))}\n")
    ok(run(ws, "advance", "j", "done"))
    assert load(ws).get("fix") is None


def test_risk_a_normal_review_cannot_skip_the_report(ws: Path) -> None:
    set_job(ws, stage="review")
    write(ws, ".factory/docs/j/rounds/1/review.md", "VERDICT: PASS\n" + "\n".join(CONFIG["review_headings"]) + "\n")
    refused(run(ws, "advance", "j", "done"), "report")


def test_edge_fix_names_the_service_when_there_are_several(ws: Path) -> None:
    two = [{"name": "api", "type": "python", "path": "."}, {"name": "web", "type": "react", "path": "web"}]
    set_job(ws, services=two)
    refused(run(ws, "fix", "j", "--file", str(ws / ".factory/request.txt")), "--service")
    start(ws, "fix", "--service", "web")
    assert next_action(ws)["subagent_type"] == "cf-frontend-builder"


@pytest.mark.parametrize("cmd", ["fix", "docs"])
def test_edge_light_commands_need_a_done_job(ws: Path, cmd: str) -> None:
    set_job(ws, stage="build")
    refused(run(ws, cmd, "j", "--file", str(ws / ".factory/request.txt")), "build")


# ---------------------------------------------------------------- review

def test_example_review_on_request_reads_everything_and_changes_nothing(ws: Path) -> None:
    ok(run(ws, "review", "j"))
    out = next_action(ws)
    assert (out["stage"], out["subagent_type"], out["model"]) == ("audit", "cf-reviewer", "opus")
    assert "RECHECK" not in out["prompt"]
    refused(run(ws, "advance", "j", "done"), "review.md")
    write(ws, ".factory/docs/j/rounds/2/review.md", "VERDICT: CHANGES\n" + "\n".join(CONFIG["review_headings"]) + "\n")
    ok(run(ws, "advance", "j", "done"))  # the user picks what to fix: no automatic build


# ---------------------------------------------------------------- docs

def test_example_docs_request_goes_to_the_explainer_without_a_gate(ws: Path) -> None:
    start(ws, "docs")
    out = next_action(ws)
    assert (out["stage"], out["subagent_type"]) == ("docs", "cf-explainer")
    assert "feedback-1.md" in out["prompt"]
    write(ws, "README.md", "better\n")
    ok(run(ws, "advance", "j", "done"))


def test_risk_docs_request_may_not_change_code(ws: Path) -> None:
    start(ws, "docs")
    write(ws, "app/main.py", "X = 5\n")
    refused(run(ws, "advance", "j", "done"), "code")


# ---------------------------------------------------------------- CLAUDE.md points to the factory

def test_risk_report_needs_claude_md_to_name_the_light_commands(ws: Path) -> None:
    set_job(ws, stage="report")
    write(ws, ".factory/docs/j/walkthrough.md", "\n".join(CONFIG["kinds"]["backend"]["walkthrough_headings"]))
    write(ws, "README.md", "docs/DESIGN.md\n")
    write(ws, "AGENTS.md", "docs/DESIGN.md\n")
    write(ws, "CLAUDE.md", "@AGENTS.md\n")
    refused(run(ws, "advance", "j", "done"), "/code-factory fix")
    write(ws, "CLAUDE.md", "@AGENTS.md\nCode or test changes go through `/code-factory fix` or `followup`.\n")
    ok(run(ws, "advance", "j", "done"))


def test_edge_unreviewed_tests_cannot_be_committed_during_a_fix(ws: Path) -> None:
    start(ws, "fix")
    add_test(ws)
    assert common.changed_tests(ws, load(ws)) == [TEST]
    from factory import git
    git(ws, "init", "-q")
    git(ws, "add", TEST)
    refused(run(ws, "precommit"), TEST)
