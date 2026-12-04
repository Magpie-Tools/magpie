# Performance Validation Harness

This folder provides a runnable validation harness for million-scale readiness:

- API latency/error SLO checks via `k6`
- queue depth / DB growth snapshots
- dropped-statistics budget checks from backend logs
- one-command release gate runner

## Backend toolchain and dependency checks

Backend source builds use Go `1.27.4`. Before releasing a toolchain or
dependency upgrade, run these checks from the sibling `maglane-backend`
repository:

```bash
go test ./... -count=1
go test -race ./... -count=1
go vet ./...
go build ./cmd/maglane
go run golang.org/x/vuln/cmd/govulncheck@v1.8.0 ./...
```

Set `MAGLANE_TEST_POSTGRES_DSN` to an isolated PostgreSQL test database to include
the storage, migration, ingestion, and operation-budget checks. Backend CI
provides that database automatically.

The backend also has benchmarks for current plaintext queue decoding, real
Redis dequeue/requeue cycles with one worker and concurrent workers, and HTTP
checks with normal and oversized judge responses. The concurrent queue case
uses 32 workers when `GOMAXPROCS=4`. Use a separate Redis instance and an empty
database for queue benchmarks. From the `maglane` repository root, for example:

```bash
docker run --rm -d --name maglane-bench-redis \
  -p 127.0.0.1:16379:6379 redis:7-alpine \
  redis-server --save '' --appendonly no

cd ../maglane-backend
REDIS_URL=redis://127.0.0.1:16379 \
MAGLANE_BENCH_REDIS_URL=redis://127.0.0.1:16379/15 \
GOMAXPROCS=4 go test -p 1 ./internal/jobs/queue/proxy ./internal/jobs/checker \
  -run '^$' -bench '^Benchmark' -benchmem -benchtime=1s -count=5

docker stop maglane-bench-redis
```

Compare the old and proposed versions on the same host with the same workload.
Record allocations and throughput, plus any cryptographic operations, JSON
encodes, Redis commands, or database queries added per check. The current
plaintext payload must reuse its stored route hash, and normal requeues must
leave the payload untouched. These local benchmarks supplement the load and
soak gate below.

## Statistics and queue scaling regressions

Run `--migrate-only` before starting the updated backend. The migration adds
the statistics event ledger and the durable reputation refresh queue. Stop
checker instances running the previous queue implementation during the
upgrade so every active worker uses lease renewal and fenced completion.
The updated queue marks leases in scheduling scores. Previous workers cannot
share the queue safely with this implementation. Bulk requeue preserves active
checks and returns the number of waiting routes actually rescheduled; it leaves
expired leases available for normal recovery.
Old and current hashes may coexist for one route after bootstrap. Updated
workers reconcile them atomically when they encounter an old alias. They merge
workspace owners and consume the alias while preserving any active current
lease. This reconciliation requires no queue flush or additional database
migration; keep the encryption key stable and the shard count consistent.

The backend tests include stream recovery with a partial pending batch,
transactional replay deduplication, concurrent reputation claims, queue head
repair, ownership changes during checks, and lease renewal between retries.
They also cover bulk scheduling during a check, imports from legacy and other
configured shards, and cancellation during statistics acknowledgement. Stream
workers leave unacknowledged events pending on shutdown, and recovery applies
each committed event once through the ledger. The in-memory fallback makes one
final persistence attempt bounded by the 30-second database timeout.
Set `MAGLANE_TEST_REDIS_URL` to a disposable Redis database to run recovery
against real Redis. Without it, recovery tests use miniredis.
Set `MAGLANE_TEST_QUEUE_REDIS_URL` to a separate empty disposable Redis database
to run queue races against real Redis. The queue fixture flushes that database.
The recovery suite includes cancellation and replay of a 5,001-event batch when
both real Redis and PostgreSQL are configured. Unset `REDIS_URL` and `redisUrl`
during full suites so connection-failure fixtures can set their own addresses.
Alias regressions also cover concurrent migrations, current claims and owner
imports during migration preparation, stale source leases, and expired current
leases with both plaintext and encrypted compatibility payloads.

`BenchmarkProxyQueueLegacyRekey` measures the compatibility cycle with distinct
old aliases and eight existing owners per current route. The alias adds a
ninth owner, exercising the atomic payload merge. Use the same empty
`MAGLANE_BENCH_REDIS_URL` fixture as the normal cycle benchmark and compare it
separately from steady-state plaintext throughput.

