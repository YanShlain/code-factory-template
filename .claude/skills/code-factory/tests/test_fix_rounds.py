"""A bug fix brings a test that was shown to notice the bug. A round that changes only tests skips the builder
and the review."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from factory import (
    CONFIG,
    common,
    entry,
    finished,
    job_mod,
    load,
    next_action,
    ok,
    refused,
    run,
    set_job,
    write,
)

HEADINGS = "\n".join(CONFIG["review_headings"]) + "\n"
BREAK = {"file": "app/main.py", "old": "X = 1", "new": "X = 2", "test": "test_risk_x"}
WEAK = "DISPUTE: test_risk_x - it passes with the bug put back\n"
BUG = "- [ ] api | app/main.py | the limit is off by one | test: test_risk_x\n"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    finished(tmp_path, "review")
    write(tmp_path, ".factory/docs/j/build-api.md", "STATUS: READY\n")
    return tmp_path


@pytest.fixture
def proofs(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Run job.py in this process, with the proof replaced: what it was asked to prove."""
    asked: list[Any] = []

    def fake(root: Path, job: dict[str, Any], red: list[str], broken: list[dict[str, str]]) -> list[str]:
        asked.append((red, broken))
        return []

    monkeypatch.setattr(job_mod, "prove", fake)
    monkeypatch.setattr(job_mod, "ruff_tests", lambda *a: None)
    return asked


def move(root: Path, to: str) -> dict[str, Any]:
    job = job_mod.load(root, "j")
    job_mod.check_and_move(root, job, to)
    job_mod.save(root, job)
    return job


def review(root: Path, tasks: str, disputes: str = "", *broken: dict[str, str]) -> None:
    n = load(root)["round"]
    write(root, f".factory/docs/j/rounds/{n}/review.md",
          f"VERDICT: CHANGES\nFIX_IN: api\n\n## Tasks\n{tasks}\n{disputes}\n{HEADINGS}")
    if broken:
        write(root, f".factory/docs/j/rounds/{n}/breaks.json", json.dumps(broken))


def approve(root: Path) -> None:
    n = load(root)["round"]
    write(root, f".factory/docs/j/rounds/{n}/arbiter.md", "DECISION: APPROVED\nSUBJECT: dispute\n")
    entry(root)
    ok(run(root, "approve-tests", "j"))


def pass_gate(root: Path) -> None:
    job = load(root)
    write(root, f".factory/docs/j/rounds/{job['round']}/checks.md",
          f"GATE: PASS\nSOURCE_SHA: {common.source_sha(root, job)}\n")


# ---------------------------------------------------------------- a fix names its test

@pytest.mark.parametrize("task", [
    "- [ ] api | app/main.py | the limit is off by one\n",
    "- [ ] api | app/main.py | the limit is off by one | test: none\n",  # no reason
])
def test_risk_a_task_without_a_test_is_refused(ws: Path, task: str) -> None:
    review(ws, task)
    refused(run(ws, "advance", "j", "build"), "test:")


def test_example_a_task_that_needs_no_test_goes_to_the_builder(ws: Path) -> None:
    review(ws, "- [ ] api | app/main.py | unclear name | test: none, the behaviour stays the same\n")
    ok(run(ws, "advance", "j", "build"))
    assert next_action(ws)["agents"]


def test_example_a_document_task_needs_no_test(ws: Path) -> None:
    review(ws, "- [ ] design | .factory/docs/j/design.md | old name\n"
               "- [ ] api | app/main.py | unclear name | test: none, only a name\n")
    ok(run(ws, "advance", "j", "build"))


def test_risk_a_bug_with_a_test_goes_to_the_tests_first(ws: Path) -> None:
    review(ws, BUG)
    refused(run(ws, "advance", "j", "build"), "tests")
    refused(run(ws, "advance", "j", "tests"), "DISPUTE")
    review(ws, BUG, "DISPUTE: test_other - x\n")
    refused(run(ws, "advance", "j", "tests"), "test_risk_x")
    review(ws, BUG, "DISPUTE: test_risk_x - add the case n = 5\n")
    ok(run(ws, "advance", "j", "tests"))
    assert "test_only" not in load(ws)


