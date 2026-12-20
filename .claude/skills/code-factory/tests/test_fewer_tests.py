"""Section C: required test kinds follow the requirements, and temporary tests (tmp_test_*.py)
never count as acceptance tests, never reach git and are gone when the job is done.

Black-box: each test writes the job's files, runs job.py or the write guard as the factory would,
and checks the exit code, the output and the files.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
JOB = SCRIPTS / "job.py"
CHECKS = SCRIPTS / "checks.py"
CONFIG: dict[str, Any] = json.loads((SCRIPTS / "config.json").read_text(encoding="utf-8"))
TMP_TEST = "tests/tmp_test_probe.py"
NO_PERF = "- NFR-1: performance: not required\n- NFR-2: a request times out after 5 s\n"


def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(JOB), "--root", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8")


def job_file(root: Path) -> Path:
    return root / "factory/jobs/j/job.json"


def load(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(job_file(root).read_text(encoding="utf-8"))
    return data


def set_job(root: Path, **values: Any) -> None:
    job_file(root).write_text(json.dumps({**load(root), **values}), encoding="utf-8")


def write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def write_tests(root: Path, *kinds: str) -> None:
    body = "\n\n".join(f"def test_{k}_x() -> None:\n    assert app.main" for k in kinds)
    write(root, "tests/test_app.py", f"import app.main\n\n\n{body}\n".replace("\n\ndef", "\n\n\ndef"))


def requirements(root: Path, nfrs: str) -> None:
    write(root, "docs/j/requirements.md",
          "DECISION: ACCEPT\n\n## Requirements\n### Functional\n- FR-1: answers in JSON\n"
          f"### Non-functional\n{nfrs}\n## Assumptions\n- none\n")


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """A backend job whose tests are written but not yet the baseline."""
    job = {"id": "j", "title": "j", "stage": "tests", "round": 1, "version": 1, "kind": "backend",
           "difficulty": "easy", "layout": "new", "created": "2026-12-20T10:00:00", "history": [],
           "services": [{"name": "api", "type": "python", "path": "."}]}
    write(tmp_path, "factory/jobs/j/job.json", json.dumps(job))
    write(tmp_path, "docs/j/tests.md", "STATUS: READY\n")
    requirements(tmp_path, NO_PERF)
    write_tests(tmp_path, "example", "edge", "risk")
    return tmp_path


# ---------------------------------------------------------------- required kinds (C1)

def test_example_no_perf_test_needed_without_a_performance_number(ws: Path) -> None:
    res = run(ws, "advance", "j", "build")
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("nfr", [
    "- NFR-1: p95 under 200 ms at 50 requests per second",
    "- **NFR-1** (performance): handles 1,000 rps",
    "| NFR-1 | Latency | below 0.5 s |",
    "- NFR-1: performance of the search\n  endpoint: each answer within 2 seconds",
])
def test_example_performance_number_requires_a_perf_test(ws: Path, nfr: str) -> None:
    requirements(ws, nfr + "\n- NFR-2: durability: not required\n")
    res = run(ws, "advance", "j", "build")
    assert res.returncode == 3
    assert "test_perf_" in res.stderr
    write_tests(ws, "example", "edge", "risk", "perf")
    assert run(ws, "advance", "j", "build").returncode == 0


@pytest.mark.parametrize("kind", ["example", "edge", "risk"])
def test_edge_the_other_kinds_stay_required(ws: Path, kind: str) -> None:
    write_tests(ws, *[k for k in ("example", "edge", "risk") if k != kind])
    res = run(ws, "advance", "j", "build")
    assert res.returncode == 3
    assert f"test_{kind}_" in res.stderr


def test_example_fullstack_still_requires_api_tests(ws: Path) -> None:
    set_job(ws, kind="fullstack")
    res = run(ws, "advance", "j", "build")
    assert res.returncode == 3
    assert "test_api_" in res.stderr


# ---------------------------------------------------------------- temporary tests (C2)

def test_example_tmp_tests_are_not_part_of_the_baseline(ws: Path) -> None:
    assert run(ws, "advance", "j", "build").returncode == 0
    write(ws, TMP_TEST, "def test_anything():\n    assert True\n")
    out = json.loads(run(ws, "next", "j").stdout)
    assert out["action"] == "spawn-parallel"  # the builders, not cf-arbiter
    assert TMP_TEST not in load(ws)["tests_files"]


def test_edge_tmp_tests_do_not_count_as_acceptance_tests(ws: Path) -> None:
    (ws / "tests/test_app.py").rename(ws / TMP_TEST)
    assert run(ws, "advance", "j", "build").returncode == 3


def test_edge_files_in_tests_builder_are_acceptance_tests_now(ws: Path) -> None:
    write(ws, "tests/builder/test_internal_x.py", "def test_x() -> None:\n    assert True\n")
    assert run(ws, "advance", "j", "build").returncode == 0
    assert "tests/builder/test_internal_x.py" in load(ws)["tests_files"]


def guard(root: Path, rel: str) -> int:
    data = {"agent_type": "cf-backend-builder", "hook_event_name": "PreToolUse", "cwd": str(root),
            "tool_input": {"file_path": str(root / rel)}}
    return subprocess.run([sys.executable, str(CHECKS), "--agent-hook"], input=json.dumps(data), cwd=root,
                          capture_output=True, text=True, encoding="utf-8").returncode


def test_example_builder_may_write_tmp_tests_only(ws: Path) -> None:
    assert run(ws, "advance", "j", "build").returncode == 0
    assert guard(ws, TMP_TEST) == 0
    assert guard(ws, "tests/test_app.py") == 2
    assert guard(ws, "tests/test_new.py") == 2
    assert guard(ws, "tests/builder/test_internal_x.py") == 2


def at_package(root: Path) -> None:
    """Passed the gate with the current files; the container check has just passed."""
    assert run(root, "advance", "j", "build").returncode == 0
    sys.path.insert(0, str(SCRIPTS))
    import common
    set_job(root, stage="package", gate_source_sha=common.source_sha(root, load(root)))
    write(root, "docs/j/rounds/1/package.md", "PACKAGE: PASS\n")


def test_example_tmp_tests_are_deleted_when_the_job_is_done(ws: Path) -> None:
    at_package(ws)
    write(ws, TMP_TEST, "def test_anything():\n    assert True\n")  # must not count as a source change
    write(ws, "tmp_test_root.py", "x = 1\n")
    other = write(ws, ".venv/tmp_test_dep.py", "x = 1\n")
    res = run(ws, "advance", "j", "done")
    assert res.returncode == 0, res.stderr
    assert not (ws / TMP_TEST).exists()
    assert not (ws / "tmp_test_root.py").exists()
    assert other.exists()
    assert (ws / "tests/test_app.py").exists()


def test_edge_tmp_tests_stay_while_the_job_is_not_done(ws: Path) -> None:
    write(ws, TMP_TEST, "def test_anything():\n    assert True\n")
    assert run(ws, "advance", "j", "build").returncode == 0
    assert (ws / TMP_TEST).exists()


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8")


def test_risk_a_users_own_tmp_test_file_is_never_deleted(tmp_path: Path) -> None:
    """An existing repo may already have a file with this name: it isn't the factory's to delete."""
    mine = write(tmp_path, TMP_TEST, "def test_mine():\n    assert True\n")
    assert run(tmp_path, "create", "j", "--layout", "existing", "--no-hook").returncode == 0
    set_job(tmp_path, kind="backend", services=[{"name": "api", "type": "python", "path": "."}], stage="package")
    sys.path.insert(0, str(SCRIPTS))
    import common
    job = load(tmp_path)
    set_job(tmp_path, gate_source_sha=common.source_sha(tmp_path, job), tests_sha=common.tests_sha(tmp_path, job))
    write(tmp_path, "docs/j/rounds/1/package.md", "PACKAGE: PASS\n")
    added = write(tmp_path, "tests/tmp_test_new.py", "x = 1\n")
    res = run(tmp_path, "advance", "j", "done")
    assert res.returncode == 0, res.stderr
    assert mine.exists()
    assert not added.exists()


def test_example_git_ignores_tmp_tests_after_create(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    assert run(tmp_path, "create", "j", "--layout", "new").returncode == 0
    assert run(tmp_path, "create", "k", "--layout", "new").returncode == 0
    write(tmp_path, TMP_TEST, "x = 1\n")
    write(tmp_path, "tests/test_app.py", "x = 1\n")
    shown = git(tmp_path, "status", "--porcelain", "-uall").stdout
    assert "tests/test_app.py" in shown
    assert "tmp_test_" not in shown
    exclude = (tmp_path / ".git/info/exclude").read_text(encoding="utf-8")
    assert exclude.count("tmp_test_") == 1  # a second job doesn't add it again
    assert not (tmp_path / ".gitignore").exists()
