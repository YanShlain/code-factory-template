<!-- code-factory-template: the code factory replaces this README with the project's own at the end of a job -->
# Code factory template

A starting repo for live or take-home coding interviews where you build a working application with
AI tools such as Claude Code, often while sharing your screen.

It carries a **code factory**: a Claude Code skill and eight agents that take a brief through
clarifying questions, an approved plan, a design, acceptance tests, a parallel build, a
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

To use the factory in other repos too, install it into `~/.claude` with
`python .claude/skills/code-factory/install-global.py`. A personal skill wins over a repo's
own copy of the same name, so run it again after you change the factory here.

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

## How it works

| Stage | What happens | What you see |
|---|---|---|
| Intake | Requirement discovery, repeated until nothing is unclear: up to 8 functional questions per round to ask the interviewer aloud, marked High, Medium or Low, each with the top options, their pros and cons, and a recommendation, plus one table of non-functional targets and defaults to confirm in a single reply (latency, scale, durability, consistency, security, observability, stack, storage, how it runs) | `requirements.md` with numbered `FR-n`, each with success criteria, and measurable `NFR-n`; `docs/DESIGN.md` with every decision and its trade-offs |
| Plan | You approve the plan. Anything left out to save time is listed under `## Skipped`, approved by the interviewer | `plan.md` |
| Spec | Design doc citing every `FR`/`NFR`; each failure mode states its exact trigger and expected result | `design.md`, `workplan.md` |
| Tests | Black-box acceptance and risk tests written before the code (a performance test only when a requirement has a number), checked to fail, then saved as the baseline. Every requirement and failure mode must have a test, and every test has a feature tag, so agents run one feature at a time and the full suite runs in the gate. Any later test change (a dispute, or an edit made anywhere) is reviewed by `cf-arbiter`, and some cases go to you; each is logged with why it was needed | `tests.md`, `docs/TEST_MAP.md`, `ADJUSTMENTS.md` |
| Build | One builder per service, in parallel. Extra tests an agent needs while working go in `tmp_test_*.py`: git-ignored, and deleted when the job is done | `build-<service>.md` |
| Gate | Lint, strict types, all tests, a smoke boot, and contract fuzzing: generated requests against the API's OpenAPI schema; any 5xx or a hang fails. Full stack adds browser tests of the running app | `rounds/N/checks.md` |
| Review | Independent check against the brief, a critical-logic list for you to audit, and an audit of the risk tests; a test that can't fail is disputed and goes to `cf-arbiter` | `rounds/N/review.md` |
| Report | Walkthrough for the deep dive; README, AGENTS.md and CLAUDE.md are brought up to date | `walkthrough.md` |
| Containers | Docker Compose (and Kubernetes if asked) start once; when the requirements ask for containers this runs before the review | `rounds/N/package.md` |

Small jobs on a finished app need no intake or plan: `/code-factory fix <task>` (one builder writes a
failing test and fixes it), `/code-factory review` (a fresh full review; you pick what to fix) and
`/code-factory docs <request>`. Every change after the first gate is logged in
`docs/<job>/ADJUSTMENTS.md`: what changed, why it was needed, why it was not right the first time, and
what it cost. The gate refuses a change without an entry.

A change request (`/code-factory followup`) goes through intake and plan approval again. Documents are
edited in place, a small change uses cheaper models, and a repeated review reads only what changed. Your
own code edits are re-checked with `/code-factory regate`. After work in a plain session,
`/code-factory rescan` first brings the requirements, design and logs up to date.

Algorithm puzzles are out of scope for the factory. Solve those in a plain Claude Code chat in the
same repo; `CLAUDE.md` still applies.

## What is inside

| Path | Purpose |
|---|---|
| `.claude/skills/code-factory/` | The orchestrator (`SKILL.md`), the state machine and gate scripts, the dashboard, and `checklists/` (input variants and paths per kind of app: CRUD API, proxy, worker, CLI, UI) |
| `.claude/skills/code-factory/agent-rules.md` | Rules every agent reads first (shared, so each agent file stays short) |
| `.claude/agents/cf-*.md` | Intake, spec writer, test writer, backend and frontend builders, reviewer, arbiter (test changes), explainer |
| `.claude/settings.json` | Builder hooks: the write guard and the gate check before a builder finishes |
| `.claude/skills/karpathy-guidelines/` | Coding guidelines every agent follows |
| `CLAUDE.md` | Rules for any Claude Code session in the repo |
| `docs/INTERVIEW.md` | Interview checklist |

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js 20+ for full-stack jobs,
`ruff`, `mypy` and `pytest` (`python -m pip install --user ruff mypy pytest`), and Docker when the
job runs in containers. The gate downloads its contract fuzzer
([Schemathesis](https://schemathesis.readthedocs.io)) and, for full-stack jobs, a browser on
first use.

## License

GPLv3, see [LICENSE](LICENSE). The dashboard is adapted from
[zazencodes-season-3](https://github.com/zazencodes/zazencodes-season-3) (GPLv3), which also inspired
the factory's design. The karpathy-guidelines skill is MIT licensed.
