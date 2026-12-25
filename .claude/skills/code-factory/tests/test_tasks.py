"""Happy path first; findings become tasks in TASKS.md, and tasks that share no file are fixed at the same time."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from factory import (
    CHECKS,
    CONFTEST,
    common,
    entry,
    finished,
    load,
    next_action,
    ok,
    refused,
    run,
    set_job,
    write,
)
from test_early_build import WORK, spec


def half(root: Path, name: str, kinds: list[str], arg: str = "client: object") -> None:
    """One of the two test writers is done."""
    body = "\n\n\n".join(f'@pytest.mark.greeting\ndef test_{k}_x({arg}) -> None:\n    """FR-1: greets."""\n'
                         "    assert client" for k in kinds)
    write(root, f"tests/test_app{'_cases' if name == 'negative' else ''}.py", f"import pytest\n\n\n{body}\n")
    ids = {"example": "FR-1", "edge": "FR-1", "risk": "FM-1"}
    rows = "".join(f"| {ids[k]} | greeting | `test_{k}_x` |\n" for k in kinds)
    write(root, f".factory/docs/j/tests-{name}.md",
          f"STATUS: READY\n\n{name} notes\n\n## Map\n\n| Requirement | Feature | Tests |\n|---|---|---|\n{rows}")


FIXTURE = CONFTEST + '\n\n@pytest.fixture\ndef client() -> object:\n    import app.main\n    return app.main\n'


@pytest.fixture
def writing(tmp_path: Path) -> Path:
    spec(tmp_path)
    (tmp_path / ".factory/TEST_MAP.md").unlink()
    (tmp_path / "tests/conftest.py").unlink(missing_ok=True)
    ok(run(tmp_path, "advance", "j", "tests"))
    return tmp_path


# ---------------------------------------------------------------- two test writers

def test_example_the_happy_path_and_the_negative_tests_are_written_together(writing: Path) -> None:
    agents = next_action(writing)["agents"]
    assert [a["subagent_type"] for a in agents] == ["cf-test-writer", "cf-test-writer", "cf-backend-builder"]
    assert "HALF: happy" in agents[0]["prompt"] and "tests-happy.md" in agents[0]["prompt"]
    assert "HALF: negative" in agents[1]["prompt"] and "check-tests j --half negative" in agents[1]["prompt"]


def test_example_the_two_halves_become_one_test_map(writing: Path) -> None:
    write(writing, "tests/conftest.py", FIXTURE)
    half(writing, "happy", ["example"])
    ok(run(writing, "check-tests", "j", "--half", "happy"))
    assert [a["subagent_type"] for a in next_action(writing)["agents"]] == ["cf-test-writer", "cf-backend-builder"]
    half(writing, "negative", ["edge", "risk"])
    ok(run(writing, "check-tests", "j", "--half", "negative"))
    write(writing, f"{WORK}/app/main.py", "X = 1\n")
    write(writing, ".factory/docs/j/build-api.md", "STATUS: READY\n")
    assert next_action(writing)["action"] == "run"
    ok(run(writing, "advance", "j", "build"))
    assert common.map_rows(writing, "j") == {"FR-1": ["test_example_x", "test_edge_x"], "FM-1": ["test_risk_x"]}
    text = (writing / ".factory/docs/j/tests.md").read_text(encoding="utf-8")
    assert text.startswith("STATUS: READY") and "happy notes" in text and "negative notes" in text
    assert not list((writing / ".factory/docs/j").glob("tests-*.md"))


def test_risk_a_fixture_that_nobody_wrote_is_refused(writing: Path) -> None:
    write(writing, "tests/conftest.py", FIXTURE)
    half(writing, "happy", ["example"])
    half(writing, "negative", ["edge", "risk"], arg="client: object, fast_clock: object")
    write(writing, ".factory/docs/j/build-api.md", "STATUS: READY\n")
    refused(run(writing, "advance", "j", "build"), "fast_clock")
    half(writing, "negative", ["edge", "risk"])  # the writer corrects its half: the map follows
    ok(run(writing, "advance", "j", "build"))


def test_risk_each_half_brings_its_own_kind_of_test(writing: Path) -> None:
    write(writing, "tests/conftest.py", FIXTURE)
    half(writing, "happy", ["edge"])
    refused(run(writing, "check-tests", "j", "--half", "happy"), "test_example_")


# ---------------------------------------------------------------- happy path first

def gate_steps(root: Path, monkeypatch: pytest.MonkeyPatch, codes: dict[str, int]) -> list[tuple[str, bool, str]]:
    import checks

    def fake(cmd: list[str], cwd: Path, *rest: Any) -> tuple[int, str]:
        if "pytest" not in cmd:
            return 0, ""
        return codes["rest" if "not test_example_" in cmd else "happy"], "1 failed"

    monkeypatch.setattr(checks, "run", fake)
    return [s for s in checks.python_service_steps(root, load(root), root, "api") if "pytest" in s[0]]


@pytest.mark.parametrize(("happy", "rest", "names"), [
    (1, 0, ["api: pytest, happy path"]),
    (0, 1, ["api: pytest, happy path", "api: pytest, edge cases and risks"]),
    (5, 0, ["api: pytest, happy path", "api: pytest, edge cases and risks"]),  # 5: all of them are slow
])
def test_example_the_other_tests_wait_for_the_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, happy: int,
                                                         rest: int, names: list[str]) -> None:
    finished(tmp_path)
    steps = gate_steps(tmp_path, monkeypatch, {"happy": happy, "rest": rest})
    assert [s[0] for s in steps] == names
    assert all(s[1] for s in steps) is (happy in (0, 5) and rest == 0)


def test_edge_the_slowest_tests_come_from_every_step(tmp_path: Path) -> None:
    import checks
    finished(tmp_path)
    steps = [("api: pytest, happy path", True, "\n".join(f"0.0{i}s call     t::fast{i}" for i in range(9))),
             ("api: pytest, edge cases and risks", True, "37.91s call     t::slow")]
    lines = checks.write_report(tmp_path, load(tmp_path), "checks.md", "GATE: PASS", steps)
    assert lines[lines.index("## Slowest tests") + 2] == "37.91s call     t::slow"


# ---------------------------------------------------------------- the task queue

REVIEW = "VERDICT: CHANGES\nFIX_IN: api\n\n## Tasks\n\n"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    finished(tmp_path, "review")
    for name in ("models", "storage", "routes"):
        write(tmp_path, f"app/{name}.py", "Y = 1\n")
    write(tmp_path, ".factory/docs/j/build-api.md", "STATUS: READY\n")
    job = load(tmp_path)
    sha = common.source_sha(tmp_path, job)
    set_job(tmp_path, gate_source_sha=sha, gated_sha=sha)
    return tmp_path


def review(root: Path, *tasks: str) -> list[dict[str, Any]]:
    write(root, ".factory/docs/j/rounds/1/review.md", REVIEW + "".join(f"- [ ] {t} | test: none, x\n" for t in tasks))
    ok(run(root, "advance", "j", "build"))
    agents: list[dict[str, Any]] = next_action(root)["agents"]
    return agents


def test_example_findings_in_different_files_are_fixed_at_the_same_time(ws: Path) -> None:
    agents = review(ws, "api | app/routes.py | 404 for a line break", "storage | app/storage.py | lost write",
                    "api | app/routes.py, app/models.py | wrong name")
    assert len(agents) == 2
    assert "T1, T3" in agents[0]["prompt"] and "T2" in agents[1]["prompt"]
    assert "build-api.r2-1.md" in agents[0]["prompt"]
    assert "app/storage.py" in agents[1]["prompt"] and "app/storage.py" not in agents[0]["prompt"]
    text = (ws / ".factory/docs/j/TASKS.md").read_text(encoding="utf-8")
    assert "## api" in text and "## storage" in text
    assert "- [ ] **T2**" in text


def test_example_the_queue_is_ticked_when_the_gate_passes(ws: Path) -> None:
    review(ws, "api | app/routes.py | a", "storage | app/storage.py | b")
    write(ws, "app/routes.py", "Y = 2\n")
    write(ws, "app/storage.py", "Y = 2\n")
    refused(run(ws, "advance", "j", "gate"), "build-api.r2-1.md")
    note = ("STATUS: READY\n\n## Adjustment: {}\n\n- Change: x\n- Why needed: x\n- Why not right the first time: x\n"
            "- Found when: review\n- Factory fix: none\n\n## Other\n\nx\n")
    write(ws, ".factory/docs/j/build-api.r2-1.md", note.format("routes"))
    write(ws, ".factory/docs/j/build-api.r2-2.md", "STATUS: READY\n")
    refused(run(ws, "advance", "j", "gate"), "build-api.r2-2.md", "Adjustment")
    write(ws, ".factory/docs/j/build-api.r2-2.md", note.format("storage"))
    ok(run(ws, "advance", "j", "gate"))
    log = common.adjustment_entries(ws, load(ws))
    assert [e.splitlines()[0] for e in log] == ["## 1. routes", "## 2. storage"]
    job = load(ws)
    assert common.missing_entry(ws, job) == ""
    write(ws, ".factory/docs/j/rounds/2/checks.md", f"GATE: PASS\nSOURCE_SHA: {common.source_sha(ws, job)}\n")
    ok(run(ws, "advance", "j", "review"))
    assert "- [ ]" not in (ws / ".factory/docs/j/TASKS.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("tasks", [
    ("api | app/routes.py | a", "api | app/routes.py | b"),
    ("api | app/routes.py | a", "api | | somewhere"),
    ("api | app/ | a", "api | app/storage.py | b"),
])
def test_risk_findings_that_may_meet_go_to_one_builder(ws: Path, tasks: tuple[str, ...]) -> None:
    agents = review(ws, *tasks)
    assert len(agents) == 1
    assert "T1, T2" in agents[0]["prompt"]


def test_risk_a_dispute_during_parallel_fixes_keeps_the_finished_one(ws: Path) -> None:
    review(ws, "api | app/routes.py | a", "storage | app/storage.py | b")
    write(ws, "app/routes.py", "Y = 2\n")
    write(ws, ".factory/docs/j/build-api.r2-1.md", "STATUS: READY\n\n## Adjustment: routes\n\n- Change: x\n- Why needed: x\n"
          "- Why not right the first time: x\n- Found when: review\n")
    write(ws, ".factory/docs/j/build-api.r2-2.md", "STATUS: BLOCKED\nDISPUTE: test_edge_x - wrong\n")
    ok(run(ws, "advance", "j", "tests"))
    assert (load(ws)["stage"], load(ws)["groups"]) == ("tests", {})
    assert len(common.adjustment_entries(ws, load(ws))) == 1


def test_risk_a_document_correction_waits_for_the_report(ws: Path) -> None:
    agents = review(ws, "design | .factory/docs/j/design.md | names the old clock", "api | app/routes.py | b")
    assert len(agents) == 1  # builders may not edit the locked design
    assert "T2" in agents[0]["prompt"] and "T1" not in agents[0]["prompt"]
    write(ws, "app/routes.py", "Y = 2\n")
    entry(ws)
    ok(run(ws, "advance", "j", "gate"))
    write(ws, ".factory/docs/j/rounds/2/checks.md", f"GATE: PASS\nSOURCE_SHA: {common.source_sha(ws, load(ws))}\n")
    ok(run(ws, "advance", "j", "review"))
    text = (ws / ".factory/docs/j/TASKS.md").read_text(encoding="utf-8")
    assert "- [ ] **T1**" in text and "- [x] **T2**" in text
    set_job(ws, stage="report")
    assert "T1" in next_action(ws)["prompt"]


def test_edge_at_most_three_builders(ws: Path) -> None:
    for i in range(5):
        write(ws, f"app/m{i}.py", "Z = 1\n")
    sha = common.source_sha(ws, load(ws))
    set_job(ws, gate_source_sha=sha, gated_sha=sha)
    agents = review(ws, *[f"api | app/m{i}.py | x" for i in range(5)])
    assert len(agents) == 3
    assert all(f"T{i}" in " ".join(a["prompt"] for a in agents) for i in range(1, 6))


def test_edge_a_review_without_a_task_list_still_works(ws: Path) -> None:
    write(ws, ".factory/docs/j/rounds/1/review.md", "VERDICT: CHANGES\nFIX_IN: api\n")
    ok(run(ws, "advance", "j", "build"))
    assert len(next_action(ws)["agents"]) == 1
    assert "**T1**" in (ws / ".factory/docs/j/TASKS.md").read_text(encoding="utf-8")


def test_example_a_failed_gate_adds_a_task(ws: Path) -> None:
    set_job(ws, stage="gate")
    write(ws, ".factory/docs/j/rounds/1/checks.md", "GATE: FAIL\nFAILED_IN: api\n\n- [x] api: ruff\n"
          "- [ ] api: pytest, happy path - 2 failed\n")
    ok(run(ws, "advance", "j", "build"))
    assert "pytest, happy path - 2 failed" in (ws / ".factory/docs/j/TASKS.md").read_text(encoding="utf-8")


def test_risk_the_stop_hook_does_not_test_half_finished_work(ws: Path) -> None:
    review(ws, "api | app/routes.py | a", "storage | app/storage.py | b")
    data = {"agent_type": "cf-backend-builder", "hook_event_name": "SubagentStop", "cwd": str(ws)}
    res = subprocess.run([sys.executable, str(CHECKS), "--agent-hook"], input=json.dumps(data), cwd=ws,
                         capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr


# ---------------------------------------------------------------- interfaces as code

PARTS = "### Task: api/core\n### Task: api/storage\n"
OWNERS = "| `app/main.py`, `pyproject.toml` | api/core |\n| `app/storage.py` | api/storage |\n"
CODE = ("```python\n# file: app/interfaces.py\nfrom typing import Protocol\n\n\nclass Store(Protocol):\n"
        "    def get(self, key: str) -> str | None: ...\n```\n")


def layered(root: Path, code: str) -> None:
    spec(root, PARTS, OWNERS)
    p = root / ".factory/docs/j/workplan.md"
    given = "```python\n# file: app/interfaces.py\nX: int = 1\n```\n"
    p.write_text(p.read_text(encoding="utf-8").replace(given, code), encoding="utf-8")


def test_example_the_interface_is_in_place_before_the_layers_are_built(tmp_path: Path) -> None:
    layered(tmp_path, CODE)
    ok(run(tmp_path, "advance", "j", "tests"))
    assert "class Store(Protocol)" in (tmp_path / WORK / "app/interfaces.py").read_text(encoding="utf-8")
    prompt = next_action(tmp_path)["agents"][-1]["prompt"]
    assert "app/interfaces.py" in prompt
    data = {"agent_type": "cf-backend-builder", "hook_event_name": "PreToolUse", "cwd": str(tmp_path),
            "tool_input": {"file_path": str(tmp_path / WORK / "app/interfaces.py")}}
    res = subprocess.run([sys.executable, str(CHECKS), "--agent-hook"], input=json.dumps(data), cwd=tmp_path,
                         capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 2 and "interface" in res.stderr


@pytest.mark.parametrize(("code", "word"), [
    ("", "# file:"),
    (CODE.replace("Protocol):", "Protocol)"), "interfaces.py"),
    (CODE.replace("str | None", "Missing"), "Missing"),
    (CODE.replace("app/interfaces.py", "../x.py"), "../x.py"),
])
def test_risk_layers_without_a_usable_interface_are_refused(tmp_path: Path, code: str, word: str) -> None:
    layered(tmp_path, code)
    refused(run(tmp_path, "advance", "j", "tests"), word)


def test_edge_independent_groups() -> None:
    import tasks
    items = [{"id": f"T{i}", "files": f} for i, f in enumerate([["a"], ["b"], ["a", "c"], ["c"]])]
    assert [[t["id"] for t in g] for g in tasks.independent(items, 3)] == [["T0", "T2", "T3"], ["T1"]]
