"""Slow tests, the clean start, the load check and the broken-on-purpose check run once, after the review."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from factory import (
    CHECKS,
    CONFIG,
    common,
    finished,
    gate,
    load,
    next_action,
    ok,
    refused,
    run,
    set_job,
    write,
)

REVIEW = "VERDICT: PASS\n" + "\n".join(CONFIG["review_headings"]) + "\n"
BREAK = {"file": "app/main.py", "old": "X = 1", "new": "X = 2", "test": "test_risk_x"}


def breaks(root: Path, *items: dict[str, str]) -> None:
    write(root, f".factory/docs/j/rounds/{load(root)['round']}/breaks.json", json.dumps(items))


def final_report(root: Path, text: str) -> None:
    sha = common.source_sha(root, load(root))
    write(root, f".factory/docs/j/rounds/{load(root)['round']}/final.md", f"{text}\nSOURCE_SHA: {sha}\n")


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    finished(tmp_path, "review")
    write(tmp_path, ".factory/docs/j/build-api.md", "STATUS: READY\n")
    write(tmp_path, ".factory/docs/j/rounds/1/review.md", REVIEW)
    return tmp_path


# ---------------------------------------------------------------- the stage

def test_example_a_passed_review_goes_to_the_final_check_then_the_report(ws: Path) -> None:
    assert next_action(ws)["on_pass"] == "final"
    refused(run(ws, "advance", "j", "report"), "final")
    breaks(ws, BREAK)
    ok(run(ws, "advance", "j", "final"))
    out = next_action(ws)
    assert (out["action"], out["on_pass"]) == ("final", "report")
    assert "--final j" in out["command"]
    refused(run(ws, "advance", "j", "report"), "final.md")
    final_report(ws, "FINAL: PASS")
    ok(run(ws, "advance", "j", "report"))


def test_risk_code_changed_after_the_final_check_is_refused(ws: Path) -> None:
    set_job(ws, stage="final")
    final_report(ws, "FINAL: PASS")
    write(ws, "app/main.py", "X = 3\n")
    refused(run(ws, "advance", "j", "report"), "changed")


def test_example_a_failed_final_check_goes_back_to_the_builder(ws: Path) -> None:
    set_job(ws, stage="final")
    final_report(ws, "FINAL: FAIL\nFAILED_IN: api")
    refused(run(ws, "advance", "j", "tests"), "DISPUTE")
    ok(run(ws, "advance", "j", "build"))
    assert str(Path("rounds/1/final.md")) in next_action(ws)["agents"][0]["prompt"]


def test_example_a_test_that_misses_a_bug_goes_to_the_arbiter(ws: Path) -> None:
    set_job(ws, stage="final")
    final_report(ws, "FINAL: FAIL\nDISPUTE: test_risk_x - still passes")
    refused(run(ws, "advance", "j", "build"), "tests")
    ok(run(ws, "advance", "j", "tests"))
    out = next_action(ws)
    assert out["subagent_type"] == "cf-arbiter"
    assert str(Path("rounds/1/final.md")) in out["prompt"]


def test_edge_an_existing_repo_has_no_final_check(ws: Path) -> None:
    set_job(ws, layout="existing", tests_sha=None)
    assert next_action(ws)["on_pass"] == "report"


@pytest.mark.parametrize(("item", "word"), [
    (None, "breaks.json"),
    ({**BREAK, "old": "not there"}, "exactly once"),
    ({**BREAK, "new": "X = ("}, "parse"),
    ({**BREAK, "test": "test_gone"}, "test_gone"),
    ({**BREAK, "file": "tests/test_app.py"}, "tests/test_app.py"),
    ({**BREAK, "file": "../x.py"}, "../x.py"),
])
def test_risk_unusable_breaks_are_refused(ws: Path, item: dict[str, str] | None, word: str) -> None:
    if item:
        breaks(ws, item)
    refused(run(ws, "advance", "j", "final"), word)


# ---------------------------------------------------------------- a real small app

APP = '''"""Counts visits."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LIMIT = 3


