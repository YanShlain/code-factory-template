#!/usr/bin/env python3
"""Code-factory job state machine. The ONLY writer of job.json and progress.md.

Every stage move is checked against evidence files written by the agents in docs/<job>/
(requirements.md, plan.md, design.md, briefing.md, workplan.md, tests.md, build*.md, rounds/N/checks.md,
rounds/N/review.md, rounds/N/package.md, walkthrough.md) and README.md / AGENTS.md / CLAUDE.md in
the workspace root. If the evidence is missing or wrong, the move is refused (exit 3) and the
orchestrator must not work around it.

Usage (run from the workspace root, i.e. the folder Claude Code is open in):
  job.py create <name> [--layout L]    new job at stage "intake"; L = auto|new|existing (auto: an
                                       existing project at the root is worked on in place)
  job.py next <job>                    JSON: what the orchestrator does next
  job.py advance <job> <stage>         move a job, checking evidence
  job.py approve <job>                 approve-plan -> spec (only after the user approved)
  job.py answer <job> --file F         needs-info/approve-plan -> intake, with the user's reply
  job.py followup <job> --file F       change request on a finished job -> intake (new version)
  job.py rescan <job> [--file F]       bring the records up to date after outside work, then gate + review
  job.py fix <job> --file F [--service S]  small fix on a done job: test first, gate, review of the diff
  job.py review <job>                  full review of a done job's current code; the user picks what to fix
  job.py docs <job> --file F           documentation request on a done job; no code change, no gate
  job.py regate <job>                  after the user's own code edits: gate + review again
  job.py package <job>                 check the containers of a done job (with DEPLOY docker|k8s they are also
                                       checked before the review, by themselves)
  job.py resume <job> <stage> --file F needs-human -> build|tests|spec with a note
  job.py restore <job>                 put back approved docs that were changed after their lock
  job.py check-tests <job>             what the end of the tests stage checks, without moving the job
  job.py approve-tests <job> [--user]  apply cf-arbiter's (or the user's) approval of a test change or dispute
  job.py reject-tests <job> [--user]   apply a rejection: put the baseline tests back, or a dispute -> build
  job.py precommit                     git pre-commit hook: refuse staged test changes not yet reviewed
  job.py reject <job> --reason TEXT
  job.py status [job]                  table of jobs, or one job's details
  job.py latest                        id of the most recently updated job
  job.py dashboard                     install factory/dashboard.html + .claude/launch.json entry
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import difflib
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402  (scripts folder on sys.path first)
    ADJUSTMENTS,
    CHECKS_FILE,
    CONFIG,
    LOCKED_DOCS,
    SCRIPTS,
    adjustment_entries,
    changed_docs,
    changed_since,
    changed_tests,
    code_files,
    code_root,
    docs_dir,
    e2e_files,
    first_line,
    forbidden_hits,
    header_value,
    is_existing,
    items,
    kind_cfg,
    lock_docs,
    manifest,
    missing_entry,
    owner,
    pick_python,
    python_tests,
    round_dir,
    service_sha,
    services,
    sha256,
    source_sha,
    state_dir,
    svc_dir,
    test_files,
    tests_manifest,
    tests_sha,
    tmp_tests,
    trace_problems,
    walk_files,
    write_baseline,
    write_file_list,
)

WALKTHROUGH = "walkthrough.md"  # not "report.md": Claude Code blocks subagents writing report files

TRANSITIONS: dict[str, set[str]] = {
    "intake": {"approve-plan", "spec", "needs-info", "rejected"},
    "needs-info": {"intake", "rejected"},
    "approve-plan": {"spec", "intake", "rejected"},
    "spec": {"tests"},
    "tests": {"build"},
    "build": {"gate", "tests", "needs-human"},
    "gate": {"review", "build", "needs-human"},
    "review": {"report", "done", "build", "tests", "needs-human"},  # done: only a 'fix', which has no report
    "report": {"done"},
    "done": set(),  # left only by the followup, regate and package commands
    "package": {"review", "done", "build"},  # before the review when DEPLOY asks for it, or on a done job
    "rescan": {"gate"},  # rescan, fix, audit and docs are started on a done job by their commands
    "fix": {"gate", "needs-human"},
    "audit": {"done"},
    "docs": {"done"},
    "needs-human": {"build", "tests", "spec", "rejected"},
    "rejected": set(),
}

AGENT_FOR_STAGE = {
    "intake": ("cf-intake", "intake"),
    "spec": ("cf-spec-writer", "spec"),
    "rescan": ("cf-spec-writer", "spec"),
    "tests": ("cf-test-writer", "tests"),
    "review": ("cf-reviewer", "review"),
    "report": ("cf-explainer", "report"),
    "audit": ("cf-reviewer", "review"),
    "docs": ("cf-explainer", "report"),
}

LIVE_STAGES = {"intake", "spec", "rescan", "fix", "audit", "docs", "tests", "build", "gate", "review", "package",
               "report"}
# After the tests stage, a change to the test files waits for cf-arbiter (and maybe the user).
REVIEWED_STAGES = {"build", "gate", "review", "report", "done", "package", "audit", "docs"}
# Tests may change here, and cf-arbiter reviews them when the stage ends; a commit still has to wait.
OPEN_STAGES = {"rescan", "fix"}
ARBITER = "arbiter.md"
HOOK_MARK = "# code-factory pre-commit"
MAX_DISPUTES = 2
SERVICE_RE = re.compile(r"^([a-z][a-z0-9-]*)\s*:\s*([a-z]+)(?:\s*@\s*(\S+))?$")  # name:type[@path]


class Refused(Exception):
    pass


# ---------------------------------------------------------------- helpers

def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def root_dir(args: argparse.Namespace) -> Path:
    return Path(args.root).resolve() if getattr(args, "root", None) else Path.cwd().resolve()


def load(root: Path, job_id: str) -> dict[str, Any]:
    p = state_dir(root, job_id) / "job.json"
    if not p.exists():
        raise Refused(f"no such job: {job_id} (looked in {p.parent})")
    data: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
    return data


def save(root: Path, job: dict[str, Any]) -> None:
    job["updated"] = now()
    p = state_dir(root, job["id"]) / "job.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    write_progress(root, job)
    write_file_list(root, job["id"])


def log(job: dict[str, Any], frm: str, to: str, note: str = "") -> None:
    job.setdefault("history", []).append({"at": now(), "from": frm, "to": to, "note": note})


def model_for(job: dict[str, Any], key: str) -> str:
    """Opus is for the first version of a medium or hard job, a large change, and a version's first review."""
    model = CONFIG["models"][key]
    if isinstance(model, dict):
        if key in ("spec", "tests", "review") and (
                job.get("size") == "small" or job["stage"] == "rescan" or (
                    key == "review" and is_recheck(job))):
            return str(model["easy"])
        return str(model.get(job.get("difficulty") or "medium", "sonnet"))
    return str(model)


def build_stage(job: dict[str, Any]) -> str:
    """Where the code gets fixed: a 'fix' goes back to its own builder, not to all of them."""
    return "fix" if job.get("fix") else "build"


def is_recheck(job: dict[str, Any]) -> bool:
    """This version was reviewed before, so the next review needs to read only what changed since."""
    return bool(job["round"] > 1 and job["stage"] != "audit" and job.get("reviewed_version") == job["version"])


def take_snapshot(root: Path, job: dict[str, Any]) -> None:
    """Keep a copy of the reviewed source, so later reviews and rescans can be given the diff (git or not)."""
    keep = state_dir(root, job["id"]) / "reviewed"
    shutil.rmtree(keep, ignore_errors=True)
    for p in code_files(root, job):
        if p.stat().st_size < 1_000_000:
            dst = keep / p.resolve().relative_to(root.resolve())
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    job["reviewed_version"] = job["version"]
    job["reviewed_at"] = now()


def write_diff(root: Path, job: dict[str, Any]) -> Path | None:
    """The commits and the source diff since the last review; None when nothing changed."""
    old = state_dir(root, job["id"]) / "reviewed"
    if not old.exists():
        return None
    before = {p.relative_to(old).as_posix(): p for p in walk_files(old)}
    after = {p.resolve().relative_to(root.resolve()).as_posix(): p for p in code_files(root, job)}
    diff: list[str] = []
    for rel in sorted(set(before) | set(after)):
        a, b = ([] if p is None else p.read_text(encoding="utf-8", errors="replace").splitlines()
                for p in (before.get(rel), after.get(rel)))
        diff += difflib.unified_diff(a, b, f"a/{rel}", f"b/{rel}", lineterm="")
    if not diff:
        return None
    since = dt.datetime.fromisoformat(job["reviewed_at"]) - dt.timedelta(seconds=2)
    code, commits = run_quiet(["git", "log", f"--since={since.isoformat()}", "--format=%h %ad %s", "--date=short"],
                              root) if shutil.which("git") else (1, "")
    out = state_dir(root, job["id"]) / f"changes-round-{job['round']}.diff"
    out.write_text("Commits since the last review:\n" + (commits.strip() if code == 0 else "") + "\n\n"
                   + "\n".join(diff) + "\n", encoding="utf-8")
    return out


def build_files(root: Path, job: dict[str, Any]) -> list[Path]:
    dd = docs_dir(root, job["id"])
    return [dd / f"build-{s['name']}.md" for s in services(job)]


def missing_headings(path: Path, headings: list[str]) -> list[str]:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    return [h for h in headings if h not in text]


def containers_asked(job: dict[str, Any]) -> bool:
    return job.get("deploy") in ("docker", "k8s")


def only_services(job: dict[str, Any], names: list[str]) -> None:
    """The builders the next build starts: these services, or every one when it isn't known which has work."""
    known = [s["name"] for s in services(job)]
    job["build_services"] = names if names and all(n in known for n in names) else []


def named_services(path: Path, header: str) -> list[str]:
    return [n.strip() for n in header_value(path, header).split(",") if n.strip()]


def gate_finished(root: Path, job: dict[str, Any]) -> None:
    """From here on, a change to this code needs an ADJUSTMENTS.md entry (whether the gate passed or not)."""
    job["gate_entries"] = len(adjustment_entries(root, job))
    job["gated_sha"] = source_sha(root, job)
    job["gated_services"] = {s["name"]: service_sha(root, job, s) for s in services(job)}
    if "rework_at" not in job:
        job["rework_at"], job["rework_round"] = now(), job["round"]


