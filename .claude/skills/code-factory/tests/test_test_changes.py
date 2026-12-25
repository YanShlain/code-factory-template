"""Section A: test changes after the baseline are reviewed by cf-arbiter and logged in HISTORY.md.

Black-box: each test sets up a workspace (job.json, docs, test files), runs job.py / checks.py as a
user would, and checks the output, the exit code and the files they write.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
JOB = SCRIPTS / "job.py"
CHECKS = SCRIPTS / "checks.py"
sys.path.insert(0, str(SCRIPTS))

import job as job_mod  # noqa: E402  (scripts folder on sys.path first)
import common  # noqa: E402

TEST_FILE = "tests/test_api.py"
ORIGINAL = "def test_example_ok():\n    assert 1 == 1\n"
CHANGED = "def test_example_ok():\n    assert 2 == 2\n"


def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(JOB), "--root", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8")


def next_action(root: Path) -> dict[str, Any]:
    res = run(root, "next", "j")
    assert res.returncode == 0, res.stderr
    data: dict[str, Any] = json.loads(res.stdout)
    return data


def load(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((root / ".factory/jobs/j/job.json").read_text(encoding="utf-8"))
    return data


def save(root: Path, job: dict[str, Any]) -> None:
    (root / ".factory/jobs/j/job.json").write_text(json.dumps(job), encoding="utf-8")


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """A backend job past the tests stage, with a baseline of one test file."""
    (tmp_path / ".factory/jobs/j").mkdir(parents=True)
    (tmp_path / ".factory/docs/j").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / TEST_FILE).write_text(ORIGINAL, encoding="utf-8")
    job: dict[str, Any] = {
        "id": "j", "title": "j", "stage": "done", "round": 2, "version": 1, "kind": "backend",
        "difficulty": "easy", "layout": "new", "created": "2026-12-05T10:00:00", "history": [],
        "services": [{"name": "api", "type": "python", "path": "."}],
    }
    job_mod.set_baseline(tmp_path, job)
    save(tmp_path, job)
    (tmp_path / ".factory/docs/j/HISTORY.md").write_text("# Adjustments: j\n", encoding="utf-8")
    return tmp_path


def change_test(root: Path) -> None:
    (root / TEST_FILE).write_text(CHANGED, encoding="utf-8")


def write_arbiter(root: Path, decision: str, subject: str = "change") -> Path:
    job = load(root)
    rd = root / ".factory/docs/j/rounds" / str(job["round"])
    rd.mkdir(parents=True, exist_ok=True)
    sha = common.tests_sha(root, job) if subject == "change" else ""
    p = rd / "arbiter.md"
    p.write_text(f"DECISION: {decision}\nSUBJECT: {subject}\nTESTS_SHA: {sha}\n\n## Why\nreason\n",
                 encoding="utf-8")
    return p


def add_entry(root: Path, user: bool = False) -> None:
    p = root / ".factory/docs/j/HISTORY.md"
    n = p.read_text(encoding="utf-8").count("\n## ") + 1
    text = (f"\n## {n}. test_example_ok ({TEST_FILE})\n\n- Change: x\n- Why needed: x\n"
            "- Why not right the first time: x\n- Found when: x\n- cf-arbiter: x\n")
    p.write_text(p.read_text(encoding="utf-8") + text + ("- User: approved\n" if user else ""), encoding="utf-8")


# ---------------------------------------------------------------- detection

def test_example_unchanged_tests_need_no_arbiter(ws: Path) -> None:
    assert next_action(ws)["action"] == "stop"


def test_example_changed_test_starts_the_arbiter(ws: Path) -> None:
    change_test(ws)
    out = next_action(ws)
    assert out["action"] == "spawn"
    assert out["subagent_type"] == "cf-arbiter"
    assert TEST_FILE in out["prompt"]
    assert "arbiter.md" in out["prompt"]
    assert "HISTORY.md" in out["prompt"]


def test_edge_new_test_file_counts_as_a_change(ws: Path) -> None:
    (ws / "tests/test_new.py").write_text(ORIGINAL, encoding="utf-8")
    out = next_action(ws)
    assert out["subagent_type"] == "cf-arbiter"
    assert "tests/test_new.py" in out["prompt"]


def test_edge_deleted_test_file_counts_as_a_change(ws: Path) -> None:
    (ws / TEST_FILE).unlink()
    out = next_action(ws)
    assert out["subagent_type"] == "cf-arbiter"
    assert TEST_FILE in out["prompt"]


def test_edge_stale_arbiter_decision_is_not_used(ws: Path) -> None:
    change_test(ws)
    write_arbiter(ws, "APPROVED")
    (ws / TEST_FILE).write_text(CHANGED + "# again\n", encoding="utf-8")  # changed after the decision
    assert next_action(ws)["subagent_type"] == "cf-arbiter"


def test_api_gate_is_blocked_when_tests_changed(ws: Path) -> None:
    job = load(ws)
    job["stage"] = "gate"
    save(ws, job)
    change_test(ws)
    res = subprocess.run([sys.executable, str(CHECKS), "j"], cwd=ws, capture_output=True, text=True,
                         encoding="utf-8")
    assert res.returncode == 2
    assert "BLOCKED" in res.stderr
    assert TEST_FILE in res.stderr
    assert not (ws / ".factory/docs/j/rounds/2/checks.md").exists()


def test_api_regate_with_changed_tests_goes_to_the_arbiter(ws: Path) -> None:
    change_test(ws)
    res = run(ws, "regate", "j")
    assert res.returncode == 0, res.stderr
    assert load(ws)["stage"] == "gate"
    assert next_action(ws)["subagent_type"] == "cf-arbiter"


# ---------------------------------------------------------------- arbiter decisions

def test_example_approved_change_becomes_the_new_baseline(ws: Path) -> None:
    change_test(ws)
    write_arbiter(ws, "APPROVED")
    add_entry(ws)
    res = run(ws, "approve-tests", "j")
    assert res.returncode == 0, res.stderr
    assert next_action(ws)["action"] == "stop"
    assert (ws / TEST_FILE).read_text(encoding="utf-8") == CHANGED
    assert "cf-arbiter" in load(ws)["history"][-1]["note"]


def test_risk_approve_without_adjustments_entry_is_refused(ws: Path) -> None:
    change_test(ws)
    write_arbiter(ws, "APPROVED")
    res = run(ws, "approve-tests", "j")
    assert res.returncode == 3
    assert "HISTORY.md" in res.stderr


def test_risk_approve_against_a_rejection_is_refused(ws: Path) -> None:
    change_test(ws)
    write_arbiter(ws, "REJECTED")
    add_entry(ws)
    res = run(ws, "approve-tests", "j")
    assert res.returncode == 3


def test_risk_approve_without_any_decision_is_refused(ws: Path) -> None:
    change_test(ws)
    add_entry(ws)
    res = run(ws, "approve-tests", "j")
    assert res.returncode == 3
    assert "arbiter.md" in res.stderr


def test_example_rejected_change_puts_the_baseline_back(ws: Path) -> None:
    change_test(ws)
    write_arbiter(ws, "REJECTED")
    add_entry(ws)
    res = run(ws, "reject-tests", "j")
    assert res.returncode == 0, res.stderr
    assert (ws / TEST_FILE).read_text(encoding="utf-8") == ORIGINAL
    assert next_action(ws)["action"] == "stop"
    kept = list((ws / ".factory/jobs/j").rglob("rejected-tests/**/test_api.py"))
    assert kept and kept[0].read_text(encoding="utf-8") == CHANGED


def test_edge_rejecting_an_added_file_removes_it(ws: Path) -> None:
    (ws / "tests/test_new.py").write_text(ORIGINAL, encoding="utf-8")
    write_arbiter(ws, "REJECTED")
    add_entry(ws)
    res = run(ws, "reject-tests", "j")
    assert res.returncode == 0, res.stderr
    assert not (ws / "tests/test_new.py").exists()


def test_example_to_user_waits_for_the_user(ws: Path) -> None:
    change_test(ws)
    arb = write_arbiter(ws, "TO-USER")
    out = next_action(ws)
    assert out["action"] == "ask-user"
    assert out["file"] == str(arb)


def test_risk_to_user_cannot_be_approved_without_user(ws: Path) -> None:
    change_test(ws)
    write_arbiter(ws, "TO-USER")
    add_entry(ws, user=True)
    assert run(ws, "approve-tests", "j").returncode == 3


def test_risk_user_decision_needs_a_user_line(ws: Path) -> None:
    change_test(ws)
    write_arbiter(ws, "TO-USER")
    add_entry(ws, user=False)
    res = run(ws, "approve-tests", "j", "--user")
    assert res.returncode == 3
    assert "User:" in res.stderr


def test_example_user_approval_is_recorded(ws: Path) -> None:
    change_test(ws)
    arb = write_arbiter(ws, "TO-USER")
    add_entry(ws, user=True)
    res = run(ws, "approve-tests", "j", "--user")
    assert res.returncode == 0, res.stderr
    assert "USER: APPROVED" in arb.read_text(encoding="utf-8")
    assert next_action(ws)["action"] == "stop"


# ---------------------------------------------------------------- disputes (A3)

def dispute(ws: Path) -> None:
    job = load(ws)
    job["stage"] = "build"
    save(ws, job)
    (ws / ".factory/docs/j/build-api.md").write_text("STATUS: BLOCKED\nDISPUTE: test_example_ok - wrong\n",
                                             encoding="utf-8")
    res = run(ws, "advance", "j", "tests")
    assert res.returncode == 0, res.stderr


def test_example_dispute_goes_to_the_arbiter_first(ws: Path) -> None:
    dispute(ws)
    out = next_action(ws)
    assert out["subagent_type"] == "cf-arbiter"
    assert "DISPUTE" in out["prompt"]


def test_example_approved_dispute_goes_to_the_test_writer(ws: Path) -> None:
    dispute(ws)
    write_arbiter(ws, "APPROVED", subject="dispute")
    add_entry(ws)
    res = run(ws, "approve-tests", "j")
    assert res.returncode == 0, res.stderr
    out = next_action(ws)
    assert out["subagent_type"] == "cf-test-writer"
    assert "arbiter.md" in out["prompt"]


def test_example_rejected_dispute_goes_back_to_build(ws: Path) -> None:
    dispute(ws)
    write_arbiter(ws, "REJECTED", subject="dispute")
    add_entry(ws)
    res = run(ws, "reject-tests", "j")
    assert res.returncode == 0, res.stderr
    assert load(ws)["stage"] == "build"
    out = next_action(ws)
    assert out["action"] == "spawn-parallel"
    assert "arbiter.md" in out["agents"][0]["prompt"]


# ---------------------------------------------------------------- create and the git hook (A6, M)

def create(tmp_path: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return run(tmp_path, "create", "j", "--layout", "new", *extra)


def test_example_create_makes_the_adjustments_log(tmp_path: Path) -> None:
    assert create(tmp_path).returncode == 0
    assert (tmp_path / ".factory/docs/j/HISTORY.md").exists()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def test_example_create_installs_the_pre_commit_hook(repo: Path) -> None:
    assert create(repo).returncode == 0
    hook = repo / ".git/hooks/pre-commit"
    assert hook.exists()
    assert "precommit" in hook.read_text(encoding="utf-8")


def test_edge_no_hook_option_installs_nothing(repo: Path) -> None:
    assert create(repo, "--no-hook").returncode == 0
    assert not (repo / ".git/hooks/pre-commit").exists()


def test_edge_existing_hook_is_kept_and_chained(repo: Path) -> None:
    mine = repo / ".git/hooks/pre-commit"
    mine.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    assert create(repo).returncode == 0
    kept = repo / ".git/hooks/pre-commit.before-factory"
    assert kept.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
    assert "pre-commit.before-factory" in mine.read_text(encoding="utf-8")


def stage(root: Path, *files: str) -> None:
    subprocess.run(["git", "add", *files], cwd=root, check=True)


def precommit(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(JOB), "precommit"], cwd=root, capture_output=True, text=True,
                          encoding="utf-8")


def test_risk_precommit_refuses_unreviewed_test_change(ws: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    change_test(ws)
    stage(ws, TEST_FILE)
    res = precommit(ws)
    assert res.returncode != 0
    assert TEST_FILE in res.stderr


def test_example_precommit_allows_code_only_commit(ws: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    change_test(ws)  # changed but not part of this commit
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    stage(ws, "app.py")
    assert precommit(ws).returncode == 0


def test_example_precommit_allows_approved_tests(ws: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    stage(ws, TEST_FILE)
    assert precommit(ws).returncode == 0
