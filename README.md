<!-- code-factory-template: the code factory replaces this README with the project's own at the end of a job -->
# Code factory template

A starting repo for live or take-home coding interviews where you build a working application with
AI tools such as Claude Code, often while sharing your screen.

It carries a **code factory**: a Claude Code skill and eight agents that take a brief through
clarifying questions, an approved plan, a design, acceptance tests, a parallel build, a
deterministic quality gate, an independent review, a final check and a written walkthrough. You stay in control:
the factory asks you the questions to put to the interviewer, and nothing enters the project before you
approve the plan. While you read, it prepares a draft from its recommended answers in a separate folder.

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
README.md  AGENTS.md  CLAUDE.md  docs/DESIGN.md      the only Markdown files in git
.factory/                          the factory's working files: plan, reviews, history, walkthrough (not in git)
```

`docs/DESIGN.md` has the requirements (ticked when their tests pass), assumptions, design decisions, configuration,
API, tests, open issues and what is out of scope. Its configuration and API sections are copied to the README.
`.factory/` exists only on your computer: back it up if you need the history later.

## How it works

| Stage | What happens | What you see |
|---|---|---|
| Intake | Requirement discovery, repeated until nothing is unclear: up to 8 functional questions per round to ask the interviewer aloud, marked High, Medium or Low, each with the top options, their pros and cons, and a recommendation, plus one table of non-functional targets and defaults to confirm in a single reply (latency, scale, durability, consistency, security, observability, stack, storage, how it runs, and the most test cases and seconds to spend on them). A choice that would override the brief is asked on its own, with an example; "defaults" doesn't accept it | `requirements.md` with numbered `FR-n`, each with success criteria, and measurable `NFR-n`; `docs/DESIGN.md` with every decision, why it was made and its alternative |
| Draft | While you answer and read the plan: design, tests and code from the recommended answers, in `.factory/draft/`. On approval the factory compares your answers with it, keeps what still fits, and redoes only what changed. No draft when an open question could change the kind of app, its services or storage, or overrides the brief | `draft-changes.md`, when an answer changed something |
| Plan | You approve the plan together with the list of tests: remove, add or change rows (40 cases at most by default). Anything left out to save time is listed under `## Skipped`, approved by the interviewer | `plan.md` |
| Spec | Design doc citing every `FR`/`NFR`; each failure mode states its exact trigger and expected result | `design.md`, `workplan.md` |
| Tests | Two agents at the same time, one for the happy path and one for edge cases and risks. Black-box tests for exactly the list you approved, checked to fail, then saved as the baseline. Every requirement has a test, risks without one are listed under "Not tested", and every test has a feature tag, so agents run one feature at a time. Tests over 1 second are tagged `slow` and wait for the final check. Any later test change (a dispute, or an edit made anywhere) is reviewed by `cf-arbiter`, and some cases go to you; each is logged with why it was needed | `tests.md`, `.factory/TEST_MAP.md`, `HISTORY.md` |
| Build | At the same time as the tests, in a separate folder: one builder per service, or per part of a service (API, logic, storage) when the parts share no file; the interfaces between parts are written first, as real typed code that nobody may change. The code meets the tests at the gate (in an existing repo, the tests come first). Extra tests an agent needs while working go in `tmp_test_*.py`: git-ignored, and deleted when the job is done | `build-<service>.md` |
| Gate | Lint, strict types, the happy path tests, then all other tests except the slow ones (if the happy path fails, it stops there), a smoke boot, and contract fuzzing: generated requests against the API's OpenAPI schema; any 5xx or a hang fails. Full stack adds browser tests of the running app | `rounds/N/checks.md` |
| Fixes | What the gate or a review finds goes into a task list with check boxes, by area. Tasks that share no file are fixed at the same time, up to three; one gate checks them together. A bug that no test caught gets its test first, which must fail 3 times out of 3 on the code with the bug. When only a test has to change, no builder and no second review run | `TASKS.md` |
| Review | Independent check against the brief, a critical-logic list for you to audit, and an audit of the risk tests; a test that can't fail is disputed and goes to `cf-arbiter` | `rounds/N/review.md` |
| Final check | Once, for a new project: all tests with the slow ones, the README's start command in a clean copy, a 5-second load check when speed has a target (the data it needs is created first; errors, or less than half the agreed speed, fail; the measured speed is reported), and bugs added on purpose to a copy of the app, to prove that the tests notice them | `rounds/N/final.md` |
| Report | Walkthrough for the deep dive; README, AGENTS.md and CLAUDE.md are brought up to date | `walkthrough.md` |
| Containers | Docker Compose (and Kubernetes if asked) start once; when the requirements ask for containers this runs before the review | `rounds/N/package.md` |

Small jobs on a finished app need no intake or plan: `/code-factory fix <task>` (one builder writes a
failing test and fixes it), `/code-factory review` (a fresh full review; you pick what to fix) and
`/code-factory docs <request>`. Every change after the first gate is logged in
`.factory/docs/<job>/HISTORY.md`: what changed, why it was needed, why it was not right the first time, and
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