def write_decision(dd: Path, reports: list[Path]) -> None:
    (dd / "decision.md").write_text("NEEDS-HUMAN\n\n" + "\n\n".join(
        f"# {p.name}\n\n{p.read_text(encoding='utf-8')}" for p in reports), encoding="utf-8")


def bump_round(root: Path, job: dict[str, Any], frm: str, reason: str, to: str = "build",
               fix_in: list[str] | None = None) -> None:
    only_services(job, fix_in or [])
    job["round"] += 1
    if job["round"] - job.get("round_base", 0) > CONFIG["max_rounds"]:  # counted since the last resume
        job["stage"] = "needs-human"
        log(job, frm, "needs-human", f"round limit {CONFIG['max_rounds']} reached: {reason}")
        last = round_dir(root, job, job["round"] - 1)
        found = [f"\n# Open findings: rounds/{last.name}/{p.name}\n\n{p.read_text(encoding='utf-8')}"
                 for p in (last / "checks.md", last / "review.md", last / "package.md")
                 if p.exists() and not first_line(p).endswith("PASS")]
        (docs_dir(root, job["id"]) / "decision.md").write_text(
            f"NEEDS-HUMAN\n\nRound limit ({CONFIG['max_rounds']}) reached. Last reason: {reason}\n" + "".join(found),
            encoding="utf-8",
        )
    else:
        to = build_stage(job) if to == "build" else to
        job["stage"] = to
        log(job, frm, to, reason)


def too_many_disputes(dd: Path, job: dict[str, Any]) -> bool:
    """Count a dispute of the acceptance tests; past the limit the user decides."""
    job["disputes"] = job.get("disputes", 0) + 1
    if job["disputes"] <= MAX_DISPUTES:
        return False
    (dd / "decision.md").write_text(
        f"NEEDS-HUMAN\n\nThe acceptance tests were disputed {job['disputes']} times. See the build-*.md "
        "files, the last review.md and tests.md.\n", encoding="utf-8")
    return True


def parse_services(text: str, kind: str, root: Path, existing: bool) -> list[dict[str, str]]:
    """name:type entries; in an existing repo name:type@path, where path is the folder the service
    already lives in, relative to the workspace root ('.' when it is the root itself)."""
    want = CONFIG["kinds"][kind]["service_types"]
    out: list[dict[str, str]] = []
    for part in text.split(","):
        m = SERVICE_RE.match(part.strip())
        if not m or m.group(2) not in want:
            fmt = "name:type@path" if existing else "name:type"
            raise Refused(f"bad SERVICES entry '{part.strip()}' for KIND {kind}; use {fmt} with type in {want}")
        svc = {"name": m.group(1), "type": m.group(2)}
        path = m.group(3)
        if existing:
            if not path:
                raise Refused(f"SERVICES entry '{part.strip()}': this job works in an existing repo, so give "
                              "the folder the service already lives in, e.g. api:python@. or web:react@frontend")
            target = (root / path).resolve()
            if target != root and root not in target.parents:
                raise Refused(f"SERVICES path '{path}' is outside the workspace root")
            if not target.is_dir():
                raise Refused(f"SERVICES path '{path}' is not an existing folder; an existing repo keeps its layout")
            svc["path"] = Path(path).as_posix().strip("/") or "."
        elif path:
            raise Refused(f"SERVICES entry '{part.strip()}': @path is only for existing repos; a new project "
                          "puts a single service at the repo root and several in one folder each")
        elif svc["name"] in CONFIG["reserved_folders"]:
            raise Refused(f"service name '{svc['name']}' is a reserved folder name; pick another, e.g. 'backend'")
        out.append(svc)
    missing = [t for t in want if not any(s["type"] == t for s in out)]
    if missing:
        raise Refused(f"KIND {kind} needs at least one service of each type {want}; missing {missing}")
    if not existing:  # the repo is the project: one service is the root, several get a folder each
        for s in out:
            s["path"] = "." if len(out) == 1 else s["name"]
    return out


def check_storage(req: Path) -> str:
    """STORAGE header. A JSON file is allowed only if the user said yes to it in Clarifications."""
    storage = (header_value(req, "STORAGE") or CONFIG["storage"]["default"]).lower()
    if "json" in storage:
        rows = [ln for ln in req.read_text(encoding="utf-8").splitlines()
                if ln.lstrip().startswith("|") and "json" in ln.lower()]
        sources = [ln.strip().strip("|").split("|")[-1].strip().lower() for ln in rows]
        if not any(src in ("user", "default (user accepted)") for src in sources):
            raise Refused("STORAGE is json, but no Clarifications row about JSON storage has Source 'user'; "
                          "ask the user for permission first (NEEDS-INFO)")
    return storage


def run_quiet(cmd: list[str], cwd: Path) -> tuple[int, str]:
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return res.returncode, (res.stdout + res.stderr)


# ---------------------------------------------------------------- tests baseline

def set_baseline(root: Path, job: dict[str, Any]) -> None:
    """The tests baseline: hash, file list and a copy of each file (to undo a rejected change)."""
    files = tests_manifest(root, job)
    job["tests_sha"] = tests_sha(root, job)
    job["tests_files"] = [rel for rel in files if not rel.startswith(f"{CONFIG['docs_dir']}/")]
    job["tests_manifest"] = files
    job["tests_locked_at"] = now()
    keep = state_dir(root, job["id"]) / "baseline-tests"
    shutil.rmtree(keep, ignore_errors=True)
    for rel in files:
        (keep / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, keep / rel)


def tests_changed(root: Path, job: dict[str, Any]) -> bool:
    return job["stage"] in REVIEWED_STAGES and bool(changed_tests(root, job))


def open_dispute(job: dict[str, Any]) -> bool:
    return job["stage"] == "tests" and bool(job.get("open_dispute")) and not job.get("dispute_decision")


def arbiter_headers(root: Path, job: dict[str, Any]) -> dict[str, str]:
    p = round_dir(root, job) / ARBITER
    return {k: header_value(p, k) for k in ("DECISION", "SUBJECT", "TESTS_SHA", "USER")}


def arbiter_decision(root: Path, job: dict[str, Any], subject: str) -> str | None:
    """cf-arbiter's decision on the current change or dispute (the user's, if they decided), or None
    when there is none or it was made for other test files."""
    h = arbiter_headers(root, job)
    if not h["DECISION"] or h["SUBJECT"] != subject:
        return None
    if subject == "change" and h["TESTS_SHA"] != tests_sha(root, job):
        return None
    return h["USER"] or h["DECISION"]


def check_adjustment(root: Path, job: dict[str, Any], user: bool) -> None:
    """Every test decision needs a new ADJUSTMENTS.md entry; a user decision, a '- User:' line in it."""
    p = docs_dir(root, job["id"]) / ADJUSTMENTS
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    count = len(adjustment_entries(root, job))
    if count <= job.get("adjustments_seen", 0):
        raise Refused(f"add an entry for this test change to {p} first")
    last = text[text.rfind("\n## "):]
    if user and not re.search(r"^- User:", last, re.M):
        raise Refused(f"the last entry in {p.name} needs a '- User:' line with the user's decision")
    job["adjustments_seen"] = count


def tests_decision(root: Path, job: dict[str, Any], want: str, user: bool) -> str:
    """Check that cf-arbiter (or, with --user, the user) decided `want`; returns the subject."""
    if tests_changed(root, job):
        subject = "change"
    elif open_dispute(job):
        subject = "dispute"
    else:
        raise Refused("no test change or test dispute is waiting for a decision")
    arb = round_dir(root, job) / ARBITER
    decision = arbiter_decision(root, job, subject)
    if decision is None:
        raise Refused(f"no current cf-arbiter decision in {arb}; run 'job.py next {job['id']}'")
    if user:
        if arbiter_headers(root, job)["DECISION"] != "TO-USER":
            raise Refused("--user is only for a decision that cf-arbiter sent to the user (DECISION: TO-USER)")
    elif decision != want:
        raise Refused(f"{arb.name} says '{decision}', not '{want}'")
    check_adjustment(root, job, user)
    if user:
        with arb.open("a", encoding="utf-8") as f:
            f.write(f"\nUSER: {want}\n")
    return subject


def restore_tests(root: Path, job: dict[str, Any]) -> list[str]:
    """Put the baseline test files back; the rejected versions are kept in the state folder."""
    sd = state_dir(root, job["id"])
    keep, bad = sd / "baseline-tests", sd / "rejected-tests" / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    changed = changed_tests(root, job)
    for rel in changed:
        cur = root / rel
        if cur.exists():
            (bad / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cur, bad / rel)
        if rel in job.get("tests_manifest", {}):
            cur.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(keep / rel, cur)
        else:
            cur.unlink()
    return changed


# An NFR about speed or load that has a number with a time or rate unit. A timeout or a retention
# period alone is not a performance target.
PERF_TOPIC = re.compile(r"perform|latency|throughput|response time|\bp\d\d\b|\b[rq]ps\b|per second|/s\b", re.I)
PERF_NUMBER = re.compile(r"\d\s*(ms|milliseconds?|s|secs?|seconds?|[rq]ps|\w+ per second|\w+/s)\b", re.I)


def has_perf_target(req: Path) -> bool:
    """True when an NFR in requirements.md has a performance number, so a test_perf_* is required."""
    return any(PERF_TOPIC.search(i) and PERF_NUMBER.search(i) for i in items(req, "NFR").values())


PYTEST_MARKS = {"parametrize", "usefixtures", "filterwarnings", "skip", "skipif", "xfail", "asyncio", "anyio",
                "timeout"}


def check_feature_tags(files: list[Path]) -> None:
    """Every test carries a feature tag (a pytest marker), so one feature's tests can run alone."""
    def tags(nodes: list[ast.expr]) -> set[str]:
        return {n.attr for root in nodes for n in ast.walk(root) if isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Attribute) and n.value.attr == "mark"} - PYTEST_MARKS

    untagged: list[str] = []
    used: set[str] = set()
    for p in files:
        tree = ast.parse(p.read_text(encoding="utf-8"))
        whole = tags([n.value for n in tree.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets)])
        for c in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
            on_class = tags(c.decorator_list)
            used |= on_class
            if on_class:  # its tests inherit the tag
                c.body = []
        used |= whole
        for t in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and n.name.startswith("test_")]:
            mine = tags(t.decorator_list)
            used |= mine
            if not mine and not whole:
                untagged.append(t.name)
    if untagged:
        raise Refused(f"tests without a feature tag (@pytest.mark.<feature>): {untagged}")
    folders = {f for p in files for f in p.parents[:4]}
    registered = "\n".join(c.read_text(encoding="utf-8") for f in folders
                           for c in (f / "conftest.py", f / "pyproject.toml") if c.exists())
    unknown = sorted(t for t in used if not re.search(rf"[\"']{t}\b", registered))
    if unknown:
        raise Refused(f"feature tags not registered in tests/conftest.py: {unknown}")


