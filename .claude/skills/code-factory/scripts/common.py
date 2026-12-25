"""Shared helpers for job.py (state machine) and checks.py (gate).

Folders per job:
  <root>/.factory/jobs/<job>/  machine state: job.json, logs, caches   (state_dir)
  <root>/.factory/docs/<job>/  the working documents of the agents     (docs_dir)
  <root>/docs/DESIGN.md        the one document people read            (design_path)
  <root>                       the code, always at the workspace root  (code_root)
    layout "new":      a single service is the root itself; several services get one folder
                       each, named after the service (plus docker-compose.yml and e2e/ at the root)
    layout "existing": each service keeps the folder it already has (SERVICES entries carry it
                       as name:type@path), and the gate runs the repo's own commands from
                       .factory/docs/<job>/checks.json
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Collection
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
CONFIG: dict[str, Any] = json.loads((SCRIPTS / "config.json").read_text(encoding="utf-8"))
IGNORE_DIRS: set[str] = set(CONFIG["ignore_dirs"])
IGNORE_SUFFIXES: tuple[str, ...] = tuple(CONFIG["ignore_file_suffixes"])  # runtime data, not source
CHECKS_FILE = "checks.json"  # existing layout only: the repo's own gate commands


def state_dir(root: Path, job_id: str) -> Path:
    return root / str(CONFIG["state_dir"]) / job_id


def docs_dir(root: Path, job_id: str) -> Path:
    return root / str(CONFIG["docs_dir"]) / job_id


def design_path(root: Path, job: dict[str, Any]) -> Path:
    """The job's design document in git. job.py create picks another name when the repo already has a DESIGN.md."""
    return root / str(job.get("design_doc", "docs/DESIGN.md"))


def is_existing(job: dict[str, Any]) -> bool:
    return job.get("layout") == "existing"


def code_root(root: Path, job: dict[str, Any]) -> Path:
    """Where the job's code lives: always the workspace root (the repo is the project)."""
    return root


def svc_dir(root: Path, job: dict[str, Any], svc: dict[str, str]) -> Path:
    return (code_root(root, job) / svc.get("path", svc["name"])).resolve()


def round_dir(root: Path, job: dict[str, Any], n: int | None = None) -> Path:
    return docs_dir(root, job["id"]) / "rounds" / str(n if n is not None else job["round"])


def kind_cfg(job: dict[str, Any]) -> dict[str, Any]:
    cfg: dict[str, Any] = CONFIG["kinds"][job.get("kind") or "backend"]
    return cfg


def services(job: dict[str, Any]) -> list[dict[str, str]]:
    """[{name, type[, path]}] from intake's SERVICES line; empty until intake is accepted."""
    svcs: list[dict[str, str]] = job.get("services") or []
    return svcs


def owner(root: Path, job: dict[str, Any], path: Path) -> str | None:
    """The service whose folder holds path; the deepest folder wins (a service at '.' owns the rest)."""
    p = path.resolve()
    best: tuple[int, str] | None = None
    for s in services(job):
        d = svc_dir(root, job, s)
        if p == d or d in p.parents:
            depth = len(d.parts)
            if best is None or depth > best[0]:
                best = (depth, s["name"])
    return best[1] if best else None


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def first_line(path: Path) -> str:
    if not path.exists():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            return line.strip()
    return ""


def header_value(path: Path, key: str) -> str:
    if not path.exists():
        return ""
    m = re.search(rf"^{re.escape(key)}:\s*(.+)$", path.read_text(encoding="utf-8"), re.M)
    return m.group(1).strip() if m else ""


def walk_files(base: Path) -> list[Path]:
    """All files under base, skipping dependency/build/cache folders and temporary tests."""
    return [p for p in _walk(base) if not is_tmp_test(p)]


def tmp_tests(base: Path) -> list[Path]:
    """The agents' temporary tests: git-ignored, not in the baseline, deleted when the job is done."""
    return [p for p in _walk(base) if is_tmp_test(p)]


def is_tmp_test(path: Path) -> bool:
    return path.name.startswith(CONFIG["tmp_test_prefix"]) and path.suffix == ".py"


def _walk(base: Path) -> list[Path]:
    out: list[Path] = []
    if not base.exists():
        return out
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base).parts
        if any(part in IGNORE_DIRS for part in rel[:-1]) or not p.is_file() or p.name.endswith(IGNORE_SUFFIXES):
            continue
        out.append(p)
    return out


