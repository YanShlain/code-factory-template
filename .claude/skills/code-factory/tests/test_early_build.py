"""The code is built while the tests are written, in a separate folder, by one builder per service or part."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from factory import DECISIONS, CHECKS, CONFIG, at_tests, load, next_action, ok, refused, run, set_job, write

WORK = ".factory/jobs/j/workspace"


def spec(root: Path, tasks: str = "### Task: api\n", owners: str = "") -> None:
    """A job whose design is written; its tests come next."""
    at_tests(root)
    set_job(root, stage="spec")
    tests = {p: p.read_text(encoding="utf-8") for p in (root / "tests").glob("*.py")}
    for p in tests:
        p.unlink()
    (root / ".factory/docs/j/tests.md").unlink()
    write(root, ".factory/docs/j/design.md", "SPEC: j\n\n" + "\n".join(CONFIG["kinds"]["backend"]["spec_headings"])
          + "\nSTART api: uv run main.py\n\n## Failure Modes\n- **FM-1**: empty name\n")
    write(root, ".factory/docs/j/briefing.md", "b\n")
    heads = [h for h in CONFIG["workplan_headings"] if h not in ("## Tasks", "## File ownership", "## Interfaces")]
    code = "```python\n# file: app/interfaces.py\nX: int = 1\n```\n" if "api/" in tasks else ""
    write(root, ".factory/docs/j/workplan.md", f"WORKPLAN: j\n\n## Tasks\n{tasks}### Task: tests\n\n## File ownership\n"
          f"| Path | Task |\n|---|---|\n| `tests/` | tests |\n{owners}\n## Test fixtures\n\n"
          f"## Interfaces\n{code}\n" + "\n".join(heads) + "\n")
    write(root, "docs/DESIGN.md", DECISIONS)
    write(root, "AGENTS.md", "a\n")
    write(root, "CLAUDE.md", "@AGENTS.md\n")


def ready_tests(root: Path) -> None:
    from factory import write_tests
    write_tests(root, "example", "edge", "risk")
    write(root, ".factory/docs/j/tests.md", "STATUS: READY\n")


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    spec(tmp_path)
    write(tmp_path, "pyproject.toml", "[project]\n")
    ok(run(tmp_path, "advance", "j", "tests"))
    return tmp_path


def agents(root: Path) -> list[str]:
    return [a["subagent_type"] for a in next_action(root)["agents"]]


def test_example_tests_and_code_are_written_at_the_same_time(ws: Path) -> None:
    out = next_action(ws)
    assert out["action"] == "spawn-parallel"
    assert agents(ws) == ["cf-test-writer", "cf-test-writer", "cf-backend-builder"]
    writer, _, builder = (a["prompt"] for a in out["agents"])
    assert "EARLY BUILD" in builder and "EARLY BUILD" not in writer
    assert str(ws / WORK) in builder
    assert "check-tests" in writer and "check-tests" not in builder
    assert (ws / WORK / "pyproject.toml").exists()


def test_example_the_code_arrives_with_the_tests_and_goes_to_the_gate(ws: Path) -> None:
    write(ws, f"{WORK}/app/main.py", "X = 1\n")
    write(ws, f"{WORK}/tests/test_app.py", "cheat\n")
    write(ws, f"{WORK}/.venv/x.txt", "no\n")
    (ws / WORK / "pyproject.toml").unlink()
    write(ws, ".factory/docs/j/build-api.md", "STATUS: READY\n")
    ready_tests(ws)
    ok(run(ws, "advance", "j", "build"))
    assert load(ws)["stage"] == "gate"
    assert "confirmed" in load(ws)["red_phase"]  # the tests failed without the code
    assert (ws / "app/main.py").read_text(encoding="utf-8") == "X = 1\n"
    assert "cheat" not in (ws / "tests/test_app.py").read_text(encoding="utf-8")
    assert not (ws / ".venv").exists() and not (ws / "pyproject.toml").exists()


def test_risk_the_stage_waits_for_every_builder(ws: Path) -> None:
    ready_tests(ws)
    refused(run(ws, "advance", "j", "build"), "build-api.md")
    assert agents(ws) == ["cf-backend-builder"]  # the test writer is done


def test_risk_an_edit_by_the_user_is_not_overwritten(ws: Path) -> None:
    write(ws, f"{WORK}/pyproject.toml", "[project]\n# builder\n")
    write(ws, "pyproject.toml", "[project]\n# user\n")
    write(ws, ".factory/docs/j/build-api.md", "STATUS: READY\n")
    ready_tests(ws)
    refused(run(ws, "advance", "j", "build"), "pyproject.toml")
    assert "# user" in (ws / "pyproject.toml").read_text(encoding="utf-8")


def test_edge_a_blocked_builder_goes_to_the_user_and_keeps_its_code(ws: Path) -> None:
    write(ws, f"{WORK}/app/main.py", "X = 1\n")
    write(ws, ".factory/docs/j/build-api.md", "STATUS: BLOCKED\nno rule for empty names\n")
    ready_tests(ws)
    ok(run(ws, "advance", "j", "build"))
    assert load(ws)["stage"] == "needs-human"
    assert "empty names" in (ws / ".factory/docs/j/decision.md").read_text(encoding="utf-8")
    assert (ws / "app/main.py").exists()


def test_example_the_first_run_of_the_tests_costs_no_round(ws: Path) -> None:
    write(ws, f"{WORK}/app/main.py", "X = 1\n")
    write(ws, ".factory/docs/j/build-api.md", "STATUS: READY\n")
    ready_tests(ws)
    ok(run(ws, "advance", "j", "build"))
    write(ws, ".factory/docs/j/rounds/1/checks.md", "GATE: FAIL\nFAILED_IN: api\n")
    ok(run(ws, "advance", "j", "build"))
    job = load(ws)
    assert (job["stage"], job["round_base"]) == ("build", 1)
    assert "gate_entries" not in job  # still the first implementation: no log entry needed


def test_edge_an_existing_repo_builds_after_the_tests(tmp_path: Path) -> None:
    spec(tmp_path)
    set_job(tmp_path, layout="existing")
    write(tmp_path, ".factory/docs/j/checks.json",
          json.dumps({"services": {"api": {"steps": [{"name": "t", "cmd": ["pytest"]}]}}}))
    ok(run(tmp_path, "advance", "j", "tests"))
    assert next_action(tmp_path)["subagent_type"] == "cf-test-writer"


def guard(root: Path, rel: str, **tool: str) -> int:
    data = {"agent_type": "cf-backend-builder", "hook_event_name": "PreToolUse", "cwd": str(root),
            "tool_input": tool or {"file_path": str(root / rel)}}
    return subprocess.run([sys.executable, str(CHECKS), "--agent-hook"], input=json.dumps(data), cwd=root,
                          capture_output=True, text=True, encoding="utf-8").returncode


def test_risk_an_early_builder_writes_only_in_its_own_folder(ws: Path) -> None:
    for rel in (f"{WORK}/app/main.py", f"{WORK}/main.py", ".factory/docs/j/build-api.md", ".factory/docs/j/build-api.scoring.md"):
        assert guard(ws, rel) == 0, rel
    for rel in ("app/main.py", "tests/test_app.py", f"{WORK}/tests/test_app.py", ".factory/docs/j/design.md"):
        assert guard(ws, rel) == 2, rel
    assert guard(ws, "", command="sed -i s/a/b/ app/main.py") == 2


# ---------------------------------------------------------------- parts of one service

PARTS = "### Task: api/core\n### Task: api/scoring\n"


def test_example_a_service_can_be_built_in_parts(tmp_path: Path) -> None:
    spec(tmp_path, PARTS, "| `app/main.py`, `pyproject.toml` | api/core |\n| `app/scorer.py` | api/scoring |\n")
    ok(run(tmp_path, "advance", "j", "tests"))
    prompts = [a["prompt"] for a in next_action(tmp_path)["agents"][2:]]
    assert len(prompts) == 2
    assert "Part: core" in prompts[0] and "build-api.core.md" in prompts[0]
    assert "Part: scoring" in prompts[1]
    write(tmp_path, ".factory/docs/j/build-api.core.md", "STATUS: READY\n")
    ready_tests(tmp_path)
    refused(run(tmp_path, "advance", "j", "build"), "build-api.scoring.md")
    write(tmp_path, ".factory/docs/j/build-api.scoring.md", "STATUS: READY\n")
    ok(run(tmp_path, "advance", "j", "build"))
    assert load(tmp_path)["stage"] == "gate"


@pytest.mark.parametrize("owners", [
    "| `app/a.py` | api/core |\n| `app/a.py` | api/scoring |\n",
    "| `app/` | api/core |\n| `app/scorer.py` | api/scoring |\n",
    "| `app/a.py` | api/core |\n",
])
def test_risk_parts_that_share_files_are_refused(tmp_path: Path, owners: str) -> None:
    spec(tmp_path, PARTS, owners)
    refused(run(tmp_path, "advance", "j", "tests"), "File ownership")


def test_edge_one_part_is_no_split(tmp_path: Path) -> None:
    spec(tmp_path, "### Task: api/core\n", "| `app/` | api/core |\n")
    refused(run(tmp_path, "advance", "j", "tests"), "two or more")