def _files_before_job(root: Path, job: dict[str, Any]) -> set[str]:
    """The files an existing repo had before the job."""
    p = state_dir(root, job["id"]) / "baseline.json"
    return set(json.loads(p.read_text(encoding="utf-8"))["files"]) if p.exists() else set()


def check_tests(root: Path, job: dict[str, Any]) -> None:
    """What the test writer must deliver. Changes no file and only notes the red phase in job."""
    dd, sd = docs_dir(root, job["id"]), code_root(root, job)
    if not first_line(dd / "tests.md").startswith("STATUS: READY"):
        raise Refused("tests.md must start with 'STATUS: READY'")
    all_files = [p for p in test_files(root, job) if p.exists()]
    svcs = services(job)
    existing = is_existing(job)
    # An existing repo already has tests that pass and may not follow the factory's naming or lint
    # rules: the checks below look only at the tests this job added or changed.
    files = changed_since(root, job, all_files, "baseline") if existing else all_files
    py_tests = [p for p in files if p.suffix == ".py"]
    if not py_tests:
        raise Refused("no new or changed Python acceptance tests found" if existing else
                      "no Python acceptance tests found (expected tests/test_*.py in each Python service folder)")
    names: list[str] = []
    for p in py_tests:
        try:
            names += [t.name for t in python_tests(p)]
        except SyntaxError as e:
            raise Refused(f"{p.name} does not parse: {e}") from e
    prefixes = [*kind_cfg(job)["test_prefixes"], *(["test_perf_"] if has_perf_target(dd / "requirements.md") else [])]
    missing = [pre for pre in prefixes if not any(n.startswith(pre) for n in names)]
    if missing:
        raise Refused(f"no tests named {missing}* (found {len(names)} Python tests)")
    # Not the browser tests (always run together), nor files an existing repo had before the job.
    old = _files_before_job(root, job) if existing else set()
    check_feature_tags([p for p in py_tests if p not in e2e_files(root, job)
                        and p.resolve().relative_to(root).as_posix() not in old])
    untraced = trace_problems(root, job)
    if untraced:
        raise Refused("every requirement and failure mode needs a test: " + "; ".join(untraced))
    for s in svcs:
        if s["type"] == "react" and not any(p.suffix in (".ts", ".tsx") and owner(root, job, p) == s["name"]
                                            for p in files):
            raise Refused(f"service '{s['name']}' has no {'new or changed ' if existing else ''}*.test.ts(x) files")
    e2e = e2e_files(root, job)
    if not existing and job.get("kind") == "fullstack" and not any(
            "def test_e2e_" in p.read_text(encoding="utf-8") for p in e2e):
        raise Refused("a fullstack job needs a browser test of the running app: "
                      "e2e/test_*.py with at least one test_e2e_* function")
    hits = [h for h in forbidden_hits(root, job) if any(h.startswith(p.resolve().relative_to(root).as_posix())
                                                         for p in files)]
    if hits:
        raise Refused(f"tests contain forbidden patterns: {hits}")

    py = pick_python(root)
    code, out = run_quiet([py, "-m", "ruff", "check", "--no-cache", "--select", CONFIG["ruff_select"],
                           "--line-length", str(CONFIG["ruff_line_length"]), *[str(p) for p in py_tests]], sd)
    if code != 0:
        raise Refused(f"tests fail ruff; fix them before locking:\n{out[-1500:]}")

    # ATDD red phase: with no implementation yet, the Python tests must fail.
    if existing:
        red_phase_existing(root, job)
    elif any((svc_dir(root, job, s) / "app").exists() for s in svcs if s["type"] == "python"):
        job["red_phase"] = "skipped: implementation already exists (new baseline after a dispute or change request)"
    else:
        # Not the browser tests: they fail without a browser plugin anyway, which would prove nothing.
        unit = [str(p) for p in py_tests if p not in e2e]
        code, out = run_quiet([py, "-B", "-m", "pytest", *unit, "-q", "-p", "no:cacheprovider"], sd)
        if code == 0:
            raise Refused("red phase failed: tests PASS without any implementation")
        job["red_phase"] = f"confirmed for Python tests (pytest exit {code}) at {now()}" + (
            "; UI and browser tests run from the first gate (the builders install the dependencies)"
            if any(s["type"] == "react" for s in svcs) else "")
    job["test_count"] = len(names)


def lock_tests(root: Path, job: dict[str, Any]) -> None:
    set_baseline(root, job)
    job.pop("open_dispute", None)
    job.pop("dispute_decision", None)


def red_phase_existing(root: Path, job: dict[str, Any]) -> None:
    """Existing repo: this version's new or changed Python tests must fail before the build,
    run with the repo's own environment (uv when the service has a pyproject.toml)."""
    if job.get("tests_sha"):
        job["red_phase"] = "skipped: new baseline after a dispute (the build already started)"
        return
    failed: list[str] = []
    for s in services(job):
        if s["type"] != "python":
            continue
        d = svc_dir(root, job, s)
        mine = [p for p in test_files(root, job) if p.suffix == ".py" and owner(root, job, p) == s["name"]]
        new = changed_since(root, job, mine, "version")
        if not new:
            continue
        runner = ["uv", "run", "--quiet"] if (d / "pyproject.toml").exists() else [pick_python(root), "-B", "-m"]
        code, out = run_quiet([shutil.which(runner[0]) or runner[0], *runner[1:], "pytest",
                               *[str(p) for p in new], "-q", "-p", "no:cacheprovider"], d)
        if code == 0:
            raise Refused(f"red phase failed: this version's new or changed tests in '{s['name']}' PASS before "
                          f"any implementation change:\n{out[-1500:]}")
        failed.append(f"{s['name']} (pytest exit {code}, {len(new)} files)")
    if not failed:
        ui = [p for p in test_files(root, job) if p.suffix in (".ts", ".tsx")]
        if not changed_since(root, job, ui, "version"):
            raise Refused("red phase: this version has no new or changed tests")
        job["red_phase"] = "n/a: this version changed only UI tests; they run from the first gate"
        return
    job["red_phase"] = f"confirmed for this version's new or changed Python tests: {', '.join(failed)} at {now()}"


# ---------------------------------------------------------------- evidence