def code_files(root: Path, job: dict[str, Any]) -> list[Path]:
    """The job's source files. The design document and the root README.md / AGENTS.md / CLAUDE.md
    are not source: they change after the gate."""
    files = walk_files(code_root(root, job))
    root_docs = {(root / n).resolve() for n in CONFIG["root_doc_files"]} | {design_path(root, job).resolve()}
    return [p for p in files if p.resolve() not in root_docs]


def is_test_file(path: Path, svc_type: str) -> bool:
    """An acceptance test in the baseline (path relative to its service folder)."""
    if svc_type == "python":
        return path.suffix == ".py" and "tests" in path.parts and not is_tmp_test(path)
    return bool(re.search(r"\.test\.tsx?$", path.name))


def e2e_files(root: Path, job: dict[str, Any]) -> list[Path]:
    """Browser tests of the whole running app (new fullstack jobs; an existing repo runs its own)."""
    if is_existing(job) or job.get("kind") != "fullstack":
        return []
    return [p for p in walk_files(code_root(root, job) / "e2e") if p.suffix == ".py"]


def test_files(root: Path, job: dict[str, Any]) -> list[Path]:
    files: dict[Path, None] = dict.fromkeys(e2e_files(root, job))
    for s in services(job):
        base = svc_dir(root, job, s)
        for p in walk_files(base):
            if is_test_file(p.relative_to(base), s["type"]) and owner(root, job, p) == s["name"]:
                files[p] = None
    return list(files)


def manifest(root: Path, files: list[Path]) -> dict[str, str]:
    base = root.resolve()
    return {p.resolve().relative_to(base).as_posix(): sha256(p) for p in files}


def manifest_sha(m: dict[str, str]) -> str:
    blob = "\n".join(f"{k} {v}" for k, v in sorted(m.items()))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def tests_sha(root: Path, job: dict[str, Any]) -> str:
    m = manifest(root, [p for p in test_files(root, job) if p.exists()])
    if is_existing(job):  # the gate commands are part of the tests baseline
        m[CHECKS_FILE] = sha256(docs_dir(root, job["id"]) / CHECKS_FILE)
    return manifest_sha(m)


def tests_manifest(root: Path, job: dict[str, Any]) -> dict[str, str]:
    """Each test file (and an existing repo's checks.json) by its path from the root, with its hash."""
    files = [p for p in test_files(root, job) if p.exists()]
    checks = docs_dir(root, job["id"]) / CHECKS_FILE
    if is_existing(job) and checks.exists():
        files.append(checks)
    return manifest(root, files)


def changed_tests(root: Path, job: dict[str, Any]) -> list[str]:
    """Test files added, changed or removed since the baseline (paths from the root)."""
    if not job.get("tests_sha") or tests_sha(root, job) == job["tests_sha"]:
        return []
    before: dict[str, str] = job.get("tests_manifest", {})
    now = tests_manifest(root, job)
    return sorted(k for k in set(now) | set(before) if now.get(k) != before.get(k))


def section(text: str, heading: str) -> str:
    """The text under a '## ' or '### ' heading, up to the next heading of the same level or higher."""
    level = len(heading) - len(heading.lstrip("#"))
    m = re.search(rf"^{re.escape(heading)}\b[^\n]*\n(.*?)(?=^#{{1,{level}}} |\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def table_rows(text: str) -> list[list[str]]:
    """The data rows of the markdown tables in text (no header, no separator)."""
    rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in text.splitlines()
            if ln.strip().startswith("|")]
    rules = [i for i, r in enumerate(rows) if all(re.fullmatch(r":?-+:?", c) for c in r)]
    return [r for i, r in enumerate(rows) if i not in rules and i + 1 not in rules]


# ---------------------------------------------------------------- traceability

ID_LINE = re.compile(r"^(?:\s*(?:[-*|#]+|\d+\.)\s*)?\**((N?FR|FM)-\d+)\b")


def items(path: Path, kind: str) -> dict[str, str]:
    """The text of each FR-n, NFR-n or FM-n a document defines, without the ones marked '(removed ...)'."""
    out: dict[str, str] = {}
    cur = ""
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        m = ID_LINE.match(line)
        if m:
            cur = m.group(1)
        elif line.startswith("#"):
            cur = ""
        if cur:
            out[cur] = out.get(cur, "") + line + "\n"
    return {k: v for k, v in out.items() if k.startswith(kind + "-") and "(removed" not in v.splitlines()[0]}


def python_tests(path: Path) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")]


