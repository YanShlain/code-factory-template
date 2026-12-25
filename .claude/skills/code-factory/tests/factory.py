"""Shared helpers for the factory's own tests: build a small workspace and run the scripts from outside."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SKILL = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL / "scripts"
JOB = SCRIPTS / "job.py"
CHECKS = SCRIPTS / "checks.py"
CONFIG: dict[str, Any] = json.loads((SCRIPTS / "config.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(SCRIPTS))

import common as common  # noqa: E402  (scripts folder on sys.path first)
import job as job_mod  # noqa: E402

TEST_FILE = "tests/test_app.py"
CONFTEST = ('import pytest\n\n\ndef pytest_configure(config: pytest.Config) -> None:\n'
            '    config.addinivalue_line("markers", "greeting: says hello")\n')
DECISIONS = "# Design: j\n\n## Design decisions\n\n- **One process.** Simple.\n  *Alternative:* two processes.\n"
PLAN = """# Plan

## Tests

### Normal use

| # | Test | What it checks | Cases | Covers |
|---|---|---|---|---|
| 1 | Greet | Says hello by name | 1 | FR-1 |

### Risks and limits

| # | Test | What it checks | Cases | Covers |
|---|---|---|---|---|
| 2 | Long name | Is accepted | 1 | FR-1 |
| 3 | No name | Is refused | 2 | FR-1 |

### Not tested

- **Two greetings at once:** nothing is stored.

## Out of scope

- **Goodbye:** the brief asks for a greeting only.

## Skipped

- Docker: runs locally only. approved by the interviewer
"""
NUMBERS = {"edge": 2, "risk": 3}  # which row of PLAN a kind of test belongs to; the others: 1
MAP_HEAD = "# Test map\n\n## j\n\n| Requirement | Feature | Tests |\n|---|---|---|\n"


def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(JOB), "--root", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8")


def gate(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(CHECKS), "j"], cwd=root, capture_output=True, text=True,
                          encoding="utf-8")


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=root,
                          capture_output=True, text=True, encoding="utf-8")


def ok(res: subprocess.CompletedProcess[str]) -> str:
    assert res.returncode == 0, res.stderr + res.stdout
    return res.stdout


def refused(res: subprocess.CompletedProcess[str], *words: str) -> None:
    assert res.returncode == 3, res.stderr + res.stdout
    for w in words:
        assert w in res.stderr


def next_action(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(ok(run(root, "next", "j")))
    return data


def write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def load(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((root / ".factory/jobs/j/job.json").read_text(encoding="utf-8"))
    return data


def set_job(root: Path, **values: Any) -> None:
    write(root, ".factory/jobs/j/job.json", json.dumps({**load(root), **values}))


def write_tests(root: Path, *kinds: str, tag: str = "@pytest.mark.greeting\n") -> None:
    body = "\n\n\n".join(f'{tag}def test_{k}_x() -> None:\n    """TC-{NUMBERS.get(k, 1)}, FR-1: greets."""\n    assert app.main'
                         for k in kinds)
    write(root, TEST_FILE, f"import app.main\nimport pytest\n\n\n{body}\n")
    write(root, "tests/conftest.py", CONFTEST)


def new_job(root: Path, stage: str, **values: Any) -> None:
    """A backend job with one service at the root."""
    job = {"id": "j", "title": "j", "stage": stage, "round": 1, "version": 1, "kind": "backend",
           "difficulty": "medium", "layout": "new", "created": "2026-12-20T10:00:00", "history": [],
           "services": [{"name": "api", "type": "python", "path": "."}], **values}
    write(root, ".factory/jobs/j/job.json", json.dumps(job))
    write(root, ".factory/docs/j/HISTORY.md", "# Adjustments: j\n")


def at_tests(root: Path) -> None:
    """Requirements, design, tests and the test map are written; the baseline isn't set yet."""
    new_job(root, "tests")
    write(root, ".factory/docs/j/tests.md", "STATUS: READY\n")
    write(root, ".factory/docs/j/requirements.md",
          "DECISION: ACCEPT\n\n## Requirements\n### Functional\n- FR-1: greets\n### Non-functional\n"
          "- NFR-1: performance: not required\n\n## Assumptions\n- none\n")
    write(root, ".factory/docs/j/design.md", "SPEC: j\n\n## Failure Modes\n- **FM-1**: empty name\n  - Trigger: x\n")
    write_tests(root, "example", "edge", "risk")
    write(root, ".factory/TEST_MAP.md",
          MAP_HEAD + "| FR-1 | greeting | test_example_x, test_edge_x |\n| FM-1 | greeting | `test_risk_x` |\n")


def entry(root: Path, what: str = "the fix") -> None:
    """One complete HISTORY.md entry."""
    p = root / ".factory/docs/j/HISTORY.md"
    n = p.read_text(encoding="utf-8").count("\n## ") + 1
    p.write_text(p.read_text(encoding="utf-8") + f"\n## {n}. {what}\n\n- Change: x\n- Why needed: x\n"
                 "- Why not right the first time: x\n- Found when: x\n- Factory fix: x\n", encoding="utf-8")


def finished(root: Path, stage: str = "done", **values: Any) -> None:
    """A job whose code passed the gate and review in round 1."""
    at_tests(root)
    write(root, "app/main.py", "X = 1\n")
    job = load(root)
    job_mod.set_baseline(root, job)
    job_mod.take_snapshot(root, job)
    job.update({"stage": stage, "gate_source_sha": common.source_sha(root, job), "gate_entries": 0, **values})
    write(root, ".factory/jobs/j/job.json", json.dumps(job))
