#!/usr/bin/env python3
"""Code-factory job state machine. The ONLY writer of job.json and progress.md.

Every stage move is checked against evidence files written by the agents in .factory/docs/<job>/
(requirements.md, plan.md, design.md, briefing.md, workplan.md, tests.md, build*.md, rounds/N/checks.md,
rounds/N/review.md, rounds/N/final.md, rounds/N/package.md, walkthrough.md) and README.md / AGENTS.md / CLAUDE.md in
the workspace root. If the evidence is missing or wrong, the move is refused (exit 3) and the
orchestrator must not work around it.

Usage (run from the workspace root, i.e. the folder Claude Code is open in):
  job.py create <name> [--layout L]    new job at stage "intake"; L = auto|new|existing (auto: an
                                       existing project at the root is worked on in place)
  job.py next <job>                    JSON: what the orchestrator does next
  job.py advance <job> <stage>         move a job, checking evidence
  job.py draft <job>                   while the user answers or approves: write design, tests and code from the
                                       recommended answers in .factory/draft/<job> (a new project's first version)
  job.py approve <job> [--drop-draft]  approve-plan -> spec, or -> tests when a finished draft still fits (only
                                       after the user approved)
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
  job.py check-tests <job> [--half H]  what the end of the tests stage checks, without moving the job
  job.py approve-tests <job> [--user]  apply cf-arbiter's (or the user's) approval of a test change or dispute
  job.py reject-tests <job> [--user]   apply a rejection: put the baseline tests back, or a dispute -> build
  job.py precommit                     git pre-commit hook: refuse staged test changes not yet reviewed
  job.py reject <job> --reason TEXT
  job.py status [job]                  table of jobs, or one job's details
  job.py latest                        id of the most recently updated job
  job.py dashboard                     install .factory/dashboard.html + .claude/launch.json entry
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
import draft  # noqa: E402  (scripts folder on sys.path first)
import document  # noqa: E402
import tasks  # noqa: E402
import testlist  # noqa: E402
from checks import prove  # noqa: E402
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
    code_sha,
    design_path,
    docs_dir,
    e2e_files,
    first_line,
    forbidden_hits,
    header_value,
    is_existing,
    is_test_file,
    items,
    kind_cfg,
    load_target,
    lock_docs,
    manifest,
    missing_entry,
    owner,
    pick_python,
    python_tests,
    read_breaks,
    round_dir,
    section,
    service_sha,
    services,
    sha256,
    source_sha,
    start_command,
    state_dir,
    svc_dir,
    table_rows,
    test_files,
    tests_manifest,
    tests_sha,
    tmp_tests,
    trace_problems,
    walk_files,
    workspace,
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
    "review": {"final", "report", "done", "build", "tests", "needs-human"},  # report, done: only without 'final'
    "final": {"report", "done", "build", "tests"},  # done: only a 'fix', which has no report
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

LIVE_STAGES = {"intake", "spec", "rescan", "fix", "audit", "docs", "tests", "build", "gate", "review", "final",
               "package", "report"}
# After the tests stage, a change to the test files waits for cf-arbiter (and maybe the user).
REVIEWED_STAGES = {"build", "gate", "review", "final", "report", "done", "package", "audit", "docs"}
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
    if not p.exists() and (root / "factory/jobs" / job_id).is_dir():
        raise Refused(f"job '{job_id}' was made by an older factory. To go on with it, move factory/jobs/{job_id} to "
                      f".factory/jobs/{job_id}, docs/{job_id} to .factory/docs/{job_id}, docs/TEST_MAP.md to "
                      f".factory/TEST_MAP.md, and rename its ADJUSTMENTS.md to {ADJUSTMENTS}")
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


def after_review(job: dict[str, Any]) -> str:
    """Where a passed review goes. An existing repo's own commands already ran all its tests at the gate."""
    return after_final(job) if is_existing(job) else "final"


def after_final(job: dict[str, Any]) -> str:
    return "done" if job.get("fix") else "report"


def build_files(root: Path, job: dict[str, Any]) -> dict[Path, str]:
    """The reports this build stage waits for, each with its service. Builders that fix independent tasks of one
    service at the same time have a report each."""
    dd = docs_dir(root, job["id"])
    out: dict[Path, str] = {}
    for s in services(job):
        groups = job.get("groups", {}).get(s["name"], [])
        names = [f"build-{s['name']}.r{job['round']}-{k}.md" for k in range(1, len(groups) + 1)]
        out |= {dd / n: s["name"] for n in names or [f"build-{s['name']}.md"]}
    return out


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
    """From here on, a change to this code needs a HISTORY.md entry (whether the gate passed or not)."""
    job["gate_entries"] = len(adjustment_entries(root, job))
    job["gated_sha"] = source_sha(root, job)
    job["gated_services"] = {s["name"]: service_sha(root, job, s) for s in services(job)}
    if "rework_at" not in job:
        job["rework_at"], job["rework_round"] = now(), job["round"]


def write_decision(dd: Path, reports: list[Path]) -> None:
    (dd / "decision.md").write_text("NEEDS-HUMAN\n\n" + "\n\n".join(
        f"# {p.name}\n\n{p.read_text(encoding='utf-8')}" for p in reports), encoding="utf-8")


def forget_dispute(job: dict[str, Any]) -> None:
    for key in ("test_only", "disputed_in", "proved", "red_tests"):
        job.pop(key, None)


def dispute_round(root: Path, job: dict[str, Any], report: Path, test_only: bool) -> None:
    """After bump_round: remember where the DISPUTE lines are, and that only tests change (with the app as it is)."""
    job["disputed_in"] = report.resolve().relative_to(root.resolve()).as_posix()
    if test_only and not is_existing(job):
        job["test_only"] = code_sha(root, job)


def check_review_disputes(root: Path, job: dict[str, Any], review: Path) -> None:
    """Every named test has a DISPUTE line, and in a round for tests only each has the bug to put back."""
    named, lines = tasks.fix_tests(review)[0], tasks.disputes(review)
    missing = [n for n in named if n.startswith("test_") and n not in lines]
    if missing:
        raise Refused(f"review.md needs a line 'DISPUTE: <test> - <the input and what it must check>' for {missing}")
    if is_existing(job) or not tasks.only_tests(review):
        return
    broken, problem = read_breaks(root, job, lines)
    if problem:
        raise Refused(f"no code changes in this round, so the final check comes next: {problem}")
    unbroken = [n for n, line in lines.items() if n not in {b["test"] for b in broken} and "no break:" not in line]
    if unbroken:
        raise Refused(f"breaks.json needs the bug that {unbroken} must notice, or '(no break: <why>)' in the DISPUTE "
                      "line")


def prove_tests(root: Path, job: dict[str, Any]) -> None:
    """A test asked for by a review or the final check must be shown to notice its bug before it is locked."""
    if "disputed_in" not in job or is_existing(job) or job.get("proved") == source_sha(root, job):
        return
    report = root / job["disputed_in"]
    red = [n for n in tasks.fix_tests(report)[0] if n.startswith("test_")]
    broken: list[dict[str, str]] = []
    if job.get("test_only"):
        broken, problem = read_breaks(root, job)
        if problem:
            raise Refused(problem)
        broken = [b for b in broken if b["test"] in tasks.disputes(report)]
    problems = prove(root, job, red, broken) if red or broken else []
    if problems:
        raise Refused("a new test must notice its bug every time: " + "; ".join(problems))
    job["proved"], job["red_tests"] = source_sha(root, job), red