def test_example_the_new_test_is_proven_then_the_builder_starts(ws: Path, proofs: list[Any]) -> None:
    review(ws, BUG, "DISPUTE: test_risk_x - add the case n = 5\n")
    ok(run(ws, "advance", "j", "tests"))
    approve(ws)
    assert "fail" in next_action(ws)["prompt"]
    assert move(ws, "build")["stage"] == "build"
    assert proofs == [(["test_risk_x"], [])]
    assert "test_risk_x" in next_action(ws)["agents"][0]["prompt"]


def test_risk_an_unproven_test_is_refused(ws: Path, monkeypatch: pytest.MonkeyPatch, proofs: list[Any]) -> None:
    review(ws, BUG, "DISPUTE: test_risk_x - add the case n = 5\n")
    ok(run(ws, "advance", "j", "tests"))
    approve(ws)
    monkeypatch.setattr(job_mod, "prove", lambda *a: ["test_risk_x passes"])
    with pytest.raises(job_mod.Refused, match="test_risk_x passes"):
        move(ws, "build")
    assert load(ws)["stage"] == "tests"


# ---------------------------------------------------------------- a round for tests only

def test_example_a_test_only_round_goes_from_the_tests_to_the_final_check(ws: Path, proofs: list[Any]) -> None:
    review(ws, "- none\n", WEAK, BREAK)
    ok(run(ws, "advance", "j", "tests"))
    approve(ws)
    assert move(ws, "build")["stage"] == "gate"  # no builder
    assert proofs == [([], [BREAK])]
    pass_gate(ws)
    ok(run(ws, "advance", "j", "review"))
    assert load(ws)["stage"] == "final"  # no review
    assert common.read_breaks(ws, load(ws)) == ([BREAK], "")  # the ones of the last review


def test_risk_changed_code_is_reviewed_after_all(ws: Path, proofs: list[Any]) -> None:
    review(ws, "- none\n", WEAK, BREAK)
    ok(run(ws, "advance", "j", "tests"))
    approve(ws)
    move(ws, "build")
    write(ws, "app/main.py", "X = 3\n")
    pass_gate(ws)
    ok(run(ws, "advance", "j", "review"))
    assert load(ws)["stage"] == "review"


def test_risk_only_an_explicit_none_skips_the_builder(ws: Path, proofs: list[Any]) -> None:
    review(ws, "The lock is missing too.\n", WEAK)
    ok(run(ws, "advance", "j", "tests"))
    approve(ws)
    assert move(ws, "build")["stage"] == "build"


def test_risk_a_test_only_round_needs_the_bug_to_put_back(ws: Path) -> None:
    review(ws, "- none\n", WEAK)
    refused(run(ws, "advance", "j", "tests"), "breaks.json")
    review(ws, "- none\n", WEAK, {**BREAK, "test": "test_edge_x"})
    refused(run(ws, "advance", "j", "tests"), "test_risk_x")
    review(ws, "- none\n", "DISPUTE: test_risk_x - tag it slow (no break: same checks)\n",
           {**BREAK, "test": "test_edge_x"})
    ok(run(ws, "advance", "j", "tests"))


def test_edge_a_new_test_may_be_named_before_it_exists(ws: Path) -> None:
    review(ws, "- none\n", "DISPUTE: test_risk_new - add it\n", {**BREAK, "test": "test_risk_new"})
    ok(run(ws, "advance", "j", "tests"))


def test_example_a_test_that_missed_a_bug_in_the_final_check_is_a_test_only_round(ws: Path, proofs: list[Any]) -> None:
    set_job(ws, stage="final")
    write(ws, ".factory/docs/j/rounds/1/breaks.json", json.dumps([BREAK]))
    write(ws, ".factory/docs/j/rounds/1/final.md", "FINAL: FAIL\nDISPUTE: test_risk_x - still passes\n")
    ok(run(ws, "advance", "j", "tests"))
    approve(ws)
    assert move(ws, "build")["stage"] == "gate"
    assert proofs == [([], [BREAK])]


def test_edge_a_final_check_that_failed_in_the_code_too_starts_the_builder(ws: Path, proofs: list[Any]) -> None:
    set_job(ws, stage="final")
    write(ws, ".factory/docs/j/rounds/1/breaks.json", json.dumps([BREAK]))
    write(ws, ".factory/docs/j/rounds/1/final.md", "FINAL: FAIL\nFAILED_IN: api\nDISPUTE: test_risk_x - still passes\n")
    ok(run(ws, "advance", "j", "tests"))
    approve(ws)
    assert move(ws, "build")["stage"] == "build"


