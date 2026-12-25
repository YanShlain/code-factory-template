"""Limits on the tests are agreed at intake and enforced, and overriding the brief needs its own answer."""

from __future__ import annotations

from pathlib import Path

import pytest
from factory import at_tests, finished, load, ok, refused, run, set_job, write
from test_clear_requirements import GOOD
from test_early_build import spec


@pytest.fixture
def intake(tmp_path: Path) -> Path:
    from factory import new_job
    new_job(tmp_path, "intake", kind=None, services=[])
    write(tmp_path, "docs/j/plan.md", "plan\n")
    write(tmp_path, "docs/j/requirements.md", GOOD)
    write(tmp_path, "docs/DESIGN.md", "# Design decisions and trade-offs\n\n- x\n  - Chosen: x\n")
    return tmp_path


LIMITS = "TEST_LIMITS: 50 tests, 60 seconds, load check yes"


def test_example_the_limits_are_recorded(intake: Path) -> None:
    ok(run(intake, "advance", "j", "approve-plan"))
    assert load(intake)["limits"] == {"tests": 50, "seconds": 60, "load": True}


@pytest.mark.parametrize("line", ["", "TEST_LIMITS: some", "TEST_LIMITS: 50 tests, 60 seconds"])
def test_risk_intake_must_agree_the_limits(intake: Path, line: str) -> None:
    assert LIMITS in GOOD
    write(intake, "docs/j/requirements.md", GOOD.replace(LIMITS, line))
    refused(run(intake, "advance", "j", "approve-plan"), "TEST_LIMITS")


@pytest.mark.parametrize(("source", "accepted"), [("default (user accepted)", False), ("user", True)])
def test_risk_defaults_does_not_accept_an_override_of_the_brief(intake: Path, source: str, accepted: bool) -> None:
    row = f"| 3 | A missing score (overrides the brief: \"first match decides\") | block | {source} |\n"
    write(intake, "docs/j/requirements.md", GOOD.replace("\n## Requirements", row + "\n## Requirements", 1))
    res = run(intake, "advance", "j", "approve-plan")
    assert (res.returncode == 0) is accepted, res.stderr
    assert accepted or "overrides the brief" in res.stderr


def test_risk_more_tests_than_agreed_are_refused(tmp_path: Path) -> None:
    at_tests(tmp_path)
    set_job(tmp_path, limits={"tests": 2, "seconds": 60, "load": True})
    refused(run(tmp_path, "check-tests", "j"), "3", "2")
    set_job(tmp_path, limits={"tests": 3, "seconds": 60, "load": True})
    ok(run(tmp_path, "check-tests", "j"))


PERF = "\n### Non-functional\n- NFR-1: 1,000 requests per second\n"


def test_example_the_load_check_replaces_the_perf_test(tmp_path: Path) -> None:
    at_tests(tmp_path)
    p = tmp_path / "docs/j/requirements.md"
    write(tmp_path, "docs/j/requirements.md", p.read_text(encoding="utf-8") + PERF)
    for load_check in (True, False):  # True: the final check sends the load, once
        set_job(tmp_path, limits={"tests": 9, "seconds": 60, "load": load_check})
        ok(run(tmp_path, "check-tests", "j"))


@pytest.mark.parametrize(("services", "text", "accepted"), [
    ("api:python", "One service in `api/`, with tests.", False),
    ("api:python", "One service at the workspace root; docs/api/ is not code.", True),
])
def test_risk_the_plan_names_the_folder_the_factory_uses(intake: Path, services: str, text: str,
                                                         accepted: bool) -> None:
    write(intake, "docs/j/plan.md", text + "\n")
    res = run(intake, "advance", "j", "approve-plan")
    assert (res.returncode == 0) is accepted, res.stderr
    assert accepted or "workspace root" in res.stderr


