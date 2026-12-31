# Runs, fix checks and their jobs

A migration run and an expert-fix check each have their own row, and each points at a `Job` row
(`job_id`, which is also the Celery task id). This note says which row is the truth, and what happens
when they disagree.

## Source of truth

| Work | Source of truth | Its statuses | Job row |
|---|---|---|---|
| Migration run | `migration_runs` (`MigrationRunRecord`) | queued → running → completed / failed | mirror |
| Fix check | `fix_verifications` (`FixVerificationRecord`) | queued → running → done / failed | mirror |

The run or fix row changes only by one conditional `UPDATE … WHERE` (`orchestration/leases.py`): the
worker claims it, keeps a heartbeat, and finishes it; a stale check fails it if its worker is gone. For the live
engine the error then says that the outcome is not known, because the worker may have committed to the target just before;
the run page and the report show that instead of a failure. The status stays `failed`.

The job row only **mirrors** it for progress: stage text, percent, and the final status, error and
summary. The UI's run page reads the run's status; it takes only the stage and percent of an
unfinished run from the job.

## When the job write fails

Job writes from the worker are best-effort (`job_tracking.sync_job`):

* a failed write is logged (the exception type only) and swallowed: it never fails the run or the
  fix check, never escapes the Celery task, and never skips the "run failed" or "fix check failed"
  alert (the alert is sent before the job is written);
* a failed **progress** write never stops a run (before C2, one failed progress write failed the
  whole run as "stopped unexpectedly").

## Bringing a job back into step

A job can still be left saying queued or running after its run or fix finished (the write above
failed, or the worker died in between). It is repaired the next time it is read
(`job_tracking.reconcile`), by `GET /api/v1/jobs`, `GET /api/v1/jobs/{id}` and `GET /api/v1/runs/{id}`:

* if the run or fix is still queued or running, its stale check runs first (`mark_if_stale`), so a job
  is never "running" for a worker that is gone;
* if the run or fix has finished, the job's status, stage, percent, error and summary are copied from
  it (masked as every job write is);
* only the job row is written, never the run or fix; finished jobs, `ping` jobs and jobs no run or fix
  points at are left as they are.

`GET /api/v1/runs/{id}` also shows a finished run's stage and percent from the run itself: "done"
and 100 for a completed run, "stopped" for a failed one, whatever the job row says.

## Mapping

| Run / fix | Job status | Stage | Percent |
|---|---|---|---|
| queued | queued | waiting for a worker | 0 |
| running | running | from the engine | from the engine |
| completed / done | succeeded | done | 100 |
| failed / cancelled | failed | stopped | last value |
