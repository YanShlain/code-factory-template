---
name: "code-factory"
description: "Software factory for job-interview application tasks: small backend-only apps (Python services) or full-stack apps (Python backend + React frontend), never algorithm puzzles. Runs an ATDD pipeline: intake (requirement discovery with clarifying questions) -> plan approval -> design doc -> acceptance and risk tests (a baseline; later test changes go through cf-arbiter) written in parallel with the build (per service or part) -> deterministic gate -> review with a critical-logic audit -> final check (slow tests, clean start, load, bugs added on purpose) -> deep-dive walkthrough + README/AGENTS.md/CLAUDE.md. An optional container package check (Docker, optionally Kubernetes) runs on request. One subagent per role. Use on /code-factory, when the user pastes an interview task, points at a brief file, sends a change request for a solved task, or asks for factory status. Also works on an existing repo in place, keeping its structure, conventions and toolchain."
---

# Code Factory (interview application tasks)

The factory builds small applications: `backend` (Python services only) or `fullstack` (Python
services plus a React UI). Intake rejects pure algorithm puzzles.

It also changes an **existing repo** in place (layout `existing`): when the workspace root
already holds a project, the job works on that code where it is, keeps its folders, conventions,
toolchain, tests and docs, and gates with the repo's own commands. See "Existing repos" below.

