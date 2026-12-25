"""Section B: the design covers whole classes of problems (input variants, every path), and the
domain checklists reach other repos through the global install.

Black-box: each test writes the job's files, runs job.py or install-global.py as a user would, and
checks the exit code, the output and the files.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from factory import DECISIONS

SKILL = Path(__file__).resolve().parent.parent
JOB = SKILL / "scripts" / "job.py"
CONFIG: dict[str, Any] = json.loads((SKILL / "scripts" / "config.json").read_text(encoding="utf-8"))
DOMAINS = ["crud-api", "proxy", "worker", "cli", "ui"]
NEW_SECTIONS = ["## Input variants", "## Paths"]


def write_spec_job(root: Path, headings: list[str]) -> None:
    """A backend job at the spec stage whose design.md has exactly these headings."""
    (root / ".factory/jobs/j").mkdir(parents=True)
    dd = root / ".factory/docs/j"
    dd.mkdir(parents=True)
    job = {"id": "j", "title": "j", "stage": "spec", "round": 1, "version": 1, "kind": "backend",
           "difficulty": "easy", "layout": "new", "created": "2026-12-08T10:00:00", "history": [],
           "services": [{"name": "api", "type": "python", "path": "."}]}
    (root / ".factory/jobs/j/job.json").write_text(json.dumps(job), encoding="utf-8")
    (dd / "design.md").write_text("SPEC: j\n\n" + "\n\ntext\n\n".join(headings) + "\nSTART api: uv run main.py\n",
                                  encoding="utf-8")
    (dd / "briefing.md").write_text("briefing\n", encoding="utf-8")
    (dd / "workplan.md").write_text(
        "WORKPLAN: j\n\n" + "\n".join(CONFIG["workplan_headings"]) + "\n### Task: api\n### Task: tests\n"
        "## Test fixtures\n",
        encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs/DESIGN.md").write_text(DECISIONS, encoding="utf-8")
    (root / "AGENTS.md").write_text("agents\n", encoding="utf-8")
    (root / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")


def advance_to_tests(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(JOB), "--root", str(root), "advance", "j", "tests"],
                          capture_output=True, text=True, encoding="utf-8")


def all_headings() -> list[str]:
    return list(CONFIG["kinds"]["backend"]["spec_headings"])


def test_example_design_with_every_section_is_accepted(tmp_path: Path) -> None:
    write_spec_job(tmp_path, all_headings())
    res = advance_to_tests(tmp_path)
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("missing", NEW_SECTIONS)
def test_risk_design_without_a_class_section_is_refused(tmp_path: Path, missing: str) -> None:
    write_spec_job(tmp_path, [h for h in all_headings() if h != missing])
    res = advance_to_tests(tmp_path)
    assert res.returncode == 3
    assert missing in res.stderr


@pytest.mark.parametrize("stage", ["spec", "review"])
def test_example_spec_and_review_prompts_name_the_checklists(tmp_path: Path, stage: str) -> None:
    write_spec_job(tmp_path, all_headings())
    p = tmp_path / ".factory/jobs/j/job.json"
    p.write_text(p.read_text(encoding="utf-8").replace('"stage": "spec"', f'"stage": "{stage}"'),
                 encoding="utf-8")
    res = subprocess.run([sys.executable, str(JOB), "--root", str(tmp_path), "next", "j"],
                         capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert str(SKILL / "checklists") in json.loads(res.stdout)["prompt"]


@pytest.mark.parametrize("kind", ["backend", "fullstack"])
def test_api_every_kind_requires_the_new_sections(kind: str) -> None:
    for section in NEW_SECTIONS:
        assert section in CONFIG["kinds"][kind]["spec_headings"]


@pytest.mark.parametrize("domain", DOMAINS)
def test_example_each_domain_has_a_checklist(domain: str) -> None:
    text = (SKILL / "checklists" / f"{domain}.md").read_text(encoding="utf-8")
    for part in ("## Intake questions", "## Input variants", "## Paths"):
        assert part in text


def test_edge_proxy_checklist_holds_the_dlp_bypass_classes() -> None:
    text = (SKILL / "checklists" / "proxy.md").read_text(encoding="utf-8").lower()
    for item in ("bom", "duplicate", "content-type", "percent", "ip address", "timeout"):
        assert item in text


def test_example_global_install_copies_the_checklists_and_arbiter(tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    res = subprocess.run([sys.executable, str(SKILL / "install-global.py")], capture_output=True, text=True,
                         encoding="utf-8", env=env)
    assert res.returncode == 0, res.stderr
    for domain in DOMAINS:
        assert (tmp_path / ".claude/skills/code-factory/checklists" / f"{domain}.md").exists()
    assert (tmp_path / ".claude/agents/cf-arbiter.md").exists()


def test_risk_the_installed_factory_has_every_script_and_runs(tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    subprocess.run([sys.executable, str(SKILL / "install-global.py")], capture_output=True, env=env, check=True)
    scripts = tmp_path / ".claude/skills/code-factory/scripts"
    for p in [*(SKILL / "scripts").glob("*.py"), *(SKILL / "scripts").glob("*.json")]:
        assert (scripts / p.name).exists(), p.name
    res = subprocess.run([sys.executable, str(scripts / "job.py"), "--root", str(tmp_path), "status"],
                         capture_output=True, text=True, encoding="utf-8", check=False)  # job.py imports all the others
    assert res.returncode == 0, res.stderr
