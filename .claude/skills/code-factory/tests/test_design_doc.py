"""One design document for people, everything else in .factory, and a list of tests that the user approves."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from factory import (
    CONFIG,
    CONFTEST,
    DECISIONS,
    PLAN,
    at_tests,
    finished,
    git,
    load,
    new_job,
    next_action,
    ok,
    refused,
    run,
    set_job,
    write,
    write_tests,
)
from test_clear_requirements import GOOD
from test_early_start import DRAFT, OPEN, answer, draft_next, drafted
from test_early_start import ws as asking  # noqa: F401  (a fixture)

DOC = "docs/DESIGN.md"
JOB = ".factory/docs/j"
SECTIONS = ["Requirements", "Assumptions", "Design decisions", "Configuration", "API", "Tests", "Open issues",
            "Out of scope"]
DESIGN = """SPEC: j
START api: uv run main.py

## Assumptions
- Names are in English.

## Configuration

| Variable | Default | What it does |
|---|---|---|
| `GREETING` | `Hello` | The first word |

```sh
# a comment, not a heading
GREETING=Hi uv run main.py
```

## API Contract

| Request | Success | Errors |
|---|---|---|
| `GET /greet?name=` | 200 text | 422 `invalid_input` |

## Failure Modes
- **FM-1**: empty name
- **FM-2** (not tested): the clock moves back
"""


def text(root: Path, rel: str = DOC) -> str:
    return (root / rel).read_text(encoding="utf-8")


def part(root: Path, name: str, rel: str = DOC) -> str:
    """A section of a document, up to the next one."""
    return text(root, rel).split(f"\n## {name}\n", 1)[1].split("\n## ", 1)[0]


@pytest.fixture
def intake(tmp_path: Path) -> Path:
    new_job(tmp_path, "intake", kind=None, services=[])
    write(tmp_path, f"{JOB}/plan.md", PLAN)
    write(tmp_path, f"{JOB}/requirements.md", GOOD)
    write(tmp_path, DOC, DECISIONS)
    return tmp_path


# ---------------------------------------------------------------- where the files are

def test_example_a_new_job_adds_only_the_design_to_git(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    out = json.loads(ok(run(tmp_path, "create", "j", "--no-hook")))
    assert Path(out["brief_file"]) == tmp_path / JOB / "brief.md"
    write(tmp_path, f"{JOB}/brief.md", "greet\n")
    assert git(tmp_path, "status", "--short", "-uall").stdout.split() == ["??", DOC]


def test_risk_a_design_of_someone_else_is_not_touched(tmp_path: Path) -> None:
    write(tmp_path, DOC, "# Our design\n")
    ok(run(tmp_path, "create", "j", "--no-hook"))
    assert text(tmp_path) == "# Our design\n"
    assert "## Design decisions" in text(tmp_path, "docs/DESIGN-j.md")
    assert "DESIGN-j.md" in next_action(tmp_path)["prompt"]


def test_edge_a_job_of_an_older_factory_says_what_to_move(tmp_path: Path) -> None:
    write(tmp_path, "factory/jobs/j/job.json", "{}")
    refused(run(tmp_path, "next", "j"), "older", ".factory/docs/j")


def test_example_agents_get_the_names_of_the_hidden_files(intake: Path) -> None:
    prompt = next_action(intake)["prompt"]
    assert "plan.md" in prompt and "requirements.md" in prompt


# ---------------------------------------------------------------- the document

def test_example_the_accepted_plan_fills_the_document(intake: Path) -> None:
    ok(run(intake, "advance", "j", "approve-plan"))
    found = [ln[3:] for ln in text(intake).splitlines() if ln.startswith("## ")]
    assert found == [s for s in SECTIONS if s in found]
    assert {"Requirements", "Design decisions", "Tests", "Open issues", "Out of scope"} <= set(found)
    assert "- [ ] The app greets a user by name." in part(intake, "Requirements")
    assert "simple code" not in part(intake, "Requirements")  # context asks for nothing
    assert "**One process.**" in part(intake, "Design decisions")
    assert "### 1. Which language?\n\n**Answer:** English" in part(intake, "Open issues")
    tests = part(intake, "Tests")
    assert "| 3 | No name | Is refused | 2 |\n" in tests and "4 cases" in tests
    assert "Two greetings at once" in tests
    scope = part(intake, "Out of scope")
    assert "Goodbye" in scope and "- Docker: runs locally only.\n" in scope


def test_example_open_questions_are_shown_as_not_answered(intake: Path) -> None:
    write(intake, f"{JOB}/requirements.md", OPEN)
    ok(run(intake, "advance", "j", "needs-info"))
    assert "Which greeting?\n\n**Answer:** Not answered yet" in part(intake, "Open issues")


def report(root: Path) -> None:
    finished(root, "report")
    write(root, f"{JOB}/requirements.md", GOOD)
    write(root, f"{JOB}/plan.md", PLAN)
    write(root, f"{JOB}/design.md", DESIGN)
    write(root, DOC, DECISIONS)
    write(root, f"{JOB}/walkthrough.md", "\n".join(CONFIG["kinds"]["backend"]["walkthrough_headings"]))
    write(root, f"{JOB}/tests.md", "STATUS: READY\n\n## Not tested\n- A full disk.\n")
    write(root, "AGENTS.md", f"{DOC}\n")
    write(root, "CLAUDE.md", "@AGENTS.md\nUse `/code-factory fix`.\n")
    write(root, "README.md", f"# Greeter\n\n{DOC}\nuv run main.py\n\n## Configuration\n\n## API\n\nold\n\n## Test\n\nx\n")
    set_job(root, limits={"cases": 40, "seconds": 60, "load": True})


def test_example_the_finished_document_is_ticked_and_copied_to_the_readme(tmp_path: Path) -> None:
    report(tmp_path)
    ok(run(tmp_path, "advance", "j", "done"))
    assert "- [x] The app greets a user by name." in part(tmp_path, "Requirements")
    assert "Names are in English" in part(tmp_path, "Assumptions")
    assert [ln[3:] for ln in text(tmp_path).splitlines() if ln.startswith("## ")] == SECTIONS
    for name in ("Configuration", "API"):
        assert part(tmp_path, name).strip() == part(tmp_path, name, "README.md").strip() != ""
    assert "GREETING=Hi" in part(tmp_path, "Configuration", "README.md")
    readme = text(tmp_path, "README.md")
    assert "\nold\n" not in readme and readme.endswith("## Test\n\nx\n")
    assert "the clock moves back" in part(tmp_path, "Tests")
    assert "A full disk" in part(tmp_path, "Tests")  # the test writer's own finding


@pytest.mark.parametrize(("load_check", "box"), [(True, "[x]"), (False, "[ ]")])
def test_risk_a_requirement_without_a_test_is_not_ticked(tmp_path: Path, load_check: bool, box: str) -> None:
    report(tmp_path)
    set_job(tmp_path, limits={"cases": 40, "seconds": 60, "load": load_check})
    ok(run(tmp_path, "advance", "j", "done"))
    assert f"- {box} It must be fast." in part(tmp_path, "Requirements")


@pytest.mark.parametrize(("old", "new", "word"), [
    ("## API\n", "## Interface\n", "## API"),
    ("# Greeter\n", "# Greeter\n\n[Design](.factory/docs/j/design.md)\n", ".factory"),
])
def test_risk_a_readme_that_does_not_fit_is_refused(tmp_path: Path, old: str, new: str, word: str) -> None:
    report(tmp_path)
    write(tmp_path, "README.md", text(tmp_path, "README.md").replace(old, new))
    refused(run(tmp_path, "advance", "j", "done"), "README.md", word)


# ---------------------------------------------------------------- the approved list of tests

@pytest.mark.parametrize(("old", "new", "word"), [
    ("## Tests", "## Checks", "## Tests"),
    ("| 1 | Greet | Says hello by name | 1 | FR-1 |\n", "", "### Normal use"),
    ("| 2 | Long name", "| 1 | Long name", "number"),
    ("| Is refused | 2 |", "| Is refused | some |", "Cases"),
    ("| Is refused | 2 |", "| Is refused | 39 |", "41"),
    ("FR-1", "FR-7", "FR-1"),
])
def test_risk_a_plan_without_a_usable_list_of_tests_is_refused(intake: Path, old: str, new: str, word: str) -> None:
    write(intake, f"{JOB}/plan.md", PLAN.replace(old, new))
    refused(run(intake, "advance", "j", "approve-plan"), word)


@pytest.mark.parametrize(("marks", "word"), [("", "(screen)"), ("*(screen)*", "(browser)")])
def test_risk_a_full_stack_plan_without_a_row_for_the_ui_is_refused(intake: Path, marks: str, word: str) -> None:
    write(intake, f"{JOB}/requirements.md", GOOD.replace("KIND: backend", "KIND: fullstack").replace(
        "SERVICES: api:python", "SERVICES: api:python, web:react"))
    write(intake, f"{JOB}/plan.md", PLAN.replace("| 1 | Greet |", f"| 1 | Greet {marks} |") + "\napi/ and web/\n")
    refused(run(intake, "advance", "j", "approve-plan"), "## Tests", word)


def test_example_the_user_may_edit_the_list_before_approving(intake: Path) -> None:
    ok(run(intake, "advance", "j", "approve-plan"))
    write(intake, f"{JOB}/plan.md", PLAN.replace("| 2 | Long name | Is accepted | 1 | FR-1 |\n", ""))
    ok(run(intake, "approve", "j"))
    assert [t["n"] for t in load(intake)["test_plan"]] == [1, 3]
    assert "Long name" not in text(intake)


ROWS = [{"n": 1, "group": "happy", "cases": 1}, {"n": 2, "group": "negative", "cases": 1},
        {"n": 3, "group": "negative", "cases": 2}]


@pytest.fixture
def written(tmp_path: Path) -> Path:
    at_tests(tmp_path)
    set_job(tmp_path, test_plan=ROWS)
    return tmp_path


def add_test(root: Path, docstring: str, marks: str = "", args: str = "") -> None:
    write(root, "tests/test_more.py", "from collections.abc import Iterator\n\nimport pytest\n\nBAD = [1, 2]\n\n\n"
          "def many() -> Iterator[int]:\n    yield 1\n\n\n"
          f"@pytest.mark.greeting\n{marks}def test_risk_more({args}) -> None:\n    \"\"\"{docstring}\"\"\"\n"
          "    import app.main\n    assert app.main\n")


def test_example_tests_from_the_list_are_accepted(written: Path) -> None:
    add_test(written, "TC-3, FR-1: x")  # row 3 has two cases, so it may have two tests
    ok(run(written, "check-tests", "j"))


@pytest.mark.parametrize(("docstring", "marks", "args", "word"), [
    ("FR-1: x", "", "", "test_risk_more"),
    ("TC-9, FR-1: x", "", "", "TC-9"),
    ("TC-2, FR-1: x", "", "", "TC-2"),
    ("TC-3, FR-1: x", '@pytest.mark.parametrize("a", [1, 2])\n', "a: int", "TC-3"),
    ("TC-3, FR-1: x", '@pytest.mark.parametrize("a", BAD)\n', "a: int", "TC-3"),
    ("TC-3, FR-1: x", '@pytest.mark.parametrize("a", many())\n', "a: int", "test_risk_more"),
])
def test_risk_tests_beyond_the_list_are_refused(written: Path, docstring: str, marks: str, args: str,
                                                word: str) -> None:
    add_test(written, docstring, marks, args)
    refused(run(written, "check-tests", "j"), word)


def test_risk_a_row_without_a_test_is_refused(written: Path) -> None:
    set_job(written, test_plan=[*ROWS, {"n": 4, "group": "negative", "cases": 1}])
    refused(run(written, "check-tests", "j"), "TC-4")


def test_edge_a_list_without_edge_cases_needs_none(written: Path) -> None:
    write_tests(written, "example", "risk")
    set_job(written, test_plan=[ROWS[0], ROWS[2]])
    write(written, ".factory/TEST_MAP.md", text(written, ".factory/TEST_MAP.md").replace(", test_edge_x", ""))
    ok(run(written, "check-tests", "j"))


def test_edge_a_fixture_may_not_multiply_the_cases(written: Path) -> None:
    write(written, "tests/conftest.py", CONFTEST + '\n\n@pytest.fixture(params=[1, 2])\ndef n() -> int:\n    return 1\n')
    refused(run(written, "check-tests", "j"), "params")


def test_example_a_failure_mode_can_stay_without_a_test(written: Path) -> None:
    p = f"{JOB}/design.md"
    write(written, p, text(written, p) + "- **FM-2** (not tested): the clock moves back\n")
    ok(run(written, "check-tests", "j"))
    write(written, p, text(written, p).replace(" (not tested)", ""))
    refused(run(written, "check-tests", "j"), "FM-2")


def test_example_a_test_for_a_bug_found_later_needs_no_row(tmp_path: Path) -> None:
    report(tmp_path)
    job = load(tmp_path)
    set_job(tmp_path, stage="tests", test_plan=ROWS, dispute_decision="approved")
    add_test(tmp_path, "FR-1: a bug from the review")
    ok(run(tmp_path, "check-tests", "j"))
    (tmp_path / "tests/test_more.py").unlink()
    set_job(tmp_path, **job, test_plan=ROWS)
    write(tmp_path, "tests/test_app.py", text(tmp_path, "tests/test_app.py").replace("TC-3, ", ""))
    from factory import job_mod
    job = load(tmp_path)
    job_mod.set_baseline(tmp_path, job)
    from factory import common
    job["gate_source_sha"] = common.source_sha(tmp_path, job)
    write(tmp_path, ".factory/jobs/j/job.json", json.dumps(job))
    ok(run(tmp_path, "advance", "j", "done"))
    assert "`test_risk_x`" in part(tmp_path, "Tests").split("### Added for bugs found later")[1]


def test_risk_a_test_for_a_bug_stays_accepted_in_the_next_version(written: Path) -> None:
    add_test(written, "FR-1: a bug from the review")
    refused(run(written, "check-tests", "j"), "test_risk_more")
    from factory import job_mod
    job = load(written)
    job_mod.set_baseline(written, job)  # cf-arbiter approved it
    assert job["bug_tests"] == ["test_risk_more"]
    set_job(written, bug_tests=job["bug_tests"])
    ok(run(written, "check-tests", "j"))


def test_example_a_removed_row_reopens_only_the_tests_of_the_draft(asking: Path) -> None:  # noqa: F811
    drafted(asking)
    assert draft_next(asking)["action"] == "wait-approval"
    write(asking, f"{JOB}/plan.md", PLAN.replace("| 2 | Long name | Is accepted | 1 | FR-1 |\n", ""))
    answer(asking)
    ok(run(asking, "approve", "j"))
    assert not (asking / DRAFT).exists()
    assert "TC-2" in text(asking, f"{JOB}/draft-changes.md")
    ok(run(asking, "advance", "j", "tests"))
    assert [a["subagent_type"] for a in next_action(asking)["agents"]] == ["cf-test-writer"]