def map_rows(root: Path, job_id: str) -> dict[str, list[str]]:
    """.factory/TEST_MAP.md, section '## <job>': requirement or failure mode -> the tests it names."""
    path = root / str(CONFIG["test_map"])
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    m = re.search(rf"^## {re.escape(job_id)}[ \t]*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    rows: dict[str, list[str]] = {}
    for line in m.group(1).splitlines() if m else []:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and re.fullmatch(r"(N?FR|FM)-\d+", cells[0]):
            names = re.findall(r"`([^`]+)`", cells[2]) or [n.strip() for n in cells[2].split(",")]
            rows.setdefault(cells[0], []).extend(n for n in names if n)
    return rows


def trace_problems(root: Path, job: dict[str, Any]) -> list[str]:
    """Requirements and failure modes with no test, and tests the map names that don't exist."""
    dd = docs_dir(root, job["id"])
    names: set[str] = set()
    docs, ui = "", ""
    for p in test_files(root, job):
        if p.suffix == ".py":
            for t in python_tests(p):
                names.add(t.name)
                docs += (ast.get_docstring(t) or "") + "\n"
        else:
            ui += p.read_text(encoding="utf-8")
    rows = map_rows(root, job["id"])
    if not rows:
        return [f"{CONFIG['test_map']} has no '## {job['id']}' table (Requirement | Feature | Tests)"]
    covered = {k for k, v in rows.items() if v} | set(re.findall(r"\b(?:FR|FM)-\d+\b", docs))
    ids = [*items(dd / "requirements.md", "FR"), *[k for k, v in items(dd / "design.md", "FM").items()
                                                       if "(not tested" not in v.splitlines()[0]]]
    out = [f"{i} has no test in {CONFIG['test_map']}" for i in ids if i not in covered]
    for key, tests in rows.items():
        for name in tests:
            if re.sub(r"\[.*\]$", "", name.split("::")[-1]) not in names and name not in ui:
                out.append(f"{CONFIG['test_map']} names '{name}' for {key}, but no such test exists")
    return out


# ---------------------------------------------------------------- early build
# A new project's code is built while its tests are written, in <state>/workspace. job.py copies the
# result to the workspace root once the tests are locked, so the tests are first seen failing without it.

def workspace(root: Path, job: dict[str, Any]) -> Path:
    return state_dir(root, job["id"]) / "workspace"


def building(job: dict[str, Any]) -> bool:
    """Builders are at work: in the build stage, or early, while the tests are written."""
    return job.get("stage") == "build" or (job.get("stage") == "tests" and bool(job.get("early_build")))


# ---------------------------------------------------------------- final check

def start_command(root: Path, job: dict[str, Any], svc: dict[str, str]) -> str:
    """The command that starts a service, from design.md's line 'START <service>: <command>'."""
    return header_value(docs_dir(root, job["id"]) / "design.md", f"START {svc['name']}")


def load_target(root: Path, job: dict[str, Any]) -> dict[str, Any] | None:
    """design.md's 'LOAD: {...}' line: the request and the rate of the load check, and in 'setup' the requests that
    first create the data it needs. None: there is no usable one."""
    try:
        data = json.loads(header_value(docs_dir(root, job["id"]) / "design.md", "LOAD") or "null")
    except json.JSONDecodeError:
        return None

    def request(r: Any) -> bool:
        return (isinstance(r, dict) and isinstance(r.get("method"), str)
                and str(r.get("path", "")).startswith("/"))

    good = (request(data) and isinstance(data.get("setup", []), list) and all(map(request, data.get("setup", [])))
            and isinstance(data.get("per_second"), int) and data["per_second"] > 0
            and data.get("service", services(job)[0]["name"]) in [s["name"] for s in services(job)])
    return data if good else None


def test_ids(root: Path, job: dict[str, Any], svc: dict[str, str], name: str) -> list[str]:
    """The pytest ids, from the service folder, of the acceptance tests with this name."""
    out: list[str] = []
    for p in test_files(root, job):
        if p.suffix != ".py" or owner(root, job, p) != svc["name"] or p in e2e_files(root, job):
            continue
        rel = p.resolve().relative_to(svc_dir(root, job, svc)).as_posix()
        for n in ast.parse(p.read_text(encoding="utf-8")).body:
            inner = [f"{n.name}::{m.name}" for m in n.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))] \
                if isinstance(n, ast.ClassDef) else \
                [n.name] if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) else []
            out += [f"{rel}::{i}" for i in inner if i.split("::")[-1] == name]
    return out


def code_sha(root: Path, job: dict[str, Any]) -> str:
    """Hash of the app without its tests."""
    tests = {p.resolve() for p in test_files(root, job)}
    return manifest_sha(manifest(root, [p for p in code_files(root, job) if p.resolve() not in tests]))