With `MAGLANE_TEST_POSTGRES_DSN` set, scaling regressions also exercise a
65,536-route rotator pool, one million managed routes during usage writes,
200,000 unrelated history rows during uptime selection, and coalesced source
health updates for a 10,000-route source. The usage test logs component timings
and verifies that the write does not query inventory.

`BenchmarkCheckerClientCacheChurn` measures distinct-route replacement at
2,048, 8,192, and 16,384 cache entries with serial and concurrent workers.
It excludes transport construction and network requests. Add it to the queue
benchmark comparison before changing worker counts.

Compose forwards `PROXY_REPUTATION_REFRESH_WORKERS`,
`PROXY_REPUTATION_REFRESH_BATCH_SIZE`, and
`PROXY_REPUTATION_REFRESH_INTERVAL_SECONDS`. Workers drain persisted work
continuously, and idle or failed workers wait for the configured interval.
Monitor `maglane_proxy_reputation_refresh_pending` and
`maglane_proxy_reputation_refresh_oldest_age_seconds`. Source counts coalesce
in a separate loop controlled by `SCRAPE_SOURCE_STATS_REFRESH_INTERVAL_SECONDS`
and `SCRAPE_SOURCE_STATS_REFRESH_BATCH_SIZE`.

## Bulk proxy deletion

Validate delete-all separately from checker throughput. Bulk deletion processes
5,000-route batches, deduplicates affected scrape sources, and refreshes source
counts and health once after the committed batches. The final orphan lookup is
also batched. No schema or configuration change is required for this correction.

From `maglane-backend`, with an isolated PostgreSQL test database:

```sh
MAGLANE_TEST_POSTGRES_DSN='host=127.0.0.1 port=55437 user=checker_test password=checker_test dbname=checker_test sslmode=disable' \
MAGLANE_TEST_BULK_DELETE_ROUTES=70000 \
  go test ./internal/database -run '^TestBulkProxyDeletion' -count=1 -v -timeout=10m
```

The fixture includes 41 overlapping sources, four checker rules, tagged plan
cascades, source health, usage, and ownership shared with another workspace. It
asserts one source-health aggregate, successful orphan loading beyond PostgreSQL's
parameter limit, and correct counts when a later batch fails. The backend's
`docs/performance/tag-checker-settings.md` records before/after component timings
and their limits. Also measure API completion while checkers and scrapers run at
the intended production load; the database fixture excludes Redis cleanup and
live snapshot reconciliation.

## Tag checker rules and shared results

Tag settings resolve from runtime snapshots with no additional per-check
cryptographic operations, JSON encodes, Redis commands, or database queries.
Asynchronous statistics persistence adds one evidence-column JSON encode per
physical event and latest rows for participating workspaces. Shared results
retain independent workspace verdicts and current configuration keys.

The backend's `docs/performance/tag-checker-settings.md` records snapshot
lookup, million-assignment retained memory, stream serialization, SQL budgets,
and PostgreSQL throughput at one and eight workspaces. The eight-workspace
sample has a substantial persistence cost, so run the load and soak gate with
the sharing level expected in production. From `maglane-backend`:

```sh
go test ./internal/checkerconfig -run '^$' -bench '^Benchmark' -benchmem -count=3
# Set MAGLANE_TEST_POSTGRES_DSN to an isolated test database first.
go test ./internal/database -run '^TestCheckerEvidencePersistenceOperationBudgetPostgres$' -count=1 -v
MAGLANE_TEST_CHECKER_SCALE_ROUTES=1000000 \
  go test ./internal/database -run '^TestCheckerRefreshScalePostgres$' -count=1 -v -timeout=20m
MAGLANE_TEST_CHECKER_SCALE_ROUTES=1000000 \
  go test ./internal/dashboard -run '^TestRecentChecksEvidenceLookupsAreBoundedPostgres$' -count=1 -v -timeout=20m
```

The scale regression loads a million routes that all have checker overrides. It
measures unchanged reconciliation and one-route tag membership and rule edits.
The dashboard regression runs the recent-checks query of a snapshot build on a
million routes. Allocation limits and SQL execution
plans catch workspace-wide reads even when projection writes remain scoped.
The regular suite uses 20,000 routes; the explicit million-route run is a release
validation gate. Column-only saves have a separate regression asserting that no
checker refresh occurs.

Keep the queue hash-reuse and scheduling-only requeue regressions in the full
test suite. Configurations and relevant assignments are refreshed outside
workers; queue payloads do not carry tag rules. The feature requires the new
frontend and every backend instance, with `--migrate-only` completed before
workers restart. Legacy current health starts unknown until matching checks
arrive, which also affects TCP rotator pools immediately after the upgrade.

## Prerequisites