def bump_round(root: Path, job: dict[str, Any], frm: str, reason: str, to: str = "build",
               fix_in: list[str] | None = None) -> None:
    forget_dispute(job)
    only_services(job, fix_in or [])
    tasks.add(root, job, round_dir(root, job) / tasks.REPORTS[frm], fix_in or [])
    job["groups"] = {}
    if not job.get("fix"):
        tasks.plan(root, job, CONFIG["max_parallel_fixes"])
    job["round"] += 1
    if job["round"] - job.get("round_base", 0) > CONFIG["max_rounds"]:  # counted since the last resume
        job["stage"] = "needs-human"
        log(job, frm, "needs-human", f"round limit {CONFIG['max_rounds']} reached: {reason}")
        last = round_dir(root, job, job["round"] - 1)
        found = [f"\n# Open findings: rounds/{last.name}/{p.name}\n\n{p.read_text(encoding='utf-8')}"
                 for p in (last / "checks.md", last / "review.md", last / "final.md", last / "package.md")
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


def check_layout(plan: Path, job: dict[str, Any]) -> None:
    """The user approves plan.md, so it must not promise a folder that the factory won't use."""
    name = services(job)[0]["name"]
    text = plan.read_text(encoding="utf-8") if plan.exists() else ""  # a draft may start before there is one
    if len(services(job)) == 1 and re.search(rf"(?<![\w/.-]){re.escape(name)}/", text):
        raise Refused(f"plan.md puts the code in '{name}/', but a single service lives at the workspace root "
                      "(app/, tests/): correct the plan")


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


TEST_LIMITS = re.compile(r"(\d+) cases, (\d+) seconds, load check (yes|no)$", re.I)


def test_limits(req: Path) -> dict[str, Any]:
    """What the user agreed to spend on tests, so that it isn't found out in the middle of the build."""
    m = TEST_LIMITS.match(header_value(req, "TEST_LIMITS"))
    if not m:
        raise Refused("requirements.md needs 'TEST_LIMITS: <n> cases, <n> seconds, load check yes|no', as agreed "
                      "with the user")
    return {"cases": int(m.group(1)), "seconds": int(m.group(2)), "load": m.group(3).lower() == "yes"}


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
    if "test_plan" in job and not is_existing(job):
        job["bug_tests"] = testlist.later(test_files(root, job))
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
    """Every test decision needs a new HISTORY.md entry; a user decision, a '- User:' line in it."""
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


def measured_nfrs(root: Path, job: dict[str, Any]) -> set[str]:
    """The NFRs that the final check's load check covers."""
    if is_existing(job) or not load_check_wanted(root, job):
        return set()
    return {k for k, v in items(docs_dir(root, job["id"]) / "requirements.md", "NFR").items()
            if PERF_TOPIC.search(v) and PERF_NUMBER.search(v)}


def load_check_wanted(root: Path, job: dict[str, Any]) -> bool:
    return bool(job.get("limits", {}).get("load", True)) and has_perf_target(docs_dir(root, job["id"])
                                                                            / "requirements.md")


PYTEST_MARKS = {"slow", "parametrize", "usefixtures", "filterwarnings", "skip", "skipif", "xfail", "asyncio", "anyio",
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
    if any("mark.slow" in p.read_text(encoding="utf-8") for p in files):
        used.add("slow")
    unknown = sorted(t for t in used if not re.search(rf"[\"']{t}\b", registered))
    if unknown:
        raise Refused(f"feature tags not registered in tests/conftest.py: {unknown}")


def _files_before_job(root: Path, job: dict[str, Any]) -> set[str]:
    """The files an existing repo had before the job."""
    p = state_dir(root, job["id"]) / "baseline.json"
    return set(json.loads(p.read_text(encoding="utf-8"))["files"]) if p.exists() else set()


# The first version's tests are written by two agents at the same time. Each has its own files, its own report
# with a '## Map' table, and its own kinds of test.
HALVES = {"happy": ("test_example_", "test_api_"), "negative": ("test_edge_", "test_risk_")}
OTHER_FIXTURES = {  # defined by pytest or a plugin
    "request", "tmp_path", "tmp_path_factory", "monkeypatch", "capsys", "capfd", "caplog", "recwarn", "pytestconfig",
    "cache", "record_property", "self", "cls", "page", "context", "browser", "browser_name", "base_url", "new_context",
    "playwright", "anyio_backend", "event_loop", "httpx_mock", "respx_mock", "mocker", "benchmark"}


def half_report(root: Path, job: dict[str, Any], half: str) -> Path:
    return docs_dir(root, job["id"]) / f"tests-{half}.md"


def two_writers(job: dict[str, Any]) -> bool:
    return "early_build" in job and job["version"] == 1 and not job.get("draft_update")


def waiting_halves(root: Path, job: dict[str, Any]) -> list[str]:
    """The test writers that have not reported yet; [''] is a single writer."""
    if first_line(docs_dir(root, job["id"]) / "tests.md").startswith("STATUS: READY"):
        return []
    if not two_writers(job):
        return [""]
    return [h for h in HALVES if not first_line(half_report(root, job, h)).startswith("STATUS: READY")]


def merge_halves(root: Path, job: dict[str, Any]) -> None:
    """Both halves are ready: write tests.md and this job's section of the test map from them."""
    reports = {h: half_report(root, job, h) for h in HALVES}
    if not all(first_line(p).startswith("STATUS: READY") for p in reports.values()):
        return
    notes: list[str] = []
    rows: dict[str, tuple[str, list[str]]] = {}
    for half, p in reports.items():
        text = p.read_text(encoding="utf-8").strip().split("\n", 1)[-1]
        for key, feature, names in (r[:3] for r in table_rows(section(text, "## Map")) if len(r) >= 3):
            old = rows.get(key, (feature, []))
            rows[key] = (old[0], [*old[1], *[n.strip() for n in names.split(",") if n.strip() not in old[1]]])
        rest = re.sub(r"^## Map\b.*?(?=^## |\Z)", "", text, flags=re.M | re.S).strip()
        notes.append(f"# {'Happy path' if half == 'happy' else 'Edge cases and risks'}\n\n{rest}\n")
    (docs_dir(root, job["id"]) / "tests.md").write_text("STATUS: READY\n\n" + "\n".join(notes), encoding="utf-8")

    def order(key: str) -> tuple[str, int]:
        kind, _, n = key.partition("-")
        return kind, int(n) if n.isdigit() else 0
    table = "\n".join([f"## {job['id']}", "", "| Requirement | Feature | Tests |", "|---|---|---|",
                       *[f"| {k} | {rows[k][0]} | {', '.join(rows[k][1])} |" for k in sorted(rows, key=order)]]) + "\n"
    path = root / str(CONFIG["test_map"])
    text = path.read_text(encoding="utf-8") if path.exists() else "# Test map\n"
    old_section = re.search(rf"^## {re.escape(job['id'])}[ \t]*$.*?(?=^## |\Z)", text, re.M | re.S)
    path.write_text(text[:old_section.start()] + table + text[old_section.end():] if old_section
                    else text.rstrip() + "\n\n" + table, encoding="utf-8")


def check_half(root: Path, job: dict[str, Any], half: str) -> bool:
    """What one of the two test writers must deliver. True: the other one is ready too, so check everything."""
    report = half_report(root, job, half)
    if not first_line(report).startswith("STATUS: READY"):
        raise Refused(f"{report.name} must start with 'STATUS: READY'")
    if not table_rows(section(report.read_text(encoding="utf-8"), "## Map")):
        raise Refused(f"{report.name} needs '## Map' with the table Requirement | Feature | Tests")
    want = [p for p in HALVES[half] if p in kind_cfg(job)["test_prefixes"]]
    mine: list[Path] = []
    names: list[str] = []
    for p in test_files(root, job):
        if p.suffix != ".py":
            continue
        try:
            found = [t.name for t in python_tests(p) if t.name.startswith(HALVES[half])]
        except SyntaxError:
            continue  # the other writer may be in the middle of it
        names += found
        mine += [p] if found else []
    missing = [w for w in want if not any(n.startswith(w) for n in names)]
    plan: list[testlist.Row] = job.get("test_plan", [])
    if missing and not plan:
        raise Refused(f"no tests named {missing}*")
    if plan:
        need = [r for r in plan if r["group"] == half and job["kind"] == "backend"]  # else the UI may cover it
        check_test_list(testlist.problems(mine, plan, only=HALVES[half], need=need, extra=job.get("bug_tests", [])))
    check_feature_tags([p for p in mine if p not in e2e_files(root, job)])
    ruff_tests(root, mine)
    return not waiting_halves(root, job)


def check_test_list(problems: list[str]) -> None:
    if problems:
        raise Refused("the tests don't match the list the user approved ('## Tests' in plan.md): "
                      + "; ".join(problems))


def check_fixtures(files: list[Path]) -> None:
    """Every fixture a test asks for exists. The two test writers agree on them only through workplan.md, and the
    red phase can't show a missing one: it fails anyway."""
    defined = set(OTHER_FIXTURES)
    asked: dict[str, str] = {}
    for p in files:
        for f in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            marks = {ast.unparse(d.func if isinstance(d, ast.Call) else d).split(".")[-1]: d for d in f.decorator_list}
            if "fixture" in marks:
                named = [k.value.value for k in getattr(marks["fixture"], "keywords", [])
                         if k.arg == "name" and isinstance(k.value, ast.Constant)]
                defined.add(str(named[0]) if named else f.name)
            elif not f.name.startswith("test_") or "given" in marks or "patch" in marks:
                continue
            given = {n.strip() for d in f.decorator_list if isinstance(d, ast.Call) and d.args
                     and ast.unparse(d.func).endswith("parametrize") for c in ast.walk(d.args[0])
                     if isinstance(c, ast.Constant) and isinstance(c.value, str) for n in c.value.split(",")}
            optional = len(f.args.defaults)
            plain = [*f.args.posonlyargs, *f.args.args]
            for a in [*plain[:len(plain) - optional], *f.args.kwonlyargs]:
                if a.arg not in given:
                    asked.setdefault(a.arg, f"{p.name}: {f.name}")
    missing = {a: where for a, where in asked.items() if a not in defined}
    if missing:
        raise Refused(f"fixtures that no conftest.py or test file defines: {missing}. Use the ones workplan.md's "
                      "'## Test fixtures' names; the happy path writer adds a missing one to conftest.py")


def ruff_tests(root: Path, files: list[Path]) -> None:
    code, out = run_quiet([pick_python(root), "-m", "ruff", "check", "--no-cache", "--select", CONFIG["ruff_select"],
                           "--line-length", str(CONFIG["ruff_line_length"]), *[str(p) for p in files]], root)
    if code != 0:
        raise Refused(f"tests fail ruff; fix them before locking:\n{out[-1500:]}")


def check_tests(root: Path, job: dict[str, Any]) -> None:
    """What the test writer must deliver. Changes no test and only notes the red phase in job."""
    merge_halves(root, job)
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
    # With agreed limits, the final check sends the load itself, so a performance test would repeat it.
    perf = load_check_wanted(root, job) and (is_existing(job) or "limits" not in job)
    plan: list[testlist.Row] = job.get("test_plan", [])  # the user chose the tests, so no other kind is required
    prefixes = [*(["test_example_"] if plan else kind_cfg(job)["test_prefixes"]), *(["test_perf_"] if perf else [])]
    missing = [pre for pre in prefixes if not any(n.startswith(pre) for n in names)]
    if missing:
        raise Refused(f"no tests named {missing}* (found {len(names)} Python tests)")
    if plan:  # a test for a bug found later comes on top, after cf-arbiter's decision
        check_test_list(testlist.problems(all_files, plan, strict=not existing and "dispute_decision" not in job,
                                          extra=job.get("bug_tests", [])))
    # Not the browser tests (always run together), nor files an existing repo had before the job.
    old = _files_before_job(root, job) if existing else set()
    check_feature_tags([p for p in py_tests if p not in e2e_files(root, job)
                        and p.resolve().relative_to(root).as_posix() not in old])
    if not existing:
        check_fixtures([p for p in all_files if p.suffix == ".py"])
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

    ruff_tests(root, py_tests)

    # ATDD red phase: with no implementation yet, the Python tests must fail.
    if existing:
        red_phase_existing(root, job)
    elif any((svc_dir(root, job, s) / "app").exists() for s in svcs if s["type"] == "python"):
        job["red_phase"] = "skipped: implementation already exists (new baseline after a dispute or change request)"
    else:
        # Not the browser tests: they fail without a browser plugin anyway, which would prove nothing.
        unit = [str(p) for p in py_tests if p not in e2e]
        code, out = run_quiet([pick_python(root), "-B", "-m", "pytest", *unit, "-q", "-p", "no:cacheprovider"], sd)
        if code == 0:
            raise Refused("red phase failed: tests PASS without any implementation")
        job["red_phase"] = f"confirmed for Python tests (pytest exit {code}) at {now()}" + (
            "; UI and browser tests run from the first gate (the builders install the dependencies)"
            if any(s["type"] == "react" for s in svcs) else "")
    prove_tests(root, job)
    job["test_count"] = len(names)


def lock_tests(root: Path, job: dict[str, Any]) -> None:
    for half in HALVES:  # they are in tests.md now
        half_report(root, job, half).unlink(missing_ok=True)
    job.pop("draft_update", None)
    set_baseline(root, job)
    job.pop("open_dispute", None)
    job.pop("dispute_decision", None)
    job.pop("disputed_in", None)
    job.pop("proved", None)


# ---------------------------------------------------------------- early build

def early_parts(job: dict[str, Any]) -> list[tuple[dict[str, str], str]]:
    """(service, part) for each early builder; the part is '' when one builder does the whole service."""
    return [(s, part) for s in services(job) for part in job.get("parts", {}).get(s["name"], [""])]


def early_report(root: Path, job: dict[str, Any], svc: dict[str, str], part: str) -> Path:
    return docs_dir(root, job["id"]) / f"build-{svc['name']}{'.' + part if part else ''}.md"


def early_files(base: Path, job: dict[str, Any]) -> dict[str, str]:
    """The files a builder may own under base, with their hashes: no tests, no docs."""
    def test(p: Path) -> bool:
        rel = p.relative_to(base)
        return rel.parts[0] in ("e2e", "docs") or any(is_test_file(rel, s["type"]) for s in services(job))
    return manifest(base, [p for p in walk_files(base) if not test(p)])


def start_early_build(root: Path, job: dict[str, Any]) -> None:
    """Give the builders a copy of the code, so that the tests are still seen failing without the new code."""
    ws = workspace(root, job)
    shutil.rmtree(ws, ignore_errors=True)
    ws.mkdir(parents=True)
    files = early_files(root, job)
    for rel in files:
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, ws / rel)
    job["early_build"] = files


INTERFACE = re.compile(r"^```python[ \t]*\n# file: *(\S+)[ \t]*\n(.*?)^```", re.M | re.S)


def interface_files(root: Path, job: dict[str, Any]) -> dict[str, str]:
    """workplan.md's interfaces between the parts, as real files: path -> code. They must hold together before
    anybody builds against them."""
    text = (docs_dir(root, job["id"]) / "workplan.md").read_text(encoding="utf-8")
    m = re.search(r"^## Interfaces\b.*?(?=^## |\Z)", text, re.M | re.S)  # not section(): '# file:' is no heading
    files = dict(INTERFACE.findall(m.group(0) if m else ""))
    if job.get("parts") and not files:
        raise Refused("workplan.md '## Interfaces': parts are built at the same time, so give the code they share in "
                      "a ```python block that starts with '# file: <path>' (types, Protocols, errors)")
    for rel, code in files.items():
        if owner(root, job, root / rel) is None or root not in (root / rel).resolve().parents or ".." in rel \
                or not rel.endswith(".py"):
            raise Refused(f"workplan.md '## Interfaces': '{rel}' is not a Python file in a service folder")
        try:
            ast.parse(code)
        except SyntaxError as e:
            raise Refused(f"workplan.md '## Interfaces': {rel} does not parse: {e}") from e
        res = subprocess.run([pick_python(root), "-m", "ruff", "check", "--isolated", "--no-cache", "--select",
                              CONFIG["ruff_select"], "--line-length", str(CONFIG["ruff_line_length"]),
                              "--stdin-filename", rel, "-"], input=code, cwd=root, capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
        if res.returncode != 0:
            raise Refused(f"workplan.md '## Interfaces': {rel} fails ruff:\n{(res.stdout + res.stderr)[-1500:]}")
    return files


def write_interfaces(root: Path, job: dict[str, Any], files: dict[str, str]) -> None:
    for rel, code in files.items():
        p = workspace(root, job) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(code, encoding="utf-8")
    job["interfaces"] = list(files)


def take_early_build(root: Path, job: dict[str, Any]) -> str:
    """Copy the early build to the workspace root. Returns the next stage."""
    reports = [early_report(root, job, s, part) for s, part in early_parts(job)]
    waiting = [p.name for p in reports if not first_line(p).startswith(("STATUS: READY", "STATUS: BLOCKED"))]
    if waiting:
        raise Refused(f"the code is being built at the same time; not finished yet: {waiting}")
    ws, before = workspace(root, job), job["early_build"]
    built, current = early_files(ws, job), early_files(root, job)
    changed = [rel for rel in sorted({*built, *before}) if built.get(rel) != before.get(rel)]
    both = [rel for rel in changed if current.get(rel) not in (before.get(rel), built.get(rel))]
    if both:
        raise Refused(f"changed by a builder (in {ws}) and in the workspace root too: {both}. Ask the user which "
                      "version to keep and put that one in both places")
    for rel in changed:
        if rel in built:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ws / rel, root / rel)
        else:
            (root / rel).unlink(missing_ok=True)
    job.pop("early_build")
    blocked = [p for p in reports if first_line(p).startswith("STATUS: BLOCKED")]
    if blocked:
        write_decision(docs_dir(root, job["id"]), blocked)
        return "needs-human"
    job["first_run"] = True  # the code meets the tests for the first time at the gate
    return "gate"


def builder_spawns(root: Path, job: dict[str, Any], prompt: str) -> list[dict[str, Any]]:
    """One builder per service with work, or several when its open tasks share no file."""
    out: list[dict[str, Any]] = []
    for s in services(job):
        if job.get("build_services") and s["name"] not in job["build_services"]:
            continue
        st = CONFIG["service_types"][s["type"]]
        open_tasks = {t["id"]: t for t in tasks.of_service(root, job, s["name"])}
        listed = docs_dir(root, job["id"]) / "TASKS.md"
        base = f"{prompt} Service: {s['name']} ({s['type']}). Service folder: {svc_dir(root, job, s)}."
        groups = job.get("groups", {}).get(s["name"], [])
        prompts = [base + (f" Tasks: {', '.join(open_tasks)} in {listed}." if open_tasks else "")]
        if groups:
            reports = [p for p, name in build_files(root, job).items() if name == s["name"]]
            prompts = [f"{base} PARALLEL FIX. Tasks: {', '.join(ids)} in {listed}. Other builders do the other tasks "
                       "in this folder right now. Follow 'Parallel fix' in your rules. Your files: "
                       f"{', '.join(dict.fromkeys(f for i in ids for f in open_tasks[i]['files']))}. "
                       f"Report to {report}." for ids, report in zip(groups, reports, strict=True)
                       if not first_line(report).startswith("STATUS: ")]
        out += [{"subagent_type": st["agent"], "model": model_for(job, st["model_key"]), "prompt": p}
                for p in prompts]
    return out


def early_spawns(root: Path, job: dict[str, Any], prompt: str) -> list[dict[str, Any]]:
    """The early builders that have not reported yet."""
    ws = workspace(root, job)
    out: list[dict[str, Any]] = []
    for s, part in early_parts(job):
        report = early_report(root, job, s, part)
        if first_line(report).startswith("STATUS: "):
            continue
        st = CONFIG["service_types"][s["type"]]
        log_it = (f" Add an entry for your change to {docs_dir(root, job['id']) / ADJUSTMENTS} (the format is in the "
                  "shared rules).") if "gate_entries" in job else ""
        out.append({"subagent_type": st["agent"], "model": model_for(job, st["model_key"]), "prompt": (
            f"{prompt} EARLY BUILD: the acceptance tests are being written at the same time, so there are none to "
            f"read or run. Follow 'Early build' in your rules. Write code only in {ws}: it stands for the workspace "
            f"root, with the same relative paths. Service: {s['name']} ({s['type']}). "
            f"Service folder: {ws / s['path']}."
            + (f" Part: {part}. Other builders write the other parts of this service in the same folder right now: "
               f"do only '### Task: {s['name']}/{part}' of workplan.md and touch only its files." if part else "")
            + (f" The interfaces are there already and fixed: {', '.join(job['interfaces'])}. Import them, never "
               "change them." if job.get("interfaces") else "")
            + f" Report to {report}.{log_it}")})
    return out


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

def read_requirements(root: Path, job: dict[str, Any]) -> None:
    """What requirements.md's header lines say about the app."""
    dd = docs_dir(root, job["id"])
    req = dd / "requirements.md"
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
    if not is_existing(job):
        job["limits"] = test_limits(req)
        check_layout(dd / "plan.md", job)
    read_test_list(root, job)


def read_test_list(root: Path, job: dict[str, Any]) -> None:
    dd = docs_dir(root, job["id"])
    job["test_plan"], problem = testlist.approved(dd / "plan.md", list(items(dd / "requirements.md", "FR")),
                                                  job.get("limits", {}).get("cases"))
    if problem:
        raise Refused(problem)
    if not is_existing(job) and job.get("kind") == "fullstack":  # check_tests demands both kinds
        missing = [m for m in ("(screen)", "(browser)") if not any(m in t["name"] for t in job["test_plan"])]
        if missing:
            raise Refused(f"plan.md '## Tests': a full-stack app needs at least one test marked {missing} in its name")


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
            job["domain"] = check_clear(root, job, req)
            read_requirements(root, job)
            check_skipped(dd / "plan.md")

    elif frm == "approve-plan":
        if to == "spec" and not job.pop("_approved", False):
            raise Refused("use 'job.py approve <job>' after the user approves the plan")
        read_test_list(root, job)  # the user may have edited plan.md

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
        check_decisions(root, job)
        check_workplan(dd / "workplan.md", job)
        if is_existing(job):
            check_checks_json(dd / CHECKS_FILE, job)
        check_agent_docs(root, job)
        if not is_existing(job):
            check_final_inputs(root, job)
            files = interface_files(root, job)
            if job.get("draft_update"):
                update_draft_work(root, job)
                write_interfaces(root, job, files)
            # After a 'resume' there are builder reports already: the usual order, tests and then code.
            elif not list(dd.glob("build*.md")):
                start_early_build(root, job)
                write_interfaces(root, job, files)

    elif frm == "tests":
        if job.get("draft"):
            raise Refused("a draft stops here: the user approves the plan first, then 'job.py approve' takes it over")
        check_tests(root, job)
        if "early_build" in job:
            to = take_early_build(root, job)
        elif job.get("test_only"):
            to = "gate"  # the app is as it was reviewed: there is nothing to build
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
        texts_of = build_files(root, job)
        texts = {p: p.read_text(encoding="utf-8") if p.exists() else "" for p in texts_of}
        if to == "gate":
            not_ready = [p.name for p, t in texts.items() if not t.lstrip().startswith("STATUS: READY")]
            if not_ready:
                raise Refused(f"not READY yet: {not_ready}")
            notes = [tasks.note(p) for p in texts if job.get("groups", {}).get(texts_of[p])]
            problems = [problem for _, problem in notes if problem]
            if problems and "gate_entries" in job:
                raise Refused("; ".join(problems))
            if tests_sha(root, job) != job.get("tests_sha"):
                raise Refused("test files differ from the baseline; builders may not edit tests. Run "
                              f"'job.py next {job['id']}': cf-arbiter reviews the change")
            if f"{source_sha(root, job)}:{job.get('tests_sha')}" == job.get("failed_gate"):
                raise Refused("the code and tests are exactly what failed the last gate: change the code, or "
                              "raise a DISPUTE (STATUS: BLOCKED) when a test is wrong or flaky")
            add_entries(root, job, [e for e, _ in notes if e])
            job["groups"] = {}
        elif to == "tests":
            if not any(t.lstrip().startswith("STATUS: BLOCKED") and "DISPUTE:" in t for t in texts.values()):
                raise Refused("moving back to tests needs a build file with 'STATUS: BLOCKED' and a 'DISPUTE:' line")
            if too_many_disputes(dd, job):
                to = "needs-human"
            else:  # the builders that are READY stay ready
                only_services(job, list(dict.fromkeys(
                    texts_of[p] for p in texts if not texts[p].lstrip().startswith("STATUS: READY"))))
                add_entries(root, job, [e for p in texts if job.get("groups", {}).get(texts_of[p]) and p.exists()
                                        and (e := tasks.note(p)[0])])
                job["groups"] = {}  # one builder does what is left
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
            job.pop("first_run", None)
            gate_finished(root, job)
            tasks.tick(root, job)
            job["passed_at"], job["passed_round"] = now(), job["round"]
            if job.get("test_only") == code_sha(root, job):
                to = after_review(job)  # only proven tests changed, and cf-arbiter approved them
            elif job.get("repackage"):  # a container problem found after the review would repeat it
                to, job["review_next"] = "package", True
        elif to == "build":
            if gate != "GATE: FAIL":
                raise Refused("gate -> build needs a 'GATE: FAIL' checks.md for this round")
            job["failed_gate"] = f"{header_value(checks, 'SOURCE_SHA')}:{header_value(checks, 'TESTS_SHA')}"
            if job.pop("first_run", False):  # built without the tests: still the first implementation
                job["round_base"] = job.get("round_base", 0) + 1
            else:
                gate_finished(root, job)
            bump_round(root, job, frm, f"gate failed in round {job['round']}",
                       fix_in=named_services(checks, "FAILED_IN"))
            return

    elif frm == "review":
        review = round_dir(root, job) / "review.md"
        verdict = first_line(review)
        if to in ("final", "report", "done"):
            if to != after_review(job):
                raise Refused(f"a passed review goes to '{after_review(job)}'"
                              + ("" if is_existing(job) else f" and then to '{after_final(job)}'"))
            if verdict != "VERDICT: PASS":
                raise Refused(f"review.md says '{verdict or 'missing'}'")
            miss = missing_headings(review, CONFIG["review_headings"])
            if miss:
                raise Refused(f"review.md is missing sections: {miss}")
            unchanged_since_gate(root, job)
            problem = read_breaks(root, job)[1] if to == "final" else ""
            if problem:
                raise Refused(problem)
        elif to == "build":
            if verdict != "VERDICT: CHANGES":
                raise Refused("review -> build needs 'VERDICT: CHANGES'")
            named, problem = tasks.fix_tests(review)
            if problem:
                raise Refused(problem)
            if named:
                raise Refused(f"the tests {named} come before the fix: advance to 'tests' (cf-arbiter, then the test "
                              "writer)")
            job["repackage"] = containers_asked(job)  # the containers must hold the final code
            bump_round(root, job, frm, f"review requested changes in round {job['round']}",
                       fix_in=named_services(review, "FIX_IN"))
            return
        elif to == "tests":  # a test that can't fail, or that forces test-only code
            text = review.read_text(encoding="utf-8") if review.exists() else ""
            if verdict != "VERDICT: CHANGES" or not re.search(r"^DISPUTE: ", text, re.MULTILINE):
                raise Refused("review -> tests needs 'VERDICT: CHANGES' and a 'DISPUTE: <test> - <why>' line")
            named, problem = tasks.fix_tests(review)
            if problem:
                raise Refused(problem)
            check_review_disputes(root, job, review)
            if not named and too_many_disputes(dd, job):  # a test for a new bug is no dispute of an old test
                job["stage"] = "needs-human"
                log(job, frm, "needs-human", "test dispute limit reached")
                return
            test_only = tasks.only_tests(review)
            job["repackage"] = containers_asked(job) and not test_only
            job["open_dispute"] = True
            job.pop("dispute_decision", None)
            bump_round(root, job, frm, f"review asks for a test in round {job['round']}", to="tests",
                       fix_in=named_services(review, "FIX_IN"))
            dispute_round(root, job, review, test_only)
            return
        elif to == "needs-human":  # builders can't fix a misread requirement; the user decides
            if verdict != "VERDICT: MISREAD":
                raise Refused("review -> needs-human needs 'VERDICT: MISREAD'")
            (dd / "decision.md").write_text(
                f"NEEDS-HUMAN\n\nThe reviewer found that the requirements misread the brief. See "
                f"rounds/{job['round']}/review.md, '## Independent check'.\n", encoding="utf-8")

    elif frm == "final":
        report = round_dir(root, job) / "final.md"
        result = first_line(report)
        if to in ("report", "done"):
            if to != after_final(job):
                raise Refused(f"a passed final check goes to '{after_final(job)}'")
            if result != "FINAL: PASS":
                raise Refused(f"final.md says '{result or 'missing'}'; run the final check first")
            if header_value(report, "SOURCE_SHA") != source_sha(root, job):
                raise Refused("the code changed after the final check ran; use 'job.py regate <job>'")
            unchanged_since_gate(root, job)
        else:
            if result != "FINAL: FAIL":
                raise Refused(f"final -> {to} needs 'FINAL: FAIL' in final.md")
            useless = bool(header_value(report, "DISPUTE"))
            if useless != (to == "tests"):
                raise Refused("final.md has a DISPUTE line, so it goes to 'tests' (cf-arbiter rules on it first)"
                              if useless else "final.md has no DISPUTE line, so it goes to 'build'")
            if useless and too_many_disputes(dd, job):
                job["stage"] = "needs-human"
                log(job, frm, "needs-human", "test dispute limit reached")
                return
            if useless:
                job["open_dispute"] = True
                job.pop("dispute_decision", None)
            failed_in = named_services(report, "FAILED_IN")
            job["repackage"] = containers_asked(job) and not (useless and not failed_in)
            bump_round(root, job, frm, f"final check failed in round {job['round']}", to=to, fix_in=failed_in)
            if useless:
                dispute_round(root, job, report, not failed_in)
            return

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
        ref = design_path(root, job).relative_to(root).as_posix()
        readme = root / "README.md"
        if not readme.exists() or ref not in readme.read_text(encoding="utf-8").replace("\\", "/"):
            raise Refused(f"README.md is missing or does not mention {ref}")
        if ".factory/" in readme.read_text(encoding="utf-8").replace("\\", "/"):
            raise Refused("README.md links to .factory/, which is not in git: readers won't have it")
        starts = [c for s in services(job) if not is_existing(job) and (c := start_command(root, job, s))]
        unshown = [c for c in starts if c not in readme.read_text(encoding="utf-8")]
        if unshown:
            raise Refused(f"README.md must show the start command that the final check ran: {unshown}")
        check_agent_docs(root, job, ref)
        checked = state_dir(root, job["id"]) / "locked" / "design.md"
        if checked.exists() and facts(checked) != facts(dd / "design.md"):
            raise Refused("the report may correct design.md's text, but not its START and LOAD lines or its list of "
                          f"failure modes, which were tested. They are in {checked}")
        # The guides are checked for content above: a correct one needs no rewrite.
        if walk.stat().st_mtime < job.get("report_started", 0):
            raise Refused(f"not updated in this report stage: ['{WALKTHROUGH}']; it describes the last round")
        unchanged_since_gate(root, job)
        document.render(root, job, measured_nfrs(root, job))
        if not is_existing(job) and (problem := document.copy_to_readme(root, job)):
            raise Refused(problem)
        tasks.tick(root, job, docs=True)

    if to != "rejected" and (frm in ("intake", "approve-plan", "spec", "tests", "docs", "rescan") or (
            to == "done" and frm != "report")):
        document.render(root, job, measured_nfrs(root, job) if to == "done" else None)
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


def add_entries(root: Path, job: dict[str, Any], entries: list[str]) -> None:
    """Number the entries of the parallel builders and put them in HISTORY.md."""
    p = docs_dir(root, job["id"]) / ADJUSTMENTS
    n = len(adjustment_entries(root, job))
    if entries:
        p.write_text(p.read_text(encoding="utf-8").rstrip("\n") + "\n" + "".join(
            f"\n## {n + i}. {e}" for i, e in enumerate(entries, 1)), encoding="utf-8")


def facts(design: Path) -> list[str]:
    """The parts of design.md that the tests and the final check used."""
    return [*re.findall(r"^(?:START|LOAD)\b.*$", design.read_text(encoding="utf-8"), re.M), *items(design, "FM")]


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


def check_clear(root: Path, job: dict[str, Any], req: Path) -> list[str]:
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
    unasked = [r[1] for r in answers if len(r) > 3 and "overrides the brief" in r[1].lower()
               and r[-1].strip().lower() != "user"]
    if unasked:
        raise Refused(f"a choice that overrides the brief needs the user's own answer, not a default: {unasked}" + ask)
    if answers:
        check_decisions(root, job)
    return domains


def check_decisions(root: Path, job: dict[str, Any]) -> None:
    p = design_path(root, job)
    entries = re.split(r"^(?=- )", document.decisions(p), flags=re.M)[1:]
    lacks = [e.splitlines()[0] for e in entries if "alternative" not in e.lower()]
    if not entries or lacks:
        raise Refused(f"{p.relative_to(root).as_posix()} needs '## Design decisions': a bullet for each decision with "
                      f"why it was made and '*Alternative:*'. Without an alternative: {lacks or 'no decisions at all'}")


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
    if not is_existing(job) and job["version"] == 1 and "## Test fixtures" not in text:
        raise Refused("workplan.md needs '## Test fixtures': the shared fixtures and feature tags (name, type, what it "
                      "gives), because two agents write the tests at the same time")
    job["parts"] = check_parts(text, job)


def check_parts(text: str, job: dict[str, Any]) -> dict[str, list[str]]:
    """'### Task: <service>/<part>': parts of one service that are built at the same time. They may not share
    a file. Returns the parts per service."""
    parts: dict[str, list[str]] = {}
    for name, part in re.findall(r"^### Task: ([a-z][a-z0-9-]*)/([a-z][a-z0-9-]*)[ \t]*$", text, re.M):
        parts.setdefault(name, []).append(part)
    owns: dict[str, list[str]] = {}
    for row in table_rows(section(text, "## File ownership")):
        owns.setdefault(row[-1].strip("` "), []).extend(p.strip("` ") for p in row[0].split(","))
    for name, mine in parts.items():
        if name not in [s["name"] for s in services(job)] or len(set(mine)) < 2:
            raise Refused(f"workplan.md: split a service of this job into two or more parts, or not at all: {name}")
        files = [(part, p) for part in mine for p in owns.get(f"{name}/{part}", [])]
        empty = [part for part in mine if part not in [f[0] for f in files]]
        shared = [f"{a} ({x}) and {b} ({y})" for i, (x, a) in enumerate(files) for y, b in files[i + 1:]
                  if x != y and (a == b or a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/"))]
        if empty or shared:
            raise Refused(f"workplan.md '## File ownership': parts of '{name}' without files: {empty}; files with two "
                          f"owners: {shared}. Parts are built at the same time and may not share a file")
    return parts


def check_final_inputs(root: Path, job: dict[str, Any]) -> None:
    """What the final check runs: each Python service's start command, and the load when speed has a target."""
    missing = [f"START {s['name']}: <command>" for s in services(job)
               if s["type"] == "python" and not start_command(root, job, s)]
    if missing:
        raise Refused(f"design.md '## Deployment' needs the README's start command on its own line: {missing}")
    if load_check_wanted(root, job) and not load_target(root, job):
        raise Refused("design.md '## Performance SLA' needs one line for the load check, e.g. "
                      'LOAD: {"method": "POST", "path": "/items", "body": {"name": "{n}"}, "per_second": 100}, '
                      'with "setup": [{"method": ..., "path": ..., "body": ...}] when it needs data first')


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
    rules = "".join(p.read_text(encoding="utf-8") for p in (claude_md, root / "AGENTS.md") if p.exists())
    if must_mention and claude_md.exists() and "/code-factory fix" not in rules:
        raise Refused("AGENTS.md or CLAUDE.md must say that code and test changes go through '/code-factory fix' or 'followup'")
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
    if job.get("draft_times"):
        begin, ready = (dt.datetime.fromisoformat(job["draft_times"][k]) for k in ("started", "ready"))
        lines.append(f"- **Draft (design, tests and code):** {begin:%H:%M:%S} to {ready:%H:%M:%S}, "
                     f"{fmt_secs((ready - begin).total_seconds())}, partly while waiting on you")
    lines += ["", "## Timeline", "", "| Stage | Started | Duration | Why it ended |", "|---|---|---|---|"]
    prev, stage = dt.datetime.fromisoformat(job["created"]), "intake"
    for e in job.get("history", []):
        at = dt.datetime.fromisoformat(e["at"])
        lines.append(f"| {stage} | {prev:%H:%M:%S} | {fmt_secs((at - prev).total_seconds())} | "
                     f"{str(e.get('note', '')).replace('|', '/')} |")
        prev, stage = at, e["to"]
    running = job["stage"] in LIVE_STAGES
    lines.append(f"| **{job['stage']}** | {prev:%H:%M:%S} | {'running' if running else '-'} | |")
    lines += ["", "## Rounds", "", "| Round | Gate | Review | Final | Package |", "|---|---|---|---|---|"]
    rounds_root = dd / "rounds"
    nums = sorted(int(p.name) for p in rounds_root.iterdir() if p.name.isdigit()) if rounds_root.exists() else []
    for n in nums:
        rd = rounds_root / str(n)
        lines.append(f"| {n} | {first_line(rd / 'checks.md') or '-'} | {first_line(rd / 'review.md') or '-'} | "
                     f"{first_line(rd / 'final.md') or '-'} | {first_line(rd / 'package.md') or '-'} |")
    if not nums:
        lines.append("| - | - | - | - | - |")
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
    (root / ".factory/.gitignore").write_text("*\n", encoding="utf-8")  # whatever the repo's own .gitignore says
    design_doc = f"docs/DESIGN-{job_id}.md" if (root / "docs/DESIGN.md").exists() else "docs/DESIGN.md"
    job = {
        "id": job_id, "title": args.name, "stage": "intake", "round": 1, "version": 1,
        "kind": None, "difficulty": None, "layout": layout, "created": now(), "history": [],
        "design_doc": design_doc,
    }
    if layout == "existing":
        write_baseline(root, job, first=True)  # what was already there before the job
        job["own_tmp_tests"] = list(manifest(root, tmp_tests(root)))  # the user's files: never deleted
    (docs_dir(root, job_id) / ADJUSTMENTS).write_text(
        f"# History: {args.name}\n\nEvery change after the first implementation: what changed, why it was "
        "needed, and why it was not right the first time.\n", encoding="utf-8")
    doc = design_path(root, job)
    doc.parent.mkdir(exist_ok=True)
    if not doc.exists():
        doc.write_text(document.start(args.name, job_id), encoding="utf-8")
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
    """Copy the dashboard page into <root>/.factory/ (refreshes it if the template changed)."""
    src = SCRIPTS.parent / "dashboard.html"
    dst = root / ".factory" / "dashboard.html"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.exists() and sha256(src) != sha256(dst):
        dst.write_bytes(src.read_bytes())
    return dst


def dashboard_port(root: Path, first: int) -> int:
    """The first port from `first` that is free, or already serves this workspace's dashboard."""
    marker = root / ".factory" / "dashboard-root.txt"
    marker.write_text(str(root), encoding="utf-8")
    for port in range(first, first + 100):
        with socket.socket() as s:
            s.settimeout(1)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/.factory/{marker.name}", timeout=1) as r:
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
        "url": f"http://127.0.0.1:{port}/.factory/dashboard.html",
    }, indent=2))


