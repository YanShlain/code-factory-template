# Checklist: worker or queue (processes jobs in the background)

## Intake questions

- Where do jobs come from, and who can add them?
- Must each job run exactly once, at least once, or at most once?
- What happens on failure: how many retries, with what delay, and where do failed jobs go?
- Does job order matter?
- What happens to running jobs on shutdown or crash?

## Input variants

- The same job sent twice (duplicate message, retry after a timeout).
- Malformed or partial payloads; wrong types; missing fields.
- Empty, huge, or very many jobs at once.
- Jobs that arrive out of order.
- Jobs for data that was changed or deleted since they were queued.

## Paths

- Job succeeds; job fails and is retried; job fails for good (dead-letter).
- Worker crashes mid-job; worker shuts down cleanly with jobs in flight.
- Queue or storage is down; a downstream service is slow or down.
- Timeouts per phase: waiting for a job, running a job, calling a downstream service.