def check_and_move(root: Path, job: dict[str, Any], to: str) -> None:
    frm = job["stage"]
    if to not in TRANSITIONS.get(frm, set()):
        raise Refused(f"illegal transition {frm} -> {to}; allowed: {sorted(TRANSITIONS.get(frm, set()))}")
    dd = docs_dir(root, job["id"])
    if frm not in ("intake", "needs-info", "approve-plan"):
        changed = changed_docs(root, job)
        if changed:
            raise Refused(f"approved docs changed after they were locked: {changed}. Put them back with "
                          "'job.py restore <job>'; a real change needs a change request (followup)")

    if frm == "intake":
        req = dd / "requirements.md"
        decision = header_value(req, "DECISION")
        want = {"spec": "ACCEPT", "approve-plan": "ACCEPT", "needs-info": "NEEDS-INFO", "rejected": "REJECT"}[to]
        if decision != want:
            raise Refused(f"requirements.md DECISION is '{decision or 'missing'}', need '{want}' to move to {to}")
        if to == "needs-info":
            check_questions(req)
        if want == "ACCEPT":
            if CONFIG.get("plan_approval", True) and to == "spec":
                raise Refused("plan approval is on: move intake -> approve-plan and let the user approve")
            job["domain"] = check_clear(root, req)
            if job["version"] > 1:
                job["size"] = header_value(req, "SIZE").lower()
                if job["size"] not in ("small", "large"):
                    raise Refused("a change request needs 'SIZE: small|large' in requirements.md")
                check_changes_section(req, job)
            kind = header_value(req, "KIND").lower()
            if kind not in CONFIG["kinds"]:
                raise Refused(f"requirements.md needs 'KIND: {'|'.join(CONFIG['kinds'])}'")
            diff = header_value(req, "DIFFICULTY").lower()
            if diff not in ("easy", "medium", "hard"):
                raise Refused("requirements.md needs 'DIFFICULTY: easy|medium|hard'")
            if not (dd / "plan.md").exists():
                raise Refused("plan.md is missing; intake writes the plan the user approves")
            job["kind"] = kind
            job["difficulty"] = diff
            job["title"] = header_value(req, "TITLE") or job.get("title", job["id"])
            job["deploy"] = (header_value(req, "DEPLOY") or "local").lower()
            if containers_asked(job):  # containers were asked for: checked before the review
                job["repackage"] = True
            job["stack"] = header_value(req, "STACK")
            job["services"] = parse_services(header_value(req, "SERVICES"), kind, root.resolve(), is_existing(job))
            job["storage"] = check_storage(req)
            check_skipped(dd / "plan.md")

    elif frm == "approve-plan":
        if to == "spec" and not job.pop("_approved", False):
            raise Refused("use 'job.py approve <job>' after the user approves the plan")

    elif frm == "spec":
        design = dd / "design.md"
        if not first_line(design).startswith("SPEC:"):
            raise Refused("design.md must start with 'SPEC: <title>'")
        miss = missing_headings(design, kind_cfg(job)["spec_headings"])
        if miss:
            raise Refused(f"design.md is missing sections: {miss}")
        if job["version"] > 1:
            check_changes_section(design, job)
        if not (dd / "briefing.md").exists():
            raise Refused("briefing.md is missing")
        check_decisions(root)
        check_workplan(dd / "workplan.md", job)
        if is_existing(job):
            check_checks_json(dd / CHECKS_FILE, job)
        check_agent_docs(root, job)

    elif frm == "tests":
        check_tests(root, job)
        lock_tests(root, job)

    elif frm == "fix":
        report = round_dir(root, job) / "fix.md"
        status = first_line(report)
        if to == "needs-human":
            if status != "STATUS: BLOCKED":
                raise Refused(f"needs-human from fix requires 'STATUS: BLOCKED' in {report}")
            write_decision(dd, [report])
        else:
            if status != "STATUS: READY":
                raise Refused(f"{report} must start with 'STATUS: READY' (it says '{status or 'missing'}')")
            if job["round"] == job["cycle_round"] + 1 and not changed_tests(root, job):
                raise Refused("a fix starts with a failing test: no test file changed since the baseline")
            if f"{source_sha(root, job)}:{job.get('tests_sha')}" == job.get("failed_gate"):
                raise Refused("the code and tests are exactly what failed the last gate: change the code")
            no_entry = missing_entry(root, job)
            if no_entry:
                raise Refused(no_entry)

    elif frm == "audit":
        review = round_dir(root, job) / "review.md"
        miss = missing_headings(review, ["VERDICT: ", *CONFIG["review_headings"]])
        if miss:
            raise Refused(f"review.md is missing or lacks {miss}")

    elif frm == "docs":
        if source_sha(root, job) != job.get("docs_source"):
            raise Refused("a docs request changed the code or the tests; put them back, or use 'job.py fix'")

    elif frm == "rescan":
        no_entry = missing_entry(root, job)
        if no_entry:
            raise Refused(no_entry)
        unchanged = source_sha(root, job) == job.get("gate_source_sha") and not changed_tests(root, job)
        if unchanged and not trace_problems(root, job):
            to = "done"  # only documents changed: there is nothing to gate or review

    elif frm == "build":
        texts = {p: p.read_text(encoding="utf-8") if p.exists() else "" for p in build_files(root, job)}
        if to == "gate":
            not_ready = [p.name for p, t in texts.items() if not t.lstrip().startswith("STATUS: READY")]
            if not_ready:
                raise Refused(f"not READY yet: {not_ready}")
            if tests_sha(root, job) != job.get("tests_sha"):
                raise Refused("test files differ from the baseline; builders may not edit tests. Run "
                              f"'job.py next {job['id']}': cf-arbiter reviews the change")
            if f"{source_sha(root, job)}:{job.get('tests_sha')}" == job.get("failed_gate"):
                raise Refused("the code and tests are exactly what failed the last gate: change the code, or "
                              "raise a DISPUTE (STATUS: BLOCKED) when a test is wrong or flaky")
        elif to == "tests":
            if not any(t.lstrip().startswith("STATUS: BLOCKED") and "DISPUTE:" in t for t in texts.values()):
                raise Refused("moving back to tests needs a build file with 'STATUS: BLOCKED' and a 'DISPUTE:' line")
            if too_many_disputes(dd, job):
                to = "needs-human"
            else:  # the builders that are READY stay ready
                only_services(job, [s["name"] for s, p in zip(services(job), texts, strict=True)
                                    if not texts[p].lstrip().startswith("STATUS: READY")])
                job["open_dispute"] = True  # cf-arbiter rules on it before the test writer runs
                job.pop("dispute_decision", None)
        elif to == "needs-human":
            blocked = [p for p, t in texts.items() if t.lstrip().startswith("STATUS: BLOCKED")]
            if not blocked:
                raise Refused("needs-human from build requires a build file with 'STATUS: BLOCKED'")
            write_decision(dd, blocked)

    elif frm == "gate":
        checks = round_dir(root, job) / "checks.md"
        gate = first_line(checks)
        if to == "review":
            if gate != "GATE: PASS":
                raise Refused(f"{checks.name} says '{gate or 'missing'}'; run the gate first")
            if header_value(checks, "SOURCE_SHA") != source_sha(root, job):
                raise Refused("the code changed after the gate ran; re-run the gate")
            job["gate_source_sha"] = source_sha(root, job)
            gate_finished(root, job)
            job["passed_at"], job["passed_round"] = now(), job["round"]
            if job.get("repackage"):  # a container problem found after the review would repeat it
                to, job["review_next"] = "package", True
        elif to == "build":
            if gate != "GATE: FAIL":
                raise Refused("gate -> build needs a 'GATE: FAIL' checks.md for this round")
            job["failed_gate"] = f"{header_value(checks, 'SOURCE_SHA')}:{header_value(checks, 'TESTS_SHA')}"
            gate_finished(root, job)
            bump_round(root, job, frm, f"gate failed in round {job['round']}",
                       fix_in=named_services(checks, "FAILED_IN"))
            return

    elif frm == "review":
        review = round_dir(root, job) / "review.md"
        verdict = first_line(review)
        if to == "done" and not job.get("fix"):
            raise Refused("a passed review goes to 'report'; only a 'fix' is done without it")
        if to in ("report", "done"):
            if verdict != "VERDICT: PASS":
                raise Refused(f"review.md says '{verdict or 'missing'}'")
            miss = missing_headings(review, CONFIG["review_headings"])
            if miss:
                raise Refused(f"review.md is missing sections: {miss}")
            unchanged_since_gate(root, job)
        elif to == "build":
            if verdict != "VERDICT: CHANGES":
                raise Refused("review -> build needs 'VERDICT: CHANGES'")
            job["repackage"] = containers_asked(job)  # the containers must hold the final code
            bump_round(root, job, frm, f"review requested changes in round {job['round']}",
                       fix_in=named_services(review, "FIX_IN"))
            return
        elif to == "tests":  # a test that can't fail, or that forces test-only code
            text = review.read_text(encoding="utf-8") if review.exists() else ""
            if verdict != "VERDICT: CHANGES" or not re.search(r"^DISPUTE: ", text, re.MULTILINE):
                raise Refused("review -> tests needs 'VERDICT: CHANGES' and a 'DISPUTE: <test> - <why>' line")
            if too_many_disputes(dd, job):
                job["stage"] = "needs-human"
                log(job, frm, "needs-human", "test dispute limit reached")
                return
            job["repackage"] = containers_asked(job)
            job["open_dispute"] = True
            job.pop("dispute_decision", None)
            bump_round(root, job, frm, f"review disputes a test in round {job['round']}", to="tests",
                       fix_in=named_services(review, "FIX_IN"))
            return
        elif to == "needs-human":  # builders can't fix a misread requirement; the user decides
            if verdict != "VERDICT: MISREAD":
                raise Refused("review -> needs-human needs 'VERDICT: MISREAD'")
            (dd / "decision.md").write_text(
                f"NEEDS-HUMAN\n\nThe reviewer found that the requirements misread the brief. See "
                f"rounds/{job['round']}/review.md, '## Independent check'.\n", encoding="utf-8")

    elif frm == "package":
        pkg = round_dir(root, job) / "package.md"
        result = first_line(pkg)
        on_pass = "review" if job.get("review_next") else "done"
        if to in ("review", "done"):
            if to != on_pass:
                raise Refused(f"this container check goes to '{on_pass}' when it passes")
            if result not in ("PACKAGE: PASS", "PACKAGE: BLOCKED"):
                raise Refused(f"package.md says '{result or 'missing'}'; run the package check "
                              "(FAIL goes to build)")
            unchanged_since_gate(root, job)
            job["package"] = f"{result.split(': ')[1]} in round {job['round']}"
            job.pop("repackage", None)
            job.pop("review_next", None)
            log(job, frm, to, f"package check {job['package']}")
            job["stage"] = to
            return
        elif to == "build":
            if result != "PACKAGE: FAIL":
                raise Refused("package -> build needs 'PACKAGE: FAIL'")
            job["repackage"] = True  # check the containers again once the fixed code passes the gate
            job.pop("review_next", None)
            bump_round(root, job, frm, f"package check failed in round {job['round']}")
            return

    elif frm == "report":
        walk = dd / WALKTHROUGH
        if not walk.exists():
            raise Refused(f"{WALKTHROUGH} is missing")
        miss = missing_headings(walk, kind_cfg(job)["walkthrough_headings"])
        if miss:
            raise Refused(f"{WALKTHROUGH} is missing sections: {miss}")
        ref = f"{CONFIG['docs_dir']}/{job['id']}"
        readme = root / "README.md"
        if not readme.exists() or ref not in readme.read_text(encoding="utf-8").replace("\\", "/"):
            raise Refused(f"README.md is missing or does not mention {ref}")
        check_agent_docs(root, job, ref)
        # The guides are checked for content above: a correct one needs no rewrite.
        if walk.stat().st_mtime < job.get("report_started", 0):
            raise Refused(f"not updated in this report stage: ['{WALKTHROUGH}']; it describes the last round")
        unchanged_since_gate(root, job)

    if to == "spec" and frm in ("intake", "approve-plan"):
        job["docs_lock"] = {}  # a newly approved plan starts a new set of locked docs
        lock_docs(root, job, "approve-plan")
    elif frm in LOCKED_DOCS and to != "rejected" and frm != "approve-plan":
        lock_docs(root, job, frm)
    if to == "report":
        job["report_started"] = dt.datetime.now().timestamp() - 1  # 1 s slack for coarse file times
    to = build_stage(job) if to == "build" else to
    if to == "done":
        job.pop("fix", None)
    log(job, frm, to)
    job["stage"] = to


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


def check_skipped(plan: Path) -> None:
    """Nothing is left out of the build without the user's answer."""
    open_skips = [ln.strip() for ln in section(plan.read_text(encoding="utf-8"), "## Skipped").splitlines()
                  if re.search(r"\bproposed\b[`*]*\s*:", ln, re.I)]
    if open_skips:
        raise Refused(f"plan.md skips something nobody approved: {open_skips}; ask the user first (NEEDS-INFO)")


def check_questions(req: Path) -> None:
    """Every functional question says how much it matters, so the user answers the blocking ones first."""
    text = section(req.read_text(encoding="utf-8"), "## Questions")
    if not text.strip():
        raise Refused("NEEDS-INFO needs a '## Questions' section in requirements.md")
    asked = re.findall(r"^\d+\..*", section(text, "### Functional"), re.M)
    unmarked = [q[:60] for q in asked if not re.search(r"\b(High|Medium|Low)\b", q)]
    if unmarked:
        raise Refused(f"mark each question High, Medium or Low: {unmarked}")


CRITERIA = ("Works when", "Fails safely when", "Edge cases")


