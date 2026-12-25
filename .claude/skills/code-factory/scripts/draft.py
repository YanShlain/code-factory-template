"""The draft: design, tests and code written from intake's recommended answers while the user still answers.

It lives in its own workspace, .factory/draft/<job>, and the project gets nothing from it before the approval.
Here: when a draft makes sense, and what the approved requirements changed in it. job.py does the moves.
"""

from __future__ import annotations

import re
from pathlib import Path

import testlist
from common import header_value, items

SHAPE = ("KIND", "SERVICES", "STORAGE")  # a change here makes it another app
DETAILS = ("STACK", "DEPLOY", "TEST_LIMITS")


def draft_root(root: Path, job_id: str) -> Path:
    return root / ".factory" / "draft" / job_id


def refusal(req: Path) -> str:
    """Why nothing can be drafted from these requirements yet ('' when it can)."""
    said = header_value(req, "DRAFT")
    if said.lower().startswith("no"):
        return f"intake said {said}"
    text = req.read_text(encoding="utf-8") if req.exists() else ""
    m = re.search(r"^## Questions\b(.*?)(?=^## |\Z)", text, re.M | re.S)
    if m and "overrides the brief" in m.group(1).lower():
        return "an open question overrides the brief, so the user answers it first"
    missing = [k for k in SHAPE if not header_value(req, k)]
    return f"requirements.md has no {missing}" if missing else ""


def plain(text: str) -> str:
    """Without marks such as '(Q1, Q3)' and '(proposed)', bold and extra spaces: they don't change the meaning."""
    text = re.sub(r"\s*\((?:Q\d+(?:\s*,\s*Q?\d+)*|[^()]*\bproposed)\)", "", text)
    return " ".join(text.replace("**", "").split())


def reshaped(old: Path, new: Path) -> list[str]:
    return [k for k in SHAPE if plain(header_value(old, k)).lower() != plain(header_value(new, k)).lower()]


def changes(old: Path, new: Path) -> str:
    """What the approved requirements say differently, as text for the agents ('' when nothing does)."""
    def said(req: Path) -> dict[str, str]:
        tests = {f"TC-{r['n']}": f"{r['name']}: {r['checks']} ({r['cases']} cases, {r['covers']})"
                 for r in testlist.rows(req.with_name("plan.md"))}
        return {**{k: header_value(req, k) for k in DETAILS}, **items(req, "FR"), **items(req, "NFR"), **tests}
    before, after = said(old), said(new)
    return "\n".join(f"## {k}\n\nDraft:\n\n{before.get(k, '').strip() or '(not there)'}\n\nApproved:\n\n"
                     f"{after.get(k, '').strip() or '(removed)'}\n"
                     for k in dict.fromkeys([*before, *after])
                     if plain(before.get(k, "")) != plain(after.get(k, "")))


def merged_decisions(base: str, mine: str, drafted: str) -> str:
    """The design decisions with intake's entries and the ones the draft's spec writer added."""
    def entries(text: str) -> list[str]:
        return [e.rstrip() for e in re.split(r"^(?=- )", text, flags=re.M)[1:]]
    known = {e.splitlines()[0] for e in [*entries(base), *entries(mine)]}
    new = [e for e in entries(drafted) if e.splitlines()[0] not in known]
    return "\n".join([*entries(mine), *new])
