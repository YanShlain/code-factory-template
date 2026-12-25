"""Section D: every requirement and failure mode has a test, and every test has a feature tag."""

from __future__ import annotations

from pathlib import Path

import pytest
from factory import (
    MAP_HEAD,
    TEST_FILE,
    common,
    gate,
    load,
    ok,
    refused,
    run,
    set_job,
    at_tests,
    write,
    write_tests,
)

MAP = ".factory/TEST_MAP.md"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    at_tests(tmp_path)
    return tmp_path


def advance(root: Path) -> None:
    ok(run(root, "advance", "j", "build"))


def test_example_complete_map_is_accepted(ws: Path) -> None:
    advance(ws)


def test_risk_requirement_without_a_test_is_refused(ws: Path) -> None:
    p = ws / ".factory/docs/j/requirements.md"
    p.write_text(p.read_text(encoding="utf-8").replace("### Non", "- **FR-2**: says goodbye\n### Non"),
                 encoding="utf-8")
    refused(run(ws, "advance", "j", "build"), "FR-2", "TEST_MAP.md")


def test_example_a_test_docstring_also_counts(ws: Path) -> None:
    write(ws, MAP, MAP_HEAD + "| FM-1 | greeting | test_risk_x |\n")  # FR-1 is only in the docstrings
    advance(ws)


def test_risk_failure_mode_without_a_test_is_refused(ws: Path) -> None:
    write(ws, MAP, MAP_HEAD + "| FR-1 | greeting | test_example_x |\n| FM-1 | greeting | |\n")
    refused(run(ws, "advance", "j", "build"), "FM-1")


def test_risk_map_naming_a_missing_test_is_refused(ws: Path) -> None:
    write(ws, MAP, MAP_HEAD + "| FR-1 | greeting | test_gone |\n| FM-1 | greeting | test_risk_x |\n")
    refused(run(ws, "advance", "j", "build"), "test_gone")


def test_edge_missing_map_is_refused(ws: Path) -> None:
    (ws / MAP).unlink()
    refused(run(ws, "advance", "j", "build"), "TEST_MAP.md")


def test_edge_other_jobs_rows_are_ignored(ws: Path) -> None:
    p = ws / MAP
    p.write_text(p.read_text(encoding="utf-8") + "\n## older-job\n\n| FR-9 | x | test_of_the_older_job |\n",
                 encoding="utf-8")
    advance(ws)


def test_edge_removed_requirement_needs_no_test(ws: Path) -> None:
    p = ws / ".factory/docs/j/requirements.md"
    p.write_text(p.read_text(encoding="utf-8").replace("### Non", "- FR-2: goodbye (removed in v2)\n### Non"),
                 encoding="utf-8")
    advance(ws)


def test_edge_ui_test_names_may_hold_commas(ws: Path) -> None:
    set_job(ws, kind="fullstack", services=[{"name": "api", "type": "python", "path": "."},
                                            {"name": "web", "type": "react", "path": "web"}])
    write(ws, "web/src/App.test.tsx", "it('greets, then waits', () => {})\n")
    write(ws, MAP, MAP_HEAD + "| FR-1 | greeting | `greets, then waits` |\n| FM-1 | greeting | `test_risk_x` |\n")
    assert common.trace_problems(ws, load(ws)) == []


def test_risk_untagged_test_is_refused(ws: Path) -> None:
    write_tests(ws, "example", "edge", "risk", tag="")
    refused(run(ws, "advance", "j", "build"), "test_example_x", "feature")


def test_edge_parametrize_is_not_a_feature_tag(ws: Path) -> None:
    write_tests(ws, "example", "edge", "risk", tag='@pytest.mark.parametrize("a", [1])\n')
    refused(run(ws, "advance", "j", "build"), "feature")


def test_example_module_wide_tag_is_accepted(ws: Path) -> None:
    write_tests(ws, "example", "edge", "risk", tag="")
    p = ws / TEST_FILE
    p.write_text(p.read_text(encoding="utf-8").replace(
        "import pytest\n", "import pytest\n\npytestmark = pytest.mark.greeting\n"), encoding="utf-8")
    advance(ws)


def test_risk_unregistered_tag_is_refused(ws: Path) -> None:
    write_tests(ws, "example", "edge", "risk", tag="@pytest.mark.greetnig\n")
    refused(run(ws, "advance", "j", "build"), "greetnig")


def test_risk_gate_is_blocked_when_the_map_loses_a_requirement(ws: Path) -> None:
    advance(ws)
    set_job(ws, stage="gate")
    write(ws, MAP, MAP_HEAD + "| FR-1 | greeting | test_gone |\n| FM-1 | greeting | test_risk_x |\n")
    res = gate(ws)
    assert res.returncode == 2
    assert "test_gone" in res.stderr


def test_example_updating_the_map_is_not_a_source_change(ws: Path) -> None:
    before = common.source_sha(ws, load(ws))
    write(ws, MAP, "changed\n")
    write(ws, "docs/DESIGN.md", "changed\n")
    assert common.source_sha(ws, load(ws)) == before
