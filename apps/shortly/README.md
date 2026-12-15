# shortly

[![CI](https://github.com/easypeasyops/links/actions/workflows/ci.yml/badge.svg)](https://github.com/easypeasyops/links/actions/workflows/ci.yml)

A URL shortener built as a hands-on DevOps practice project: uv, strict typing, tests, CI/CD, containers, and observability.

## Docs

- [Design](docs/DESIGN.md): architecture, decisions, failure modes, security
- [Runbook](docs/RUNBOOK.md): release, deploy, rollback, incident playbooks

## API

| Method | Path       | Result                                                     |
|--------|------------|------------------------------------------------------------|
| GET    | `/`        | Web UI: create a link in the browser                       |
| POST   | `/links`   | `{"url": "...", "ttl_seconds": 3600}` → 201 with `code`, `short_url` · 429 + `Retry-After` over the per-client limit (burst 20, then 60/min) |
| GET    | `/{code}`  | 307 redirect · 404 unknown · 410 expired (for 7 days; then the cleanup job deletes it and it's 404) |
| GET    | `/healthz` | Liveness: process is up (no dependencies checked)          |
| GET    | `/readyz`  | Readiness: 503 if the database is unreachable              |

Interactive docs at `/docs` while the server runs.

## Development

Requires [uv](https://docs.astral.sh/uv/) and Docker.

```bash
uv sync                          # create .venv from uv.lock
uv run pre-commit install        # local quality gate
cp .env.example .env             # local config (git-ignored)
docker compose up -d --wait      # Postgres on localhost:5432
uv run alembic upgrade head      # apply migrations
uv run shortly                   # http://localhost:8000
```

## Tests

```bash
uv run pytest                        # everything; starts a throwaway Postgres via testcontainers
uv run pytest -m "not integration"   # fast loop, no Docker needed
```

Without Docker, integration tests are skipped locally. In CI they fail instead of skipping.

Coverage is reported on every run but only *enforced* in CI (90% floor on the full suite).
To reproduce CI exactly: `uv run pytest --cov-fail-under=90` with Docker running.

## Container

```bash
docker compose --profile app up -d --build --wait   # Postgres → migrate (one-shot) → app
SHORTLY_IMAGE=shortly:dev scripts/smoke.sh          # the same black-box test CI runs
docker compose --profile app down -v
```

The image is multi-stage (build tools never ship), runs as UID 10001 with read-only code,
has pip removed, and handles SIGTERM gracefully. Migrations run as a separate one-shot
command (`alembic upgrade head`) from the same image — never on app startup.

## Observability

| Signal  | Where | Notes |
|---------|-------|-------|
| Logs    | stdout, one JSON object per line | `request_id` on every line; `trace_id` when tracing is on |
| Metrics | `GET /metrics` on port 9100 (Prometheus only, by NetworkPolicy) | RED metrics by route *template*, plus links created, resolutions, code collisions |
| Traces  | OTLP/HTTP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set | request span → SQL spans (psycopg) |

Every response carries `x-request-id` (a valid caller-supplied ID is propagated).

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318 \
  docker compose --profile app --profile obs up -d --build --wait
# Prometheus: http://localhost:9090   Jaeger: http://localhost:16686
```

Useful queries:

```promql
sum by (route, status) (rate(http_requests_total[5m]))                       # traffic & errors
histogram_quantile(0.99, sum by (le, route) (rate(http_request_duration_seconds_bucket[5m])))  # p99
rate(code_collisions_total[1h])                                              # code space filling up?
```

## Release

Every step opens or merges a PR; nothing is tagged or deployed by hand.

1. **Bump.** In Slack, `/shortly release patch` (or `minor`) in #shortly-deploys; or
   **Actions → Bump version**; or:

   ```bash
   gh workflow run bump.yml --repo easypeasyops/links -f app=shortly -f part=patch
   ```

   `bump.yml` opens the PR `shortly X.Y.Z` (the version in `pyproject.toml` and `uv.lock`),
   which merges itself once `ci` is green. Apply a migration the new version needs first.
2. **Tag.** `tag-release.yml` tags the merge commit `shortly/vX.Y.Z`.
3. **Release.** `release.yml` checks the tag matches `pyproject.toml`, builds and **scans
   before publishing**, pushes a multi-arch (amd64 + arm64) image to
   `ghcr.io/easypeasyops/links/shortly` with an SBOM and provenance, signs a provenance
   attestation (Sigstore, keyless), and creates a GitHub Release whose notes contain the
   image **digest**. It then opens staging's deploy PR.

```bash
gh attestation verify oci://ghcr.io/easypeasyops/links/shortly@sha256:<digest> --owner easypeasyops
```

The `/shortly` command is [deploybot](https://github.com/easypeasyops/hotel_social_posts/tree/main/apps/deploybot);
`/shortly status` says which release each environment runs. If a step fails, or to tag by
hand: [RUNBOOK, Cut a release](docs/RUNBOOK.md#cut-a-release).

## Deploy

Argo CD deploys each environment from `deploy/envs/<env>.yaml` on `main`, within a minute
of a merge: **a merged PR that changes `image.digest` is the deploy**. The same digest goes
to staging, then prod (build once, deploy many).

| Step | How |
| --- | --- |
| Staging | The release's deploy PR merges itself once `ci` (which verifies the digest's provenance) is green |
| Prod | `/shortly promote`, **Actions → Promote to prod**, or `gh workflow run promote.yml --repo easypeasyops/links -f app=shortly` opens the PR giving prod staging's digest. Review and merge it yourself. Prod is a canary: 10%, then 50% of traffic, each step judged by Prometheus |
| Roll back | `/shortly rollback staging` (or `prod`), **Actions → Roll back**, or `rollback.yml`: the PR back to the previous release. Staging's merges itself; prod's waits for review |

Only images built by this repo's `release.yml` from a release tag run in staging and prod:
CI and `scripts/promote.sh` check the provenance (the platform's `scripts/verify-image.sh`),
and the cluster's admission policy (Kyverno) refuses anything else, even from a hand-run
`kubectl`. Namespaces enforce the **restricted** Pod Security Standard. Details:
[RUNBOOK, Deploy](docs/RUNBOOK.md#deploy) and [Roll back](docs/RUNBOOK.md#roll-back).

### The local cluster

The environments run on a kind cluster built by the platform's `cluster.sh`, from a
platform checkout beside this repo. Requires Docker, [kind](https://kind.sigs.k8s.io),
kubectl, and Helm 4.

```bash
../../../platform/scripts/cluster.sh up                              # kind, Argo CD, the platform, shortly's environments
docker build -t shortly:dev . && scripts/deploy.sh staging shortly:dev   # try a local build (kind only)
```

`scripts/k8s-e2e.sh` (run in CI) deploys, promotes, breaks a release on purpose and asserts
it rolled back with zero failed requests, loads prod and checks that the
HorizontalPodAutoscaler adds pods, then checks monitoring and admission end to end. More:
[RUNBOOK, Local cluster operations](docs/RUNBOOK.md#local-cluster-operations).

## Load testing and capacity

```bash
SHORTLY_IMAGE=shortly:dev docker compose --profile app up -d --wait
scripts/loadtest.sh                          # k6 step test, app pinned to 1 CPU; prints PASS/FAIL per rate
RATES="200 250 300" scripts/loadtest.sh
```

One pod sustains about 250 req/s within the latency SLO (redirect p99 < 50 ms) and is
CPU-bound; prod autoscales on CPU from 2 pods. Method, numbers and sizing:
[DESIGN.md, Capacity](docs/DESIGN.md#capacity).

## SLOs and alerts

| SLO | Objective (30 days) |
| --- | --- |
| Redirects without a server error | 99.9% |
| Redirects under 50 ms | 99% |
| Creates without a server error | 99.5% |
| Creates under 100 ms | 99% |

Declared in `deploy/prometheus/slos.yaml`; `scripts/gen_slo_rules.py` generates the
recording rules and multi-window burn-rate alerts in `deploy/prometheus/rules/`, which
shortly's values (`deploy/service/`) hand to the platform's service chart; it ships them as
PrometheusRules along with a Grafana SLO dashboard. Every alert
has promtool unit tests, and CI fails if a rule selects a metric the app doesn't export.
Locally, `docker compose --profile app --profile obs up -d` and open
http://localhost:9090/alerts. Details: [DESIGN.md, SLOs and alerting](docs/DESIGN.md#slos-and-alerting).

## Migrations

```bash
uv run alembic revision --autogenerate -m "describe change"   # after editing src/shortly/db.py
uv run alembic upgrade head
uv run alembic upgrade head --sql                              # print SQL for review, don't run it
```

`tests/test_postgres.py` fails if `db.py` and the migrations drift apart.