def check_clear(root: Path, req: Path) -> list[str]:
    """Intake may accept only when nothing is left to guess: the whole brief is covered, every
    requirement has success criteria, no question is open and the decisions are logged. Returns the domains."""
    text = req.read_text(encoding="utf-8")
    ask = "; ask the user instead (NEEDS-INFO)"
    known = sorted(p.stem for p in (SCRIPTS.parent / "checklists").glob("*.md"))
    domains = [d.strip() for d in header_value(req, "DOMAIN").lower().split(",") if d.strip()]
    if not domains or any(d not in known for d in domains):
        raise Refused(f"requirements.md needs 'DOMAIN: ' with one or more of {known}")
    if section(text, "## Questions").strip():
        raise Refused("requirements.md still has open questions" + ask)
    frs, nfrs = items(req, "FR"), items(req, "NFR")
    if not frs:
        raise Refused("requirements.md has no FR-n")
    trace = table_rows(section(text, "## Brief trace"))
    if not trace:
        raise Refused("requirements.md needs '## Brief trace': a table of each brief sentence and the FR or NFR "
                      "that covers it")
    for row in trace:
        ids = re.findall(r"\bN?FR-\d+\b", row[-1])
        if not ids and not row[-1].lower().startswith("context"):
            raise Refused(f"no requirement covers this part of the brief: '{row[0]}'" + ask)
        unknown = [i for i in ids if i not in frs and i not in nfrs]
        if unknown:
            raise Refused(f"'## Brief trace' names {unknown}, which the requirements don't define")
    missing = [f"{i}: {c}" for i, body in frs.items() for c in CRITERIA
               if not re.search(rf"{c}\**:\**\s*[^\s*-]", body) and not re.search(rf"{c}\**:\**\s*\n\s+[-*] \S", body)]
    if missing:
        raise Refused(f"requirements without success criteria: {missing}")
    answers = table_rows(section(text, "## Clarifications"))
    guessed = [r[1] for r in answers if len(r) > 3 and "not asked" in r[-1].lower()]
    if guessed:
        raise Refused(f"intake may not answer for the user (default not asked): {guessed}" + ask)
    if answers:
        check_decisions(root)
    return domains


def check_decisions(root: Path) -> None:
    p = root / "docs" / "DESIGN.md"
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    if "# Design decisions and trade-offs" not in text or "Chosen:" not in text:
        raise Refused("docs/DESIGN.md needs '# Design decisions and trade-offs' with each decision: what was "
                      "chosen ('Chosen:'), the alternatives, and their advantages and disadvantages")


def check_changes_section(path: Path, job: dict[str, Any]) -> None:
    """A new version edits its documents in place and says what changed."""
    heading = f"## Changes in v{job['version']}"
    if heading not in path.read_text(encoding="utf-8"):
        raise Refused(f"{path.name} needs '{heading}': what this version changed, with the FR and FM ids")


def check_workplan(path: Path, job: dict[str, Any]) -> None:
    """workplan.md: who builds what, in which files, in which order, and how each task is checked."""
    if not first_line(path).startswith("WORKPLAN:"):
        raise Refused("workplan.md must exist and start with 'WORKPLAN: <title>'")
    miss = missing_headings(path, CONFIG["workplan_headings"])
    if miss:
        raise Refused(f"workplan.md is missing sections: {miss}")
    text = path.read_text(encoding="utf-8")
    tasks = [f"### Task: {s['name']}" for s in services(job)] + ["### Task: tests"]
    missing = [t for t in tasks if t not in text]
    if missing:
        raise Refused(f"workplan.md needs one task per service plus the tests: missing {missing}")


def check_checks_json(path: Path, job: dict[str, Any]) -> None:
    """Existing repo: the spec writer declares the repo's own gate commands per service.

    {"services": {"<name>": {"steps": [{"name": str, "cmd": [str, ...], "timeout"?: int, "env"?: {str: str}}],
                             "smoke"?: {"cmd": [..., "{port}", ...], "path": "/health", "env"?: {...}}}}}
    Commands run from the service folder. Each service must run its tests (pytest for python;
    npm test or vitest for react).
    """
    if not path.exists():
        raise Refused(f"{CHECKS_FILE} is missing: an existing-repo job declares the repo's own gate commands there")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise Refused(f"{CHECKS_FILE} is not valid JSON: {e}") from e

    def is_cmd(v: Any) -> bool:
        return isinstance(v, list) and bool(v) and all(isinstance(a, str) and a for a in v)

    def is_env(v: Any) -> bool:
        return v is None or (isinstance(v, dict) and all(isinstance(k, str) and isinstance(x, str)
                                                         for k, x in v.items()))

    declared = data.get("services") if isinstance(data, dict) else None
    if not isinstance(declared, dict):
        raise Refused(f"{CHECKS_FILE} needs a 'services' object")
    for s in services(job):
        cfg = declared.get(s["name"])
        steps = cfg.get("steps") if isinstance(cfg, dict) else None
        if not isinstance(steps, list) or not steps:
            raise Refused(f"{CHECKS_FILE}: service '{s['name']}' needs a non-empty 'steps' list")
        for st in steps:
            if not (isinstance(st, dict) and isinstance(st.get("name"), str) and is_cmd(st.get("cmd"))
                    and isinstance(st.get("timeout", 1), int) and is_env(st.get("env"))):
                raise Refused(f"{CHECKS_FILE}: bad step in '{s['name']}': {st!r} (need name, cmd list, "
                              "optional int timeout and string env)")
        words = [a.lower() for st in steps for a in st["cmd"]]
        runs_tests = any("pytest" in a for a in words) if s["type"] == "python" else \
            any(a in ("test", "vitest") or "vitest" in a for a in words)
        if not runs_tests:
            raise Refused(f"{CHECKS_FILE}: service '{s['name']}' has no step that runs its tests "
                          f"({'pytest' if s['type'] == 'python' else 'npm test / vitest'})")
        smoke = cfg.get("smoke") if isinstance(cfg, dict) else None
        if smoke is not None and not (isinstance(smoke, dict) and is_cmd(smoke.get("cmd"))
                                      and "{port}" in " ".join(smoke["cmd"])
                                      and str(smoke.get("path", "")).startswith("/") and is_env(smoke.get("env"))):
            raise Refused(f"{CHECKS_FILE}: smoke for '{s['name']}' needs a cmd containing '{{port}}', a path "
                          "starting with '/', and an optional string env")


def check_agent_docs(root: Path, job: dict[str, Any], must_mention: str = "") -> None:
    claude_md = root / "CLAUDE.md"
    if must_mention and claude_md.exists() and "/code-factory fix" not in claude_md.read_text(encoding="utf-8"):
        raise Refused("CLAUDE.md must say that code and test changes go through '/code-factory fix' or 'followup'")
    if is_existing(job):
        # Keep the repo's own agent docs as they are: CLAUDE.md must exist (and point to this job's
        # docs once the job is finished); AGENTS.md is optional and its structure is left alone.
        if not claude_md.exists():
            raise Refused("CLAUDE.md is missing in the workspace root")
        if must_mention and must_mention not in claude_md.read_text(encoding="utf-8").replace("\\", "/"):
            raise Refused(f"CLAUDE.md does not mention {must_mention}")
        return
    agents = root / "AGENTS.md"
    if not agents.exists():
        raise Refused("AGENTS.md is missing in the workspace root")
    if must_mention and must_mention not in agents.read_text(encoding="utf-8").replace("\\", "/"):
        raise Refused(f"AGENTS.md does not mention {must_mention}")
    if not claude_md.exists() or "@AGENTS.md" not in claude_md.read_text(encoding="utf-8"):
        raise Refused("CLAUDE.md must exist and import '@AGENTS.md'")


def unchanged_since_gate(root: Path, job: dict[str, Any]) -> None:
    if tests_sha(root, job) != job.get("tests_sha"):
        raise Refused(f"test files differ from the baseline; run 'job.py next {job['id']}': cf-arbiter reviews "
                      "the change")
    if source_sha(root, job) != job.get("gate_source_sha"):
        raise Refused("files changed after the gate passed; use 'job.py regate <job>' to re-verify them")


# ---------------------------------------------------------------- progress.md

