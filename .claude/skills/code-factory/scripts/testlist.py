"""The list of tests the user approves: '## Tests' in plan.md. Here: reading it, and holding the tests against it.

A test names its row as TC-<number>, in its docstring (Python) or its title (UI).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Collection
from pathlib import Path
from typing import Any

from common import section, table_rows

Row = dict[str, Any]
GROUPS = {"### Normal use": "happy", "### Risks and limits": "negative"}
FORMAT = "| # | Test | What it checks | Cases | Covers |"


def rows(plan: Path) -> list[Row]:
    text = section(plan.read_text(encoding="utf-8") if plan.exists() else "", "## Tests")
    return [{"n": r[0], "group": group, "name": r[1], "checks": r[2], "cases": r[3], "covers": r[4]}
            for heading, group in GROUPS.items() for r in table_rows(section(text, heading)) if len(r) >= 5]


def approved(plan: Path, frs: list[str], most: int | None) -> tuple[list[Row], str]:
    """The list with its numbers as int, and why it can't be used ('' when it can)."""
    found = rows(plan)
    if not found:
        return [], f"plan.md needs '## Tests', the list the user approves, with {list(GROUPS)} and the table {FORMAT}"
    empty = [h for h, g in GROUPS.items() if g not in [r["group"] for r in found]]
    if empty:
        return [], f"plan.md '## Tests' has no rows with all five columns under {empty}"
    names = [r["n"] for r in found]
    if not all(n.isdigit() for n in names) or len(set(names)) < len(names):
        return [], f"plan.md '## Tests': every test needs a number of its own, found {names}"
    wrong = [r["n"] for r in found if not r["cases"].isdigit() or int(r["cases"]) < 1]
    if wrong:
        return [], f"plan.md '## Tests': Cases must be a number from 1, see tests {wrong}"
    out = [{**r, "n": int(r["n"]), "cases": int(r["cases"])} for r in found]
    covered = {i for r in out for i in re.findall(r"\bFR-\d+\b", r["covers"])}
    missing = [i for i in frs if i not in covered]
    if missing:
        return [], f"plan.md '## Tests': no test covers {missing}"
    total = sum(r["cases"] for r in out)
    if most and total > most:
        return [], f"plan.md '## Tests' has {total} cases, but TEST_LIMITS allows {most}: drop the least important ones"
    return out, ""


def functions(path: Path) -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, int | None]]:
    """Each test of a file with its number of cases (None: it can't be counted without running it)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    named = {t.id: n.value for n in tree.body if isinstance(n, ast.Assign) for t in n.targets
             if isinstance(t, ast.Name)}
    named |= {n.target.id: n.value for n in tree.body
              if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value}

    def count(marks: list[ast.expr]) -> int | None:
        total = 1
        for d in marks:
            if not (isinstance(d, ast.Call) and ast.unparse(d.func).endswith("parametrize")):
                continue
            values: ast.expr | None = d.args[1] if len(d.args) > 1 else next(
                (k.value for k in d.keywords if k.arg == "argvalues"), None)
            if isinstance(values, ast.Name):
                values = named.get(values.id)
            if not isinstance(values, (ast.List, ast.Tuple)) or any(isinstance(e, ast.Starred) for e in values.elts):
                return None
            total *= len(values.elts)
        return total

    out: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, int | None]] = []
    for node in tree.body:
        body, marks = (node.body, node.decorator_list) if isinstance(node, ast.ClassDef) else ([node], [])
        for f in body:
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name.startswith("test_"):
                out.append((f, count([*f.decorator_list, *marks])))
    return out


def numbers(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"\bTC-(\d+)\b", text)]


def ui_titles(path: Path) -> list[str]:
    return [m[1] for m in re.findall(r"\b(?:it|test)\(\s*(['\"`])(.*?)\1", path.read_text(encoding="utf-8"), re.S)]


def problems(files: list[Path], plan: list[Row], only: tuple[str, ...] = (), strict: bool = True,
             need: list[Row] | None = None, extra: Collection[str] = ()) -> list[str]:
    """What doesn't fit the approved list. only: the name prefixes of one test writer, whose other files are left
    out. strict=False: tests without a row are fine (an existing repo has its own, and so has a bug found later).
    need: the rows that must have a test (default: all). extra: the tests for bugs that were accepted before."""
    out: list[str] = []
    used: dict[int, int] = {}
    known = {r["n"] for r in plan}

    def take(name: str, text: str, cases: int | None) -> None:
        mine = numbers(text)
        if not mine and name.split(": '")[-1].rstrip("'") in extra:
            return
        unknown = [f"TC-{n}" for n in mine if n not in known]
        if strict and (not mine or unknown):
            out.append(f"{name} names no test of the approved list" + (f": {unknown}" if unknown else " (TC-<number>)"))
        if strict and cases is None:
            out.append(f"{name}: write its cases as a list in the same file, so that they can be counted")
        for n in mine:
            used[n] = used.get(n, 0) + (cases or 1)

    for p in files:
        if p.suffix != ".py":
            if not only:
                for title in ui_titles(p):
                    take(f"{p.name}: '{title}'", title, 1)
                if strict and re.search(r"\b(?:it|test)\.each\b", p.read_text(encoding="utf-8")):
                    out.append(f"{p.name}: write each case as its own test, not with .each, so they can be counted")
            continue
        for f, cases in functions(p):
            if not only or f.name.startswith(only):
                take(f.name, ast.get_docstring(f) or "", cases)
        if strict and not only and re.search(r"fixture\([^)]*\bparams\s*=", p.read_text(encoding="utf-8")):
            out.append(f"{p.name}: a fixture with params multiplies the cases; use parametrize in the test")
    out += [f"TC-{r['n']} has no test" for r in (plan if need is None else need) if r["n"] not in used]
    if strict:
        out += [f"TC-{r['n']} has {used[r['n']]} cases, approved: {r['cases']}" for r in plan
                if used.get(r["n"], 0) > r["cases"]]
    return out


def later(files: list[Path]) -> list[str]:
    """The tests without a row: they were added for bugs found after the approval."""
    return [f.name for p in files if p.suffix == ".py" for f, _ in functions(p)
            if not numbers(ast.get_docstring(f) or "")] + [
        t for p in files if p.suffix != ".py" for t in ui_titles(p) if not numbers(t)]
