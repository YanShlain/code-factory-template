"""docs/DESIGN.md, the one design document people read. The agents keep only its design decisions; the other sections
are written from the working files in .factory/docs/<job>/, so they can't drift apart. The README gets a copy of two."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import testlist
from common import design_path, docs_dir, header_value, is_existing, items, map_rows, section, services, table_rows

DECISIONS = "Design decisions"
ORDER = ["Requirements", "Assumptions", DECISIONS, "Configuration", "API", "Tests", "Open issues", "Out of scope"]
COPIED = ("Configuration", "API")


def split(text: str) -> tuple[str, dict[str, str]]:
    """The text before the first '## ' heading, and each section by its name. Code blocks have no headings."""
    head: list[str] = []
    parts: dict[str, list[str]] = {}
    lines, fenced = head, False
    for ln in text.splitlines():
        fenced ^= ln.lstrip().startswith("```")
        if ln.startswith("## ") and not fenced:
            lines = parts.setdefault(ln[3:].strip(), [])
        else:
            lines.append(ln)
    return "\n".join(head).strip(), {k: "\n".join(v).strip() for k, v in parts.items()}


def join(head: str, parts: dict[str, str]) -> str:
    return "\n\n".join([head, *[f"## {k}\n\n{v}".rstrip() for k, v in parts.items()]]).strip() + "\n"


def start(title: str, job_id: str) -> str:
    return (f"<!-- Written by the code factory from .factory/docs/{job_id}/. Edit only '{DECISIONS}' here: the other "
            f"sections are written again. -->\n# Design: {title}\n\n## {DECISIONS}\n")


def decisions(path: Path) -> str:
    return split(path.read_text(encoding="utf-8"))[1].get(DECISIONS, "") if path.exists() else ""


def set_decisions(path: Path, text: str) -> None:
    head, parts = split(path.read_text(encoding="utf-8"))
    path.write_text(join(head, {**parts, DECISIONS: text}), encoding="utf-8")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def bullets(text: str) -> str:
    """A list without the lines that say there is nothing."""
    return "\n".join(ln for ln in text.strip().splitlines() if not re.fullmatch(r"\W*(none|nothing)\W*", ln, re.I))


def _requirements(root: Path, job: dict[str, Any], old: str, measured: set[str] | None) -> str:
    """The brief's own sentences. measured: the NFRs the load check covers; None while the job isn't finished."""
    out: list[str] = []
    mapped = {k for k, v in map_rows(root, job["id"]).items() if v}
    for row in table_rows(section(read(docs_dir(root, job["id"]) / "requirements.md"), "## Brief trace")):
        ids = re.findall(r"\bN?FR-\d+\b", row[-1])
        if not ids:
            continue  # context
        untested = [i for i in ids if i.startswith("N") and i not in mapped | (measured or set())]
        done = f"- [x] {row[0]}" in old.splitlines() if measured is None else not untested
        out.append(f"- [{'x' if done else ' '}] {row[0]}"
                   + (f" *(no test: {', '.join(untested)})*" if measured is not None and untested else ""))
    return "\n".join(out)


def _tests(root: Path, job: dict[str, Any]) -> str:
    dd = docs_dir(root, job["id"])
    rows = testlist.rows(dd / "plan.md")
    if not rows:
        return ""
    most = job.get("limits", {}).get("cases")
    single = not is_existing(job) and [s["type"] for s in services(job)] == ["python"]
    out = [f"*{len(rows)} tests, {sum(int(r['cases']) for r in rows if str(r['cases']).isdigit())} cases"
           + (f" (limit: {most})" if most else "") + "." + (" Run them all with `uv run pytest`.*" if single else "*")]
    for heading, group in testlist.GROUPS.items():
        out += ["", heading, "", "| # | Test | What it checks | Cases |", "|---|---|---|---|",
                *[f"| {r['n']} | {r['name']} | {r['checks']} | {r['cases']} |" for r in rows if r["group"] == group]]
    skipped = [bullets(section(section(read(dd / "plan.md"), "## Tests"), "### Not tested")),
               *[f"- {m[1].strip()}" for v in items(dd / "design.md", "FM").values()
                 if (m := re.search(r"\(not tested\)[*:\s]*(.+)", v.splitlines()[0]))],
               *[bullets(t) for t in re.findall(r"^## Not tested[ \t]*\n(.*?)(?=^##? |\Z)", read(dd / "tests.md"),
                                                re.M | re.S)]]  # what the test writers found; two halves, two lists
    if any(skipped):
        out += ["", "### Not tested", "", *[s for s in skipped if s]]
    if job.get("bug_tests"):
        out += ["", "### Added for bugs found later", "", *[f"- `{name}`" for name in job["bug_tests"]]]
    return "\n".join(out)


def _issues(req: Path) -> str:
    text = read(req)
    asked: list[tuple[str, str]] = []
    for r in table_rows(section(text, "## Clarifications")):
        own = r[-1].strip().lower() == "user"
        if len(r) > 3 and (own or not r[0].upper().startswith("N")):  # N-rows: accepted targets, see Assumptions
            asked.append((r[1], f"{r[2]} *({'your choice' if own else 'default, accepted'})*"))
    for q in re.findall(r"^\d+\. *(.+)$", section(section(text, "## Questions"), "### Functional"), re.M):
        asked.append((re.sub(r"^\**(High|Medium|Low)\**[:.]? *", "", q), "Not answered yet"))
    return "\n\n".join(f"### {i}. {q}\n\n**Answer:** {a}" for i, (q, a) in enumerate(asked, 1))


def render(root: Path, job: dict[str, Any], measured: set[str] | None = None) -> None:
    """Write every section but the design decisions again."""
    dd, path = docs_dir(root, job["id"]), design_path(root, job)
    head, old = split(read(path) or start(job.get("title") or job["id"], job["id"]))
    req, plan, design = dd / "requirements.md", read(dd / "plan.md"), split(read(dd / "design.md"))[1]
    skipped = re.sub(r"[ ,;(]*\bapproved by the interviewer\W*$", "", section(plan, "## Skipped"), flags=re.M)
    new = {"Requirements": _requirements(root, job, old.get("Requirements", ""), measured),
           "Assumptions": "\n".join(filter(None, [bullets(section(read(req), "## Assumptions")),
                                                  bullets(design.get("Assumptions", ""))])),
           DECISIONS: old.get(DECISIONS, ""),
           "Configuration": design.get("Configuration", ""),
           "API": design.get("API Contract", ""),
           "Tests": _tests(root, job),
           "Open issues": _issues(req),
           "Out of scope": "\n".join(filter(None, [bullets(section(plan, "## Out of scope")), bullets(skipped)]))}
    if header_value(req, "TITLE"):
        head = re.sub(r"^# Design: .*$", lambda _: f"# Design: {header_value(req, 'TITLE')}", head, flags=re.M)
    parts = {k: new[k] for k in ORDER if new[k] or k == DECISIONS}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(join(head, parts | {k: v for k, v in old.items() if k not in ORDER}), encoding="utf-8")


def copy_to_readme(root: Path, job: dict[str, Any]) -> str:
    """Put the README's copied sections in line with the design document. Returns what is wrong with the README."""
    path = root / "README.md"
    head, parts = split(read(path))
    source = split(read(design_path(root, job)))[1]
    wanted = [k for k in COPIED if source.get(k)]
    missing = [f"## {k}" for k in wanted if k not in parts]
    if missing:
        return f"README.md needs the headings {missing}: their text is copied from the design document"
    path.write_text(join(head, {**parts, **{k: source[k] for k in wanted}}), encoding="utf-8")
    return ""