def write_progress(root: Path, job: dict[str, Any]) -> None:
    dd = docs_dir(root, job["id"])
    if not dd.exists():
        return
    lines = [f"# Progress: {job.get('title') or job['id']}", "",
             f"- **Stage:** {job['stage']}  ·  **Round:** {job['round']}  ·  **Version:** {job['version']}",
             f"- **Kind:** {job.get('kind') or '-'}  ·  **Difficulty:** {job.get('difficulty') or '-'}"
             f"  ·  **Deploy:** {job.get('deploy') or '-'}  ·  **Storage:** {job.get('storage') or '-'}"
             f"  ·  **Package:** {job.get('package') or 'not run'}  ·  **Layout:** {job.get('layout') or 'new'}"]
    if job.get("services"):
        lines.append("- **Services:** " + ", ".join(f"{s['name']} ({s['type']})" for s in job["services"]))
    if job.get("test_count"):
        lines.append(f"- **Acceptance tests:** {job['test_count']} Python tests, baseline at "
                     f"{job.get('tests_locked_at', '-')}; red phase: {job.get('red_phase', '-')}")
    waiting = {"needs-info": "your answers to the questions in requirements.md",
               "approve-plan": "your approval of plan.md (or changes)",
               "needs-human": "your decision (see decision.md)"}.get(job["stage"])
    if waiting:
        lines.append(f"- **Waiting on you:** {waiting}")
    lines += ["", "## Timeline", "", "| Stage | Started | Duration | Why it ended |", "|---|---|---|---|"]
    prev, stage = dt.datetime.fromisoformat(job["created"]), "intake"
    for e in job.get("history", []):
        at = dt.datetime.fromisoformat(e["at"])
        lines.append(f"| {stage} | {prev:%H:%M:%S} | {fmt_secs((at - prev).total_seconds())} | "
                     f"{str(e.get('note', '')).replace('|', '/')} |")
        prev, stage = at, e["to"]
    running = job["stage"] in LIVE_STAGES
    lines.append(f"| **{job['stage']}** | {prev:%H:%M:%S} | {'running' if running else '-'} | |")
    lines += ["", "## Rounds", "", "| Round | Gate | Review | Package |", "|---|---|---|---|"]
    rounds_root = dd / "rounds"
    nums = sorted(int(p.name) for p in rounds_root.iterdir() if p.name.isdigit()) if rounds_root.exists() else []
    for n in nums:
        rd = rounds_root / str(n)
        lines.append(f"| {n} | {first_line(rd / 'checks.md') or '-'} | {first_line(rd / 'review.md') or '-'} | "
                     f"{first_line(rd / 'package.md') or '-'} |")
    if not nums:
        lines.append("| - | - | - | - |")
    (dd / "progress.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def fmt_secs(s: float) -> str:
    s = int(max(0, s))
    return f"{s}s" if s < 60 else f"{s // 60}m{s % 60:02d}s" if s < 3600 else f"{s // 3600}h{(s % 3600) // 60:02d}m"


# ---------------------------------------------------------------- commands

def cmd_create(args: argparse.Namespace) -> None:
    root = root_dir(args)
    base = re.sub(r"[^a-z0-9]+", "-", args.name.lower()).strip("-")[:40] or "problem"
    job_id, n = base, 2
    while state_dir(root, job_id).exists() or docs_dir(root, job_id).exists():
        job_id, n = f"{base}-{n}", n + 1
    layout = args.layout if args.layout != "auto" else detect_layout(root)
    state_dir(root, job_id).mkdir(parents=True)
    docs_dir(root, job_id).mkdir(parents=True)
    job = {
        "id": job_id, "title": args.name, "stage": "intake", "round": 1, "version": 1,
        "kind": None, "difficulty": None, "layout": layout, "created": now(), "history": [],
    }
    if layout == "existing":
        write_baseline(root, job, first=True)  # what was already there before the job
        job["own_tmp_tests"] = list(manifest(root, tmp_tests(root)))  # the user's files: never deleted
    (docs_dir(root, job_id) / ADJUSTMENTS).write_text(
        f"# Adjustments: {args.name}\n\nEvery change after the first implementation: what changed, why it was "
        "needed, and why it was not right the first time.\n", encoding="utf-8")
    save(root, job)
    install_dashboard(root)
    ignore_tmp_tests(root)
    out = paths(root, job)
    if not args.no_hook:
        out["pre_commit_hook"] = install_hook(root)
    print(json.dumps(out, indent=2))


def ignore_tmp_tests(root: Path) -> None:
    """Keep temporary tests out of git through .git/info/exclude, so the repo's .gitignore is untouched."""
    pattern = f"{CONFIG['tmp_test_prefix']}*.py"
    git = shutil.which("git")
    code, out = run_quiet([git, "rev-parse", "--git-path", "info/exclude"], root) if git else (1, "")
    if code != 0:
        return  # no git, or not a git repo
    exclude = root / out.strip()
    text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if pattern not in text.splitlines():
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as f:
            f.write(("" if not text or text.endswith("\n") else "\n") + pattern + "\n")


def delete_tmp_tests(root: Path, job: dict[str, Any]) -> list[str]:
    """Remove the agents' temporary tests; files that were there before the job stay."""
    gone = [rel for rel in manifest(root, tmp_tests(code_root(root, job))) if rel not in job.get("own_tmp_tests", [])]
    for rel in gone:
        (root / rel).unlink()
    return gone


def install_hook(root: Path) -> str:
    """A git pre-commit hook that refuses test changes cf-arbiter has not reviewed. A hook that was
    already there is kept as pre-commit.before-factory and runs first."""
    if not (root / ".git").is_dir():
        return "not installed: no .git folder"
    hooks = root / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    hook, before = hooks / "pre-commit", hooks / "pre-commit.before-factory"
    if hook.exists() and HOOK_MARK not in hook.read_text(encoding="utf-8", errors="replace"):
        if before.exists():
            return f"not installed: both {hook.name} and {before.name} already exist"
        os.replace(hook, before)
    py = Path(sys.executable).as_posix()
    hook.write_text(
        f"#!/bin/sh\n{HOOK_MARK}: refuse commits of test changes that cf-arbiter has not reviewed\n"
        'hooks="$(dirname "$0")"\n'
        'if [ -f "$hooks/pre-commit.before-factory" ]; then\n'
        '  "$hooks/pre-commit.before-factory" "$@" || exit $?\n'
        "fi\n"
        f'PY="{py}"\n'
        '[ -x "$PY" ] || PY="$(command -v python || command -v python3)"\n'
        f'"$PY" "{(SCRIPTS / "job.py").as_posix()}" precommit\n', encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    return str(hook)


def detect_layout(root: Path) -> str:
    """'existing' when the workspace root already holds a project (its code stays where it is)."""
    return "existing" if any((root / m).exists() for m in CONFIG["existing_markers"]) else "new"


DASHBOARD_PORT = 8765


def install_dashboard(root: Path) -> Path:
    """Copy the dashboard page into <root>/factory/ (refreshes it if the template changed)."""
    src = SCRIPTS.parent / "dashboard.html"
    dst = root / "factory" / "dashboard.html"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.exists() and sha256(src) != sha256(dst):
        dst.write_bytes(src.read_bytes())
    return dst


def dashboard_port(root: Path, first: int) -> int:
    """The first port from `first` that is free, or already serves this workspace's dashboard."""
    marker = root / "factory" / "dashboard-root.txt"
    marker.write_text(str(root), encoding="utf-8")
    for port in range(first, first + 100):
        with socket.socket() as s:
            s.settimeout(1)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/factory/{marker.name}", timeout=1) as r:
                if r.read().decode("utf-8", "replace") == str(root):
                    return port
        except (OSError, http.client.HTTPException):
            continue
    raise Refused(f"no free port from {first} to {first + 99}")


def cmd_dashboard(args: argparse.Namespace) -> None:
    """Install the dashboard and a .claude/launch.json entry for the app's browser pane."""
    root = root_dir(args)
    install_dashboard(root)
    launch = root / ".claude" / "launch.json"
    data: dict[str, Any] = {"version": "0.0.1", "configurations": []}
    if launch.exists():
        data = json.loads(launch.read_text(encoding="utf-8"))
    configs = data.setdefault("configurations", [])
    name = "code-factory-dashboard"
    old = next((c for c in configs if c.get("name") == name), None)
    port = dashboard_port(root, int(old["port"]) if old else DASHBOARD_PORT)
    if not old or old["port"] != port:
        data["configurations"] = [c for c in configs if c is not old] + [{
            "name": name, "runtimeExecutable": "python", "port": port,
            "runtimeArgs": ["-m", "http.server", str(port), "--bind", "127.0.0.1"]}]
        launch.parent.mkdir(parents=True, exist_ok=True)
        launch.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "launch_config": name,
        "serve": f"python -m http.server {port} --bind 127.0.0.1   (from {root})",
        "url": f"http://127.0.0.1:{port}/factory/dashboard.html",
    }, indent=2))


def paths(root: Path, job: dict[str, Any]) -> dict[str, Any]:
    sd, dd = code_root(root, job), docs_dir(root, job["id"])
    out: dict[str, Any] = {
        "job": job["id"],
        "layout": job.get("layout") or "new",
        "job_folder": str(dd),
        "state_folder": str(state_dir(root, job["id"])),
        "solution_folder": str(sd),
        "brief_file": str(dd / "brief.md"),
    }
    if services(job):
        out["services"] = {s["name"]: str(svc_dir(root, job, s)) for s in services(job)}
    return out


def arbiter_step(root: Path, job: dict[str, Any], header: str) -> dict[str, Any]:
    """What happens next for a test change or a test dispute: cf-arbiter decides, then the user (if
    it sent the case to them), then approve-tests or reject-tests applies the decision."""
    dd = docs_dir(root, job["id"])
    arb = round_dir(root, job) / ARBITER
    subject = "change" if tests_changed(root, job) else "dispute"
    decision = arbiter_decision(root, job, subject)
    if decision == "TO-USER":
        return {"action": "ask-user", "show": "the test change and cf-arbiter's reasons", "file": str(arb),
                "then": f'add a "- User:" line to the last entry in {dd / ADJUSTMENTS}, then run '
                        f'python "{SCRIPTS / "job.py"}" approve-tests|reject-tests {job["id"]} --user'}
    if decision in ("APPROVED", "REJECTED"):
        cmd = "approve-tests" if decision == "APPROVED" else "reject-tests"
        return {"action": "run", "command": f'python "{SCRIPTS / "job.py"}" {cmd} {job["id"]}'}
    if subject == "change":
        what = (f"Test files changed after the baseline: {', '.join(changed_tests(root, job))}. The baseline "
                f"copies are in {state_dir(root, job['id']) / 'baseline-tests'}. Decide whether the change is "
                f"right. Write {arb} with 'DECISION: APPROVED|REJECTED|TO-USER', 'SUBJECT: change' and "
                f"'TESTS_SHA: {tests_sha(root, job)}'.")
    else:
        review = round_dir(root, job, job["round"] - 1) / "review.md"
        where = (f"the DISPUTE lines in {review}" if review.exists() and re.search(
            r"^DISPUTE: ", review.read_text(encoding="utf-8"), re.M) else f"the build-*.md files in {dd}")
        what = (f"A test is disputed (DISPUTE): read {where}. Decide whether the test is wrong. Write {arb} with "
                "'DECISION: APPROVED|REJECTED|TO-USER' and 'SUBJECT: dispute'; when approved, describe the exact "
                "test change for cf-test-writer.")
    prompt = f"{header} {what} Then add one entry to {dd / ADJUSTMENTS}."
    return {"action": "spawn", "subagent_type": "cf-arbiter", "model": model_for(job, "arbiter"), "prompt": prompt}