- running Maglane stack (`docker compose up -d`)
- `k6`
- `docker` with compose support

## Auth inputs

All suites in one gate run use the same account, so the read suites see the
seeded pool and repeated imports land in the same workspace. Supply one of:

- `MAGLANE_TOKEN` (recommended for CI and required where public registration is
  disabled, which includes the production Compose file)
- `MAGLANE_USER_EMAIL` + `MAGLANE_USER_PASSWORD`; the first suite registers the
  account when it does not exist and `MAGLANE_REGISTER_IF_MISSING=true` (default)

With neither, `run-gate.sh` registers a new account with a random password and
saves its credentials to `perf-account.env` (mode `0600`) in the artifact
directory. Running a suite directly without credentials registers a new,
empty account each time.

Optional:

- `MAGLANE_BASE_URL` (default `http://localhost:5656`)
- `MAGLANE_COMPOSE_FILE` (default `<repo>/docker-compose.yml`)
- `MAGLANE_ENV_FILE` (default `<repo>/.env`)

## Workload scripts

- `k6/seed.js`
  - imports the whole proxy pool once; `run-gate.sh` runs it before the start
    snapshot
- `k6/read-path.js`
  - the requests the UI makes on first load: the proxy list (40 rows with the
    default columns), filter options, the dashboard query, the viewer, and a
    proxy's check history (first page of 20, newest first)
  - default duration: `30m`
- `k6/write-path.js`
  - sustained `/api/addProxies` ingestion from the proxy pool
  - default duration: `30m`
- `k6/mixed-soak.js`
  - mixed read/write soak profile
  - default duration: `2h`

The dashboard query in `read-path.js` is a copy of `DASHBOARD_QUERY` in
`maglane-frontend/src/app/services/graphql.service.ts`. Update both together.

### Proxy pool

