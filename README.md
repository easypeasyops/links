# links

[![CI](https://github.com/easypeasyops/links/actions/workflows/ci.yml/badge.svg)](https://github.com/easypeasyops/links/actions/workflows/ci.yml)

The `links` domain's apps, deployed on [easypeasyops/platform](https://github.com/easypeasyops/platform).
Each app lives in its own folder under `apps/`, with its code, tests, deploy values, scripts
and docs (platform plan 3.5):

| App | What it is | Docs |
| --- | --- | --- |
| [shortly](apps/shortly/) | A URL shortener: `POST /links`, `GET /{code}` | [README](apps/shortly/README.md) · [Design](apps/shortly/docs/DESIGN.md) · [Runbook](apps/shortly/docs/RUNBOOK.md) |

At the repo root: CI and releases (`.github/workflows/`), `platform.lock` (the platform commit
every app here is tested and deployed against) and `CLAUDE.md`.

Releases are per app, from `<app>/vX.Y.Z` tags: `bump.yml` opens the version bump PR,
`tag-release.yml` tags it once merged, `release.yml` publishes the image and opens staging's
deploy PR, and `promote.yml` and `rollback.yml` open the deploy PRs for prod and for going
back. Argo CD deploys each environment from `apps/<app>/deploy/envs/<env>.yaml` on `main`.
In Slack, `/shortly` in #shortly-deploys starts the same workflows. shortly's README,
Release and Deploy, has the steps.