def cmd_next(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    stage = job["stage"]
    p = paths(root, job)
    dd = docs_dir(root, job["id"])
    out: dict[str, Any] = {"job": job["id"], "stage": stage, "round": job["round"]}
    header = (f"Job: {job['id']}. Job folder: {p['job_folder']}. Solution folder: {p['solution_folder']}. "
              f"Workspace root: {root}. Kind: {job.get('kind') or 'unknown'}. "
              f"Storage: {job.get('storage') or 'not decided'}. Deploy: {job.get('deploy') or 'not decided'}. "
              f"Shared rules (read them first): {SCRIPTS.parent / 'agent-rules.md'}. "
              f"Round: {job['round']}. Version: {job['version']}. Layout: {p['layout']}."
              + (" Service folders: " + ", ".join(f"{s['name']} ({s['type']}) at {svc_dir(root, job, s)}"
                                                  for s in services(job)) + "." if services(job) else ""))
    ctx: list[str] = []
    if is_existing(job):
        ctx.append("EXISTING REPO: the solution folder is the workspace root, which already holds a project. "
                   "Preserve its structure: keep each service in the folder it already has, follow the repo's "
                   "own conventions, tooling, test layout and docs (read its CLAUDE.md / AGENTS.md / README.md "
                   "first), change only what this job needs, and never move, rename or reformat existing "
                   f"files. The gate runs the repo's own commands from {dd / CHECKS_FILE}.")
    if stage == "intake":
        ctx.append(f"Default stack: {CONFIG['default_stack']}.")
        notes = sorted(dd.glob("answers-*.md"), key=lambda q: int(q.stem.split("-")[1]))
        if notes:
            ctx.append(f"The user's latest reply to your questions or plan: {notes[-1]}")
    if stage in ("intake", "spec", "review"):
        ctx.append(f"Domain checklists (input variants and paths per kind of app): {SCRIPTS.parent / 'checklists'}.")
    if job.get("change_request") and stage in ("intake", "spec", "tests", "build", "review", "report"):
        ctx.append(f"This version implements the change request in {job['change_request']}.")
    if stage in ("build", "fix") and job["round"] > 1:
        for n in range(job["round"] - 1, job.get("cycle_round", 0), -1):  # a round may have stopped before its gate
            reports = [r for f in ("checks.md", "review.md", "package.md")
                       if (r := round_dir(root, job, n) / f).exists()]
            if reports:
                ctx += [f"Fix what {r} reports." for r in reports if not first_line(r).endswith("PASS")]
                break
    if job.get("user_note") and stage in ("spec", "tests", "build", "fix"):
        ctx.append(f"The user decided how to continue: read {job['user_note']} and follow it.")
    if stage == "tests":
        ctx.append(f'When everything is written, run: python "{SCRIPTS / "job.py"}" --root "{root}" check-tests '
                   f"{job['id']}. Fix what it refuses before you reply.")
    if stage == "rescan":
        diff = write_diff(root, job)
        ctx.append("RESCAN: the code or a decision changed outside the factory. Follow 'Rescan' in your rules. "
                   + (f"Changes since the last review: {diff}. " if diff else "No copy of the reviewed code or no "
                      "change in it: use git log and the note. ")
                   + (f"The user's note: {job['rescan_note']}." if job.get("rescan_note") else ""))
    if stage == "fix":
        ctx.append(f"FIX: do the small fix described in {job['fix']['task']}. Follow 'Small fix' in your rules. Report "
                   f"to {round_dir(root, job) / 'fix.md'} (first line 'STATUS: READY' or 'STATUS: BLOCKED').")
    if stage == "audit":
        ctx.append("FULL REVIEW on the user's request: read all the current code, whatever earlier reviews said. "
                   "The user picks which findings to fix, so list every one, most important first.")
    if stage == "docs":
        ctx.append(f"DOCS REQUEST: do only what {job['docs_request']} asks. Don't change code or tests.")
    if stage == "review" and is_recheck(job):
        diff = write_diff(root, job)
        last = next((r for n in range(job["round"] - 1, 0, -1)
                     if (r := round_dir(root, job, n) / "review.md").exists()), None)
        ctx.append("RECHECK: this version was reviewed before. Read only "
                   + (f"the changes since then ({diff}), " if diff else "")
                   + (f"the open findings in {last}, " if last else "")
                   + f"and {round_dir(root, job) / 'checks.md'}. Don't read the whole repo again.")
    if stage in ("build", "fix") and "gate_entries" in job:
        ctx.append(f"If you change code, add an entry for it to {dd / ADJUSTMENTS} (the format is in the shared "
                   "rules).")
    arb = round_dir(root, job) / ARBITER
    if stage == "tests" and job.get("dispute_decision") == "approved":
        ctx.append(f"cf-arbiter approved a test change for a dispute: apply exactly the change {arb} describes, "
                   "then set tests.md to STATUS: READY.")
    if stage == "build" and arbiter_headers(root, job)["SUBJECT"] == "dispute":
        ctx.append(f"cf-arbiter ruled on a test dispute in {arb}: read it. Fix the code, never the tests.")
    prompt = header + (" " + " ".join(ctx) if ctx else "")

    if tests_changed(root, job) or open_dispute(job):
        out.update(arbiter_step(root, job, header))
    elif stage == "build":
        spawns = []
        for s in services(job):
            if job.get("build_services") and s["name"] not in job["build_services"]:
                continue
            st = CONFIG["service_types"][s["type"]]
            spawns.append({"subagent_type": st["agent"], "model": model_for(job, st["model_key"]),
                           "prompt": f"{prompt} Service: {s['name']} ({s['type']}). "
                                     f"Service folder: {svc_dir(root, job, s)}."})
        out.update({"action": "spawn-parallel", "agents": spawns})
    elif stage == "fix":
        s = next(s for s in services(job) if s["name"] == job["fix"]["service"])
        st = CONFIG["service_types"][s["type"]]
        out.update({"action": "spawn", "subagent_type": st["agent"], "model": model_for(job, st["model_key"]),
                    "prompt": f"{prompt} Service: {s['name']} ({s['type']}). "
                              f"Service folder: {svc_dir(root, job, s)}."})
    elif stage in AGENT_FOR_STAGE:
        agent, key = AGENT_FOR_STAGE[stage]
        out.update({"action": "spawn", "subagent_type": agent, "model": model_for(job, key), "prompt": prompt})
        if stage == "review":
            out["on_pass"] = "done" if job.get("fix") else "report"
    elif stage == "gate":
        out.update({"action": "gate", "command": f'python "{SCRIPTS / "checks.py"}" {job["id"]}'})
    elif stage == "package":
        out.update({"action": "package", "command": f'python "{SCRIPTS / "checks.py"}" --package {job["id"]}',
                    "on_pass": "review" if job.get("review_next") else "done"})
    elif stage == "needs-info":
        out.update({"action": "ask-user", "show": "## Questions", "file": str(dd / "requirements.md")})
    elif stage == "approve-plan":
        out.update({"action": "ask-user", "show": "plan.md, plus the assumptions in requirements.md",
                    "file": str(dd / "plan.md")})
    elif stage == "needs-human":
        out.update({"action": "ask-user", "file": str(dd / "decision.md")})
    elif stage == "done" and job.get("repackage"):
        out.update({"action": "start-package", "command": f'python "{SCRIPTS / "job.py"}" package {job["id"]}'})
    else:
        out.update({"action": "stop", "walkthrough": str(dd / WALKTHROUGH), "readme": str(root / "README.md")})
    print(json.dumps(out, indent=2))


def cmd_advance(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    reviewed = job["stage"] in ("review", "audit")
    check_and_move(root, job, args.stage)
    if reviewed:
        take_snapshot(root, job)
    save(root, job)
    print(f"{job['id']}: now at stage '{job['stage']}' (round {job['round']})")
    if job["stage"] == "done":
        add_cost(root, job)
        gone = delete_tmp_tests(root, job)
        if gone:
            print(f"deleted {len(gone)} temporary test file(s): {', '.join(gone)}")


def start_cycle(job: dict[str, Any]) -> None:
    """A new piece of work on a finished job: its own round, round limit and clock."""
    job["round_base"] = job["cycle_round"] = job["round"]
    job["round"] += 1
    job["cycle_at"] = now()
    for key in ("failed_gate", "build_services", "user_note"):
        job.pop(key, None)


def add_cost(root: Path, job: dict[str, Any]) -> None:
    """Add '- Cost:' to the ADJUSTMENTS.md entries of this cycle (the ones that have none yet)."""
    entries = adjustment_entries(root, job)
    if all("\n- Cost:" in e for e in entries):
        return
    new = sum("\n- Cost:" not in e for e in entries)
    if "cycle_at" in job:
        rounds, start, end = job["round"] - job.get("cycle_round", 0), job["cycle_at"], now()
    else:  # the first build is not rework: count from its first finished gate to the last passed one
        start = job.get("rework_at", now())
        rounds, end = job["round"] - job.get("rework_round", job["round"]), max(start, job.get("passed_at", now()))
    secs = (dt.datetime.fromisoformat(end) - dt.datetime.fromisoformat(start)).total_seconds()
    cost = "- Cost: " + (f"{rounds} extra round{'' if rounds == 1 else 's'}, {fmt_secs(secs)}"
                         if rounds else "no extra round") + (f" (for the {new} changes together)" if new > 1 else "")
    p = docs_dir(root, job["id"]) / ADJUSTMENTS
    head = p.read_text(encoding="utf-8").split("\n## ", 1)[0].rstrip("\n")
    p.write_text(head + "\n\n" + "\n\n".join(
        e.rstrip("\n") + ("" if "\n- Cost:" in e else f"\n{cost}") for e in entries) + "\n", encoding="utf-8")


def copy_note(root: Path, job: dict[str, Any], prefix: str, src: str) -> Path:
    dd = docs_dir(root, job["id"])
    k = len(list(dd.glob(f"{prefix}-*.md"))) + 1
    dst = dd / f"{prefix}-{k}.md"
    dst.write_text(Path(src).read_text(encoding="utf-8"), encoding="utf-8")
    return dst


def cmd_answer(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] not in ("needs-info", "approve-plan"):
        raise Refused(f"job is at '{job['stage']}', not needs-info or approve-plan")
    dst = copy_note(root, job, "answers", args.file)
    log(job, job["stage"], "intake", f"user reply in {dst.name}")
    job["stage"] = "intake"
    save(root, job)
    print(f"{job['id']}: reply saved to {dst}; back to intake")


def cmd_approve(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] != "approve-plan":
        raise Refused(f"job is at '{job['stage']}', not approve-plan")
    job["_approved"] = True
    check_and_move(root, job, "spec")
    job["history"][-1]["note"] = "plan approved by user"
    save(root, job)
    print(f"{job['id']}: plan approved; now at stage 'spec'")


def cmd_followup(args: argparse.Namespace) -> None:
    """A change request: archive this version's docs and restart at intake."""
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] not in ("done", "needs-human"):
        raise Refused(f"change requests need a finished job; this one is at '{job['stage']}'")
    dst = copy_note(root, job, "feedback", args.file)
    dd = docs_dir(root, job["id"])
    archive = dd / "history" / f"v{job['version']}"
    archive.mkdir(parents=True, exist_ok=True)
    if is_existing(job):  # the red phase of the next version looks at tests changed from here on
        write_baseline(root, job, first=False)
        job.pop("tests_sha", None)
    for name in ("requirements.md", "plan.md", "design.md"):  # kept in place: intake and the spec writer edit them
        if (dd / name).exists():
            shutil.copy2(dd / name, archive / name)
    for name in ("briefing.md", "workplan.md", "tests.md", WALKTHROUGH, "decision.md", "rounds",
                 *[p.name for p in dd.glob("build*.md")], *[p.name for p in dd.glob("answers-*.md")]):
        if (dd / name).exists():
            os.replace(dd / name, archive / name)
    frm = job["stage"]
    for key in ("fix", "build_services", "user_note", "review_next"):
        job.pop(key, None)
    job.update({"version": job["version"] + 1, "round": 1, "disputes": 0, "round_base": 0, "cycle_round": 0,
                "cycle_at": now(), "size": None,
                "change_request": str(dst), "stage": "intake"})
    log(job, frm, "intake", f"change request {dst.name}")
    save(root, job)
    print(f"{job['id']}: change request saved to {dst}; version {job['version']} starts at intake "
          f"(previous docs in {archive})")


def cmd_rescan(args: argparse.Namespace) -> None:
    """Code or decisions changed outside the factory: bring the records up to date, then gate and review."""
    root = root_dir(args)
    job = done_job(root, args.job, "rescan")
    if not args.file and source_sha(root, job) == job.get("gate_source_sha"):
        raise Refused("nothing changed since the last gate; pass --file with a note to record a decision")
    note = copy_note(root, job, "feedback", args.file) if args.file else None
    start_cycle(job)
    job["rescan_note"] = str(note) if note else None
    job["stage"] = "rescan"
    log(job, "done", "rescan", "records follow the work done outside the factory")
    save(root, job)
    print(f"{job['id']}: round {job['round']} at stage 'rescan'")


def done_job(root: Path, job_id: str, command: str) -> dict[str, Any]:
    job = load(root, job_id)
    if job["stage"] != "done":
        raise Refused(f"{command} works on a done job; this one is at '{job['stage']}'")
    return job


def cmd_fix(args: argparse.Namespace) -> None:
    """A small fix: one builder writes a failing test and fixes the code; no intake, plan, spec or report."""
    root = root_dir(args)
    job = done_job(root, args.job, "fix")
    names = [s["name"] for s in services(job)]
    name = args.service or (names[0] if len(names) == 1 else "")
    if name not in names:
        raise Refused(f"say which service to fix: --service {'|'.join(names)}")
    unchanged_since_gate(root, job)
    note = copy_note(root, job, "feedback", args.file)
    start_cycle(job)
    job["fix"] = {"task": str(note), "service": name}
    job["stage"] = "fix"
    log(job, "done", "fix", f"small fix in {note.name}")
    save(root, job)
    print(f"{job['id']}: round {job['round']} at stage 'fix' ({name})")


def cmd_review(args: argparse.Namespace) -> None:
    """A full review of the current code; the user then picks what to fix."""
    root = root_dir(args)
    job = done_job(root, args.job, "review")
    start_cycle(job)
    job["stage"] = "audit"
    log(job, "done", "audit", "full review on request")
    save(root, job)
    print(f"{job['id']}: round {job['round']} at stage 'audit'")


def cmd_docs(args: argparse.Namespace) -> None:
    """A documentation request: the explainer does it; code and tests must stay as they are."""
    root = root_dir(args)
    job = done_job(root, args.job, "docs")
    note = copy_note(root, job, "feedback", args.file)
    job["docs_request"], job["docs_source"] = str(note), source_sha(root, job)
    job["stage"] = "docs"
    log(job, "done", "docs", f"docs request in {note.name}")
    save(root, job)
    print(f"{job['id']}: at stage 'docs'")


def cmd_regate(args: argparse.Namespace) -> None:
    """The user edited code by hand (no requirement change): run the gate and review again."""
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] not in ("review", "report", "done"):
        raise Refused(f"regate works after the gate has passed; this job is at '{job['stage']}'")
    frm = job["stage"]  # changed test files are reviewed by cf-arbiter before the gate runs
    start_cycle(job)
    job["stage"] = "gate"
    log(job, frm, "gate", "regate after the user's own code edits")
    save(root, job)
    print(f"{job['id']}: round {job['round']} at stage 'gate'")