Imports draw from a finite pool, so the routes a run adds are bounded by the
pool size. By default the pool holds 10,000 generated routes in the RFC 5737
documentation networks (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`).
Those addresses are never routed on the public internet, so the checker's
attempts to reach them cannot touch a third-party host; every such route checks
as dead. Set `PERF_PROXY_POOL_SIZE` (up to 49,158,144) to the route count you
want to measure, or set `PERF_PROXY_FIXTURE_FILE` to a text file of controlled
proxy addresses instead. Set one or the other, not both. k6 reads a fixture
file once and shares it between VUs. Blank lines are ignored, and an empty
file fails before requests start. Use reachable proxies on an isolated network
when checks should exercise controlled services.

`seed.js` imports the pool in batches of `PERF_SEED_BATCH_SIZE` (default
`5000`) within `PERF_SEED_MAX_DURATION` (default `2h`). It fails when an import
response is invalid or when no proxy is visible afterwards, for example because
the blacklist rejected the pool. Because seeding happens before the start
snapshot, the suites' imports repeat existing routes and measure reimport
behavior. Run a separate churn exercise with new and deleted routes to assess
inventory growth and cleanup under load.

### Pass criteria

Each scenario has an error budget: 1% of requests for reads and 2% for imports.
A request counts against it when any of its checks fails, whether through an
HTTP error, a malformed body or an HTTP-200 GraphQL error. The
`perf_invalid_responses` and `http_req_failed` thresholds both enforce the
budget per scenario. Each scenario must also issue requests and may drop at
most `PERF_MAX_DROPPED_ITERATION_RATIO` (default `0.001`) of its scheduled
arrivals; at 30 requests per second for 30 minutes that allows 54 drops. Short
runs allow none. These failures propagate to `run-gate.sh` before it can
report PASS.

Read and mixed suites require an existing proxy in the authenticated workspace
for statistics requests. Missing samples fail setup, with a failed
missing-sample metric; the suites never replace statistics requests with list
reads.

The command regression runs the shipped suites against a disposable HTTP
fixture. It covers valid responses, the UI's request parameters, HTTP-200
application errors inside and beyond the error budget, missing sample proxies,
seeding, the pool bounds and insufficient VUs. Run it with k6 installed:

```bash
python3 -m unittest discover -s scripts/tests -p test_perf_gate.py -v
```

Distribution CI installs k6 `2.3.0` and runs this regression with the tooling
suite. Set `MAGLANE_TEST_PERF_ARTIFACT_DIR` to retain fixture command logs and
summaries while investigating a failure.

## Quick run

```bash
cd scripts/perf
./run-gate.sh
```

The gate seeds the proxy pool, captures the start snapshot, then runs 30-minute
read and write suites plus a required 24-hour mixed soak. Release mode rejects
shorter soaks and missing drop-budget logs.
For a short functional check, use `PERF_GATE_MODE=smoke ./run-gate.sh`. Smoke
mode defaults to one minute per read/write suite and two minutes of mixed load;
it does not establish production capacity.

For an extended release soak:

```bash
PERF_SOAK_DURATION=72h ./run-gate.sh
```

If your running stack is in another directory (for example installer-created `~/maglane`), point the scripts to that Compose/env pair:

```bash
MAGLANE_COMPOSE_FILE=~/maglane/docker-compose.yml \
MAGLANE_ENV_FILE=~/maglane/.env \
./run-gate.sh
```

## Snapshot and budget tools

- `capture-snapshot.sh`
  - collects:
    - legacy `proxy_queue` plus supported proxy queue shards `0` through `127`
    - legacy `scrapesite_queue` plus supported scrape queue shards `0` through `63`
    - `proxies` row count
    - `proxy_statistics` row count
    - `proxy_statistics.response_body` non-empty row count
    - table/database byte sizes, including every statistics partition and its indexes
- `assert-snapshot-delta.sh <start> <end>`
  - checks growth deltas against configured budgets
- `check-drop-budget.sh`
  - parses backend logs for `dropped_total` from proxy-statistics queue drops
  - log source controls:
    - `PERF_DROP_BUDGET_SOURCE=auto` (default): compose backend logs if available, else `PERF_BACKEND_LOG_FILE` if set, else fail
    - `PERF_DROP_BUDGET_SOURCE=compose`: require compose backend logs
    - `PERF_DROP_BUDGET_SOURCE=file`: require `PERF_BACKEND_LOG_FILE`
    - `PERF_DROP_BUDGET_SOURCE=skip`: available only with `PERF_GATE_MODE=smoke`

Queue collection uses 194 fixed `ZCARD` reads in a short atomic aggregate. It
includes shards left over from earlier shard counts and performs no keyspace
scan. Its Redis work stays constant as proxy payload keys grow. Keep the shard
bounds in sync with the backend's supported limits when increasing those limits.

## Budget env overrides

You can tune gate budgets for your infra:

- `PERF_MAX_PROXY_QUEUE_DEPTH_DELTA` (default `50000`)
- `PERF_MAX_SCRAPESITE_QUEUE_DEPTH_DELTA` (default `5000`)
- `PERF_MAX_PROXY_STATISTICS_ROW_DELTA` (default `25000000`)
- `PERF_MAX_PROXY_STATISTICS_RESPONSE_ROWS_DELTA` (default `250000`)
- `PERF_MAX_PROXY_STATISTICS_BYTES_DELTA` (default `16106127360`)
- `PERF_MAX_DATABASE_BYTES_DELTA` (default `21474836480`)
- `PERF_PROXY_STAT_DROPS_BUDGET` (default `0`)
- `PERF_MAX_DROPPED_ITERATION_RATIO` (default `0.001`, share of each
  scenario's scheduled arrivals that k6 may drop; at least `0` and below `1`)
- `PERF_DROP_LOG_SINCE` (gate default: start timestamp; standalone default: `24h`)
- `PERF_DROP_BUDGET_SOURCE` (default `auto`)
- `PERF_BACKEND_LOG_FILE` (used when drop-budget source is `file` or `auto` fallback)

## Suite-level load controls

The `k6` scripts expose per-suite rate/vu env vars (for example `PERF_RATE_PROXY_PAGE`, `PERF_RATE_ADD_PROXIES`, `PERF_SOAK_RATE_PROXY_PAGE`). See each script header for defaults.
See [Proxy pool](#proxy-pool) for `PERF_PROXY_POOL_SIZE`, `PERF_PROXY_FIXTURE_FILE`
and the seeding controls.

## Local backend (no backend container)

If you run backend with `go run` and only keep Postgres/Redis in compose, capture backend logs and pass them into the gate:

```bash
# terminal 1
cd ../maglane-backend
go run ./cmd/maglane 2>&1 | tee /tmp/maglane-backend.log
```

```bash
# terminal 2
cd scripts/perf
PERF_BACKEND_LOG_FILE=/tmp/maglane-backend.log ./run-gate.sh
```

The artifact directory contains start/end snapshots and JSON summaries from the
seed step and all three k6 suites. Keep backend logs for the complete run,
including rotated logs, and record hardware, route count, pool size, shard
count, tenant sharing, checker/scraper settings and maintenance settings with
the results. A passing small dataset does not establish throughput for millions
of proxies; raise `PERF_PROXY_POOL_SIZE` or seed the workspace to the intended
route count first.
