<!-- code-factory-template: the code factory replaces this README with the project's own at the end of a job -->
# Code factory template

A starting repo for live or take-home coding interviews where you build a working application with
AI tools such as Claude Code, often while sharing your screen.

It carries a **code factory**: a Claude Code skill and seven agents that take a brief through
clarifying questions, an approved plan, a design, locked acceptance tests, a parallel build, a
deterministic quality gate, an independent review and a written walkthrough. You stay in control:
the factory asks you the questions to put to the interviewer, and nothing is built before you
approve the plan.

## Use it

1. On GitHub, click **Use this template** and create a repo for the interview (public or private).
2. Clone it and check your machine: `.claude/skills/code-factory/check-env.ps1` on Windows, or
   `bash .claude/skills/code-factory/check-env.sh` elsewhere.
3. Open Claude Code in the repo and confirm that you trust the folder. The builders' guard and
   self-check are hooks in `.claude/settings.json`, and Claude Code runs a repo's hooks only
   after you trust it. Then start the progress board: `/code-factory dashboard`.
4. Give it the brief: `/code-factory <brief text>` or `/code-factory path/to/brief.md`.

[docs/INTERVIEW.md](docs/INTERVIEW.md) is the checklist for before, during and after the interview.

## What it builds

Small applications, backend only or full stack. The default stack is Python with FastAPI and uv,
React with TypeScript and Vite, SQLite, and Docker Compose. The factory proposes it and asks you to
confirm it. The code goes at the repo root:

```
backend-only                       full stack
pyproject.toml  app/  tests/       backend/   frontend/   e2e/
Dockerfile                         docker-compose.yml
docs/<job>/   the factory's documents: requirements, plan, design, tests, reviews, walkthrough
```

Algorithm puzzles are out of scope for the factory. Solve those in a plain Claude Code chat in the
same repo; `CLAUDE.md` still applies.

## What is inside

| Path | Purpose |
|---|---|
| `.claude/skills/code-factory/` | The orchestrator (`SKILL.md`), the state machine and gate scripts, the dashboard |
| `.claude/agents/cf-*.md` | Intake, spec writer, test writer, backend and frontend builders, reviewer, explainer |
| `.claude/settings.json` | Builder hooks: the write guard and the gate check before a builder finishes |
| `.claude/skills/karpathy-guidelines/` | Coding guidelines every agent follows |
| `CLAUDE.md` | Rules for any Claude Code session in the repo |
| `docs/INTERVIEW.md` | Interview checklist |

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js 20+ for full-stack jobs,
`ruff`, `mypy` and `pytest` (`python -m pip install --user ruff mypy pytest`), and Docker only for
the optional container check.

## License

GPLv3, see [LICENSE](LICENSE). The dashboard is adapted from
[zazencodes-season-3](https://github.com/zazencodes/zazencodes-season-3) (GPLv3), which also inspired
the factory's design. The karpathy-guidelines skill is MIT licensed.
