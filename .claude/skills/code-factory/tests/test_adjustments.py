"""Section M: after the first implementation, no change passes the gate without saying why it was needed."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from factory import CHECKS, common, entry, finished, gate, load, next_action, ok, run, set_job, write


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """The user changed the code of a finished job; it is about to be gated again."""
    finished(tmp_path, "gate", round=2)
    write(tmp_path, "app/main.py", "X = 2\n")
    return tmp_path


def blocked_for_entry(root: Path) -> bool:
    res = gate(root)
    return res.returncode == 2 and "HISTORY.md" in res.stderr


def test_risk_change_without_an_entry_is_blocked(ws: Path) -> None:
    assert blocked_for_entry(ws)
    assert not (ws / ".factory/docs/j/rounds/2/checks.md").exists()


def test_example_logged_change_reaches_the_gate_steps(ws: Path) -> None:
    entry(ws)
    assert not blocked_for_entry(ws)


@pytest.mark.parametrize("line", ["Change", "Why needed", "Why not right the first time", "Found when"])
def test_edge_incomplete_entry_is_blocked(ws: Path, line: str) -> None:
    entry(ws)
    p = ws / ".factory/docs/j/HISTORY.md"
    p.write_text(p.read_text(encoding="utf-8").replace(f"- {line}: x\n", ""), encoding="utf-8")
    res = gate(ws)
    assert res.returncode == 2
    assert line in res.stderr


def test_edge_entry_from_an_earlier_cycle_does_not_count(ws: Path) -> None:
    entry(ws)
    set_job(ws, gate_entries=1)
    assert blocked_for_entry(ws)


def test_edge_unchanged_code_needs_no_entry(ws: Path) -> None:
    write(ws, "app/main.py", "X = 1\n")
    assert not blocked_for_entry(ws)


def test_edge_first_implementation_needs_no_entry(ws: Path) -> None:
    job = load(ws)
    job.pop("gate_entries")
    write(ws, ".factory/jobs/j/job.json", json.dumps(job))
    assert not blocked_for_entry(ws)


def test_example_passing_the_gate_counts_the_entries_so_far(ws: Path) -> None:
    entry(ws)
    job = load(ws)
    write(ws, ".factory/docs/j/rounds/2/checks.md", f"GATE: PASS\nSOURCE_SHA: {common.source_sha(ws, job)}\n")
    ok(run(ws, "advance", "j", "review"))
    assert load(ws)["gate_entries"] == 1


def test_example_builders_are_told_to_log_the_change(ws: Path) -> None:
    set_job(ws, stage="build")
    assert "HISTORY.md" in next_action(ws)["agents"][0]["prompt"]


def guard(root: Path, rel: str) -> int:
    data = {"agent_type": "cf-backend-builder", "hook_event_name": "PreToolUse", "cwd": str(root),
            "tool_input": {"file_path": str(root / rel)}}
    return subprocess.run([sys.executable, str(CHECKS), "--agent-hook"], input=json.dumps(data), cwd=root,
                          capture_output=True, text=True, encoding="utf-8").returncode


def test_example_builder_may_write_the_log_but_no_other_shared_doc(ws: Path) -> None:
    set_job(ws, stage="build")
    assert guard(ws, ".factory/docs/j/HISTORY.md") == 0
    for rel in (".factory/docs/j/design.md", ".factory/TEST_MAP.md", "docs/DESIGN.md"):
        assert guard(ws, rel) == 2


def test_example_done_adds_the_cost_to_this_cycles_entries(ws: Path) -> None:
    entry(ws, "old one")
    p = ws / ".factory/docs/j/HISTORY.md"
    p.write_text(p.read_text(encoding="utf-8") + "- Cost: 9 rounds\n", encoding="utf-8")
    entry(ws, "new one")
    job = load(ws)
    set_job(ws, stage="package", gate_source_sha=common.source_sha(ws, job), cycle_round=1,
            cycle_at="2026-12-20T10:00:00")
    write(ws, ".factory/docs/j/rounds/2/package.md", "PACKAGE: PASS\n")
    ok(run(ws, "advance", "j", "done"))
    old, new = common.adjustment_entries(ws, load(ws))
    assert old.count("- Cost:") == 1 and "9 rounds" in old
    assert new.count("- Cost:") == 1 and "1 extra round" in new


# ---------------------------------------------------------------- the first build, after its first gate

def failed_first_gate(root: Path) -> None:
    finished(root, "gate")
    job = load(root)
    for key in ("gate_entries", "gate_source_sha"):
        job.pop(key)
    write(root, ".factory/jobs/j/job.json", json.dumps(job))
    write(root, ".factory/docs/j/rounds/1/checks.md", "GATE: FAIL\n")
    ok(run(root, "advance", "j", "build"))


def test_risk_a_fix_after_a_failed_first_gate_needs_an_entry(tmp_path: Path) -> None:
    failed_first_gate(tmp_path)
    assert "HISTORY.md" in next_action(tmp_path)["agents"][0]["prompt"]
    write(tmp_path, "app/main.py", "X = 2\n")
    set_job(tmp_path, stage="gate")
    assert blocked_for_entry(tmp_path)
    entry(tmp_path)
    assert not blocked_for_entry(tmp_path)


def test_edge_the_same_code_after_a_failed_gate_needs_no_entry(tmp_path: Path) -> None:
    failed_first_gate(tmp_path)
    set_job(tmp_path, stage="gate")
    assert not blocked_for_entry(tmp_path)


def test_example_the_cost_leaves_out_the_first_build(tmp_path: Path) -> None:
    failed_first_gate(tmp_path)  # the job was created hours before its first gate
    entry(tmp_path, "one")
    entry(tmp_path, "two")
    set_job(tmp_path, stage="package", gate_source_sha=common.source_sha(tmp_path, load(tmp_path)))
    write(tmp_path, ".factory/docs/j/rounds/2/package.md", "PACKAGE: PASS\n")
    ok(run(tmp_path, "advance", "j", "done"))
    cost = common.adjustment_entries(tmp_path, load(tmp_path))[0].split("- Cost: ")[1]
    assert cost.startswith("1 extra round, ")
    assert "h" not in cost.split(",")[1].split("(")[0]
    assert "2 changes" in cost