def allowed(n: int) -> bool:
    return n <= LIMIT


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self.answer(200)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.answer(200)

    def answer(self, code: int) -> None:
        body = json.dumps({"ok": True}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT", "8000"))), Handler).serve_forever()
'''
TESTS = '''import time

import pytest

from app.main import allowed


@pytest.mark.greeting
def test_risk_limit() -> None:
    """FM-1: over the limit."""
    assert not allowed(4)


@pytest.mark.greeting
def test_risk_useless() -> None:
    """FM-1: checks nothing."""
    assert allowed(1)


@pytest.mark.slow
@pytest.mark.greeting
def test_risk_slow() -> None:
    """FM-1: waits."""
    time.sleep(0.1)
    assert SLOW_OK


SLOW_OK = True
'''
LOAD = 'LOAD: {"method": "POST", "path": "/visits", "body": {"n": "{n}"}, "per_second": 50}\n'


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("app")
    finished(root, "final")
    write(root, "pyproject.toml", '[project]\nname = "x"\nversion = "0"\nrequires-python = ">=3.11"\n'
                                  '[dependency-groups]\ndev = ["pytest"]\n'
                                  '[tool.pytest.ini_options]\npythonpath = ["."]\n')
    write(root, "app/__init__.py", "")
    write(root, "app/main.py", APP)
    write(root, "main.py", "from app.main import main\n\nmain()\n")
    write(root, "tests/test_app.py", TESTS)
    write(root, "tests/conftest.py", "import pytest\n\n\ndef pytest_configure(config: pytest.Config) -> None:\n"
          '    for m in ("greeting: x", "slow: x"):\n        config.addinivalue_line("markers", m)\n')
    write(root, ".factory/docs/j/design.md", "SPEC: j\n\n## Performance SLA\n" + LOAD + "\n## Deployment\nSTART api: "
                                    "uv run main.py\n")
    from factory import job_mod
    job = load(root)
    job_mod.set_baseline(root, job)
    job["limits"] = {"tests": 50, "seconds": 60, "load": True}
    write(root, ".factory/jobs/j/job.json", json.dumps(job))
    return root


def final(root: Path) -> tuple[int, str]:
    res = subprocess.run([sys.executable, str(CHECKS), "--final", "j"], cwd=root, capture_output=True, text=True,
                         encoding="utf-8")
    return res.returncode, (root / ".factory/docs/j/rounds/1/final.md").read_text(encoding="utf-8")


CAUGHT = {"file": "app/main.py", "old": "n <= LIMIT", "new": "True", "test": "test_risk_limit"}


def test_example_the_final_check_runs_everything_once(project: Path) -> None:
    breaks(project, CAUGHT)
    code, text = final(project)
    assert code == 0, text
    assert text.startswith("FINAL: PASS")
    assert "3 passed" in text  # the slow test too
    assert "uv run main.py" in text
    assert "of 50 requests per second" in text
    assert "n <= LIMIT" in (project / "app/main.py").read_text(encoding="utf-8")  # only a copy was broken


def test_risk_a_test_that_misses_the_bug_is_reported(project: Path) -> None:
    breaks(project, CAUGHT, {**CAUGHT, "test": "test_risk_useless"})
    code, text = final(project)
    assert code == 1
    assert "\nDISPUTE: test_risk_useless" in text
    assert "DISPUTE: test_risk_limit" not in text
    assert "FAILED_IN" not in text  # nothing for the builders to fix


def test_risk_a_start_command_that_fails_is_reported(project: Path) -> None:
    breaks(project, CAUGHT)
    good = (project / "main.py").read_text(encoding="utf-8")
    write(project, "main.py", 'raise SystemExit("no key")\n')
    try:
        code, text = final(project)
    finally:
        write(project, "main.py", good)
    assert code == 1
    assert "FAILED_IN: api" in text and "no key" in text


def test_edge_a_break_that_stops_the_app_from_loading_is_shown_but_blames_nobody(project: Path) -> None:
    breaks(project, {**CAUGHT, "old": "LIMIT = 3", "new": "LIMIT = MISSING"})
    code, text = final(project)
    assert code == 0, text
    assert "proves nothing" in text


def test_risk_the_clean_copy_holds_only_what_git_would(tmp_path: Path) -> None:
    import checks
    from factory import git
    root = tmp_path / "repo"
    for rel in ("app/main.py", "local.yaml", ".factory/x.txt", ".venv/y.txt"):
        write(root, rel, "x\n")
    write(root, ".gitignore", "local.yaml\n.venv/\n")
    git(root, "init", "-q")
    checks.clean_copy(root, tmp_path / "copy")
    copied = {p.relative_to(tmp_path / "copy").as_posix() for p in (tmp_path / "copy").rglob("*") if p.is_file()}
    assert copied == {"app/main.py", ".gitignore"}


@pytest.mark.parametrize(("delay", "passed"), [(0.0, True), (0.5, False)])
def test_risk_less_than_half_the_agreed_speed_fails(monkeypatch: pytest.MonkeyPatch, delay: float,
                                                    passed: bool) -> None:
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import checks

    class Slow(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            time.sleep(delay)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    monkeypatch.setitem(checks.CONFIG, "load_check_seconds", 1)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        step = checks.load_step({"name": "api"}, server.server_port, {"method": "GET", "path": "/", "per_second": 100})
    finally:
        server.shutdown()
    assert step[1] is passed, step


@pytest.mark.parametrize(("setup", "passed", "said"), [
    ([{"method": "POST", "path": "/products", "body": {"sku": "A{n}"}}], True, "POST /holds"),
    ([], False, "404"),
    ([{"method": "POST", "path": "/nowhere"}], False, "setup POST /nowhere: HTTP 404"),
])
def test_risk_the_load_check_first_creates_the_data_it_needs(monkeypatch: pytest.MonkeyPatch, setup: list[Any],
                                                             passed: bool, said: str) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import checks
    products: set[str] = set()
    holds: list[str] = []

    class Shop(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
            if self.path == "/products":
                products.add(body["sku"])
            elif self.path == "/holds":
                holds.append(body["sku"])
            found = self.path == "/products" or (self.path == "/holds" and body["sku"] in products)
            self.send_response(201 if found else 404)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    monkeypatch.setitem(checks.CONFIG, "load_check_seconds", 1)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        step = checks.load_step({"name": "api"}, server.server_port, {
            "setup": setup, "method": "POST", "path": "/holds", "body": {"sku": "A{n}"}, "per_second": 50})
    finally:
        server.shutdown()
    assert step[1] is passed, step
    assert said in step[0] + step[2]
    if passed:
        assert len(products) == 250  # one for every value '{n}' takes in the load
    if "nowhere" in said:
        assert not holds  # no load without its data


# ---------------------------------------------------------------- slow tests stay out of the build

def pytest_steps(root: Path, monkeypatch: pytest.MonkeyPatch, out: str = "") -> list[str]:
    """The pytest command the gate runs, with every tool replaced by one that passes."""
    import checks
    seen: list[list[str]] = []

    def fake(cmd: list[str], cwd: Path, *rest: Any) -> tuple[int, str]:
        seen.append(cmd)
        return 0, out if "pytest" in cmd else ""

    monkeypatch.setattr(checks, "run", fake)
    checks.python_service_steps(root, load(root), root, "api")
    return next(c for c in seen if "pytest" in c)


def test_example_the_gate_leaves_slow_tests_for_the_end(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cmd = pytest_steps(ws, monkeypatch)
    assert cmd[cmd.index("-m") + 1] == "not slow"


def test_example_an_untagged_slow_test_runs_once_and_then_waits(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = "1.75s call     tests/test_app.py::test_risk_x[a b]\n0.30s call     tests/test_app.py::test_edge_x\n" \
          "3.00s setup    tests/test_app.py::test_example_x\n3 passed"
    assert "--deselect" not in pytest_steps(ws, monkeypatch, out)
    cmd = pytest_steps(ws, monkeypatch)
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "--deselect"] == ["tests/test_app.py::test_risk_x[a b]"]


def test_risk_the_slow_tag_must_be_registered(tmp_path: Path) -> None:
    from factory import at_tests, write_tests
    at_tests(tmp_path)
    write_tests(tmp_path, "example", "edge", "risk", tag="@pytest.mark.slow\n@pytest.mark.greeting\n")
    refused(run(tmp_path, "check-tests", "j"), "slow")


def test_edge_the_slow_tag_is_not_a_feature(tmp_path: Path) -> None:
    from factory import at_tests, write_tests
    at_tests(tmp_path)
    write_tests(tmp_path, "example", "edge", "risk", tag="@pytest.mark.slow\n")
    refused(run(tmp_path, "check-tests", "j"), "without a feature tag")


def test_edge_the_gate_still_names_a_missing_file(tmp_path: Path) -> None:
    finished(tmp_path, "gate")
    assert gate(tmp_path).returncode == 1
