"""Section E: intake may only accept a brief when everything in it is clear, and every decision is logged."""

from __future__ import annotations

from pathlib import Path

import pytest
from factory import DECISIONS, PLAN, SCRIPTS, load, new_job, next_action, ok, refused, run, write

GOOD = """DECISION: ACCEPT
TITLE: Greeter
KIND: backend
DIFFICULTY: easy
DOMAIN: crud-api
STACK: Python
SERVICES: api:python
STORAGE: none
DEPLOY: local
TEST_LIMITS: 40 cases, 60 seconds, load check yes

## Brief trace
| Brief sentence | Covered by |
|---|---|
| The app greets a user by name. | FR-1 |
| It must be fast. | NFR-1 |
| We like simple code. | context |

## Clarifications
| # | Question | Answer | Source |
|---|---|---|---|
| 1 | Which language? | English | user |
| 2 | Where does it run? | locally | default (user accepted) |

## Requirements
### Functional
- **FR-1**: greets a user by name
  - Works when: name "Ann" -> "Hello Ann"
  - Fails safely when: the name is missing -> 422
  - Edge cases: empty name, 200-character name
### Non-functional
- NFR-1: p95 under 200 ms

## Assumptions
- none
"""


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    new_job(tmp_path, "intake", kind=None, services=[])
    write(tmp_path, ".factory/docs/j/plan.md", PLAN)
    write(tmp_path, ".factory/docs/j/requirements.md", GOOD)
    write(tmp_path, "docs/DESIGN.md", DECISIONS)
    return tmp_path


def change(ws: Path, old: str, new: str) -> None:
    assert old in GOOD
    write(ws, ".factory/docs/j/requirements.md", GOOD.replace(old, new))


def accept(ws: Path) -> None:
    ok(run(ws, "advance", "j", "approve-plan"))


def test_example_clear_requirements_are_accepted(ws: Path) -> None:
    accept(ws)
    assert load(ws)["domain"] == ["crud-api"]


@pytest.mark.parametrize("label", ["Works when", "Fails safely when", "Edge cases"])
def test_risk_requirement_without_success_criteria_is_refused(ws: Path, label: str) -> None:
    change(ws, f"  - {label}:", "  - Note:")
    refused(run(ws, "advance", "j", "approve-plan"), "FR-1", label)


def test_edge_empty_success_criterion_is_refused(ws: Path) -> None:
    change(ws, "  - Edge cases: empty name, 200-character name", "  - Edge cases:")
    refused(run(ws, "advance", "j", "approve-plan"), "Edge cases")


def test_edge_criteria_may_be_nested_lists(ws: Path) -> None:
    change(ws, "  - Edge cases: empty name, 200-character name", "  - **Edge cases**:\n    - empty name")
    accept(ws)


def test_edge_removed_requirement_needs_no_criteria(ws: Path) -> None:
    change(ws, "### Non-functional", "- FR-2: says goodbye (removed in v2)\n### Non-functional")
    accept(ws)


@pytest.mark.parametrize(("old", "new", "word"), [
    ("| The app greets a user by name. | FR-1 |", "| The app greets a user by name. | |", "greets a user"),
    ("| The app greets a user by name. | FR-1 |", "| The app greets a user by name. | FR-7 |", "FR-7"),
    ("## Brief trace", "## Something", "## Brief trace"),
    ("## Assumptions", "## Questions\n1. **High** Which names?\n\n## Assumptions", "open questions"),
    ("| English | user |", "| English | default (not asked) |", "not asked"),
    ("DOMAIN: crud-api", "DOMAIN: banking", "DOMAIN"),
    ("DOMAIN: crud-api\n", "", "DOMAIN"),
])
def test_risk_unclear_requirements_are_refused(ws: Path, old: str, new: str, word: str) -> None:
    change(ws, old, new)
    refused(run(ws, "advance", "j", "approve-plan"), word)


def test_edge_several_domains(ws: Path) -> None:
    change(ws, "DOMAIN: crud-api", "DOMAIN: proxy, worker")
    accept(ws)
    assert load(ws)["domain"] == ["proxy", "worker"]


@pytest.mark.parametrize("text", [None, "# Something else\n", "## Design decisions\n\n- **English only.** Simple.\n"])
def test_risk_answers_without_a_logged_decision_are_refused(ws: Path, text: str | None) -> None:
    if text is None:
        (ws / "docs/DESIGN.md").unlink()
    else:
        write(ws, "docs/DESIGN.md", text)
    refused(run(ws, "advance", "j", "approve-plan"), "DESIGN.md")


def test_example_questions_need_an_importance(ws: Path) -> None:
    q = GOOD.replace("DECISION: ACCEPT", "DECISION: NEEDS-INFO")
    write(ws, ".factory/docs/j/requirements.md", q + "\n## Questions\n### Functional\n1. Which names are valid?\n")
    refused(run(ws, "advance", "j", "needs-info"), "High")
    write(ws, ".factory/docs/j/requirements.md", q + "\n## Questions\n### Functional\n1. **High** Which names are valid?\n")
    ok(run(ws, "advance", "j", "needs-info"))


def test_example_intake_gets_the_checklists(ws: Path) -> None:
    assert str(SCRIPTS.parent / "checklists") in next_action(ws)["prompt"]


@pytest.mark.parametrize(("line", "accepted"), [
    ("- Login: small app. approved by the interviewer", True),
    ("- Nothing", True),
    ("- Login: small app. proposed: ask the interviewer", False),
    ("- Login: small app. `Proposed`: ask the interviewer", False),
])
def test_risk_a_skip_nobody_approved_is_refused(ws: Path, line: str, accepted: bool) -> None:
    write(ws, ".factory/docs/j/plan.md", PLAN.replace("- Docker: runs locally only. approved by the interviewer", line))
    if accepted:
        accept(ws)
    else:
        refused(run(ws, "advance", "j", "approve-plan"), "Login")
