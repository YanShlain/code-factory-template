"""The task queue: what a gate, review, final or package report found, as check boxes in .factory/docs/<job>/TASKS.md.

job.py keeps the list in job.json and writes the file. Tasks that share no file are fixed at the same time.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from common import CONFIG, ENTRY_LINES, docs_dir, first_line, owner, services

Task = dict[str, Any]
REPORTS = {"gate": "checks.md", "review": "review.md", "final": "final.md", "package": "package.md"}


def meet(a: list[str], b: list[str]) -> bool:
    """Two tasks may touch the same file. A task without files may touch any."""
    if not a or not b:
        return True
    paths = [(x.rstrip("/"), y.rstrip("/")) for x in a for y in b]
    return any(x == y or x.startswith(y + "/") or y.startswith(x + "/") for x, y in paths)


def independent(tasks: list[Task], most: int) -> list[list[Task]]:
    """Groups that share no file, at most `most`: the smallest groups are joined."""
    groups: list[list[Task]] = []
    for t in tasks:
        near = [g for g in groups if any(meet(t["files"], other["files"]) for other in g)]
        joined = [x for g in near for x in g] + [t]
        groups = [g for g in groups if g not in near] + [joined]
    while len(groups) > most:
        groups.sort(key=len, reverse=True)
        last = groups.pop()
        groups[-1] = groups[-1] + last
    order = [t["id"] for t in tasks]
    return sorted((sorted(g, key=lambda t: order.index(t["id"])) for g in groups),
                  key=lambda g: order.index(g[0]["id"]))


def tasks_section(report: Path) -> str:
    text = report.read_text(encoding="utf-8") if report.exists() else ""
    m = re.search(r"^## Tasks[ \t]*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def listed(report: Path) -> list[Task]:
    """The reviewer's '- [ ] area | files | what' lines."""
    rows = [[c.strip() for c in ln.split("|", 2)] for ln in re.findall(r"^- \[ \] (.+)$", tasks_section(report), re.M)]
    return [{"area": r[0], "files": [f for f in (x.strip(" `") for x in r[1].split(",")) if f], "what": r[2]}
            for r in rows if len(r) == 3]


def disputes(report: Path) -> dict[str, str]:
    """The tests that a report's DISPUTE lines name, each with its line."""
    text = report.read_text(encoding="utf-8") if report.exists() else ""
    return {m[1]: m[0] for m in re.finditer(r"^DISPUTE: *`?([^\s`]+).*$", text, re.M)}


def fix_tests(report: Path) -> tuple[list[str], str]:
    """The tests that the reviewer's code tasks name ('... | test: <name>'), and what is wrong with a task."""
    out: list[str] = []
    for t in listed(report):
        if for_docs(t):
            continue
        m = re.search(r"\| *test: *(.+)$", t["what"])
        if m is None or re.fullmatch(r"none\W*", m[1]):
            return [], (f"a task in {report.name} must end with '| test: <name of the test that notices it>' or "
                        f"'| test: none, <why>': {t['what']}")
        if not re.match(r"none\b", m[1]):
            out += re.findall(r"\btest_\w+", m[1]) or [m[1].strip(" `")]
    return out, ""


def only_tests(report: Path) -> bool:
    """The review says outright that no code has to change: '- none' under ## Tasks, or only document tasks."""
    todo = listed(report)
    return all(for_docs(t) for t in todo) if todo else bool(re.match(r"\s*- none\b", tasks_section(report)))


def found(report: Path, fix_in: list[str]) -> list[Task]:
    """The tasks in a report: the ones the reviewer listed, else one per service."""
    out = listed(report)
    if out:
        return out
    if only_tests(report):
        return [{"area": "tests", "files": [], "what": line} for line in disputes(report).values()]
    text = report.read_text(encoding="utf-8") if report.exists() else ""
    failed = re.findall(r"^- \[ \] (.+)$", text, re.M)
    for name in fix_in or ["app"]:
        mine = [f.removeprefix(f"{name}: ") for f in failed if f.startswith(f"{name}: ") or not fix_in]
        out.append({"area": name, "files": [], "what": "; ".join(mine) or f"see {report.parent.name}/{report.name}"})
    return out


def add(root: Path, job: dict[str, Any], report: Path, fix_in: list[str]) -> None:
    """Put a report's findings in the queue."""
    queue: list[Task] = job.setdefault("tasks", [])
    for t in found(report, fix_in):
        queue.append({"id": f"T{len(queue) + 1}", **t, "done": False,
                      "source": f"round {report.parent.name}, {report.stem}"})
    write(root, job)


def for_docs(t: Task) -> bool:
    """A correction of a document: builders may not edit those, so the explainer does it at the report."""
    docs = (f"{CONFIG['docs_dir']}/", "docs/", str(CONFIG["test_map"]), *CONFIG["root_doc_files"])
    return bool(t["files"]) and all(f.startswith(docs) for f in t["files"])


def tick(root: Path, job: dict[str, Any], docs: bool = False) -> None:
    """The gate passed: the open tasks are done. The ones for documents are done after the report."""
    if job.get("tasks"):
        for t in job["tasks"]:
            t["done"] = t["done"] or docs or not for_docs(t)
        write(root, job)


def write(root: Path, job: dict[str, Any]) -> None:
    lines = [f"# Tasks: {job.get('title') or job['id']}", "",
             "Written by the factory. A task is ticked when the gate passes after its fix."]
    for area in dict.fromkeys(t["area"] for t in job["tasks"]):
        lines += ["", f"## {area}", ""]
        for t in [t for t in job["tasks"] if t["area"] == area]:
            files = ", ".join(f"`{f}`" for f in t["files"])
            lines.append(f"- [{'x' if t['done'] else ' '}] **{t['id']}** {t['what']}"
                         + (f" ({files})" if files else "") + f" - {t['source']}")
    (docs_dir(root, job["id"]) / "TASKS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def of_service(root: Path, job: dict[str, Any], name: str) -> list[Task]:
    """A service's open tasks, each with only the files of that service."""
    names = [s["name"] for s in services(job)]
    out: list[Task] = []
    for t in job.get("tasks", []):
        if t["done"] or for_docs(t):
            continue
        owners = {f: owner(root, job, root / f) for f in t["files"]}
        if any(owners.values()):
            mine = [f for f, o in owners.items() if o == name]
            if mine:
                out.append({**t, "files": mine})
        elif t["area"] == name or t["area"] not in names:
            out.append(t)
    return out


def plan(root: Path, job: dict[str, Any], most: int) -> None:
    """job['groups']: service -> lists of task ids, for the services where several builders can work at once."""
    job["groups"] = {}
    for s in services(job):
        groups = independent(of_service(root, job, s["name"]), most)
        if len(groups) > 1:
            job["groups"][s["name"]] = [[t["id"] for t in g] for g in groups]


def note(report: Path) -> tuple[str, str]:
    """A parallel builder's '## Adjustment: <what>' section, as (entry, problem). It goes to HISTORY.md
    when all are done, so that two builders never write that file at the same time."""
    text = report.read_text(encoding="utf-8")
    m = re.search(r"^## Adjustment: *(\S.*?)[ \t]*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    if m is None:
        same = first_line(report) == "STATUS: READY" and re.search(r"^NO CHANGE:", text, re.M)
        return "", "" if same else f"{report.name} needs a '## Adjustment: <what changed>' section"
    lacks = [k for k in ENTRY_LINES if not re.search(rf"^- {k}: *\S", m.group(2), re.M)]
    return f"{m.group(1)}\n\n{m.group(2).strip()}\n", f"{report.name}, '## Adjustment' lacks {lacks}" if lacks else ""