def read_breaks(root: Path, job: dict[str, Any], new_tests: Collection[str] = ()) -> tuple[list[dict[str, str]], str]:
    """The reviewer's rounds/N/breaks.json: protections to remove from a copy of the app, each with the test
    that must notice. Returns the list and why it can't be used ('' when it can). new_tests may not exist yet."""
    n = job["round"]
    while job.get("test_only") and n > 1 and not (round_dir(root, job, n) / "breaks.json").exists():
        n -= 1  # a round for tests only has no review: the last one's list still fits the code
    path = round_dir(root, job, n) / "breaks.json"
    if not path.exists():
        return [], f"{path} is missing: the reviewer lists protections to break on purpose"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return [], f"breaks.json is not valid JSON: {e}"
    keys = ("file", "old", "new", "test")
    if not (isinstance(data, list) and 0 < len(data) <= CONFIG["max_breaks"]
            and all(isinstance(b, dict) and all(isinstance(b.get(k), str) for k in keys) for b in data)):
        return [], f"breaks.json needs a list of 1 to {CONFIG['max_breaks']} objects with the texts {list(keys)}"
    source = {p.resolve(): p for p in code_files(root, job)}
    tests = set(test_files(root, job))
    by_name = {s["name"]: s for s in services(job) if s["type"] == "python"}
    for b in data:
        p = source.get((root / b["file"]).resolve())
        svc = by_name.get(owner(root, job, p) or "") if p else None
        if p is None or svc is None or p in tests or p.suffix != ".py":
            return [], f"breaks.json: '{b['file']}' is not a source file of a Python service"
        text = p.read_text(encoding="utf-8")
        if text.count(b["old"]) != 1 or b["old"] == b["new"]:
            return [], f"breaks.json: 'old' must be in {b['file']} exactly once and differ from 'new': {b['old']!r}"
        try:
            ast.parse(text.replace(b["old"], b["new"]))
        except SyntaxError as e:
            return [], f"breaks.json: {b['file']} no longer parses with {b['new']!r}: {e}"
        if b["test"] not in new_tests and not test_ids(root, job, svc, b["test"]):
            return [], f"breaks.json: '{svc['name']}' has no test named '{b['test']}'"
    return data, ""


# ---------------------------------------------------------------- adjustments log
# .factory/docs/<job>/HISTORY.md: why each change after the first implementation was needed.

ADJUSTMENTS = "HISTORY.md"
ENTRY_LINES = ("Change", "Why needed", "Why not right the first time", "Found when")


def adjustment_entries(root: Path, job: dict[str, Any]) -> list[str]:
    p = docs_dir(root, job["id"]) / ADJUSTMENTS
    return re.split(r"^(?=## )", p.read_text(encoding="utf-8"), flags=re.M)[1:] if p.exists() else []


def missing_entry(root: Path, job: dict[str, Any]) -> str:
    """Why the code or tests that changed since the last gate lack a complete entry ('' if they don't)."""
    if "gate_entries" not in job:
        return ""  # still the first implementation
    if source_sha(root, job) == job.get("gated_sha", job.get("gate_source_sha")):  # the tests are source files too
        return ""
    log = f"{CONFIG['docs_dir']}/{job['id']}/{ADJUSTMENTS}"
    new = adjustment_entries(root, job)[job["gate_entries"]:]
    if not new:
        return f"{log} has no entry for what changed since the last gate"
    for e in new:
        lacks = [k for k in ENTRY_LINES if not re.search(rf"^- {k}: *\S", e, re.M)]
        if lacks:
            return f"{log}, entry '{e.splitlines()[0]}' lacks {lacks}"
    return ""


def source_sha(root: Path, job: dict[str, Any]) -> str:
    """Hash of every source file of the job (dependency and cache folders excluded)."""
    return manifest_sha(manifest(root, code_files(root, job)))


def service_sha(root: Path, job: dict[str, Any], svc: dict[str, str]) -> str:
    """Hash of one service's own source files."""
    return manifest_sha(manifest(root, [p for p in code_files(root, job) if owner(root, job, p) == svc["name"]]))


def _lang(p: Path) -> str:
    return "python" if p.suffix == ".py" else "ts" if p.suffix in (".ts", ".tsx") else ""