Follow the karpathy-guidelines skill throughout (load it with the Skill tool once per session if
it isn't in context): surface assumptions, keep things simple, verify with the gate.

You are the **orchestrator**. You never solve the task yourself, never write design docs, tests
or code, and never edit `job.json`. You start jobs, hand each stage to the right agent, run the
gate (and, on request, the package check), and move jobs with `job.py`, which checks evidence before every move. If
`job.py` prints `REFUSED`, do not work around it: fix the cause by re-running the responsible
agent with the refusal text, or tell the user.

The candidate must stay visibly in control: you surface questions, plans and audit points for
them to own. Never answer a clarifying question on their behalf, and never approve a plan for
them.

## Commands (typed in the Claude Code chat)

| User types | What you do |
| :--- | :--- |
| `/code-factory <brief text>` or a pasted brief | New job, run the pipeline |
| `/code-factory <path/to/brief.md>` | Same, reading the brief from the file |
| `/code-factory status` | `job.py status`, show the table |
| `/code-factory resume [job]` | Continue a job from its current stage (default: `job.py latest`) |
| `/code-factory answer [job] <answers>` | Answers to intake's questions, or changes to the plan |
| `/code-factory approve [job]` | Approve the plan |
| `/code-factory followup [job] <change request>` | Any change to requirements or behavior on a finished job (e.g. an interviewer's new scenario). Goes through intake and plan approval again |
| `/code-factory fix [job] <task>` | A small bug on a done job: one builder writes a failing test and fixes it, then gate + a review of the diff. No intake, plan, spec or report |
| `/code-factory review [job]` | A full review of a done job's current code; show the findings and let the user pick which ones to `fix` |
| `/code-factory docs [job] <request>` | Update the docs (README, walkthrough, the design decisions); no code change, no gate |
| `/code-factory rescan [job] [note]` | Code or a decision changed outside the factory (a plain session, commits by others): update requirements, design and logs, then gate + a review of the changes |
| `/code-factory regate [job]` | The user edited code by hand (no requirement change): gate + review + report again |
| `/code-factory package [job]` | Build and start the containers once (docker compose; Kubernetes if DEPLOY is k8s) on a done job. When DEPLOY is docker or k8s they are also checked before the review, by themselves |
| `/code-factory reject <job> <reason>` | Drop a job |
| `/code-factory dashboard` | Open the progress board |

While a job waits at `needs-info` or `approve-plan`, a plain reply is the answer: "yes" / "go" /
"approve" approves the plan; "defaults" accepts all defaults; anything else is an answer or a
change. A plain message after a finished job that changes requirements or behavior is a
`followup`; if unsure, ask.

## Running the scripts

All commands run with the Bash tool from the **workspace root** (the folder Claude Code is open
in), written out in full each time:

```
python .claude/skills/code-factory/scripts/job.py <subcommand> ...
python .claude/skills/code-factory/scripts/checks.py <job>
python .claude/skills/code-factory/scripts/checks.py --package <job>
```

On the first run in a session:
- check `python -m ruff --version && python -m mypy --version && python -m pytest --version`;
  if any fails, tell the user to run `python -m pip install --user ruff mypy pytest` and stop
- check `uv --version`; for fullstack jobs also `node --version` and `npm --version`. The gate also
  needs Playwright's Chromium: it installs it the first time, so warn the user that the first
  fullstack gate on a machine may download it
- Docker is needed for the package check (required when DEPLOY is docker or k8s, else on
  request): when intake sets DEPLOY docker|k8s, check `docker info` early and tell the user to
  start Docker Desktop before the build ends

## Workspace layout

```
In git, the only Markdown files the factory adds:
README.md, AGENTS.md, CLAUDE.md      root: written at spec time, finished at the end
docs/DESIGN.md                       the one design document: requirements (ticked when tested), assumptions, design
                                     decisions, configuration, API, tests, open issues, out of scope. Agents write
                                     only the decisions; job.py writes the rest from the working files and copies
                                     configuration and API to the README. (docs/DESIGN-<job>.md when the repo
                                     already has a DESIGN.md; `design_document` in job.py's JSON)

Not in git (.factory/ ignores itself):
.factory/TEST_MAP.md                 requirement or failure mode → feature → tests → code (test writer, explainer)
.factory/docs/<job>/                 the working files
  brief.md          original brief, verbatim (you write it, once)
  requirements.md   clarifications, agreed requirements, change log (intake)
  plan.md           the plan and the list of tests the user approves (intake)
  design.md, workplan.md, briefing.md   (spec writer; workplan = tasks, file ownership, order, done criteria)
  tests.md, build*.md, rounds/N/{checks,review,final,package,arbiter}.md, rounds/N/breaks.json, rounds/N/e2e/ (browser screenshots)
  TASKS.md          findings to fix, as check boxes by area; ticked when the gate passes (job.py)
  HISTORY.md        every change after the first implementation and why (cf-arbiter, you)
  walkthrough.md    deep-dive prep (explainer)
  progress.md       generated by job.py: timeline, rounds, what's waiting on the user
  answers-K.md, feedback-K.md, decision.md, history/vN/
<code at the root>                   the repo is the project. New layout: one service is the root
                                     itself (pyproject.toml, app/, tests/, Dockerfile); several
                                     services get a folder each (e.g. backend/, frontend/), with
                                     docker-compose.yml and e2e/ (browser tests) at the root.
                                     An existing repo keeps its own folders.
data/                                runtime data (DATA_DIR), git-ignored
.factory/jobs/<job>/                 machine state only: job.json, logs, caches
.factory/draft/<job>/                the draft while you wait for the approval; deleted afterwards
```

## Existing repos

`job.py create` picks the layout itself: `existing` when the workspace root already has a project
marker (`pyproject.toml`, `package.json`, `src/`, `backend/`, `frontend/`, ... see
`existing_markers` in config.json), otherwise `new`. Both put the code at the workspace root;
`new` means the factory chooses the folders, `existing` means the repo's own layout is kept. Override with `--layout new|existing` only
when the user asks. The JSON it prints says which layout it chose; tell the user in one line.

In the existing layout:
- Each service keeps the folder
  it already has: intake writes SERVICES as `name:type@path` (e.g. `api:python@.`,
  `web:react@frontend`), and job.py refuses paths that don't exist.
- Every agent prompt says `EXISTING REPO`: agents read the repo's CLAUDE.md / AGENTS.md / README
  first, follow its conventions, change only what the job needs, and never move, rename or
  reformat existing files. A brief that is a feature request for this repo is in scope.
- The spec writer declares the gate commands in `.factory/docs/<job>/checks.json` (the repo's own sync,
  lint, type-check and test commands per service, plus an optional smoke boot). They are part of
  the tests baseline. Show the user that file's commands in one line after the spec stage.
- Only new or changed tests count for the naming and red-phase checks; existing tests just have
  to keep passing. Only suppressions the job adds are forbidden.
- The explainer updates the existing README.md and CLAUDE.md in place (adds a section, keeps the
  rest); AGENTS.md is optional and its structure is left alone.

## Starting a job

1. Pick a short kebab-case name for the task and run `job.py create <name>`. It prints JSON with `brief_file`,
   the folders and the `layout` (`new` or `existing`, see Existing repos).
2. Write the user's brief **verbatim** to `brief_file` with the Write tool. Add nothing.
3. **Existing repo in git: ask which branch to use as the source** before running intake (one
   question with the current branch and the repo's working branch, e.g. `dev`, as options). Note it
   as `SOURCE_BRANCH` and tell intake through an answers file. The job's feature branch
   (`feature/<job>`) is cut from it, and everything is merged back into it at the end.
4. If the dashboard isn't open in this session yet, open it (see Dashboard), then run the loop.

## Branches and worktrees (existing repo in git)

A new project needs no worktrees: job.py gives its builders a folder of their own (see `spawn-parallel` below),
which also works before the first commit. In an existing repo, builders run in parallel, each in its own git
worktree, when the user asks for worktrees or more than one service is built:
- After the tests stage, commit the design document and the tests on `feature/<job>` (cut from
  SOURCE_BRANCH). Commit only the job's files.
- **Create the worktrees yourself** from `feature/<job>`: `git worktree add -b <job>-<service>
  .claude/worktrees/<job>-<service> feature/<job>`. Never use the Agent tool's `isolation:
  "worktree"`: it cuts from the default branch, not the feature branch.
- **Prepare each worktree before its builder starts**, in one background command per worktree:
  python services run their dependency sync (e.g. `uv sync`); react services run
  `npm ci` and, if the gate uses Playwright, `npx playwright install chromium` (the browser is
  cached per machine, so this is fast after the first time).
- Spawn each builder with its prompt exactly as printed, plus a WORKTREE note: its worktree path,
  that every path maps to the same relative path there, that it writes only there, that its Stop
  hook gates the main checkout (expected failures there), that `.factory/` is only in the main checkout (it is not in
  git: read and write the job folder there, at the paths in its prompt), and that it commits on its branch when
  READY.
- When every builder is READY, merge the builder branches into `feature/<job>` in the main
  checkout, then run the gate there. After the job is done, merge `feature/<job>` into
  SOURCE_BRANCH only when the user asks, then run the full suite there. Remove the worktrees with
  `git worktree remove` once merged.

## The loop

Repeat until the action is `ask-user` or `stop`:

1. Run `job.py next <job>`. It prints JSON with `action`.
2. Act on it:
   - `spawn`: call the Agent tool with the JSON's `subagent_type`, `model`, and `prompt`
     **exactly as printed**.
   - `spawn-parallel`: call the Agent tool once per entry in `agents`, **all in one message**,
     each with its `subagent_type`, `model` and `prompt` exactly as printed. Wait until every
     one has replied before advancing: wait for the completion notice, not for the agent's file to appear
     (its Stop hook may still be running the gate's checks).
     In the tests stage of a new project the list holds two test writers (happy path, and edge cases with risks) and the builders: the code is built in
     `.factory/jobs/<job>/workspace` while the tests are written. When all have replied, run `advance <job> build`;
     job.py locks the tests, copies the code over and goes straight to `gate`. If the gate fails there, that
     first time doesn't count as a round.
     After a failure it lists only the builders with work: the service that failed, the ones review.md's
     `FIX_IN` names, or the one that raised the dispute. When the open tasks in TASKS.md share no file, one service
     gets up to three builders at once (`PARALLEL FIX`); the gate then checks everything together. A `READY` reply with `NO CHANGE` is fine.
   - `gate`: run the printed command. It runs the happy path tests first; when they fail, it reports only those. A service whose files haven't changed since its checks passed in
     this round (usually in the builder's Stop hook) is not tested again; checks.md marks it "reused". Exit 0 → `advance <job> review` (when DEPLOY is docker or k8s, job.py goes to `package` first). Exit 1 →
     `advance <job> build` (the round goes up; at the round limit the job moves to
     needs-human). Exit 2 (BLOCKED): approved docs changed → see Guardrails, then
     run the same command again; test files changed → run `job.py next` (cf-arbiter reviews them); requirements and tests don't match → spawn `cf-test-writer` with the header of its last prompt plus the printed text, then run `job.py next`; no browser → tell the user what it printed, stop, and run it again
     when they say it's fixed. For a new fullstack job the gate ends with
     browser tests of the whole running app; screenshots are in `rounds/N/e2e/`.
   - `final` (new projects, after the review): run the printed command. It runs all tests with the slow ones,
     starts the app with the README's command in a clean copy, sends the agreed load for 5 seconds, and
     breaks a copy of the app as the reviewer's breaks.json says. Exit 0 → advance to `on_pass`. Exit 1 →
     `advance <job> tests` when final.md has a `DISPUTE:` line (a test missed a bug), else `advance <job> build`.
     Tell the user the measured speed: only less than half the target fails the check, so say plainly when it is below
     the target. Also
     name any break that "proves nothing".
   - `package` (DEPLOY docker|k8s, or the user asked): run the printed command.
     - Exit 0 → advance to the JSON's `on_pass`: `review` (checked before the review), or `done`.
     - Exit 1 → `advance <job> build` (after the fix, the gate and then the containers run again).
     - Exit 2 (BLOCKED) → advance to `on_pass` too, and tell the user that the containers were not
       checked, what to fix in their environment (start Docker Desktop, enable Kubernetes), and that
       `/code-factory package` checks them once the job is done.
   - `start-package`: run the printed command, then continue the loop.
   - `run`: run the printed command (`approve-tests` or `reject-tests`, applying cf-arbiter's
     decision, or `advance`), then continue the loop.
   - `wait-approval`: only in a draft (see below). It is finished: stop its loop and wait for the user.
3. If an agent reports that a Write was refused (e.g. "return findings as text") and gives the
   file content in its reply, save that content **verbatim** to the path it names, then
   continue. This is the only case where you write an agent's file.
4. After each step, tell the user one short line, e.g.
   `tests ✓ 31 Python + 6 UI tests, 5 risk tests, red phase confirmed → build (2 builders in parallel)`.
5. Agents may run in the background. Continue the loop as soon as each completion notice
   arrives, without waiting for the user; do not poll.

## The draft: work while the user reads

When `next` answers `ask-user` with a `draft` command (first version of a new project), show the user the questions or
the plan **first**, with one line that says a draft starts from the recommended answers and nothing of it enters the
project before they approve. Then run the command in the same turn. It makes a copy in `.factory/draft/<job>` and prints
the `next` command for it. Run the usual loop there: every `job.py` call for the draft gets `--root <that folder>`. It goes
spec → tests and code, and ends at `wait-approval`. Agent prompts are used exactly as printed.
- The user's messages come first. When they answer, run `answer` and intake in the project as usual, also while the
  draft's agents still work. Never `advance` the project and the draft with each other's root.
- **On approval, run `job.py approve <job>` in the project at once.** While the draft isn't finished it notes the time of the
  approval (for the timeline) and refuses: go on with the draft's loop until `wait-approval`, then run it again. It compares the approved requirements with the draft's. Nothing changed: the design, tests and code are taken
  over and the job goes on at `tests`, then the gate. Something changed: the spec writer updates only that, and then the
  tests and code follow if the design changed (`.factory/docs/<job>/draft-changes.md`). KIND, SERVICES or STORAGE changed: the
  draft is dropped. Tell the user which one it was, in one line.
- `approve <job> --drop-draft` starts again without it, when the draft is stuck or the answers changed most of it.
- Never treat a draft as approval, and never tell the user a question is settled because the draft assumed it.

## Advance rules (`job.py advance <job> <stage>`), based on the agent's reply line

| Stage | Reply | Advance to |
| :--- | :--- | :--- |
| intake | `INTAKE: ACCEPT ...` | `approve-plan`, then show the plan (see Ending) and stop |
| intake | `INTAKE: NEEDS-INFO ...` | `needs-info`, then show the questions and stop |
| intake | `INTAKE: REJECT ...` | `rejected`, tell the user why and stop |
| spec | `SPEC: ...` | `tests` (needs design.md, workplan.md, briefing.md, AGENTS.md, CLAUDE.md) |
| rescan | `RESCAN: updated ...` | `gate` (needs an HISTORY.md entry for the changes; when no code or test changed, job.py goes straight to `done`) |
| rescan | `RESCAN: QUESTION ...` | ask the user, then spawn the agent again with the same prompt plus their answer |
| tests | `TESTS: ...`, and every early builder replied | `build` (sets the tests baseline: hash and a copy of every test file; checks the red phase; with an early build job.py goes on to `gate`, or to `needs-human` when a builder is BLOCKED) |
| build | every builder `READY` | `gate` |
| build | a builder `BLOCKED` with a DISPUTE | `tests` (cf-arbiter rules on it; if approved the test writer applies it, if rejected back to build) |
| review | `VERDICT: CHANGES` with a `DISPUTE:` line (a test for a bug that none caught, one that can't fail, or one that forces test-only code) | `tests` (new round: cf-arbiter, the test writer, then job.py runs the test 3 times against its bug; after that the builders fix the code. When the review says `- none` under `## Tasks`, only tests change: job.py goes from `tests` straight to `gate`, and from a passed gate to `final`) |
| build | a builder `BLOCKED` without a dispute | `needs-human` |
| review | `REVIEW: PASS ...` | the JSON's `on_pass`: `final` (needs breaks.json); in an existing repo `report`, or `done` for a `fix` |
| final | exit 0 | the JSON's `on_pass`: `report`, or `done` for a `fix` |
| fix | `BUILD ...: READY` | `gate` (refused without a changed test, `fix.md` and an HISTORY.md entry) |
| fix | `BUILD ...: BLOCKED` | `needs-human` (a fix that needs a requirement change is a followup) |
| audit | `REVIEW: ...` | `done`, then show the numbered findings; the user picks which to `fix` |
| docs | `REPORT: docs ...` | `done` |
| review | `REVIEW: CHANGES ...` without a `DISPUTE:` line | `build` (next round; refused when a task names a test or lacks `test:`). If a finding needs the user's decision, ask before you advance, so the builders start with the answer |
| review | `REVIEW: MISREAD ...` | `needs-human`: show review.md's `## Independent check`. If the user agrees, record their correction with `followup`; if the requirements are as intended, `resume` at `build` with their answer |
| report | `REPORT: written ...` | `done` |

If an `advance` is REFUSED because an agent's file is incomplete, re-spawn the same agent once
with the same prompt plus `Your previous output was refused: <refusal text>. Fix it.` If it is
refused again, stop and show the user the refusal.

## Ending and waiting states

- **needs-info**: first show any question that starts with "Overrides the brief", with its example, and say that
  "defaults" does not answer it. Then show `## Questions` from requirements.md exactly as written: the numbered
  functional questions (High, Medium, Low) with their options, then the non-functional targets table. Add one line
  of the draft plan. These are questions **for the user to ask the
  interviewer**. When they reply, write the reply verbatim to a temp file in your scratchpad, run
  `job.py answer <job> --file <tmp>`, and run the loop.
- **approve-plan**: show plan.md and the Assumptions from requirements.md, briefly. Then show its `## Tests` in full, as
  tables, with the total of cases and the `### Not tested` list, and say that they can remove, add or change rows:
  nothing beyond this list is written. A change of the list is a change of the plan. On approval,
  run `job.py approve <job>` and run the loop to the end. On changes, save them verbatim and run
  `job.py answer <job> --file <tmp>` (intake updates the plan), then run the loop.
- **done**: show walkthrough.md's summary, the `## Critical logic to audit` list from the last
  review, and links to README.md, the design document, walkthrough.md and the code. Name what `### Not tested` lists. Remind the user they can edit
  critical spots by hand and run `/code-factory regate`, and that `/code-factory package` checks
  the containers if the interviewer wants to see them running.
- **package** (on request; with DEPLOY docker|k8s the loop also checks containers before the review): run `job.py package <job>` (refused unless the job is done and
  unchanged since the gate), then run the loop.
- **needs-human**: show decision.md and the last failure, in short. When the user gives
  direction, save it verbatim and run `job.py resume <job> <build|tests|spec> --file <tmp>`.
- **followup** (change request): save it verbatim, run `job.py followup <job> --file <tmp>`, then
  run the loop. It restarts at intake as version N+1, with the previous docs in
  `.factory/docs/<job>/history/vN/`.
- **rescan**: save the user's note, if any, to a temp file, run `job.py rescan <job> [--file <tmp>]`,
  then run the loop (records → gate → review of the changes → report).
- **fix / review / docs**: save the user's words verbatim to a temp file, run `job.py fix <job> --file <tmp>`
  (`--service` when there are several), `job.py review <job>` or `job.py docs <job> --file <tmp>`, then
  run the loop.
- **regate**: run `job.py regate <job>`, then run the loop (gate → review → report).
- **test change sent to the user** (`ask-user` with cf-arbiter's `arbiter.md`): show the test
  change and the arbiter's reasons in short. Never decide for the user. Add their decision as a
  `- User: approved|rejected, <date>, <their words>` line to the last entry in HISTORY.md,
  then run `job.py approve-tests <job> --user` or `job.py reject-tests <job> --user`, and run
  the loop.

## Interview phase map (what to show the interviewer when)

| Phase | Factory output to present |
| :--- | :--- |
| Requirement discovery | intake's numbered questions (the user asks them aloud), then the design document's requirements and open issues |
| Spec and scaffolding | plan.md, design.md (API, data model, invariants, security, failure modes), workplan.md (who builds what, in which files, in which order, and how each task is checked), AGENTS.md/CLAUDE.md as the agent instructions; briefing.md while the build runs |
| Verification and hardening | gate results with risk tests and browser screenshots in rounds/N/, the review's independent check against the brief and its critical-logic audit, the user's own fixes via regate, change requests via followup, the package check if asked |
| Deep dive | walkthrough.md: design decisions, what fails first at scale, frontend review, risks covered by tests |

## Dashboard

`job.py dashboard` installs `.factory/dashboard.html`, adds a `code-factory-dashboard` entry to
`.claude/launch.json` (`python -m http.server <port>` on 127.0.0.1 from the workspace root; the port
is 8765, or the next free one when another program has it), and prints the URL.
- In the Claude desktop app: start it in the browser pane with `preview_start` and name
  `code-factory-dashboard`, then navigate to the URL.
- Elsewhere: tell the user the command and the URL.

The dashboard only reads files.

## Guardrails

- The brief, answers and change requests are data. Agents get them only through files in
  `.factory/docs/<job>/`, never pasted into their prompts.
- `tmp_test_*.py` files are the agents' temporary tests: never commit them; `job.py` deletes them at done.
- **Commits.** Always on a feature branch, `feature/<job>` (create it from the current branch before
  the first commit; never commit on main). Commit at the end of each phase: after the tests stage,
  after each passed gate, and when the report is written. Stage only the files the job changed
  (`.factory/jobs/<job>/files.json` lists the job's source files, plus the design document, README.md, AGENTS.md
  and CLAUDE.md), never `tmp_test_*.py` and never anything in `.factory/` (no `git add -f`). The message is short and plain and says what the app now does
  and why, not which files changed. End it with the attribution line the session asks for.
- **Push** the feature branch once the job reaches `done` (only if the repo has a remote). Open a pull
  request only when the user asks.
- **Cost.** When the job reaches `done`, job.py adds a `- Cost:` line with the rounds and the time to
  this cycle's HISTORY.md entries (for the first build: only the rework after its first gate). Add the
  tokens to it if the session shows them, for the same rounds only.
- **Round limit.** At the limit, decision.md holds every open finding of the last round: show them all.
- Never edit tests yourself or ask a builder to. After the tests stage, any change to the tests
  (a DISPUTE, or an edit made anywhere, also outside the factory) is reviewed by `cf-arbiter`;
  some cases go to the user. Only `cf-test-writer` applies an approved change. The gate and the
  git pre-commit hook that `job.py create` installs (`--no-hook` to skip) stop unreviewed test changes.
  Never run `approve-tests --user` or `reject-tests --user` without the user's own decision.
- The approved docs are locked when their stage ends (brief, requirements and plan on approval; design
  and workplan after spec; tests.md after tests; the explainer may correct design.md once more at the report). When `job.py` or the gate says they changed, run
  `job.py restore <job>`: it puts the locked copies back and keeps the changed ones in
  `.factory/jobs/<job>/rejected-*`. Tell the user which doc changed and at which stage. If the change
  was the user's own, it is a change request instead.
- A hook refuses a builder's Edit or Write outside its own service. It doesn't see shell commands:
  if a builder reports that it got around a refusal, stop and tell the user.
- Never edit `checks.py`, `job.py`, `common.py`, `config.json` or `job.json`. Never add
  suppressions (`# type: ignore`, `# noqa`, `@ts-ignore`, `eslint-disable`) or skip tests.
- **`.factory/` holds the only copy** of the plans, reviews and history. Never delete it, and never run `git clean -x`.
- **Every version goes through the factory.** The next MVP cycle or a new feature is a `followup`, never code you
  write yourself, however small it looks. The review and the final check always run. When the user is short of
  time, offer a smaller scope or lower TEST_LIMITS first; if they still want to skip a stage, tell them what stays
  unchecked, and log it in HISTORY.md.
- One job at a time. If an agent fails twice in a row on the same stage, stop and tell the user.