def cmd_package(args: argparse.Namespace) -> None:
    """Optional container check on a finished job (not part of the default loop)."""
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] != "done":
        raise Refused(f"the package check runs on a done job; this one is at '{job['stage']}'")
    unchanged_since_gate(root, job)
    log(job, "done", "package", "user asked for the container check")
    job["stage"] = "package"
    save(root, job)
    print(f"{job['id']}: at stage 'package' (round {job['round']})")


def cmd_resume(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] != "needs-human":
        raise Refused(f"job is at '{job['stage']}', not needs-human")
    if args.stage not in TRANSITIONS["needs-human"] - {"rejected"}:
        raise Refused("resume to build, tests or spec")
    dst = copy_note(root, job, "feedback", args.file)
    job["round"] += 1  # keep counting so earlier rounds' reports stay; the round limit restarts here
    job["round_base"] = job["round"] - 1
    job.pop("failed_gate", None)  # the user decided what happens next
    job["disputes"] = 0
    job["user_note"] = str(dst)
    only_services(job, [])  # the decision may concern any of them
    job["stage"] = build_stage(job) if args.stage == "build" else args.stage
    log(job, "needs-human", job["stage"], f"human note {dst.name}")
    save(root, job)
    print(f"{job['id']}: resumed at {args.stage}; note in {dst}")


def cmd_restore(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    changed = changed_docs(root, job)
    for name in changed:
        bad = docs_dir(root, job["id"]) / name
        if bad.exists():  # keep what was written, for the user to look at
            shutil.copy2(bad, state_dir(root, job["id"]) / f"rejected-{name}")
        shutil.copy2(state_dir(root, job["id"]) / "locked" / name, bad)
    print(f"{job['id']}: restored {changed or 'nothing'}")


def cmd_check_tests(args: argparse.Namespace) -> None:
    """Lets the test writer find a refusal before it replies."""
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] != "tests":
        raise Refused(f"check-tests works in the tests stage; this job is at '{job['stage']}'")
    check_tests(root, job)
    print(f"{job['id']}: the tests are ready ({job['test_count']} Python tests)")


def cmd_approve_tests(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    subject = tests_decision(root, job, "APPROVED", args.user)
    who = "the user" if args.user else "cf-arbiter"
    if subject == "change":
        set_baseline(root, job)
        log(job, job["stage"], job["stage"], f"test change approved by {who}; new baseline")
    else:
        job["dispute_decision"] = "approved"
        log(job, "tests", "tests", f"test dispute approved by {who}; cf-test-writer applies it")
    save(root, job)
    print(f"{job['id']}: test {subject} approved by {who}")


def cmd_reject_tests(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    subject = tests_decision(root, job, "REJECTED", args.user)
    who = "the user" if args.user else "cf-arbiter"
    if subject == "change":
        put_back = restore_tests(root, job)
        log(job, job["stage"], job["stage"], f"test change rejected by {who}; baseline put back")
        print(f"{job['id']}: test change rejected by {who}; put back {put_back}")
    else:
        job.pop("open_dispute", None)
        job["stage"] = build_stage(job)
        log(job, "tests", job["stage"], f"test dispute rejected by {who}; the builders fix the code")
        print(f"{job['id']}: test dispute rejected by {who}; back to build")
    save(root, job)


def cmd_precommit(args: argparse.Namespace) -> None:
    """Git pre-commit hook: refuse a commit that holds test changes cf-arbiter has not reviewed."""
    root = root_dir(args)
    code, out = run_quiet(["git", "diff", "--cached", "--name-only"], root)
    staged = set(out.split()) if code == 0 else set()
    bad = sorted({rel for j in all_jobs(root) if j["stage"] in REVIEWED_STAGES | OPEN_STAGES
                  for rel in changed_tests(root, j)} & staged)
    if bad:
        raise Refused(f"these test files differ from the reviewed baseline: {bad}. Run 'job.py next <job>' so "
                      "cf-arbiter reviews them, or put them back")


def cmd_reject(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    log(job, job["stage"], "rejected", args.reason)
    job["stage"] = "rejected"
    save(root, job)
    print(f"{job['id']}: rejected")


def all_jobs(root: Path) -> list[dict[str, Any]]:
    jobs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / str(CONFIG["state_dir"])).glob("*/job.json")]
    return sorted(jobs, key=lambda j: j.get("updated", ""), reverse=True)


def cmd_status(args: argparse.Namespace) -> None:
    root = root_dir(args)
    if args.job:
        job = load(root, args.job)
        print(json.dumps({**job, "paths": paths(root, job)}, indent=2))
        return
    jobs = all_jobs(root)
    if not jobs:
        print(f"no jobs under {root / str(CONFIG['state_dir'])}")
        return
    print(f"{'JOB':<32} {'STAGE':<13} {'KIND':<10} {'DIFF':<7} {'ROUND':<6} {'VER':<4} UPDATED")
    for j in jobs:
        print(f"{j['id']:<32} {j['stage']:<13} {str(j.get('kind') or '-'):<10} "
              f"{str(j.get('difficulty') or '-'):<7} {j['round']:<6} {j['version']:<4} {j.get('updated', '')}")


def cmd_latest(args: argparse.Namespace) -> None:
    jobs = all_jobs(root_dir(args))
    if not jobs:
        raise Refused("no jobs yet")
    print(jobs[0]["id"])


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # refusal texts can contain non-ASCII tool output
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", help="workspace root (default: current directory)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name: str, fn: Any, *positional: str, **options: dict[str, Any]) -> None:
        s = sub.add_parser(name)
        for a in positional:
            if a.endswith("?"):
                s.add_argument(a[:-1], nargs="?")
            else:
                s.add_argument(a)
        for flag, kw in options.items():
            s.add_argument(f"--{flag}", **kw)
        s.set_defaults(fn=fn)

    add("create", cmd_create, "name", layout={"choices": ["auto", "new", "existing"], "default": "auto",
                                              "help": "existing = work in the repo already at the root "
                                                      "(auto-detected from project markers)"},
        **{"no-hook": {"action": "store_true", "help": "don't install the git pre-commit hook"}})
    add("next", cmd_next, "job")
    add("advance", cmd_advance, "job", "stage")
    add("approve", cmd_approve, "job")
    add("answer", cmd_answer, "job", file={"required": True})
    add("followup", cmd_followup, "job", file={"required": True})
    add("rescan", cmd_rescan, "job", file={})
    add("fix", cmd_fix, "job", file={"required": True}, service={})
    add("review", cmd_review, "job")
    add("docs", cmd_docs, "job", file={"required": True})
    add("regate", cmd_regate, "job")
    add("package", cmd_package, "job")
    add("resume", cmd_resume, "job", "stage", file={"required": True})
    add("restore", cmd_restore, "job")
    add("check-tests", cmd_check_tests, "job")
    add("approve-tests", cmd_approve_tests, "job", user={"action": "store_true"})
    add("reject-tests", cmd_reject_tests, "job", user={"action": "store_true"})
    add("precommit", cmd_precommit)
    add("reject", cmd_reject, "job", reason={"required": True})
    add("status", cmd_status, "job?")
    add("latest", cmd_latest)
    add("dashboard", cmd_dashboard)
    args = ap.parse_args()
    try:
        args.fn(args)
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    main()
