"""Section I: the dashboard finds a free port, and the round limit shows every open finding."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

from factory import SKILL, finished, load, ok, run, set_job, write


def dashboard(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(ok(run(root, "dashboard")))
    return data


def port_of(data: dict[str, Any]) -> int:
    return int(data["url"].split(":")[2].split("/")[0])


def launch_port(root: Path) -> int:
    configs = json.loads((root / ".claude/launch.json").read_text(encoding="utf-8"))["configurations"]
    assert len(configs) == 1
    assert str(configs[0]["port"]) in configs[0]["runtimeArgs"]
    return int(configs[0]["port"])


def test_example_dashboard_keeps_its_port(tmp_path: Path) -> None:
    first = port_of(dashboard(tmp_path))
    assert first >= 8765
    assert launch_port(tmp_path) == first
    assert port_of(dashboard(tmp_path)) == first


def test_edge_dashboard_moves_when_another_program_has_the_port(tmp_path: Path) -> None:
    first = port_of(dashboard(tmp_path))
    with socket.socket() as s:
        s.bind(("127.0.0.1", first))
        s.listen()
        second = port_of(dashboard(tmp_path))
    assert second > first
    assert launch_port(tmp_path) == second


def test_example_round_limit_shows_all_open_findings(tmp_path: Path) -> None:
    finished(tmp_path)
    set_job(tmp_path, stage="review", round=3)
    write(tmp_path, ".factory/docs/j/rounds/3/review.md", "VERDICT: CHANGES\n1. first finding\n9. last finding\n")
    ok(run(tmp_path, "advance", "j", "build"))
    assert load(tmp_path)["stage"] == "needs-human"
    text = (tmp_path / ".factory/docs/j/decision.md").read_text(encoding="utf-8")
    assert "first finding" in text and "last finding" in text


def test_example_template_sets_line_endings() -> None:
    assert "eol=lf" in (SKILL.parents[2] / ".gitattributes").read_text(encoding="utf-8")
