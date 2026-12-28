# Demo guide

Three demos, from "no setup" to "production topology". Every number you will see is
**simulated** (synthetic legal corpus, simulated retrieval/latency/cost) and says so.

```mermaid
flowchart LR
    D1[1 · CLI demo<br/>30 TPE trials<br/>baseline → winner → holdout] --> D2[2 · Background job<br/>API + pause/resume/cancel<br/>idempotency]
    D2 --> D3[3 · Crash recovery<br/>SIGKILL the worker<br/>study completes, no duplicates]
    D3 --> D4[4 · Governance<br/>tenants · RBAC · audit chain<br/>encrypted secrets]
```

## Demo 1 - the optimization loop (2 minutes, nothing to start)

```bash
ragoptima demo --trials 30 --seed 0 --data-dir ./data --json-out ./data/result.json
```

What to point at (a captured run is in [`demo_output_sample.txt`](demo_output_sample.txt)):

1. The banner: *SIMULATED*, dataset hash, **87 train / 21 validation / 37 holdout - "holdout is
   untouched until the final validation"**.
2. Trial lines: TPE learning (scores climb from ~0.56 to ~0.89); `cached` marks duplicate
   configurations that cost nothing.
3. Baseline vs optimised on *train* - then the **holdout** table: the number that counts, from
   a single evaluation.
4. Paired-bootstrap CIs and the regression check, then the **verdict line**. It says
   `confirmed`, `directional`, `improved_with_regressions` or `not_confirmed`; the demo never
   claims more than the statistics support.
5. The approved YAML export - "nothing is applied anywhere".

Exit code 0 = improvement, 2 = none, 1 = bad arguments.

## Demo 2 - background experiments with control (5 minutes)

Single process, no Redis (thread pool), authentication on:

```bash
export RAGOPTIMA_EXECUTION_BACKEND=thread RAGOPTIMA_AUTH_MODE=api_key
export RAGOPTIMA_BOOTSTRAP_ADMIN_KEY=demo-admin-key RAGOPTIMA_KEY_HASH_SECRET=demo-secret
ragoptima serve --port 8000 &
ADMIN='X-API-Key: demo-admin-key'

# mint a least-privilege key for a tenant (shown once)
KEY=$(curl -s -X POST localhost:8000/api/admin/api-keys -H "$ADMIN" -H 'content-type: application/json' \
      -d '{"name":"demo-operator","role":"operator","tenant_id":"acme"}' | jq -r .api_key)
OP="X-API-Key: $KEY"

# submit - returns immediately with status "queued"; the same Idempotency-Key never starts twice
curl -s -X POST localhost:8000/api/jobs/optimization -H "$OP" -H 'Idempotency-Key: demo-1' \
     -H 'content-type: application/json' \
     -d '{"name":"nightly","algorithm":"tpe","mode":"quality_first","max_trials":12,"seed":0}' | jq '{id,status,created}'
JOB=<id from above>
curl -s localhost:8000/api/jobs/$JOB -H "$OP" | jq '{status,progress}'        # watch last_trial advance
curl -s -X POST localhost:8000/api/jobs/$JOB/pause  -H "$OP" | jq .display_status   # "pausing"
curl -s localhost:8000/api/jobs/$JOB -H "$OP" | jq '{status,progress}'        # "paused" after the current trial
curl -s -X POST localhost:8000/api/jobs/$JOB/resume -H "$OP" | jq .status          # back to "queued", same study
curl -s localhost:8000/api/jobs/$JOB -H "$OP" | jq '.result | {n_trials,best_score,holdout_improvement}'
```

A real run of exactly this flow (12 trials) paused at trial 3, resumed, and finished with
`n_trials: 12`, `best_score 0.8557` vs `baseline_score 0.6253`, `holdout_improvement +0.159`; the
trial listing had 12 distinct trial numbers (nothing repeated across the pause).

Also show: `POST …/cancel` on a running job; `GET /api/optimization/{study}/trials?sort=score&order=desc`;
submitting the same `Idempotency-Key` again (`"created": false`).

## Demo 3 - crash recovery on the production topology (5 minutes)

Without Docker (PostgreSQL 16 and Redis come from the dev wheels):

```bash
python scripts/local_stack.py        # migrate → serve + worker + beat → smoke test → PASS
```

or with Docker (`.env.stack` filled in, see CONFIGURATION_GUIDE.md §3):

```bash
docker compose --profile stack up --build -d postgres redis migrate stack-api worker beat
docker compose --profile stack ps                       # everything "healthy"
python scripts/smoke_stack.py --base-url http://localhost:8000 --admin-key "$BOOTSTRAP_KEY"
```

The crash story (also automated in `tests/test_full_stack_e2e.py`):

```bash
# 1. submit a 14-trial job; wait until progress.last_trial >= 2
# 2. kill -9 the worker process (or: docker compose kill -s SIGKILL worker)
curl .../api/jobs/$JOB   # still "running" - nobody left to update it
# 3. wait past RAGOPTIMA_JOB_LEASE_SECONDS, start a worker, let beat (or the admin endpoint) recover
curl -X POST .../api/admin/jobs/recover -H "$ADMIN"      # {"requeued": ["<job>"], …}
# 4. the job finishes with attempt=2; /trials shows 14 distinct trial numbers
```

Expected: the job audit trail shows `job.submit → job.recovered → job.succeeded`
(`system:recovery`, `system:worker`), the trial list has no duplicates, and the holdout was
evaluated exactly once.

## Demo 4 - governance in two minutes

```bash
# tenant isolation: another tenant's key gets 404, not 403
curl -i localhost:8000/api/jobs/$JOB -H "X-API-Key: $OTHER_TENANT_KEY"
# RBAC: a viewer cannot submit, an operator cannot export
curl -s -X POST localhost:8000/api/jobs/optimization -H "X-API-Key: $VIEWER_KEY" … # 403 forbidden
# encrypted connection settings: the response and the audit log never contain the secret
curl -s -X PUT localhost:8000/api/connection-settings/prod-rag -H "$ADMIN" -H 'content-type: application/json' \
     -d '{"kind":"http","config":{"url":"https://rag.example.com"},"secrets":{"api_key":"sk-live-…"}}'
# audit trail + tamper evidence
curl -s localhost:8000/api/audit/events?limit=5 -H "$ADMIN" | jq '.items[] | {seq,actor,action,outcome}'
curl -s localhost:8000/api/audit/verify -H "$ADMIN"      # {"ok": true, "events_checked": N}
```

To show tamper detection live (SQLite): edit one `audit_events.actor` value with `sqlite3`, call
`/api/audit/verify` again → `{"ok": false, "first_bad_seq": N, "reason": "event content does
not match its hash"}`.

## Talking points and honest caveats

- The *method* is the product: train/validation/holdout discipline, hard budgets, honest
  verdicts, immutable records. The simulated RAG makes it reproducible offline.
- Two trade-offs the spec expected do not reproduce in the simulation (small chunks → context
  precision; hybrid > dense on recall). This is documented, not tuned away.
- Background execution is reliable at the *study* level (checkpointed, idempotent, recoverable);
  trials within a study are sequential, and a trial in flight cannot be interrupted mid-run.
- Docker artefacts are statically validated only; the equivalent topology was run as local
  processes against real PostgreSQL 16 and Redis.
- The Next.js frontend ([FRONTEND.md](FRONTEND.md)) is separate from these demos and is wired
  only to the milestone-1 endpoints; the demos here use the API (`/docs`) or the CLI.