def forbidden_counts(root: Path, files: list[Path]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for p in files:
        lang = _lang(p)
        if not lang:
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        counts = {pat: text.count(pat) for pat in CONFIG["forbidden_patterns"][lang] if pat in text}
        if counts:
            out[p.resolve().relative_to(root.resolve()).as_posix()] = counts
    return out


# ---------------------------------------------------------------- existing-repo baselines
# baseline.json (written once, at create): every source file's hash and the suppressions that
#   were already there. Pre-existing suppressions are the repo's business; only new ones fail.
# version.json (at create and at every followup): file hashes at the start of this version, so
#   the red phase can tell this version's new or changed tests from the ones already passing.

def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def write_baseline(root: Path, job: dict[str, Any], first: bool) -> None:
    files = code_files(root, job)
    sd = state_dir(root, job["id"])
    snap = {"files": manifest(root, files)}
    if first:
        (sd / "baseline.json").write_text(
            json.dumps({**snap, "forbidden": forbidden_counts(root, files)}, indent=1), encoding="utf-8")
    (sd / "version.json").write_text(json.dumps(snap, indent=1), encoding="utf-8")


def changed_since(root: Path, job: dict[str, Any], files: list[Path], which: str) -> list[Path]:
    """The files that are new or changed since 'baseline' (job start) or 'version' (this version's start)."""
    before: dict[str, str] = _read_json(state_dir(root, job["id"]) / f"{which}.json").get("files", {})
    base = root.resolve()
    return [p for p in files if before.get(p.resolve().relative_to(base).as_posix()) != sha256(p)]


def forbidden_hits(root: Path, job: dict[str, Any]) -> list[str]:
    """Suppressions and skipped tests in the job's source files (existing repo: only new ones)."""
    now = forbidden_counts(root, code_files(root, job))
    before: dict[str, dict[str, int]] = (
        _read_json(state_dir(root, job["id"]) / "baseline.json").get("forbidden", {}) if is_existing(job) else {})
    return [f"{rel}: {pat}" for rel, counts in now.items() for pat, n in counts.items()
            if n > before.get(rel, {}).get(pat, 0)]


# ---------------------------------------------------------------- approved docs
# Each doc is locked when its stage is left: hash in job.json, copy in <state>/locked/.

LOCKED_DOCS: dict[str, tuple[str, ...]] = {
    "approve-plan": ("brief.md", "requirements.md", "plan.md"),
    "spec": ("design.md", "workplan.md"),
    "tests": ("tests.md",),
    "rescan": ("requirements.md", "design.md"),
    "report": ("design.md",),  # a fix may have made a sentence of it wrong
}


def lock_docs(root: Path, job: dict[str, Any], stage: str) -> None:
    keep = state_dir(root, job["id"]) / "locked"
    keep.mkdir(exist_ok=True)
    for name in LOCKED_DOCS[stage]:
        src = docs_dir(root, job["id"]) / name
        if src.exists():
            (keep / name).write_bytes(src.read_bytes())
            job.setdefault("docs_lock", {})[name] = sha256(src)


def changed_docs(root: Path, job: dict[str, Any]) -> list[str]:
    """Locked docs that differ from their locked copy. The current stage's own docs may change."""
    lock: dict[str, str] = job.get("docs_lock", {})
    return [n for n, sha in lock.items() if n not in LOCKED_DOCS.get(job["stage"], ())
            and sha256(docs_dir(root, job["id"]) / n) != sha]


def pick_python(root: Path) -> str:
    """The workspace's .venv Python if it has ruff, mypy and pytest; else the global one."""
    for venv_py in (root / ".venv" / "Scripts" / "python.exe", root / ".venv" / "bin" / "python"):
        if venv_py.exists():
            probe = subprocess.run(
                [str(venv_py), "-c", "import importlib.util as u, sys; "
                 "sys.exit(any(u.find_spec(m) is None for m in ('ruff', 'mypy', 'pytest')))"],
                capture_output=True)
            if probe.returncode == 0:
                return str(venv_py)
    return sys.executable


def write_file_list(root: Path, job_id: str) -> None:
    """.factory/jobs/<job>/files.json: the job's source files relative to its code root, for the dashboard.

    The dashboard can't rely on directory listings: http.server serves a folder's index.html
    instead of listing it.
    """
    job = load_job(root, job_id)
    if job is None:
        return
    cr = code_root(root, job)
    files = [p.relative_to(cr).as_posix() for p in code_files(root, job)
             if not p.name.endswith(("lock.json", ".lock"))]
    out = state_dir(root, job_id) / "files.json"
    if out.parent.exists():
        out.write_text(json.dumps(files), encoding="utf-8")


def load_job(root: Path, job_id: str) -> dict[str, Any] | None:
    p = state_dir(root, job_id) / "job.json"
    if not p.exists():
        return None
    data: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
    return data