@pytest.mark.parametrize(("line", "load_check", "accepted"), [
    ("", True, False),
    ("LOAD: {nope}", True, False),
    ('LOAD: {"method": "POST", "path": "/x", "body": {}, "per_second": 1000}', True, True),
    ('LOAD: {"setup": [{"method": "POST", "path": "/a", "body": {}}], "method": "GET", "path": "/", "per_second": 9}',
     True, True),
    ('LOAD: {"setup": [{"path": "/a"}], "method": "GET", "path": "/", "per_second": 9}', True, False),
    ('LOAD: {"setup": {"method": "POST", "path": "/a"}, "method": "GET", "path": "/", "per_second": 9}', True, False),
    ("", False, True),
])
def test_risk_a_speed_target_needs_a_load_check(tmp_path: Path, line: str, load_check: bool, accepted: bool) -> None:
    spec(tmp_path)
    p = tmp_path / "docs/j/requirements.md"
    write(tmp_path, "docs/j/requirements.md", p.read_text(encoding="utf-8") + PERF)
    d = tmp_path / "docs/j/design.md"
    write(tmp_path, "docs/j/design.md", d.read_text(encoding="utf-8") + "\n" + line + "\n")
    set_job(tmp_path, limits={"tests": 9, "seconds": 60, "load": load_check})
    res = run(tmp_path, "advance", "j", "tests")
    assert (res.returncode == 0) is accepted, res.stderr
    assert accepted or "LOAD" in res.stderr


def test_risk_the_design_names_the_start_command(tmp_path: Path) -> None:
    spec(tmp_path)
    d = tmp_path / "docs/j/design.md"
    write(tmp_path, "docs/j/design.md", d.read_text(encoding="utf-8").replace("START api", "Start"))
    refused(run(tmp_path, "advance", "j", "tests"), "START api")


def test_risk_the_readme_shows_the_start_command_that_was_checked(tmp_path: Path) -> None:
    from factory import CONFIG
    finished(tmp_path, "report")
    write(tmp_path, "docs/j/design.md", "SPEC: j\nSTART api: uv run main.py\n\n## Failure Modes\n- **FM-1**: x\n")
    write(tmp_path, "docs/j/walkthrough.md", "\n".join(CONFIG["kinds"]["backend"]["walkthrough_headings"]))
    write(tmp_path, "AGENTS.md", "docs/j\n")
    write(tmp_path, "CLAUDE.md", "@AGENTS.md\nUse `/code-factory fix`.\n")
    write(tmp_path, "README.md", "docs/j\nuv run other.py\n")
    refused(run(tmp_path, "advance", "j", "done"), "uv run main.py")
    write(tmp_path, "README.md", "docs/j\nuv run main.py\n")
    ok(run(tmp_path, "advance", "j", "done"))


DESIGN = "SPEC: j\nSTART api: uv run main.py\nRoute: /x/{id:path}\n\n## Failure Modes\n- **FM-1**: x\n"


@pytest.fixture
def report(tmp_path: Path) -> Path:
    from factory import CONFIG, common
    finished(tmp_path, "report")
    write(tmp_path, "docs/j/design.md", DESIGN)
    job = load(tmp_path)
    common.lock_docs(tmp_path, job, "spec")
    set_job(tmp_path, docs_lock=job["docs_lock"])
    write(tmp_path, "docs/j/walkthrough.md", "\n".join(CONFIG["kinds"]["backend"]["walkthrough_headings"]))
    write(tmp_path, "AGENTS.md", "docs/j\n")
    write(tmp_path, "CLAUDE.md", "@AGENTS.md\nUse `/code-factory fix`.\n")
    write(tmp_path, "README.md", "docs/j\nuv run main.py\nuv run other.py\n")
    return tmp_path


def test_example_the_report_brings_the_design_up_to_date(report: Path) -> None:
    from factory import common
    write(report, "docs/j/design.md", DESIGN.replace("{id:path}", "{id:client_id}"))
    ok(run(report, "advance", "j", "done"))
    assert common.changed_docs(report, load(report)) == []  # locked again, as corrected


@pytest.mark.parametrize(("old", "new"), [("main.py", "other.py"), ("FM-1", "FM-2")])
def test_risk_the_report_cannot_change_what_was_checked(report: Path, old: str, new: str) -> None:
    write(report, "docs/j/design.md", DESIGN.replace(old, new))
    refused(run(report, "advance", "j", "done"), "design.md")