def test_risk_a_failed_gate_ends_the_short_way(ws: Path, proofs: list[Any]) -> None:
    review(ws, "- none\n", WEAK, BREAK)
    ok(run(ws, "advance", "j", "tests"))
    approve(ws)
    move(ws, "build")
    write(ws, ".factory/docs/j/rounds/2/checks.md", "GATE: FAIL\n")
    ok(run(ws, "advance", "j", "build"))
    assert load(ws)["stage"] == "build" and "test_only" not in load(ws)


def test_edge_the_short_way_survives_the_round_limit(ws: Path, proofs: list[Any]) -> None:
    set_job(ws, round=CONFIG["max_rounds"])
    review(ws, "- none\n", WEAK, BREAK)
    ok(run(ws, "advance", "j", "tests"))
    assert load(ws)["stage"] == "needs-human"
    write(ws, ".factory/note.txt", "one more round")
    ok(run(ws, "resume", "j", "tests", "--file", str(ws / ".factory/note.txt")))
    assert str(Path(f"rounds/{CONFIG['max_rounds']}/review.md")) in next_action(ws)["prompt"]
    approve(ws)
    assert move(ws, "build")["stage"] == "gate"


def test_edge_a_rejected_dispute_takes_the_usual_way(ws: Path) -> None:
    review(ws, "- none\n", WEAK, BREAK)
    ok(run(ws, "advance", "j", "tests"))
    write(ws, ".factory/docs/j/rounds/2/arbiter.md", "DECISION: REJECTED\nSUBJECT: dispute\n")
    entry(ws)
    ok(run(ws, "reject-tests", "j"))
    job = load(ws)
    assert job["stage"] == "build" and "test_only" not in job


# ---------------------------------------------------------------- the proof itself, with real tests

TESTS = '''from pathlib import Path

import pytest

from app.main import allowed


@pytest.mark.greeting
def test_risk_limit() -> None:
    """FM-1: over the limit."""
    assert not allowed(4)


@pytest.mark.greeting
def test_risk_useless() -> None:
    """FM-1: checks nothing."""
    assert allowed(1)


@pytest.mark.greeting
def test_risk_sometimes() -> None:
    """FM-1: notices the bug only the first time."""
    seen = Path(__file__).with_name("seen.txt")
    first = not seen.exists()
    seen.write_text("x")
    assert allowed(4) is False or not first


@pytest.mark.greeting
def test_risk_error(no_such_fixture: None) -> None:
    """FM-1: can't run."""
'''
GOOD = "LIMIT = 3\n\n\ndef allowed(n: int) -> bool:\n    return n <= LIMIT\n"
BAD = GOOD.replace("n <= LIMIT", "True")


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("app")
    finished(root, "tests")
    write(root, "pyproject.toml", '[project]\nname = "x"\nversion = "0"\nrequires-python = ">=3.11"\n'
                                  '[dependency-groups]\ndev = ["pytest"]\n'
                                  '[tool.pytest.ini_options]\npythonpath = ["."]\n')
    write(root, "app/__init__.py", "")
    write(root, "tests/test_app.py", TESTS)
    return root


def proven(root: Path, code: str, red: list[str], *tests: str) -> list[str]:
    import checks
    write(root, "app/main.py", code)
    broken = [{"file": "app/main.py", "old": "n <= LIMIT", "new": "True", "test": t} for t in tests]
    return checks.prove(root, load(root), red, broken)


def test_example_a_test_that_notices_the_bug_is_proven(project: Path) -> None:
    assert proven(project, BAD, ["test_risk_limit"]) == []
    assert proven(project, GOOD, [], "test_risk_limit") == []
    assert (project / "app/main.py").read_text(encoding="utf-8") == GOOD  # only a copy was broken
    assert not (project / "tests/seen.txt").exists()


@pytest.mark.parametrize("name", ["test_risk_useless", "test_risk_sometimes", "test_risk_error"])
def test_risk_a_test_that_can_miss_the_bug_is_not_proven(project: Path, name: str) -> None:
    [problem] = proven(project, BAD, [name])
    assert name in problem


def test_risk_a_weak_test_misses_the_bug_put_back(project: Path) -> None:
    [problem] = proven(project, GOOD, [], "test_risk_limit", "test_risk_useless")
    assert "test_risk_useless" in problem


def test_risk_a_test_that_fails_on_correct_code_is_not_proven(project: Path) -> None:
    [problem] = proven(project, GOOD, [], "test_risk_error")
    assert "test_risk_error" in problem and "correct" in problem