def paths(root: Path, job: dict[str, Any]) -> dict[str, Any]:
    sd, dd = code_root(root, job), docs_dir(root, job["id"])
    out: dict[str, Any] = {
        "job": job["id"],
        "layout": job.get("layout") or "new",
        "job_folder": str(dd),
        "design_document": str(design_path(root, job)),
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
        where = (f"the DISPUTE lines in {root / job['disputed_in']}" if "disputed_in" in job
                 else f"the build-*.md files in {dd}")
        what = (f"A test is disputed (DISPUTE): read {where}. Decide whether the test is wrong. Write {arb} with "
                "'DECISION: APPROVED|REJECTED|TO-USER' and 'SUBJECT: dispute'; when approved, describe the exact "
                "test change for cf-test-writer.")
    prompt = f"{header} {what} Then add one entry to {dd / ADJUSTMENTS}."
    return {"action": "spawn", "subagent_type": "cf-arbiter", "model": model_for(job, "arbiter"), "prompt": prompt}


def half_prompt(root: Path, job: dict[str, Any], prompt: str, half: str) -> str:
    if not half:
        return prompt
    mine = ", ".join(f"TC-{r['n']}" for r in job.get("test_plan", []) if r["group"] == half)
    return (prompt.replace(f"check-tests {job['id']}.", f"check-tests {job['id']} --half {half}.")
            + f" HALF: {half}. Another test writer does the other half right now: follow 'Two test writers' in your "
            f"rules. Report to {half_report(root, job, half)}, not to tests.md or the test map."
            + (f" Your tests of the approved list: {mine}." if mine else ""))


def draft_command(root: Path, job: dict[str, Any]) -> str:
    """What to run while the user reads: start the draft, or go on with it. '' when there is none to make."""
    ws = draft.draft_root(root, job["id"])
    if (state_dir(ws, job["id"]) / "job.json").exists():
        return f'python "{SCRIPTS / "job.py"}" --root "{ws}" next {job["id"]}'
    return "" if draft_refusal(root, job) else f'python "{SCRIPTS / "job.py"}" draft {job["id"]}'


def cmd_next(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    stage = job["stage"]
    p = paths(root, job)
    dd = docs_dir(root, job["id"])
    out: dict[str, Any] = {"job": job["id"], "stage": stage, "round": job["round"]}
    header = (f"Job: {job['id']}. Job folder: {p['job_folder']} (git-ignored, so a search may skip it; it holds: "
              f"{', '.join(sorted(f.name for f in dd.iterdir())) if dd.exists() else 'nothing'}). "
              f"Design document: {p['design_document']}. Test map: {root / str(CONFIG['test_map'])}. Solution folder: {p['solution_folder']}. "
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
            reports = [r for f in ("checks.md", "review.md", "final.md", "package.md")
                       if (r := round_dir(root, job, n) / f).exists()]
            if reports:
                ctx += [f"Fix what {r} reports." for r in reports if not first_line(r).endswith("PASS")]
                break
    if job.get("user_note") and stage in ("spec", "tests", "build", "fix"):
        ctx.append(f"The user decided how to continue: read {job['user_note']} and follow it.")
    corrections = [t["id"] for t in job.get("tasks", []) if not t["done"] and tasks.for_docs(t)]
    if stage == "report" and corrections:
        ctx.append(f"Also correct the documents as tasks {', '.join(corrections)} in {dd / 'TASKS.md'} say.")
    if job.get("draft"):
        ctx.append("DRAFT: the user is still answering intake's questions. Take the recommended option of every open "
                   "question and every proposed target in requirements.md as agreed; don't wait and don't ask. This is "
                   f"a copy of the project: write only under {root}.")
    if job.get("draft_update") and stage in ("spec", "tests"):
        old = state_dir(root, job["id"])
        ctx.append(f"DRAFT UPDATE: a draft was written from the recommended answers. {dd / 'draft-changes.md'} says "
                   "what the user decided differently. The files are there: change only what this touches"
                   + (f", see {old / 'design-changes.diff'}" if (old / "design-changes.diff").exists()
                      and stage == "tests" else "")
                   + ", and leave the rest as it is.")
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
                   + f"and {round_dir(root, job) / 'checks.md'}. Don't read the whole repo again."
                   + (f" Start your breaks.json from {last.parent / 'breaks.json'}: keep the breaks that still apply."
                      if last and (last.parent / "breaks.json").exists() else ""))
    if stage in ("build", "fix") and "gate_entries" in job:
        ctx.append(f"If you change code, add an entry for it to {dd / ADJUSTMENTS} (the format is in the shared "
                   "rules).")
    arb = round_dir(root, job) / ARBITER
    if stage == "tests" and job.get("dispute_decision") == "approved":
        ctx.append(f"cf-arbiter approved a test change for a dispute: apply exactly the change {arb} describes, "
                   "then set tests.md to STATUS: READY."
                   + (f" The check runs each new or changed test {CONFIG['proof_runs']} times against its bug: it must "
                      "fail every time." if "disputed_in" in job else ""))
    if stage in ("build", "fix") and job.get("red_tests"):
        ctx.append(f"These tests were just shown to fail on this code: {', '.join(job['red_tests'])}. Run them until "
                   "they pass, the slow ones too (the gate leaves those out).")
    if stage == "build" and arbiter_headers(root, job)["SUBJECT"] == "dispute":
        ctx.append(f"cf-arbiter ruled on a test dispute in {arb}: read it. Fix the code, never the tests.")
    prompt = header + (" " + " ".join(ctx) if ctx else "")

    if tests_changed(root, job) or open_dispute(job):
        out.update(arbiter_step(root, job, header))
    elif stage == "build":
        out.update({"action": "spawn-parallel", "agents": builder_spawns(root, job, prompt)})
    elif stage == "tests" and "early_build" in job:
        early = early_spawns(root, job, header + "".join(f" {c}" for c in ctx if "check-tests" not in c))
        writers = [{"subagent_type": AGENT_FOR_STAGE["tests"][0], "model": model_for(job, "tests"),
                    "prompt": half_prompt(root, job, prompt, half)} for half in waiting_halves(root, job)]
        if writers or early:
            out.update({"action": "spawn-parallel", "agents": [*writers, *early]})
        elif job.get("draft"):
            out.update({"action": "wait-approval"})
        else:
            out.update({"action": "run", "command": f'python "{SCRIPTS / "job.py"}" advance {job["id"]} build'})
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
            out["on_pass"] = after_review(job)
    elif stage == "gate":
        out.update({"action": "gate", "command": f'python "{SCRIPTS / "checks.py"}" {job["id"]}'})
    elif stage == "final":
        out.update({"action": "final", "command": f'python "{SCRIPTS / "checks.py"}" --final {job["id"]}',
                    "on_pass": after_final(job)})
    elif stage == "package":
        out.update({"action": "package", "command": f'python "{SCRIPTS / "checks.py"}" --package {job["id"]}',
                    "on_pass": "review" if job.get("review_next") else "done"})
    elif stage == "needs-info":
        out.update({"action": "ask-user", "show": "## Questions", "file": str(dd / "requirements.md")})
    elif stage == "approve-plan":
        out.update({"action": "ask-user", "show": "plan.md with its list of tests, plus the assumptions in requirements.md",
                    "file": str(dd / "plan.md")})
    elif stage == "needs-human":
        out.update({"action": "ask-user", "file": str(dd / "decision.md")})
    elif stage == "done" and job.get("repackage"):
        out.update({"action": "start-package", "command": f'python "{SCRIPTS / "job.py"}" package {job["id"]}'})
    else:
        out.update({"action": "stop", "walkthrough": str(dd / WALKTHROUGH), "readme": str(root / "README.md")})
    if stage in ("needs-info", "approve-plan") and (command := draft_command(root, job)):
        out["draft"] = command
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
    forget_dispute(job)
    for key in ("failed_gate", "build_services", "user_note"):
        job.pop(key, None)


def add_cost(root: Path, job: dict[str, Any]) -> None:
    """Add '- Cost:' to the HISTORY.md entries of this cycle (the ones that have none yet)."""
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
    job.pop("approved_at", None)
    log(job, job["stage"], "intake", f"user reply in {dst.name}")
    job["stage"] = "intake"
    save(root, job)
    print(f"{job['id']}: reply saved to {dst}; back to intake")


def draft_refusal(root: Path, job: dict[str, Any]) -> str:
    """Why this job gets no draft ('' when it may have one)."""
    if not CONFIG["early_start"]:
        return "early_start is off in config.json"
    if is_existing(job) or job["version"] > 1:
        return "a draft is only for the first version of a new project"
    if job["stage"] not in ("needs-info", "approve-plan"):
        return f"the user isn't being asked anything at stage '{job['stage']}'"
    return draft.refusal(docs_dir(root, job["id"]) / "requirements.md")


def project_files(root: Path, job: dict[str, Any]) -> list[Path]:
    """The project with the job's working documents, which are in an ignored folder."""
    test_map = root / str(CONFIG["test_map"])
    return [*walk_files(root), *walk_files(docs_dir(root, job["id"])), *([test_map] if test_map.exists() else [])]


def cmd_draft(args: argparse.Namespace) -> None:
    """Copy the project to .factory/draft/<job> and start there at spec, with the recommended answers as agreed."""
    root = root_dir(args)
    job = load(root, args.job)
    why = draft_refusal(root, job)
    if why:
        raise Refused(f"no draft: {why}")
    ws = draft.draft_root(root, job["id"])
    if (state_dir(ws, job["id"]) / "job.json").exists():
        raise Refused(f"there is a draft already in {ws}")
    shutil.rmtree(ws, ignore_errors=True)
    files = project_files(root, job)
    for p in files:
        dst = ws / p.relative_to(root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
    req = docs_dir(ws, job["id"]) / "requirements.md"
    req.write_text(re.sub(r"^DECISION:.*$", "DECISION: ACCEPT", req.read_text(encoding="utf-8"), count=1, flags=re.M),
                   encoding="utf-8")
    state_dir(ws, job["id"]).mkdir(parents=True)
    if design_path(root, job).exists():  # to tell the draft's own entries apart later
        shutil.copy2(design_path(root, job), state_dir(ws, job["id"]) / "DESIGN.md")
    copy = {**job, "stage": "spec", "draft": True, "draft_base": manifest(root, files), "created": now(),
            "history": [], "docs_lock": {}}
    try:
        read_requirements(ws, copy)
    except Refused:
        shutil.rmtree(ws, ignore_errors=True)
        raise
    lock_docs(ws, copy, "approve-plan")
    save(ws, copy)
    print(f"{job['id']}: draft started in {ws}; nothing in it reaches the project before the approval. "
          f"Next: {draft_command(root, job)}")


def take_draft(root: Path, job: dict[str, Any], ws: Path) -> str:
    """The plan is approved and job is at 'spec': take over what the draft has. Returns what happened."""
    old = load(ws, job["id"])
    dd, drafted = docs_dir(root, job["id"]), docs_dir(ws, job["id"])
    shape = draft.reshaped(drafted / "requirements.md", dd / "requirements.md")
    if shape:
        return f"draft dropped: the answers changed {', '.join(shape)}"
    base: dict[str, str] = old["draft_base"]
    kept: list[str] = []
    skip = {"requirements.md", "plan.md", "brief.md", "progress.md", ADJUSTMENTS}
    for p in project_files(ws, old):
        rel = p.relative_to(ws).as_posix()
        dst = root / rel
        if sha256(p) == base.get(rel, "") or (p.parent == drafted and p.name in skip):
            continue
        if p == design_path(ws, old) and dst.exists():
            known = document.decisions(state_dir(ws, job["id"]) / "DESIGN.md")
            document.set_decisions(dst, draft.merged_decisions(known, document.decisions(dst), document.decisions(p)))
        elif sha256(dst) not in (base.get(rel, ""), sha256(p)):
            kept.append(rel)  # the user changed it meanwhile
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    src, target = workspace(ws, old), workspace(root, job)
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    for p in walk_files(src):
        dst = target / p.relative_to(src)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
    for key in ("early_build", "parts", "interfaces"):
        job[key] = old.get(key, {})
    merge_halves(root, job)
    reports = [drafted / "tests.md", *[half_report(ws, old, h) for h in HALVES],
               *[early_report(ws, old, s, part) for s, part in early_parts(old)]]
    ready = max(p.stat().st_mtime for p in reports if p.exists())
    job["draft_times"] = {"started": old["created"],
                          "ready": dt.datetime.fromtimestamp(ready).isoformat(timespec="seconds")}
    said = draft.changes(drafted / "requirements.md", dd / "requirements.md")
    if said:
        (dd / "draft-changes.md").write_text(
            "# What the user decided differently from the draft\n\n" + said, encoding="utf-8")
        for name in ("design.md", "workplan.md"):
            shutil.copy2(dd / name, state_dir(root, job["id"]) / f"draft-{name}")
        job["draft_update"] = True
        what = "draft taken over; the spec writer updates what the answers changed (draft-changes.md)"
    else:
        check_and_move(root, job, "tests")
        what = "draft taken over as it is"
    return what + (f"; your own version kept of {kept}" if kept else "")


def update_draft_work(root: Path, job: dict[str, Any]) -> None:
    """The spec writer went over the draft's design: if it changed, the tests and the code follow; else they stay."""
    dd, sd = docs_dir(root, job["id"]), state_dir(root, job["id"])
    diff: list[str] = []
    for name in ("design.md", "workplan.md"):
        before, after = ((p.read_text(encoding="utf-8").splitlines()) for p in (sd / f"draft-{name}", dd / name))
        diff += difflib.unified_diff(before, after, f"a/{name}", f"b/{name}", lineterm="")
    new_list = "## TC-" in (dd / "draft-changes.md").read_text(encoding="utf-8")
    if not diff and not new_list:
        return
    if diff:
        (sd / "design-changes.diff").write_text("\n".join(diff) + "\n", encoding="utf-8")
    ready = dd / "tests.md"
    if ready.exists():  # the test writer sets it to READY again
        ready.write_text(ready.read_text(encoding="utf-8").replace("STATUS: READY", "STATUS: UPDATE", 1),
                         encoding="utf-8")
    for p in [half_report(root, job, h) for h in HALVES] + (list(dd.glob("build*.md")) if diff else []):
        p.unlink(missing_ok=True)


def cmd_approve(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] != "approve-plan":
        raise Refused(f"job is at '{job['stage']}', not approve-plan")
    ws = draft.draft_root(root, job["id"])
    drafted = (state_dir(ws, job["id"]) / "job.json").exists() and not args.__dict__["drop-draft"]
    if drafted:
        waiting = draft_waiting(ws, load(ws, job["id"]))
        if waiting:
            job.setdefault("approved_at", now())  # for the timeline: from here on nobody waits for the user
            save(root, job)
            raise Refused(f"the approval is noted, but the draft isn't finished: {waiting}. Go on with "
                          f"'{draft_command(root, job)}' until it says wait-approval, then approve; or approve with --drop-draft to start again without it")
    job["_approved"] = True
    check_and_move(root, job, "spec")
    job["history"][-1]["note"] = "plan approved by user"
    if "approved_at" in job:
        end = job["history"].pop()
        job["history"] += [{**end, "at": job.pop("approved_at"), "to": "draft"},
                           {**end, "from": "draft", "note": "the draft went on after the approval"}]
    what = take_draft(root, job, ws) if drafted else ""
    save(root, job)
    shutil.rmtree(ws, ignore_errors=True)
    print(f"{job['id']}: plan approved; now at stage '{job['stage']}'" + (f" ({what})" if what else ""))


def draft_waiting(ws: Path, old: dict[str, Any]) -> list[str]:
    """What the draft's agents still have to deliver."""
    if old["stage"] != "tests":
        return ["design.md"]
    return [*[f"tests-{h}.md" if h else "tests.md" for h in waiting_halves(ws, old)],
            *[p.name for s, part in early_parts(old) if not first_line(p := early_report(ws, old, s, part)).startswith(
                "STATUS: ")]]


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
                 "TASKS.md", "draft-changes.md",
                 *[p.name for p in dd.glob("build*.md")], *[p.name for p in dd.glob("answers-*.md")]):
        if (dd / name).exists():
            os.replace(dd / name, archive / name)
    frm = job["stage"]
    for key in ("fix", "build_services", "user_note", "review_next", "first_run", "early_build", "parts", "interfaces",
                "groups", "tasks", "draft_update"):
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
    if job["stage"] not in ("review", "final", "report", "done"):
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
    job["groups"] = {}
    if args.stage != "tests":
        forget_dispute(job)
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
    if args.half and not check_half(root, job, args.half):
        print(f"{job['id']}: the {args.half} tests are ready; the other half is still being written")
        return
    check_tests(root, job)
    if "proved" in job:  # so that 'advance' doesn't prove the same files again
        save(root, {**load(root, args.job), "proved": job["proved"], "red_tests": job["red_tests"]})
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
        forget_dispute(job)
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
    add("draft", cmd_draft, "job")
    add("approve", cmd_approve, "job", **{"drop-draft": {"action": "store_true", "dest": "drop-draft"}})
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
    add("check-tests", cmd_check_tests, "job", half={"choices": list(HALVES)})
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
