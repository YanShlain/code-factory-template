"""Fewer wasted agent runs: only the builder with work starts, prompts name what failed and what the user
decided, containers are checked before the review, and unchanged code is not checked again."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from factory import (
    CONFIG,
    at_tests,
    entry,
    finished,
    gate,
    load,
    next_action,
    ok,
    refused,
    run,
    set_job,
    write,
    write_tests,
)

TWO = [{"name": "api", "type": "python", "path": "."}, {"name": "web", "type": "react", "path": "web"}]
REVIEW = "\n".join(CONFIG["review_headings"]) + "\n"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """Two services, built and gated once."""
    finished(tmp_path, "gate", services=TWO)
    for name in ("api", "web"):
        write(tmp_path, f".factory/docs/j/build-{name}.md", "STATUS: READY\n")
    write(tmp_path, ".factory/note.txt", "Change the box right away.\n")
    return tmp_path


def builders(root: Path) -> list[str]:
    agents: list[dict[str, Any]] = next_action(root)["agents"]
    return [a["subagent_type"] for a in agents]


def prompt(root: Path) -> str:
    out = next_action(root)
    return str(out["agents"][0]["prompt"] if "agents" in out else out["prompt"])


def report(name: str, n: int = 1) -> str:
    return str(Path(f"rounds/{n}/{name}"))


def gate_passed(root: Path) -> None:
    from factory import common
    sha = common.source_sha(root, load(root))
    write(root, f".factory/docs/j/rounds/{load(root)['round']}/checks.md", f"GATE: PASS\nSOURCE_SHA: {sha}\n")


# ---------------------------------------------------------------- only the builder with work

@pytest.mark.parametrize(("failed", "started"), [
    ("FAILED_IN: web\n", ["cf-frontend-builder"]),
    ("FAILED_IN: api\n", ["cf-backend-builder"]),
    ("", ["cf-backend-builder", "cf-frontend-builder"]),  # browser tests: either side can be the cause
])
def test_example_a_failed_gate_restarts_the_failed_service(ws: Path, failed: str, started: list[str]) -> None:
    write(ws, ".factory/docs/j/rounds/1/checks.md", f"GATE: FAIL\n{failed}")
    ok(run(ws, "advance", "j", "build"))
    assert builders(ws) == started


def test_example_the_gate_names_the_failed_service(tmp_path: Path) -> None:
    finished(tmp_path, "gate")  # no pyproject.toml, so the service 'api' fails its first check
    assert gate(tmp_path).returncode == 1
    assert "\nFAILED_IN: api\n" in (tmp_path / ".factory/docs/j/rounds/1/checks.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("fix_in", "started"), [("web", 1), ("api, web", 2), ("", 2), ("typo", 2)])
def test_example_a_review_restarts_the_services_it_names(ws: Path, fix_in: str, started: int) -> None:
    set_job(ws, stage="review")
    write(ws, ".factory/docs/j/rounds/1/review.md", f"VERDICT: CHANGES\nFIX_IN: {fix_in}\n")
    ok(run(ws, "advance", "j", "build"))
    assert len(builders(ws)) == started


def test_example_a_dispute_restarts_only_the_builder_that_stopped(ws: Path) -> None:
    set_job(ws, stage="build")
    write(ws, ".factory/docs/j/build-api.md", "STATUS: BLOCKED\nDISPUTE: test_x - wrong\n")
    ok(run(ws, "advance", "j", "tests"))
    set_job(ws, stage="build", open_dispute=False)
    assert builders(ws) == ["cf-backend-builder"]


def test_edge_a_user_decision_starts_every_builder(ws: Path) -> None:
    set_job(ws, stage="needs-human", build_services=["web"])
    ok(run(ws, "resume", "j", "build", "--file", str(ws / ".factory/note.txt")))
    assert len(builders(ws)) == 2


# ---------------------------------------------------------------- the right instructions

def test_risk_builders_are_told_what_the_user_decided(ws: Path) -> None:
    write(ws, ".factory/docs/j/rounds/1/checks.md", "GATE: FAIL\n")
    set_job(ws, stage="needs-human", round=2)
    ok(run(ws, "resume", "j", "build", "--file", str(ws / ".factory/note.txt")))
    text = prompt(ws)
    assert "feedback-1.md" in text
    assert report("checks.md") in text  # round 2 has no reports: the last failed one still counts


def test_risk_the_arbiter_finds_the_dispute_after_the_round_limit(ws: Path) -> None:
    write(ws, ".factory/docs/j/rounds/3/review.md", "VERDICT: CHANGES\nFIX_IN: api\nDISPUTE: test_x - too weak\n" + REVIEW)
    set_job(ws, stage="review", round=3)
    ok(run(ws, "advance", "j", "tests"))
    assert load(ws)["stage"] == "needs-human"
    ok(run(ws, "resume", "j", "tests", "--file", str(ws / ".factory/note.txt")))
    out = next_action(ws)
    assert out["subagent_type"] == "cf-arbiter"
    assert str(Path("rounds/3/review.md")) in out["prompt"]  # round 4 has no reports


def test_example_only_failed_reports_are_sent_to_the_builders(ws: Path) -> None:
    write(ws, ".factory/docs/j/rounds/1/checks.md", "GATE: PASS\n")
    write(ws, ".factory/docs/j/rounds/1/review.md", "VERDICT: PASS\n## Nits\n")
    write(ws, ".factory/docs/j/rounds/1/package.md", "PACKAGE: FAIL\n")
    set_job(ws, stage="package")
    ok(run(ws, "advance", "j", "build"))
    text = prompt(ws)
    assert report("package.md") in text
    assert report("checks.md") not in text and report("review.md") not in text


def test_edge_a_blocked_builder_leaves_a_decision_for_the_user(ws: Path) -> None:
    set_job(ws, stage="build")
    write(ws, ".factory/docs/j/build-web.md", "STATUS: BLOCKED\nthe design has no login page\n")
    ok(run(ws, "advance", "j", "needs-human"))
    assert "no login page" in Path(next_action(ws)["file"]).read_text(encoding="utf-8")


# ---------------------------------------------------------------- containers before the review

def test_example_containers_are_checked_before_the_review(ws: Path) -> None:
    set_job(ws, repackage=True, deploy="docker")
    gate_passed(ws)
    ok(run(ws, "advance", "j", "review"))
    out = next_action(ws)
    assert (out["action"], out["on_pass"]) == ("package", "review")
    write(ws, ".factory/docs/j/rounds/1/package.md", "PACKAGE: PASS\n")
    refused(run(ws, "advance", "j", "done"), "review")
    ok(run(ws, "advance", "j", "review"))
    assert next_action(ws)["on_pass"] == "final"


def test_example_fixed_containers_are_checked_again_before_the_review(ws: Path) -> None:
    set_job(ws, repackage=True, deploy="docker")
    gate_passed(ws)
    ok(run(ws, "advance", "j", "review"))
    write(ws, ".factory/docs/j/rounds/1/package.md", "PACKAGE: FAIL\n")
    ok(run(ws, "advance", "j", "build"))
    set_job(ws, stage="gate")
    gate_passed(ws)
    ok(run(ws, "advance", "j", "review"))
    assert load(ws)["stage"] == "package"


def test_edge_no_docker_does_not_stop_the_review(ws: Path) -> None:
    set_job(ws, repackage=True, deploy="docker")
    gate_passed(ws)
    ok(run(ws, "advance", "j", "review"))
    write(ws, ".factory/docs/j/rounds/1/package.md", "PACKAGE: BLOCKED\n")
    ok(run(ws, "advance", "j", "review"))
    assert load(ws)["stage"] == "review"


@pytest.mark.parametrize(("deploy", "stage"), [("docker", "package"), ("local", "review")])
def test_risk_code_changed_by_the_review_is_checked_in_containers_again(ws: Path, deploy: str, stage: str) -> None:
    set_job(ws, stage="review", deploy=deploy)
    write(ws, ".factory/docs/j/rounds/1/review.md", "VERDICT: CHANGES\n")
    ok(run(ws, "advance", "j", "build"))
    set_job(ws, stage="gate")
    gate_passed(ws)
    ok(run(ws, "advance", "j", "review"))
    assert load(ws)["stage"] == stage


def test_edge_a_check_asked_for_on_a_done_job_ends_at_done(ws: Path) -> None:
    set_job(ws, stage="done")
    ok(run(ws, "package", "j"))
    assert next_action(ws)["on_pass"] == "done"
    write(ws, ".factory/docs/j/rounds/1/package.md", "PACKAGE: PASS\n")
    refused(run(ws, "advance", "j", "review"), "done")
    ok(run(ws, "advance", "j", "done"))


# ---------------------------------------------------------------- no work for unchanged code

def rescan_docs(ws: Path) -> None:
    set_job(ws, stage="done")
    ok(run(ws, "rescan", "j", "--file", str(ws / ".factory/note.txt")))


def test_example_a_rescan_without_code_changes_is_done_at_once(ws: Path) -> None:
    rescan_docs(ws)
    ok(run(ws, "advance", "j", "gate"))
    assert load(ws)["stage"] == "done"


def test_risk_a_rescan_that_adds_a_requirement_still_needs_the_gate(ws: Path) -> None:
    rescan_docs(ws)
    p = ws / ".factory/docs/j/requirements.md"
    p.write_text(p.read_text(encoding="utf-8").replace("- FR-1: greets\n", "- FR-1: greets\n- FR-2: waves\n"),
                 encoding="utf-8")
    ok(run(ws, "advance", "j", "gate"))
    assert load(ws)["stage"] == "gate"


def test_example_correct_guides_need_no_rewrite(ws: Path) -> None:
    set_job(ws, stage="report", report_started=4102444800)  # every file is older than this report
    write(ws, ".factory/docs/j/walkthrough.md", "\n".join(CONFIG["kinds"]["backend"]["walkthrough_headings"]))
    write(ws, "README.md", "docs/DESIGN.md\n")
    write(ws, "AGENTS.md", "docs/DESIGN.md\n")
    write(ws, "CLAUDE.md", "@AGENTS.md\nUse `/code-factory fix`.\n")
    refused(run(ws, "advance", "j", "done"), "['walkthrough.md']")
    set_job(ws, report_started=0)
    ok(run(ws, "advance", "j", "done"))


# ---------------------------------------------------------------- the test writer checks its own work

def test_example_the_test_writer_can_check_its_tests(tmp_path: Path) -> None:
    at_tests(tmp_path)
    assert "check-tests j" in prompt(tmp_path)
    before = load(tmp_path)
    ok(run(tmp_path, "check-tests", "j"))
    assert load(tmp_path) == before
    assert not (tmp_path / ".factory/jobs/j/baseline-tests").exists()


def test_risk_the_check_finds_what_the_stage_would_refuse(tmp_path: Path) -> None:
    at_tests(tmp_path)
    write_tests(tmp_path, "example", "edge")
    refused(run(tmp_path, "check-tests", "j"), "test_risk_")


def test_edge_the_check_works_only_in_the_tests_stage(ws: Path) -> None:
    entry(ws)
    refused(run(ws, "check-tests", "j"), "gate")
