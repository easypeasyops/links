# shortly — Runbook

> Last updated 2026-12-01 for v0.8.0 / chart 1.4.0. Mirrored at
> [Claude Docs](https://claude.ai/artifact/6bjjkcg6hjcAW2HbkHnUzV). Update both in the
> same PR as the change they describe (see `CLAUDE.md`).

> **Platform files live in [easypeasyops/platform](https://github.com/easypeasyops/platform)**
> (platform plan 3.4). Paths below under `deploy/argocd/platform`, `deploy/kind/`,
> `deploy/platform/`, `deploy/policies/`, `scripts/cluster.sh`, `scripts/lib/namespaces.sh` and
> `scripts/verify-image.sh` (the deploy gate) are in that repo, at the commit `platform.lock` names; so are the tests that check them.
> Run `cluster.sh` from a platform checkout beside this one (`../../../platform/scripts/cluster.sh`).

Operational procedures for shortly. shortly lives in `apps/shortly/` of the links repo (platform plan 3.5): commands and paths here assume you are in `apps/shortly/`, with `kubectl` pointed at `kind-shortly` and the platform repo cloned beside links (`../../../platform`). Design rationale lives in [DESIGN.md](DESIGN.md).

## Quick reference

| Item | Value |
| --- | --- |
| Repo | [github.com/easypeasyops/links](https://github.com/easypeasyops/links), in `apps/shortly/` |
| Image | `ghcr.io/easypeasyops/links/shortly` since v0.7.2 (released per app from links: platform plan 3.5); `ghcr.io/statsguy/shortly` up to v0.7.1. Each environment's file names its release's repository and digest. Deploy by digest, never by tag |
| Current release | v0.8.0, `ghcr.io/easypeasyops/links/shortly@sha256:76588f95b4bbb4de9a7cfe8584ba825fa33ea1a7843d3b7ec29584e7898e7fd8` (previous: v0.7.2, `ghcr.io/easypeasyops/links/shortly@sha256:656822ee670d160ebde14c40308a411c9b3d1f1aa18d0935fb6cc580ddafa950`) |
| Environments | kind cluster `shortly`; staging in namespace `shortly-staging` (Deployment, 1 replica), prod in `shortly-prod` (Argo Rollout, canary releases, HPA 2–4 replicas). On the cluster now: staging only (deployed by the platform again since platform #430); prod has been off it since platform #80. Scripts take the environment (`staging`, `prod`); `scripts/lib/namespaces.sh` maps it to the namespace |
| Capacity | about 250 req/s per pod within SLO; HPA targets about 170 (70% of a 500m CPU request) |
| Helm release | `shortly` in each namespace; the platform's service chart (digest in `deploy/application/envs/<env>.yaml`), values in `deploy/service/` and `deploy/envs/` |
| Canary (prod) | New versions get 10%, then 50% of the Gateway's traffic, each step judged by Prometheus (traffic, 5xx ≤ 1%, redirect p99 ≤ 250 ms), then 100%: about 7 min. A failed step aborts and `deploy.sh` rolls back. Rollbacks to the last 3 revisions are immediate. See Deploy |
| Deploys | GitOps: Argo CD (namespace `argocd`) syncs each environment from `deploy/envs/<env>.yaml` on `main` within 60 s. A release (`bump.yml`) reaches staging through a PR that merges itself; `promote.yml` opens prod's PR, `rollback.yml <env>` the PR back to the previous release (prod's wait for review); by hand, `scripts/promote.sh` or reverting the promotion PR. UI: http://argocd.localhost:8090 (front door) |
| Front door | Gateway `gateway/front-door` (Envoy Gateway); prod = `sho.rt.localhost`, staging = `staging.sho.rt.localhost`. Locally, always on: `http://sho.rt.localhost:8080/<code>`; the dev tools at `http://{argocd,grafana,prometheus,alertmanager}.localhost:8090` (the front door, Local cluster operations) |
| Endpoints | `/` web UI (create a link in the browser) · `/healthz` liveness · `/readyz` readiness on port 8000 · `/metrics` on port **9100** (Prometheus only, by NetworkPolicy) |
| Database | CloudNativePG Cluster `shortly-db` per namespace (Service `shortly-db-rw`); the app reads Secret `shortly-db-app` (key `uri`). The primary pod: `kubectl -n shortly-prod get cluster shortly-db -o jsonpath='{.status.currentPrimary}'` (`shortly-db-1` until a failover); psql there with `kubectl -n shortly-prod exec -it <primary> -c postgres -- psql -d shortly` |
| Backups | WAL archived continuously and a base backup hourly at :23 UTC, by the Barman Cloud plugin, to `s3://cnpg-backups/<ns>/shortly-db` (SeaweedFS, namespace `backups`), 7 days. RPO: the archive's lag (minutes); prove: `scripts/restore-drill-cnpg.sh`; restore: "Restore Postgres from a backup" |
| Cleanup | CronJob `shortly-cleanup`, hourly at :17 UTC: deletes links expired more than 7 days ago (`cleanup:` in the chart values) |
| Network | Default-deny ingress per namespace; Postgres accepts shortly only; the app may reach DNS and Postgres only (`networkPolicy` values; the platform's `deploy/app-namespace/`) |
| Logs | JSON on stdout; `request_id` and `trace_id` on every line |
| SLOs | redirects 99.9% available and 99% < 50 ms; creates 99.5% and 99% < 100 ms; 30-day window (`deploy/prometheus/slos.yaml`) |
| Alerts | Rules in `deploy/prometheus/rules/`, carried as text in `deploy/service/` (shipped by the prod release). kind: Prometheus, Alertmanager and Grafana in namespace `monitoring` (see Local cluster operations). Compose: `http://localhost:9090/alerts` |
| Admission | Kyverno (namespace `kyverno`) refuses shortly images without release provenance in `staging` and `prod`, and refuses images outside the allowlist (`deploy/policies/`; Audit, so only reported, before platform PT-111) |
| Rate limit | `POST /links`: per client IP (IPv6 /64), burst 20 then 60 per minute → 429 + `Retry-After`; state in Postgres, shared by all pods (`config.rateLimit`) |
| Alert routing | anything in `staging` → `staging`; `severity=page` → `pager`; `severity=ticket` → `tickets` (`deploy/kind/monitoring-values.yaml`) |

```bash
# Most-used commands
D=sha256:f8e4982b3a4197e0d68b83ef7bd06f0213bd54afffd65f4a088c21fd0852e046
scripts/promote.sh staging $D --pr                         # deploy = merge this PR (Argo CD syncs)
scripts/promote.sh prod $D --pr                            # after staging ran it
kubectl -n argocd get applications                         # SYNC STATUS / HEALTH per environment
git log --oneline -5 -- deploy/envs/prod.yaml              # what prod ran; roll back = revert one
kubectl -n shortly-prod get pods -l app.kubernetes.io/name=shortly # pod status
kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly --tail=100
kubectl -n shortly-prod get rollout shortly                        # prod: PHASE Healthy, or the canary's step
kubectl -n shortly-staging rollout status deploy/shortly
kubectl -n shortly-prod get events --sort-by=.lastTimestamp | tail -20
kubectl -n shortly-prod get hpa shortly                            # current CPU % vs target, replicas
curl -s http://sho.rt.localhost:8080/readyz              # the user path; staging: staging.sho.rt.localhost
```

## Health checks and key queries

shortly is healthy when every desired pod is Ready, `/readyz` returns 200 through the Service, and the 5xx rate is near zero.

```bash
NS=shortly-prod
kubectl -n $NS get rollout,deploy shortly 2>/dev/null     # READY must equal desired (prod: a Rollout, Healthy)
kubectl -n $NS get hpa shortly                             # TARGETS like "12%/70%", never "<unknown>"
kubectl -n $NS get pods -l app.kubernetes.io/name=shortly -o wide   # restarts, node placement
kubectl -n $NS run probe --rm -i --restart=Never --image=postgres:17-alpine -- wget -q -O- http://shortly/readyz   # through the Service, in-cluster
helm -n $NS status shortly                                # STATUS: deployed
```

Do not judge health through `kubectl port-forward svc/...`: it attaches to one pod and stops working when that pod is replaced.

**PromQL** (Prometheus at `http://localhost:9090` with the `obs` compose profile, or your cluster's Prometheus):

| Question | Query |
| --- | --- |
| Traffic and errors by route | `sum by (route, status) (rate(http_requests_total[5m]))` |
| 5xx ratio | `sum(rate(http_requests_total{status=~"5.."}[5m])) / sum(rate(http_requests_total[5m]))` |
| p99 latency by route | `histogram_quantile(0.99, sum by (le, route) (rate(http_request_duration_seconds_bucket[5m])))` |
| Redirect outcomes | `sum by (outcome) (rate(link_resolutions_total[5m]))` |
| Code space filling up | `rate(code_collisions_total[1h])` |
| Readiness failing | `rate(http_requests_total{route="/readyz",status="503"}[5m])` |
| Load being shed, and why | `sum by (reason) (rate(load_shed_total[5m]))` (concurrency, pool, db_timeout) |
| Pool saturation per pod | `db_pool_in_use / db_pool_size` |
| Error budget left, per SLO (1 = untouched, below 0 = overspent) | `slo:error_budget_remaining:ratio` |
| Current burn rate (1 = on pace to spend exactly the 30-day budget) | `slo:sli_error:ratio_rate1h / on(slo) group_left () (1 - slo:objective:ratio)` |

**Logs.** Filter structured fields with `jq`:

```bash
kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly --tail=500 \
  | jq -c 'select(.level=="error" or .level=="warning")'
kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly --tail=2000 \
  | jq -c 'select(.request_id=="<id from the x-request-id response header>")'
```

A `trace_id` in a log line opens the full trace in Jaeger (`http://localhost:16686`, search by trace ID) when tracing is enabled.

## Cut a release

A release is a pushed `shortly/vX.Y.Z` tag (the app, then its version: platform plan 3.5) on a `main` commit whose `apps/shortly/pyproject.toml` version matches; the workflow does the rest, publishing `ghcr.io/easypeasyops/links/shortly`. Releases up to v0.7.1 were plain `vX.Y.Z` tags and `ghcr.io/statsguy/shortly`.

1. Start the bump (semver: patch for fixes, minor for features; a major bump for breaking API changes is a hand-made PR). In Slack, `/shortly release patch` (or `minor`) in #shortly-deploys (deploybot, below); or **Actions → Bump version → Run workflow**; or:

   ```bash
   gh workflow run bump.yml --repo easypeasyops/links -f app=shortly -f part=patch
   ```

   `bump.yml` opens the PR `shortly X.Y.Z` that bumps `version` in `pyproject.toml` and `uv.lock`, with auto-merge on: it merges once `ci` is green. Its `requested_by` input names who asked, for the PR (deploybot fills it in).

   **From Slack:** deploybot (code in [hotel_social_posts `apps/deploybot/`](https://github.com/easypeasyops/hotel_social_posts/tree/main/apps/deploybot), running in the platform's `deploybot-ops`) answers `/shortly` in #shortly-deploys only. `/shortly status` (anyone there) says which release staging and prod run, from the env files on `main`; `release`, `promote` and `rollback` are for its allowed users and start the same three workflows, through its own GitHub App, with the Slack name as `requested_by`. Its reply in the channel links the run. `/shortly` alone shows the help. If it doesn't answer, check `kubectl -n deploybot-ops get pods` (Ready only while its Slack connection is up) and deploybot's RUNBOOK. The PRs this chain opens come from the `easypeasyops-release` GitHub App (variable `RELEASE_APP_CLIENT_ID`, secret `RELEASE_APP_PRIVATE_KEY`): a PR opened with `GITHUB_TOKEN` would never get its `ci` check.
2. The merge tags itself: `tag-release.yml` pushes `shortly/vX.Y.Z` on the merge commit, which starts the release. Only if that failed, tag by hand:

   ```bash
   git switch main && git pull
   git tag shortly/v0.8.1 && git push origin shortly/v0.8.1
   ```
3. Watch **Actions → Release**. Once the image is published, its `deploy-staging` job opens staging's deploy PR (`.github/scripts/deploy-pr.sh`): Deploy, below. It fails before publishing if the tag names no app, the tag and version differ or the image scan finds a fixable HIGH/CRITICAL vulnerability.
4. Copy the digest from the GitHub Release notes. Every deploy uses this digest.
   An app's **first** release creates its package (`links/shortly`) as private, so the cluster can't pull it: make it public once, under the org's **Packages → links/shortly → Package settings → Change visibility**.
5. Check the provenance. `promote.sh` and CI do this themselves for every promotion, but you can run the same check by hand:

   ```bash
   D=sha256:<digest from the release notes>
   ../../../platform/scripts/verify-image.sh ghcr.io/easypeasyops/links/shortly@$D
   # verified: built by …/release.yml@refs/tags/shortly/v0.7.2, from … refs/tags/shortly/v0.7.2 @ <commit>
   ```

   It must exit 0. Record the digest in the Quick reference above when it is worth documenting (`tests/test_deploy_gate.py` and the e2e verify and use the digest documented there); the release reaches staging without it.

**If the release workflow fails**

| Failing step | Cause | Fix |
| --- | --- | --- |
| Bump version: `… is already tagged` | That version was released before | Bump again (`part=minor`), or fix `version` by hand in a PR |
| Bump version: `doesn't hold … exactly once` | `pyproject.toml` or `uv.lock` doesn't hold the version where the workflow looks | Fix the file in a PR, then run it again |
| Tag must match pyproject version | Tagged the wrong commit, or forgot the bump | `git push --delete origin vX.Y.Z && git tag -d vX.Y.Z`; fix; re-tag |
| Scan image | New fixable CVE in a dependency or base image | Bump it (`uv lock --upgrade-package <pkg>`, merge the Dependabot PR, or for a Debian package move `APT_UPGRADED` in the Dockerfile), merge, re-tag |
| Build and push | Registry or network error | Re-run the job; nothing was published |
| Attest / Create release | Permissions or API error | Re-run the job; the image is already pushed, so the digest is unchanged |
| Open the staging deploy PR | The release app's token (variable or secret missing, app not installed on links) or an API error | Re-run the job; or open the PR by hand: `scripts/promote.sh staging <digest> --pr` |

Never move or re-use a published tag; cut a new patch version instead.

## Deploy

Staging and prod are deployed by **Argo CD from git** (docs/DESIGN.md, GitOps with Argo CD). What runs in an environment is the `image.repository` and `image.digest` in `deploy/envs/<env>.yaml` on `main` (`promote.sh` writes both); a merged PR that changes it is the deploy, and Argo CD applies it within a minute. Promote the verified digest to staging, check it, then promote the identical digest to prod. Never rebuild for prod.

1. Staging gets every release by itself: the release opens the PR `deploy: shortly staging runs vX.Y.Z`, which writes `digest: "sha256:…" # shortly vX.Y.Z` into `deploy/envs/staging.yaml` and merges itself once `ci` (which verifies the provenance) is green. **That merge is the deploy.** For a digest the release didn't deploy, `promote.sh` verifies its provenance, writes it into the env file and with `--pr` opens the PR; merge it yourself:

   ```bash
   git switch main && git pull
   scripts/promote.sh staging sha256:<digest from the release notes> --pr
   ```
2. Watch Argo CD sync it (the migration Job runs first, as a PreSync hook):

   ```bash
   kubectl -n argocd get application shortly-staging -w      # SYNC STATUS Synced, HEALTH Healthy
   kubectl -n shortly-staging get deploy shortly -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
   ```
3. Check staging (see Health checks):

   ```bash
   kubectl -n shortly-staging run probe --rm -i --restart=Never --image=postgres:17-alpine -- wget -q -O- http://shortly/readyz
   # through the Gateway, as users (the front door)
   curl -s -X POST http://staging.sho.rt.localhost:8080/links -H 'content-type: application/json' -d '{"url":"https://example.com"}'
   curl -si http://staging.sho.rt.localhost:8080/<code from the response> | head -3   # expect 307 + Location
   ```
4. Promote the same digest to prod. In Slack, `/shortly promote` in #shortly-deploys; or **Actions → Promote to prod → Run workflow**; or:

   ```bash
   gh workflow run promote.yml --repo easypeasyops/links -f app=shortly
   ```

   `promote.yml` reads the digest and version from `deploy/envs/staging.yaml` on `main` and opens the PR `deploy: shortly prod runs vX.Y.Z, the digest staging runs` (nothing when prod already runs it). It never merges itself: review it and merge it yourself. Its `requested_by` input names who asked (deploybot fills it in). By hand, `promote.sh` does the same; it (and CI) refuse a digest that staging hasn't run on `main`:

   ```bash
   git switch main && git pull
   scripts/promote.sh prod sha256:<same digest> --pr
   ```

   If it says `REFUSED: staging has not run …` but `grep digest deploy/envs/staging.yaml` on an up-to-date main shows that digest, the guard itself is wrong (as in PR #55): don't hand-edit around it; fix the script. CI runs the same check in `tests/test_gitops.py`.

   Merge it. Prod is a **canary**: the Rollout gives the new version 10%, then 50% of the traffic, judging each step (about 7 minutes; "Canary releases" below):

   ```bash
   kubectl -n shortly-prod get rollout shortly -w                     # step, weights, PHASE Healthy at the end
   kubectl -n argocd get application shortly-prod             # Synced; Healthy once the canary is done
   ```
5. Watch for 15 minutes: 5xx ratio, p99 latency, restarts. The canary checks the first few minutes on a share of traffic; it doesn't replace this. If anything regresses, roll back (next section).

The Argo CD UI shows the same, with diffs and history: http://argocd.localhost:8090, user `admin`, password from `kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d`.

### Canary releases

What happens in prod after a new version is synced (docs/DESIGN.md, Canary releases):

| Step | Traffic on the new version | Judged by |
| --- | --- | --- |
| 1–2 | 10% (1 pod) | analysis: 60 s delay, then 4 checks 30 s apart |
| 3–4 | 50% | the same |
| done | 100%; old pods removed 30 s later | — |

Each check, on the new version's pods only: at least 0.5 req/s of traffic, a 5xx ratio of at most 1%, and a redirect p99 of at most 250 ms. While each analysis runs, its `synthetic-traffic` Job sends 20 req/s through the Gateway (links to `example.com`); with real users, set `canary.analysis.syntheticTraffic.enabled: false` in `deploy/envs/prod.yaml`.

```bash
kubectl -n shortly-prod get rollout shortly -w                                   # PHASE, step, weights
kubectl -n shortly-prod get httproute shortly -o jsonpath='{range .spec.rules[0].backendRefs[*]}{.name}={.weight}{" "}{end}{"\n"}'
kubectl -n shortly-prod get analysisrun                                          # one per analysis step
kubectl -n shortly-prod get analysisrun <name> -o jsonpath='{range .status.metricResults[*]}{.name}: {.phase} {.measurements[-1:].value}{"\n"}{end}'
```

Stop a canary by hand (traffic goes back to stable at once), then revert the promotion PR so git says what should run:

```bash
kubectl -n shortly-prod patch rollout shortly --subresource=status --type=merge -p '{"status":{"abort":true}}'
gh pr list --state merged --search "deploy: in:title" --limit 3       # find the promotion PR
git revert <its merge commit> && git push   # via a PR, as for any change to main
```

Steps and thresholds are chart values (`canary:` in `values.yaml`). An aborted canary leaves the Application **Degraded** until the revert is merged; that's expected (Argo CD and git agree, the Rollout refused the version).

**First upgrade onto chart 0.10.0** (Argo CD takes over): `../../../platform/scripts/cluster.sh up` installs Argo CD and applies `deploy/argocd/`. Each Application adopts the resources `deploy.sh` created (same names) and syncs `main`; nothing restarts unless `main` differs from what runs. Then delete Helm's release records, so that a stray `helm` command can't act on resources Argo CD owns: `kubectl -n shortly-staging delete secret -l owner=helm,name=shortly` and the same for `prod`. From then on, `deploy.sh` refuses both environments.

**First upgrade onto chart 0.9.0** (prod becomes a Rollout): `deploy.sh` keeps the old Deployment serving (it annotates it `helm.sh/resource-policy: keep`), waits for the Rollout to be Healthy, then deletes the Deployment, and prints `migrated`. Meanwhile it shows `first version, no canary`: the first Rollout version starts at 100% (there is no stable version yet), so this one deploy has no canary. If it fails, the rollback brings the Deployment back under Helm; check `kubectl -n shortly-prod get deploy,rollout`.

**First upgrade onto chart 0.2.0** (the HPA arrives): the chart stops setting `replicas`, so Kubernetes may briefly set an existing prod Deployment to 1 replica until the HPA restores its minimum of 2, typically within 15 s. Do this upgrade at a quiet time, then check `kubectl -n shortly-prod get hpa,deploy shortly`. Fresh installs are not affected.

**`deploy.sh` (CI's e2e and break glass only).** It refuses an environment that Argo CD manages (`REFUSED: … deployed by Argo CD from git`). For a digest, it first verifies the image's provenance (`../../../platform/scripts/verify-image.sh`) and stops if that fails; a tag is accepted only on a `kind-*` context. Then it runs `helm upgrade --install --rollback-on-failure --wait --timeout 3m` with the chart and values Argo CD uses for that environment: the platform's service chart at the digest shortly's env file (`deploy/application/envs/<env>.yaml`) pins, and the values files listed there (`deploy/service/values.yaml`, `deploy/service/slo-rules.values.yaml`, then the environment's file). The env file is this repo's; the chart comes from GHCR, so it needs network access to `ghcr.io` (prod: `--wait=legacy`, then it follows the canary). Override the timeout with `DEPLOY_TIMEOUT=5m`. Extra arguments go to Helm, for example `--set config.logLevel=DEBUG`.

**If `deploy.sh` says REFUSED**, nothing was deployed:

| Message | Cause | Fix |
| --- | --- | --- |
| `no valid provenance from …release.yml` | Wrong or mistyped digest, an image from somewhere else, or the registry or Sigstore unreachable | Copy the digest from the GitHub Release notes again; check network access to `ghcr.io` and `tuf-repo-cdn.sigstore.dev` |
| `not from a release tag` | The image was built by `release.yml` but from a branch, or from another app's tag (an app image needs `<app>/vX.Y.Z`) | Deploy a tagged release of that app |
| `is not one of easypeasyops's images` / `is not a ghcr.io/<owner>/<repo>/<app> image` | The image isn't ours, or not in the form `ghcr.io/easypeasyops/<repo>/<app>` (the old `ghcr.io/statsguy/shortly`, up to v0.7.1, is refused since platform plan 3.5), so no source repository can vouch for it | Deploy a release of one of our apps; set `VERIFY_OWNER` only for a different owner |
| `is a tag; outside kind, deploy a released digest` | A tag was passed against a non-kind cluster | Use the digest from the release notes |
| `gh (GitHub CLI) is required` | `gh` isn't installed | `brew install gh` |

**Deploy by hand while Argo CD manages the environment** (break glass: git or GitHub is unreachable mid-incident, or the cluster must run something git doesn't say yet). Turn auto-sync off first, or Argo CD reverts you within seconds; turn it back on, from git, as soon as you can:

```bash
kubectl -n argocd patch application shortly-prod --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
ARGOCD_OVERRIDE=1 scripts/deploy.sh prod ghcr.io/easypeasyops/links/shortly@$D
# afterwards: put the same digest in deploy/envs/prod.yaml via a PR, merge, then restore
# auto-sync: delete the Application; the platform's ApplicationSet recreates it from git
# within seconds (no finalizer, so shortly keeps running while it does)
kubectl -n argocd delete application shortly-prod
```

Say so in the incident channel. If verification itself is broken (Sigstore down), add `INSECURE_SKIP_VERIFY=1` too; it prints a warning, and the cluster's admission policy still applies (see "Admission policy refuses pods").

**If a deploy fails**, the old version keeps serving: a staging rollout that never gets ready stalls with the old pods up, and a failed prod canary is aborted, so users only saw it on its share of traffic. The Application shows Degraded (or the sync failed). Find out why, then revert the promotion PR (prod canary: see [Canary aborted](#canary-aborted)):

```bash
kubectl -n argocd get application shortly-prod -o jsonpath='{.status.operationState.message}{"\n"}'
kubectl -n shortly-prod get events --sort-by=.lastTimestamp | tail -30
kubectl -n shortly-prod get jobs                                      # a failed migrate Job is kept
kubectl -n shortly-prod logs job/shortly-migrate-1
kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly --previous --tail=50
```

## Roll back

Roll back first, investigate second: when a release is bad, restore the last good revision, then debug from logs and the failed revision.

**Automatic.** A staging release whose pods never become ready stalls with the old pods serving. In prod, a canary that fails analysis or isn't ready within 180 s is aborted: all traffic stays on the old version. Either way the environment keeps working; git still names the bad digest, so finish with a manual rollback (the revert below) to make git true again.

**Manual: the rollback workflow** (the release deployed fine but misbehaves, or a canary was aborted). In Slack, `/shortly rollback staging` (or `prod`) in #shortly-deploys; or **Actions → Roll back → Run workflow**; or:

```bash
gh workflow run rollback.yml --repo easypeasyops/links -f app=shortly -f env=staging   # or env=prod
```

`rollback.yml` reads the version the environment runs from its digest line, finds the `shortly/v*` release before it, and opens the PR `deploy: shortly <env> rolls back to vX.Y.Z` with that release's digest (from its release notes). Staging's PR merges itself once `ci` is green; prod's waits for your review and merge, as every prod PR. Run it again to go back one more release. Then verify (step 2 below).

**Manual: revert the promotion** (to go back to a digest that isn't the previous release):

1. Find the promotion PR and revert it:

   ```bash
   git log --oneline -5 -- deploy/envs/prod.yaml        # "deploy: vX.Y.Z to prod"
   git switch -c revert-prod main && git revert <commit> && git push -u origin revert-prod
   gh pr create --fill                                  # CI checks the old digest's provenance again
   ```

   Merge it. Argo CD syncs within a minute. In prod, going back to one of the last 3 versions skips the canary steps (`rollbackWindow`): Healthy within seconds.
2. Verify:

   ```bash
   kubectl -n argocd get application shortly-prod     # Synced, Healthy
   kubectl -n shortly-prod get rollout shortly -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
   kubectl -n shortly-prod run probe --rm -i --restart=Never --image=postgres:17-alpine -- wget -q -O- http://shortly/readyz
   ```

   The image must be the previous digest.
3. Roll back staging the same way if the bad release is there, so the environments don't diverge.
4. Open an incident note (see Incident process) with the bad digest and the revert PR.

**Faster than a PR**, when every minute counts: Argo CD can sync the Application to the previous git revision (UI: History and rollback; it turns auto-sync off while you're there). Merge the revert anyway, then turn auto-sync back on (`kubectl -n argocd delete application shortly-prod`: the platform's ApplicationSet recreates it from git): until then, git and the cluster disagree.

**Schema is not rolled back.** A rollback runs the migration Job too (Argo CD runs it on every sync), but with the older image it finds the database at a revision it doesn't know and leaves the schema as it is (`migrate: the database is at a newer revision than this release (a rollback)` in its log). It never downgrades. That is safe because every migration must be backward compatible with the previous version (expand/contract).

If a migration itself broke something and the old code cannot run on the new schema, downgrade **before** rolling back. Only the new image contains the new revision, so the old one cannot undo it:

1. Take a base backup, so the moment before the downgrade can be restored: `BACKUP=1 SOURCE=shortly-prod scripts/restore-drill-cnpg.sh` (it also proves the backup restores).
2. Downgrade one revision from a pod still running the new image:

   ```bash
   POD=$(kubectl -n shortly-prod get pods -l app.kubernetes.io/name=shortly,rollouts-pod-template-hash=$(kubectl -n shortly-prod get rollout shortly -o jsonpath='{.status.currentPodHash}') -o name | head -1)
   kubectl -n shortly-prod exec $POD -- alembic downgrade -1
   kubectl -n shortly-prod exec $POD -- alembic current
   ```
3. Then revert the promotion as above.

**Rehearsal.** `scripts/k8s-e2e.sh` performs both an automatic and a manual rollback on every PR, plus a healthy and a faulty canary. If those steps start failing in CI, treat it as a broken rollback path, not a flaky test.

## The database: CloudNativePG

Since platform plan 4.3, each environment runs on a CloudNativePG Cluster, `shortly-db` in `shortly-<env>`, rendered by the service chart from `deploy/envs/<env>.yaml` (staging since links #119, prod since links #121). The old StatefulSet `postgres` they replaced was removed at the end of 4.3.

```bash
kubectl -n shortly-prod get cluster shortly-db                    # STATUS "Cluster in healthy state", PRIMARY
kubectl -n shortly-prod exec -it "$(kubectl -n shortly-prod get cluster shortly-db -o jsonpath='{.status.currentPrimary}')" \
  -c postgres -- psql -d shortly                                  # psql as the superuser
kubectl -n shortly-prod get backups,scheduledbackups              # base backups to s3://cnpg-backups/shortly-prod
```

- The app reads `shortly-db-app` (key `uri`), which the operator writes for the `shortly` user. Services: `shortly-db-rw` (the primary), `shortly-db-ro`.
- It was filled once, when the Cluster was created, by importing the old Postgres's database (`bootstrap.initdb.import`, type microservice).
- WAL is archived continuously and a base backup taken hourly (:23), by the Barman Cloud plugin, to the bucket.
- **Prove the backups restore:** `SOURCE=shortly-prod scripts/restore-drill-cnpg.sh` recovers the newest base backup and every archived WAL segment after it into a scratch Cluster (namespace `restore-drill`, deleted afterwards; `KEEP=1` keeps it, `BACKUP=1` takes a base backup first) and prints how long it took. It never touches the source. CI runs it against prod on every PR (e2e step 11) with a link written after the base backup, which only WAL replay can bring back.
- Argo CD never deletes the Cluster (`Prune=false,Delete=false`): removing it is a deliberate `kubectl -n shortly-staging delete cluster shortly-db`, and its volumes go with it.

| Symptom | Likely cause | Check / fix |
| --- | --- | --- |
| `shortly-<env>` stuck Progressing on `Cluster/shortly-db` | The import or initdb Job is failing or slow | `kubectl -n shortly-<env> get pods -l cnpg.io/cluster=shortly-db`; the `*-import-*` / `*-initdb-*` pod's logs. Can't reach the database it imports from: that database's NetworkPolicy must admit `cnpg.io/cluster` pods |
| Cluster healthy, but WAL archiving fails (`kubectl get cluster shortly-db -o jsonpath='{.status.conditions}'`, `ContinuousArchiving` False) | The bucket's keys (`shortly-db-backup`, an ExternalSecret from the `backup-bucket` store) or the bucket isn't reachable | `kubectl -n shortly-<env> describe externalsecret shortly-db-backup`; the bucket's NetworkPolicy admits `cnpg.io/cluster` pods |
| Migration Job waits | It runs after the Cluster is healthy (an Argo CD Sync hook, wave -1), so it waits for the row above | As above |

### Move an environment's database (how prod moved)

The record of platform plan 4.3: the old Postgres (`postgres-0`) is gone since, but the procedure is the one to follow when a database moves again.

An environment moves in one PR that turns on `database.cluster` with `bootstrap.initdb.import` from the old Postgres and points the app at `shortly-db-app` (see `deploy/envs/prod.yaml`); Argo CD's waves import, migrate, then roll out. The import copies the database as it is when it runs, so **freeze writes first**, or the writes made during the import stay behind in the old database:

1. **Freeze** (right before merging): the old database becomes read-only, and its open connections are closed so the app's pool reconnects read-only. Redirects keep working; creates fail with 5xx until the new pods take over, a minute or two.
   ```bash
   kubectl -n shortly-prod exec postgres-0 -- psql -U shortly -d shortly \
     -c "ALTER DATABASE shortly SET default_transaction_read_only = on" \
     -c "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname = 'shortly' AND pid <> pg_backend_pid()" \
     -c "SELECT count(*) FROM links"                                # note the count
   ```
2. **Merge** the PR. `kubectl -n shortly-prod get cluster shortly-db -w` until "Cluster in healthy state"; then the migration runs and the canary rolls out. The canary's pods write to the new database; the stable ones can't write to the old one, so every write lands in the new one.
3. **Verify**: the same count on the new primary (`… exec shortly-db-1 -c postgres -- psql -d shortly -tAc 'select count(*) from links'`), an old link redirects, and a new one can be created.
4. **If it goes wrong before the merge**: unfreeze with `ALTER DATABASE shortly SET default_transaction_read_only = off` and the same `pg_terminate_backend`. After the merge, revert the PR: the app goes back to the old database, which is unchanged (read-only); unfreeze it. Argo CD keeps the new Cluster (never pruned); delete it by hand before trying again, so the next import starts fresh.

The old database stays read-only afterwards, so nothing can write to it by mistake.

## Restore Postgres from a backup

**On CloudNativePG (both environments).** WAL is archived continuously, so a restore can reach any moment of the last 7 days, not just the last hourly dump.

1. **Recover a copy, never in place:** `TARGET_TIME="2026-11-01 09:30:00+00" KEEP=1 SOURCE=shortly-prod scripts/restore-drill-cnpg.sh` recovers the database as it was at that moment (leave out `TARGET_TIME` for the latest) into the Cluster `drill` in namespace `restore-drill`, and keeps it. Check it there (`kubectl -n restore-drill exec -it drill-1 -c postgres -- psql -d shortly`).
2. **Copy it into prod's database**, replacing its content (a logical copy: the Cluster, its backups and the app's credentials stay as they are):
   ```bash
   kubectl -n restore-drill exec drill-1 -c postgres -- pg_dump -d shortly --format=custom --no-owner --no-privileges >/tmp/restore.dump
   kubectl -n shortly-prod exec -i "$(kubectl -n shortly-prod get cluster shortly-db -o jsonpath='{.status.currentPrimary}')" -c postgres -- \
     pg_restore -d shortly --clean --if-exists --no-owner --role=shortly --exit-on-error </tmp/restore.dump
   kubectl delete namespace restore-drill
   ```
   Writes made since the target time are replaced: say so in the incident.

## Ship a schema change safely

Every migration must work with both the new code and the code it replaces, because old pods serve during a rollout and a rollback runs old code on the new schema. Destructive changes therefore take three releases.

1. **Expand** (release N): add the new shape without removing the old. New columns are nullable or have a default; new tables are unused so far.

   ```bash
   # edit src/shortly/db.py, then
   uv run alembic revision --autogenerate -m "add clicks column"
   uv run alembic upgrade head --sql      # read the SQL before committing
   uv run pytest                          # alembic check + downgrade/upgrade round trip run here
   ```
2. **Migrate code** (release N or N+1): the app writes both shapes and reads the new one. Backfill existing rows in a separate, batched job if needed, never inside the migration.
3. **Contract** (release N+2): once no running version reads the old shape (check `helm -n shortly-prod history` for what can still be rolled back to), drop it.

**Rules for the migration itself**

- Locks: in Postgres, adding a nullable column is quick; adding a `NOT NULL` column with a volatile default, changing a column type, or creating an index without `CONCURRENTLY` can lock the table. Use `op.create_index(..., postgresql_concurrently=True)` inside an `autocommit_block()`.
- Keep the hook within budget: the migration Job has `activeDeadlineSeconds: 300`. Longer work goes in a backfill job.
- Renames are a drop plus an add. Do them with expand/contract, never in one step.
- Every revision needs a working `downgrade()`; CI runs it.

## Incident playbooks

Start every incident with the same two questions: did something just change (`helm -n shortly-prod history shortly`), and is the database reachable? Most incidents are a recent release or the DB.

```mermaid
flowchart TD
  A[Alert or user report] --> B{Release in the last hour?}
  B -- yes --> R[Roll back<br/>revert the promotion PR, then verify]
  B -- no --> C{"/readyz returning 503?"}
  C -- yes --> D[Database playbook<br/>check the Cluster shortly-db; app recovers itself]
  C -- no --> E{Pods restarting?}
  E -- yes --> F[CrashLoop playbook<br/>logs --previous: config, OOM or bug]
  E -- no --> S{"load_shed_total rising,<br/>or HPA at max?"}
  S -- yes --> T[Saturation playbook<br/>DB slow, or out of capacity]
  S -- no --> G[Errors or latency<br/>open a request_id trace]
```

Ask the questions in order; the first yes picks the playbook below.

### SLO burn-rate alerts

`<Slo>BudgetBurn` (for example `RedirectAvailabilityBudgetBurn`) means users are hurting faster than the SLO allows. The `slo` label says which promise is at risk; `severity` says how fast.

| Severity | Meaning | Response |
| --- | --- | --- |
| `page` | 2% of the 30-day budget gone in an hour, or 5% in six hours; still happening | Now. Mitigate first, investigate after |
| `ticket` | 10% gone in a day or three days; a slow leak | Working hours. Find the cause before the budget runs out |

Either needs at least 5 bad requests in its long window: a single slow request on a quiet service doesn't page. A ticket also needs at least 1000 requests in its long window (a day or three days), so a quiet service or a freshly rebuilt cluster pages on a real incident but opens no ticket for a slow burn. On the kind cluster the latency SLOs burn whenever it serves traffic (DESIGN, Known limitations): check whether the old and new versions are equally slow before blaming a release.

1. Find the scale and the shape:

   ```promql
   slo:sli_error:ratio_rate5m                          # error ratio now, per SLO and namespace
   slo:error_budget_remaining:ratio                    # how much of the month is left
   sum by (status) (rate(http_requests_total{route="/{code}"}[5m]))   # which status codes
   ```
2. Pick the playbook with the triage questions above. An availability SLO burning usually means 5xx: see 5xx rate rising, or Saturation if `load_shed_total` is rising. A latency SLO burning means Latency up.
3. After mitigation, watch `slo:sli_error:ratio_rate5m` drop to 0: that is your confirmation. The page itself keeps firing for up to about 30 minutes (the short window of its 6x pair), and the ticket for up to 6 hours. That is expected, so don't take it as a sign the fix failed. Silence the alert with a note instead of changing the rule.
4. If the budget is spent (`slo:error_budget_remaining:ratio` below 0), the usual policy is to freeze feature releases and spend the time on reliability until it recovers.

### ShortlyDown

No shortly target is being scraped, so every SLO alert is blind. Assume a full outage until you prove otherwise.

```bash
kubectl -n shortly-prod get pods -l app.kubernetes.io/name=shortly     # are there pods at all?
kubectl -n shortly-prod run probe --rm -i --restart=Never --image=postgres:17-alpine -- wget -q -O- http://shortly/readyz   # does the Service answer?
```

- Pods are missing or crash-looping: see CrashLoopBackOff, or Deploy stuck or failed.
- Pods are fine and the Service answers: the problem is the scrape, not the app. Check the target in Prometheus (Status → Targets, `serviceMonitor/prod/shortly`), the ServiceMonitor (`kubectl -n shortly-prod get servicemonitor shortly`), and any NetworkPolicy. Fix it anyway: until scraping works, nothing else can page.

### ShortlyNoAvailablePods

One environment's Deployment (staging) or Rollout (prod) has zero ready pods, so every request to it fails. The alert carries the `namespace`; the burn-rate and readiness alerts for that namespace are inhibited, because they are symptoms of the same thing.

```bash
NS=shortly-prod
kubectl -n $NS get deploy,rollout,rs,pods -l app.kubernetes.io/name=shortly
kubectl -n $NS get events --sort-by=.lastTimestamp | tail -20
helm -n $NS history shortly
```

| You see | Cause | Fix |
| --- | --- | --- |
| `READY 0/0`, desired 0 | Someone (or something) scaled it to zero | `helm -n $NS rollback shortly <last good rev>`, or `kubectl -n $NS scale deploy/shortly --replicas=2` (prod: `rollout/shortly`) |
| Pods crash-looping | Bad release or config | CrashLoopBackOff playbook; roll back |
| Pods Pending | No room on the nodes | Deploy stuck or failed playbook (`Insufficient cpu/memory`) |
| Pods Running but not Ready | Database unreachable | Pods not Ready playbook |

### Users can't reach the app, but pods are Ready

The Gateway is the user path; probes and Prometheus go around it. So a broken front door looks like **traffic dropping**, not errors: no alert fires on the pods.

```bash
kubectl -n gateway get gateway front-door                      # PROGRAMMED must be True
kubectl -n shortly-prod get httproute shortly -o jsonpath='{.status.parents[0].conditions}'   # Accepted, ResolvedRefs
kubectl -n envoy-gateway-system get pods                       # envoy-gateway (controller) and the proxy
kubectl -n envoy-gateway-system logs deploy/envoy-gateway --tail=50
kubectl -n shortly-prod run probe --rm -i --restart=Never --image=postgres:17-alpine -- wget -q -O- --header 'Host: sho.rt.localhost' http://front-door.envoy-gateway-system.svc/readyz
```

| What you see | Cause | Fix |
| --- | --- | --- |
| Gateway not `Programmed` | The controller is down, or the EnvoyProxy/GatewayClass is invalid | Controller logs; `kubectl get gatewayclass envoy -o yaml` |
| Route not `Accepted` | Its namespace isn't allowed on the listener, or `hostnames` conflict with another route | Compare with `allowedRoutes` in `deploy/kind/gateway.yaml`; one hostname per environment |
| Route not `Accepted`, `NotAllowedByListeners` | The namespace lacks the `easypeasyops.github.io/app` label the app listener selects (a namespace Argo CD hasn't synced since the label was added) | `kubectl get ns -l easypeasyops.github.io/app`. Missing: label both now (`kubectl label namespace shortly-<env> --overwrite easypeasyops.github.io/app=shortly easypeasyops.github.io/env=<env>`), then sync each Application so Argo CD owns them (`kubectl -n argocd patch app shortly-<env> --type merge -p '{"operation":{"sync":{}}}'`). The same missing label also stops WAL archiving (the bucket's policy) and takes the namespace out of the admission policies |
| `ResolvedRefs: False` | The route points at a Service or port that doesn't exist (a renamed release) | `kubectl -n shortly-prod get svc`; the route's `backendRefs` |
| Direct `wget http://shortly/readyz` works, through the Gateway it doesn't | The proxy can't reach the pods: a NetworkPolicy change narrowed `httpFrom` | Allow the proxy's namespace (`envoy-gateway-system`) on port 8000 |

### Pods not Ready, `/readyz` returns 503

**Likely cause:** the database is unreachable. `/healthz` stays 200, so pods are not restarted; they are only removed from the Service.

```bash
kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly --tail=200 | jq -c 'select(.msg=="database ping failed")' | tail -3
kubectl -n shortly-prod get cluster shortly-db                   # STATUS, PRIMARY, READY instances
kubectl -n shortly-prod get pods -l cnpg.io/cluster=shortly-db
kubectl -n shortly-prod logs shortly-db-1 -c postgres --tail=50 | jq -c 'select(.level=="error" or .level=="fatal")'
kubectl -n shortly-prod exec shortly-db-1 -c postgres -- pg_isready -d shortly
```

**Fix:** the operator restarts a failed instance by itself (and, with more than one, fails over); check its PVC and free disk, and the operator's own logs (`kubectl -n cnpg-system logs deploy/cloudnative-pg --tail=50`). The app recovers by itself once the DB answers; do not restart app pods. If the database's password changed, the operator rewrote `shortly-db-app` too: the app reads it at start, so its pods need a restart then.

### CrashLoopBackOff

```bash
kubectl -n shortly-prod describe pod <pod> | sed -n '/Last State/,/Exit Code/p'
kubectl -n shortly-prod logs <pod> --previous --tail=30
```

| What the log or state shows | Cause | Fix |
| --- | --- | --- |
| `ValidationError for Settings` naming a field | Bad or missing config | Fix the value in `deploy/envs/<env>.yaml` or the Secret; redeploy |
| `OOMKilled` | Memory above 256Mi | Raise `resources.limits.memory`; look for a leak |
| `Liveness probe failed … context deadline exceeded` during heavy load | The process was alive but couldn't answer within 2 s: CPU starvation on the node, or a regression that put `/healthz` back in the threadpool | `kubectl top pods`/nodes; check that `healthz` is still `async def` in `api.py`; add capacity. Don't lengthen the timeout to hide it |
| Exit code 1 right after a deploy | Bad release | Roll back (Roll back section) |

### Deploy stuck or failed

The old version keeps serving (a stalled rollout, or an aborted canary). If Argo CD itself didn't apply the change, see "A merged change didn't deploy (Argo CD)" below. To see why the pods didn't come up:

```bash
kubectl -n shortly-prod get pods,jobs
kubectl -n shortly-prod get events --sort-by=.lastTimestamp | tail -30
```

| Event or state | Cause | Fix |
| --- | --- | --- |
| `ImagePullBackOff` | Wrong digest, or the GHCR package is private | Check the digest; make the package public or add `imagePullSecrets` |
| `violates PodSecurity "restricted"` | A chart change dropped a security setting | Restore the `securityContext` in the chart |
| Migrate Job `Failed` | Migration error | `kubectl -n shortly-prod logs job/shortly-migrate-<REV>`; fix the migration in a new release |
| `admission webhook … denied the request: … require-release-provenance` | The image isn't a release digest with valid provenance | See [Admission policy refuses pods](#admission-policy-refuses-pods) |
| `failed calling webhook … kyverno-svc` | Kyverno is down; no Pod can be created in `shortly-staging` or `shortly-prod` | See [Admission policy refuses pods](#admission-policy-refuses-pods) |
| `Pending`, `Insufficient cpu/memory` | Node is full (the HPA may have asked for more pods than fit) | Add nodes, or lower `autoscaling.maxReplicas`; don't lower the CPU request without re-measuring |

### Canary aborted

The prod Rollout aborted a new version (`kubectl -n argocd get application shortly-prod` shows Degraded; with `deploy.sh`, it printed `FAILED: canary aborted`). Users only saw the new version on its share of traffic, at most 50% and usually 10%, for a few minutes. Prod is serving the previous version; check that first, then find out why, then revert the promotion PR (Roll back):

```bash
kubectl -n shortly-prod get rollout shortly                     # PHASE Healthy, on the old pod hash
kubectl -n shortly-prod get analysisrun --sort-by=.metadata.creationTimestamp | tail -3
kubectl -n shortly-prod get analysisrun <newest> -o jsonpath='{range .status.metricResults[*]}{.name}: {.phase} {.message} {.measurements[-1:].value}{"\n"}{end}'
kubectl -n shortly-prod get events --sort-by=.lastTimestamp | grep -i -E 'rollout|analysis' | tail -10
```

| Failed metric or message | Meaning | Next |
| --- | --- | --- |
| `error-ratio: Failed` | The new version answered 5xx on more than 1% of its requests | Its logs: `kubectl -n shortly-prod logs -l rollouts-pod-template-hash=<hash> --tail=200` (the canary's pods are kept 30 s after the abort; staging still runs the same digest). A real bug: fix it in a new release |
| `redirect-p99: Failed` | Redirects on the new version were slower than 250 ms at p99, twice | A slow query or a CPU regression: compare with `scripts/loadtest.sh` on staging |
| `traffic: Failed` | Too little traffic to judge, not a bad release | Did the analysis's `synthetic-traffic` Job run (`kubectl -n shortly-prod get jobs`, k6 image pull, its logs)? With synthetic traffic off, real traffic was below 0.5 req/s at 10%: deploy at a busier time, or turn it on |
| metrics in `Error` | Analysis couldn't query Prometheus | `kubectl -n monitoring get pods`; the Rollout aborts after 4 errors in a row. Fix Prometheus, then deploy again |
| `ProgressDeadlineExceeded` | A canary pod wasn't ready within 180 s | Same as a crash loop or Pending pod: CrashLoopBackOff and Deploy stuck playbooks |
| `out of time` | The canary didn't finish in `CANARY_TIMEOUT` (15 min) | Was the Argo Rollouts controller running (`kubectl -n argo-rollouts get pods`)? |

Don't retry the same digest hoping for a different result: the analysis is deterministic enough that a second run will fail the same way, at the same cost.

### A merged change didn't deploy (Argo CD)

The promotion PR is merged, but the environment still runs the old version, or `kubectl -n argocd get applications` shows something other than Synced and Healthy.

```bash
kubectl -n argocd get applications
kubectl -n argocd get application shortly-prod -o jsonpath='{.status.sync.revision}{"\n"}{range .status.conditions[*]}{.type}: {.message}{"\n"}{end}{.status.operationState.phase}: {.status.operationState.message}{"\n"}'
git rev-parse origin/main                                    # what it should have synced
kubectl -n argocd get pods
kubectl -n argocd logs deploy/argocd-repo-server --tail=50
```

| What you see | Cause | Fix |
| --- | --- | --- |
| Synced, but to an older revision | Not polled yet (every 60 s), or the repo server can't reach GitHub | Wait a minute; `kubectl -n argocd annotate application shortly-prod argocd.argoproj.io/refresh=normal --overwrite` forces a check; then repo-server logs |
| `ComparisonError` | The chart doesn't render with that env file (a typo, a bad value) | The message names the template; fix it in a PR. Nothing changed in the cluster |
| OutOfSync, sync failed, `PreSync` hook failed | The migration Job failed | `kubectl -n shortly-prod logs job/shortly-migrate-1`; fix in a new release or revert. The old version keeps serving |
| Synced, Degraded, Rollout aborted | The canary was refused | "Canary aborted" above, then revert the promotion |
| Synced, Progressing for minutes | A canary in progress (about 7 minutes), or pods not becoming ready | `kubectl -n shortly-prod get rollout shortly`; "Deploy stuck or failed" |
| OutOfSync, auto-sync not running | Someone turned auto-sync off (break glass) and didn't turn it back on | After checking git says what should run: `kubectl -n argocd delete application shortly-prod`; the platform's ApplicationSet recreates it from git |
| `shortly-<env>` missing, or `ComparisonError` naming the service chart or `deploy/service/` | shortly's env file (`deploy/application/envs/<env>.yaml`) or this repo's values don't render; or the ApplicationSet isn't running | `kubectl -n argocd get applicationset apps -o jsonpath='{.status.conditions}'`; the platform's CI (`apps` job) renders every env file, so a merged break is rare: revert the last change to either |
| A canary with no AnalysisRuns; its steps are `pause: 60s` (`kubectl -n shortly-prod get rollout shortly -o jsonpath='{.spec.strategy.canary.steps}'`) | Argo CD's list of the cluster's APIs misses a Prometheus Operator CRD, so it renders the chart without analysis (DESIGN, The platform under Argo CD) | A canary already running is judged by nothing: stop it if you doubt the release (Canary releases). `kubectl -n argocd rollout restart statefulset argocd-application-controller`, wait for it, then `kubectl -n argocd annotate application shortly-prod argocd.argoproj.io/refresh=hard --overwrite`: the steps become `analysis` again |
| OutOfSync on the HTTPRoute or the `shortly-stable`/`shortly-canary` Services only | The Application lost its `ignoreDifferences` for what Argo Rollouts owns (an edited Application) | The ApplicationSet restores it within seconds; if not, delete the Application to have it recreated |

### Handing shortly to the platform's ApplicationSet

Once per cluster set up before platform plan 3.3, when `deploy/argocd/applications.yaml` still made `shortly-staging` and `shortly-prod`. `../../../platform/scripts/cluster.sh up` does it (`take_over_apps`), and you run it as for any other change:

1. It upgrades Argo CD with the ApplicationSet controller on (`deploy/kind/argocd-values.yaml`).
2. For each `shortly-<env>` the ApplicationSet doesn't own, it **deletes the Application**: it has no finalizer, so its resources keep running, unmanaged, for a few seconds.
3. It applies the platform's `apps` root. Its ApplicationSet generates `shortly-staging` and `shortly-prod` under the **same names**, so Argo CD's tracking matches and they adopt what runs.
4. It waits for both to be Synced and Healthy.

Nothing restarts: the service chart renders the same pods (the platform's goldens). What changes is the chart label on objects, and in prod the dashboards: two panels move from "shortly / SLOs" to "shortly / Causes".

Check afterwards:

```bash
kubectl -n argocd get applicationset apps
kubectl -n argocd get applications shortly-staging shortly-prod \
  -o custom-columns='NAME:.metadata.name,OWNER:.metadata.ownerReferences[0].name,SYNC:.status.sync.status,HEALTH:.status.health.status'
kubectl -n shortly-prod get pods      # AGE: from before the handover
```

If it stops with "has finalizers": someone added `resources-finalizer.argocd.argoproj.io`, and deleting that Application would delete shortly. Remove it first (`kubectl -n argocd patch application shortly-prod --type json -p '[{"op":"remove","path":"/metadata/finalizers"}]'`), then run `cluster.sh up` again.

### Argo CD alerts

Four tickets and no pages. A stuck Argo CD never breaks what already runs; it stops new changes from landing. The prod SLO alerts cover users. Rules: `deploy/argocd/platform/files/argocd-rules.yaml`.

| Alert | Means | First look |
| --- | --- | --- |
| `ArgoCDAppOutOfSync` | An Application has differed from git for 15 minutes (auto-sync normally takes about a minute) | `kubectl -n argocd get applications`, then "A merged change didn't deploy (Argo CD)" above |
| `ArgoCDAppUnhealthy` | Degraded, Missing or Unknown for 10 minutes (a canary between steps is Suspended or Progressing, never this) | `kubectl -n argocd get application <name> -o jsonpath='{range .status.resources[?(@.health.status!="Healthy")]}{.kind}/{.namespace}/{.name}: {.health.message}{"\n"}{end}'`; for `shortly-prod`, "Canary aborted" |
| `ArgoCDSyncFailed` | A sync was refused in the last 15 minutes (admission policy, invalid manifest, failed migration hook), even if a retry worked | `kubectl -n argocd get application <name> -o jsonpath='{.status.operationState.message}'` |
| `ArgoCDDown` | No application controller scraped for 10 minutes: nothing syncs, nothing self-heals, and the three above are blind | `kubectl -n argocd get pods`; `kubectl -n argocd logs statefulset/argocd-application-controller --tail=50` |

A **platform** Application (`kubectl -n argocd get applications -l app.kubernetes.io/part-of=platform`) that won't sync is usually one of:

| What you see | Cause | Fix |
| --- | --- | --- |
| `kyverno-policies` fails with a webhook error | Kyverno's admission webhook isn't serving yet | It retries for about 5 minutes; if it still fails, `kubectl -n kyverno get pods` |
| `monitoring` or `backups` Degraded on an ExternalSecret | It can't read the store: the value isn't there yet (the generator runs within seconds), or the store isn't Ready (row below) | `kubectl -n monitoring get externalsecret grafana-admin -o jsonpath='{.status.conditions}'` (or `-n backups … seaweedfs-s3`) |
| `barman-cloud` stays Progressing or Degraded | Its Certificates aren't issued: cert-manager isn't running, or its webhook refused the Issuer before it was serving (the sync retry catches up) | `kubectl -n cnpg-system get certificates,issuers`; `kubectl -n cert-manager logs deploy/cert-manager --tail=30` |
| An app's `<release>-db-backup` ExternalSecret isn't Ready | The `backup-bucket` store refuses it: the namespace isn't in its conditions, or the store's reader can't get `seaweedfs-s3` | `kubectl get clustersecretstore backup-bucket -o jsonpath='{.status.conditions}'`; `kubectl -n <ns> describe externalsecret <release>-db-backup` |
| `secret-store` stays Degraded | The ClusterSecretStore can't read its namespace: External Secrets isn't running, or its token request for `store-reader` was refused | `kubectl get clustersecretstore platform -o jsonpath='{.status.conditions}'`; `kubectl -n external-secrets logs deploy/external-secrets --tail=30` |
| `kyverno-policies` (wave 1) never appears | A wave-0 Application isn't Healthy, so the root waits | Fix that one first: `kubectl -n argocd get application platform -o jsonpath='{.status.operationState.message}'` |
| OutOfSync on a webhook's `caBundle` or an aggregated ClusterRole | A field another controller writes, missing from the child's `ignoreDifferences` | Add it in `deploy/argocd/platform/templates/applications.yaml` (a PR) |
| `ComparisonError` on a chart | The registry is unreachable, or a digest in `deploy/argocd/platform/values.yaml` doesn't exist | `kubectl -n argocd logs deploy/argocd-repo-server --tail=50`; `uv run pytest -m integration tests/test_platform.py` in the platform repo checks every pin against its registry |

### Admission policy refuses pods

Kyverno checks every Pod in `staging` and `prod` before it is created (`deploy/policies/`). Pods that are already running are never touched, so a refusal blocks deploys and scale-ups, not traffic. Find which case it is:

```bash
kubectl -n shortly-prod get events --sort-by=.lastTimestamp | grep -i -E 'denied|webhook' | tail
kubectl -n kyverno get pods
kubectl get imagevalidatingpolicy,validatingpolicy     # READY must be true
```

| Message | Cause | Fix |
| --- | --- | --- |
| `our images must be a release digest with provenance…` | An unreleased or unattested image: a CI build, a fork, or a per-platform child digest instead of the release's index digest | Deploy the digest from the GitHub Release notes. `../../../platform/scripts/verify-image.sh <ref>` tells you why it fails |
| `image ghcr.io/easypeasyops/links/shortly:… does not have a digest` | A tag was used | Use `@sha256:…`; tags are never verified |
| `provenance names a different repository than the image's` | The image was built and signed by another of our repos' release workflows (`ghcr.io/easypeasyops/<repo>/<app>` must come from `easypeasyops/<repo>`) | Treat as suspicious: an image pushed under another repo's name. Find who pushed it |
| `an app image must be ghcr.io/easypeasyops/<repo>/<app>, built from a <app>/vX.Y.Z tag` | An app image built from another app's tag, or a name without the app part | Treat as suspicious unless it's a mistyped name: one app's release published as another |
| `provenance is not from a GitHub Actions workflow build` | The attestation exists but describes a different build | Treat as suspicious: who produced this image? |
| `failed calling webhook "…kyverno…"` or `context deadline exceeded` | Kyverno is down or slow, or it can't reach `ghcr.io` / Sigstore (Rekor, TUF). The policy fails closed, so **every** new Pod in `staging` and `prod`, Postgres included, is refused | `kubectl -n kyverno logs deploy/kyverno-admission-controller --tail=50`; `kubectl -n kyverno rollout restart deploy/kyverno-admission-controller` |

**Break glass**, only when Kyverno can't be recovered and pods must start (for example a node died and prod is below its minimum). It needs cluster-admin. Say so in the incident channel first:

```bash
# 1. Remove the provenance policy (the webhook follows within seconds).
kubectl delete imagevalidatingpolicy require-release-provenance
# 2. If Kyverno itself is down, the webhook still fails closed: remove its configurations.
kubectl get validatingwebhookconfigurations,mutatingwebhookconfigurations | grep -i kyverno
kubectl delete validatingwebhookconfiguration <name>      # each kyverno one listed above
# 3. Restore as soon as possible (reinstalls Kyverno if needed and waits for the policies):
../../../platform/scripts/cluster.sh up
```

Afterwards, check that everything running is a release: `../../../platform/scripts/verify-image.sh` on each image from `kubectl -n shortly-prod get pods -o jsonpath='{..image}'`.

**Allowlist** (`app-allowed-images`): from platform PT-111 it is Deny, so an image outside it is refused at `kubectl apply` or sync with `image not allowed in the namespaces of app shortly: <image>`; the local build `shortly:e2e` / `shortly:dev` is admitted by a named exception. Before PT-111 it is Audit: nothing is refused, violations are only reported:

```bash
kubectl -n shortly-prod get policyreport -o wide                  # FAIL > 0: an image outside the allowlist ran
```


### A network policy blocks a connection

Symptoms: connections that time out (rather than being refused) between pods that used to talk; a new dependency that never answers; Prometheus targets `down` with `context deadline exceeded`. NetworkPolicies drop packets silently, so it looks like a slow network, not an error.

```bash
kubectl -n shortly-prod get networkpolicy                        # shortly, default-deny-ingress, postgres
kubectl -n shortly-prod describe networkpolicy shortly            # what the app may receive and send
kubectl -n shortly-prod get pods --show-labels                    # policies select by label: check them
```

| What fails | Likely cause | Fix |
| --- | --- | --- |
| The app can't reach a new service (collector, external API) | The app's egress allows DNS and Postgres only | Add a rule to `networkPolicy.extraEgress` in the env values and redeploy |
| Prometheus shows shortly targets down | Scraper pods don't match `networkPolicy.metricsFrom` (a namespace or label change) | Compare its labels with the policy; fix the values |
| A new workload in `shortly-staging` or `shortly-prod` gets no traffic | Default-deny ingress: nothing lets it in | Write a NetworkPolicy for it, as the chart does for the app and its database |
| The app or a Job can't reach Postgres after a relabel | Postgres accepts pods labelled `app.kubernetes.io/part-of: shortly` only | The chart sets it from `app.partOf` in its values (default `shortly`). Keep it on every pod template, or change it in both places at once: add the new one, deploy, then remove the old one (expand/contract) |

Don't delete a policy to "see if it helps" in prod. Check labels first: almost every case is a selector that no longer matches.

### 5xx rate rising

```bash
kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly --tail=1000 | jq -c 'select(.status>=500)' | tail -20
```

- 503 with `Retry-After`, and `load_shed_total` rising: the pod or the database is saturated. Its `reason` label says which. See Saturation.
- 503 on `route="/links"` only: code space exhausted (5 collisions in a row). Check `rate(code_collisions_total[1h])`; the fix is longer codes (`DEFAULT_LENGTH`) in a release.
- 500s with an `exc` field: an unhandled bug. Find the `request_id`, open its trace, roll back if it started with a release.

### Latency up

Check p99 by route, then `kubectl -n shortly-prod get hpa shortly`.

- **CPU above target and replicas rising:** the HPA is catching up with a spike. Latency should recover within about a minute.
- **Pinned at `maxReplicas`:** out of capacity; see Saturation.
- **Slow on every pod at once, old and new versions alike, with little traffic:** something else on the node is taking the CPU. `kubectl top pods -A --sort-by=cpu`, or in Prometheus `topk(5, sum by (namespace, pod) (rate(container_cpu_usage_seconds_total{container!=""}[1m])))`. On kind this was Kyverno's reports controller (DESIGN, issues found while building): background work belongs under a CPU limit.
- **Neither:** open a slow request's trace in Jaeger. A long `SELECT` or `INSERT` span points at the database; a gap before it points at the pool (`db_pool_in_use`).

### Saturation: load shed or HPA at max

| Signal | Cause | Fix |
| --- | --- | --- |
| `load_shed_total{reason="concurrency"}` rising; `requests_in_flight` at the limit (16); CPU high | More traffic than the pods can serve: each pod answers the excess with 503 at once instead of queueing | Normally the HPA fixes it within a minute; if HPA `REPLICAS` = max, see the next row. Raising `maxConcurrentRequests` doesn't add capacity, it only brings back the queueing |
| `load_shed_total{reason="concurrency"}` rising; CPU **low** | Requests are slow but not busy: they wait on something (the database, a lock) while holding a slot | Database first, as in the `pool` and `db_timeout` rows. If they're clean, check traces for the slow span |
| `load_shed_total{reason="db_timeout"}` rising | Queries ran past `dbStatementTimeoutMs` (2 s) or waited past `dbLockTimeoutMs` (1 s) on a lock | Postgres: `pg_stat_activity` (long-running queries, `wait_event_type = Lock`), `pg_locks`, disk and CPU. Raising the timeouts only makes requests wait longer |
| `load_shed_total{reason="pool"}` rising; `db_pool_in_use` = `db_pool_size`; CPU low | Database slow or frozen: queries hold connections | Database first (`pg_stat_activity`, locks, disk). Don't raise the pool: more connections to a struggling DB make it worse |
| HPA `REPLICAS` = max; CPU above target; p99 up; concurrency shedding | Traffic above provisioned capacity | Raise `autoscaling.maxReplicas` and keep `maxReplicas × dbPoolSize` within `maxDbConnections` and Postgres `max_connections`; add nodes if pods go Pending |
| HPA `TARGETS` shows `<unknown>` | No CPU metrics: metrics-server down, or no CPU request | `kubectl -n kube-system get deploy metrics-server`; `kubectl top pods -n shortly-prod`; `kubectl -n shortly-prod describe hpa shortly` |

```bash
kubectl -n shortly-prod describe hpa shortly | sed -n '/Conditions/,$p'    # why it did or didn't scale
kubectl top pods -n shortly-prod -l app.kubernetes.io/name=shortly
kubectl -n shortly-prod exec shortly-db-1 -c postgres -- psql -d shortly -c \
  "select state, wait_event_type, count(*) from pg_stat_activity group by 1,2"
kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly --tail=500 | jq -c 'select(.status==503) | .route' | sort | uniq -c
```

### Cleanup job not running

`ShortlyCleanupNotRunning` (ticket) means the `shortly-cleanup` CronJob hasn't succeeded for over 3 hours, or never has. Nothing user-facing breaks: expired links keep answering 410 Gone. But expired rows pile up, and the longer it stays broken, the bigger the backlog the next runs must work through (at most 100,000 rows per run).

After a laptop sleep the alert stays quiet for about 2h15m (while the platform's `platform:slept_last_3h` is 1), so a cleanup that is really stuck fires about 2.5 hours after the wake.

```bash
kubectl -n shortly-prod get cronjob shortly-cleanup               # SUSPEND, LAST SCHEDULE, LAST SUCCESSFUL
kubectl -n shortly-prod get jobs -l app.kubernetes.io/name=shortly-cleanup
kubectl -n shortly-prod logs job/<the latest one> --tail=30        # one JSON line per run, or the error
```

| What you see | Cause | Fix |
| --- | --- | --- |
| Jobs fail with `cleanup failed` and a connection error | Postgres unreachable, or the network policy doesn't admit the Job (labels changed) | Database first (Pods not Ready playbook); else compare the pod's labels with the `postgres` NetworkPolicy |
| Jobs fail with a timeout (`DeadlineExceeded`) | A huge backlog, or a slow database: 900 s wasn't enough | Check the DB; the next runs continue where it stopped. To catch up faster, run it by hand (below) |
| No Jobs at all; `SUSPEND` is `True` | Someone suspended it | `kubectl -n shortly-prod patch cronjob shortly-cleanup -p '{"spec":{"suspend":false}}'` |
| No failed Jobs; `LAST SCHEDULE` hours old; on the laptop | The Mac slept: the CronJob controller's timers stall while Docker's VM is paused | `../../../platform/scripts/cluster.sh wake` (below) |
| No Jobs, not suspended | Created by Kyverno? Check events: an image without release provenance is refused | `kubectl -n shortly-prod get events --sort-by=.lastTimestamp \| grep -i cleanup`; see Admission policy refuses pods |
| Jobs succeed but the alert fires | kube-state-metrics down or not scraping | `kubectl -n monitoring get pods`; the alert can't see successes without it |

**Run it now**, for example after fixing the cause, or to work off a backlog. It's safe while a scheduled run is going: the two split the work.

```bash
kubectl -n shortly-prod create job cleanup-manual-$(date +%s) --from=cronjob/shortly-cleanup
kubectl -n shortly-prod logs -f job/cleanup-manual-<that number>   # "cleanup finished", deleted=…, complete=…
```

**How big is the backlog?**

```bash
kubectl -n shortly-prod exec shortly-db-1 -c postgres -- psql -d shortly -c \
  "select count(*) from links where expires_at < now() - interval '7 days'"
```

### Fault injection left on

`ShortlyFaultInjectionOn` (ticket) means `faults_injected_total` has been rising for 15 minutes: requests are failing **on purpose**. Fault injection is for canary drills, which last minutes, so either a drill was abandoned or `config.faultErrorRatio` leaked into a release.

```bash
kubectl -n shortly-prod get deploy,rollout -o yaml 2>/dev/null | grep -A1 SHORTLY_FAULT_ERROR_RATIO   # which release has it (prod: a canary drill that wasn't rolled back?)
kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly --tail=500 | grep 'FAULT INJECTION IS ON'
helm -n shortly-prod get values shortly | grep -i fault
```

Fix: if it is in `deploy/envs/`, revert that change (a PR); Argo CD removes it within a minute. If someone set it by hand, Argo CD's self-heal has already removed it, unless auto-sync is off: turn it back on (`kubectl -n argocd delete application shortly-prod`; the platform's ApplicationSet recreates it from git). Then find out how it got there: it must never be in `deploy/envs/`.

### Backups not running

The platform's alerts watch each database's backups (CloudNativePG's Barman Cloud plugin, to `s3://cnpg-backups/<ns>/shortly-db`), from the instances' metrics (the chart's PodMonitor). They are warnings in the platform's channel, with the database's namespace in `exported_namespace`; shortly has none of its own. The two to expect here (all of them: the platform's RUNBOOK, [CloudNativePG alerts](https://github.com/easypeasyops/platform/blob/main/docs/RUNBOOK.md#cloudnativepg-alerts)):
- `DatabaseBackupTooOld`: the newest base backup is over 24 hours old (they run hourly at :23), or there is none. Held back after a laptop sleep.
- `DatabaseArchivingFailing`: the last attempt to archive WAL failed and none has succeeded since, for 15 minutes. The point a restore can reach stops moving, and unarchived WAL fills the database's volume.

Nothing user-facing breaks yet, but a database loss now loses everything since the last good backup or archived segment.

```bash
kubectl -n shortly-prod get scheduledbackups,backups                  # the newest Backup's PHASE and its error
kubectl -n shortly-prod get cluster shortly-db -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}'   # ContinuousArchiving
kubectl -n shortly-prod logs shortly-db-1 -c plugin-barman-cloud --tail=30   # the sidecar: uploads, errors
kubectl -n shortly-prod describe externalsecret shortly-db-backup     # the bucket's keys
```

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Backups `failed`, or archiving errors mentioning access or credentials | The bucket's keys: the `shortly-db-backup` ExternalSecret isn't Ready, or the store's value was rotated | Fix the ExternalSecret (its `describe` names the cause); after a rotation, delete the Secret so it's copied again |
| Errors connecting to `seaweedfs.backups.svc` | The bucket is down: since PT-45 it runs outside kind, as the container `shortly-backups` beside the node | `docker ps -a --filter name=shortly-backups`; `scripts/cluster.sh create` in the platform repo starts it (its RUNBOOK, The backup bucket) |
| No new Backups at all; on the laptop | The Mac slept, or the operator isn't running | `kubectl -n cnpg-system get pods`; the ScheduledBackup catches up on the next hour |
| Archiving fails with "WAL archive not empty" after the Cluster was recreated | A new Cluster won't archive into a folder that holds another one's WAL | Move the old backups aside in the bucket, or delete them if they aren't needed, then the Cluster archives again |

**Take one now**, after fixing the cause, and prove it restores: `BACKUP=1 SOURCE=shortly-prod scripts/restore-drill-cnpg.sh`.

### Rate limiting: 429 on POST /links

Each client (IP address, IPv6 by /64) may create `config.rateLimit.burst` links at once (default 20), then `createsPerMinute` per minute (default 60). Beyond that it gets **429 + `Retry-After`**. Redirects are never limited, and a 429 is a client error, so it doesn't burn the availability SLO. `ShortlyRateLimiting` (ticket) means more than 10% of creates were refused for 30 minutes. Find out who:

```bash
kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly --since=1h | grep '"rate limited"' \
  | python3 -c 'import json,sys,collections; c=collections.Counter(json.loads(l)["client"] for l in sys.stdin); print(c.most_common(10))'
```

| What you see | Cause | Fix |
| --- | --- | --- |
| One or a few clients account for almost all refusals | Abuse, or a client integration stuck in a loop | Nothing urgent: the limit is doing its job. Block it at the edge if it persists |
| Many different clients, each refused a little | The limit is too tight for real use | Raise `config.rateLimit` in the env values and redeploy |
| One client that is really many users (an office or a mobile carrier's NAT) | Shared address | Raise the limit, or exempt that range at the ingress |
| Every request seems to come from the same address (the ingress, or a node) | `config.forwardedAllowIps` doesn't include the proxy, so its address is the "client" | Set it to the ingress or load-balancer addresses (never `*` on the internet: then anyone can claim any address) |

The limiter's state is a small Postgres table, `rate_limits`, with one row per recently active client. Each create therefore makes two queries instead of one. When the database is slow or the pool is full, creates are shed with 503 like any other request (see Saturation), not refused with 429. To turn limiting off in an emergency: `scripts/deploy.sh prod <digest> --set config.rateLimit.createsPerMinute=0`.

### Code collisions rising

Not an outage: retries absorb it. Plan a release that raises `DEFAULT_LENGTH` from 7 to 8 (62× more codes). Existing codes keep working.

### A vulnerability is announced in a dependency

Check whether the running digest is affected (the SBOM is attached to the image). Bump the package (`uv lock --upgrade-package <pkg>`) or merge the Dependabot PR, cut a patch release, deploy.

## CI failures

Every CI step can be reproduced locally with the same command; reproduce before you guess.

The kind e2e runs as two jobs in parallel, `kind e2e (platform)` and `kind e2e (delivery)`; the one required check, `ci`, fails if either does (or any other job): its log lists every job's result, so open the one it names. Platform covers steps 3b, 3c and 6–12 (rate limit, front door, HPA, monitoring, admission, network policies, cleanup, backups, GitOps); delivery covers 4, 5 and 5b (rollbacks and canaries). To rerun just one half locally: `E2E_SUITE=delivery IMAGE=shortly:e2e scripts/k8s-e2e.sh`.

Both jobs install the platform from `easypeasyops/platform` at the commit in `platform.lock` (step "Which platform"). A failure that appears right after a PR moved the lock is the new platform's: compare with the PR before it, and fix in the platform repo or move the lock back. Locally the scripts use the platform clone beside this repo (`../../../platform`, or `PLATFORM_DIR`) and print a note when it isn't at the locked commit.

**A red nightly run.** CI also runs every night at 11:37 UTC on `main` (`schedule`), with the platform at its `main` instead of `platform.lock` (the step "Which platform" names the commit). Pull requests and pushes keep the lock. A nightly that fails while the PRs are green means the platform's `main` broke shortly: the next lock move will fail the same way. Find the platform change in the failing drill, then fix shortly in the PR that moves the lock, or the platform. GitHub emails whoever last edited the cron. To try a platform commit by hand: `gh workflow run ci.yml --ref main -f platform-ref=<branch, tag or sha>` (empty: the lock).

A slow or stuck platform install: the kind job's progress lines name what holds each Application back (`[Degraded Deployment/…: message]`), and the step "Platform start-up report" lists image pulls and the slowest pods to become Ready.

Checks from the reusable workflows are named `<job> / <step job>`: `check / lint, type-check, test` and `image / build, scan, smoke-test image`; their steps are in `.github/workflows/reusable-*.yml`.

A PR that changes only Markdown files (other than `docs/RUNBOOK.md`) skips the work in every CI job (`scripts/ci-scope.sh`): every check passes in under a minute with the notice "Docs-only change". If a PR you expected to be tested shows that notice, check its file list. A RUNBOOK change always runs everything, because the tests and the e2e read the current release digest from it. A PR that changes only app code or tests (`src/`, `tests/`) runs `check` and `image` but skips both kind e2e jobs, with the notice "App code or tests only"; it finishes in a few minutes. The e2e then runs on the push to main: if that run is red after such a merge, the change broke something only a cluster shows (a probe, startup, a config variable), so revert it or fix it on main. To run the e2e on such a PR anyway, run CI by hand on its branch (`gh workflow run ci.yml --ref <branch>`).

| Job → step | Usual cause | Reproduce and fix |
| --- | --- | --- |
| k8s → "a healthy canary was not promoted", events show `ErrImagePull` for `grafana/k6` | Docker Hub was slow or refused the pull (the canary's synthetic traffic never ran) | Re-run the job. CI preloads k6 (step "Preload k6 into kind"); if that step failed after its three tries, Docker Hub is down: wait |
| test → `test_service_values.py` | `deploy/prometheus/rules/` and the rule text in `deploy/service/` differ | Copy the rule file's text into `monitoring.rules` (cause alerts), or regenerate `slo-rules.values.yaml` (SLO rules) |
| test → `test_generated_slo_rules_are_current` | `slos.yaml` or the generator changed without regenerating | `uv run python scripts/gen_slo_rules.py`, commit `deploy/prometheus/rules/slo.yaml`; regenerate `deploy/service/slo-rules.values.yaml` too (Change an SLO or an alert, below) |
| test → `test_every_rule_selector_matches_something_the_app_exports` | A metric, route, label or histogram bucket changed, and an alert now selects nothing | Update the rule (or `slos.yaml`) to the new name, or revert the rename |
| test → `test_promtool_unit_tests_pass` | A rule's behaviour changed, or its annotations no longer match the test | Run promtool (command in `deploy/prometheus/tests/alerts_test.yaml`); fix the rule or update the expected alert |
| test → `test_runbook_links_point_at_real_sections` | A RUNBOOK heading was renamed | Rename it back, or update `runbook_url` in the rules |
| lint → `uv sync --locked` | `pyproject.toml` changed without updating `uv.lock` | `uv lock`, commit the lockfile |
| lint → format check | Unformatted code | `uv run ruff format .` (pre-commit does this on commit) |
| lint → ruff / mypy | Lint or type error | `uv run ruff check .` / `uv run mypy src tests` |
| test → `test_toolchain.py` | Dockerfile Python and `.python-version` differ (e.g. a Dependabot base-image bump) | Move both, plus `requires-python` and ruff `target-version`, in one PR |
| test → `test_models_match_migrations` | `db.py` changed without a migration | `uv run alembic revision --autogenerate -m "…"` |
| test → coverage below 90% | New code without tests | `uv run pytest --cov-fail-under=90` with Docker running |
| test → `Docker is required` | Integration tests can't reach Docker | CI only; re-run. Locally they skip instead |
| image → Scan image | New fixable HIGH/CRITICAL CVE, often transitive | Find the package in the Trivy table; `uv lock --upgrade-package <pkg>` or bump the base digest. A Debian package (target `debian`) whose fix the newest base doesn't have: move `APT_UPGRADED` in the Dockerfile to today, which re-runs its `apt-get upgrade` layer |
| image → Smoke test | The container misbehaves | `docker build -t shortly:dev . && scripts/smoke.sh`; on failure it prints container logs |
| k8s → digest-mode render | API server rejects a manifest (e.g. an invalid label) | `helm template … --set image.digest=sha256:<64 hex> \| kubectl apply --dry-run=server -f -` against kind |
| k8s → `GitOps: Argo CD rendered prod's canary without analysis`, or `GitOps: analysis runs for the canary: ''` | Argo CD's list of the cluster's APIs lacks ServiceMonitor even after the platform's `cluster.sh up` rebuilt it (DESIGN, The platform under Argo CD) | In the job's `cluster.sh up` output, check that it restarted the application controller (or found it newer than every CRD) and that `kubectl get crd servicemonitors.monitoring.coreos.com` exists; with both, it is a new Argo CD bug: re-run and report it to the platform |
| k8s → monitoring checks | `scrapes 0 healthy prod pods` (ServiceMonitor or labels), `rule groups loaded` (PrometheusRule missing: is `monitoring.clusterWide` on for prod?), `rules not evaluating cleanly` (a PromQL error), or `a dashboard query is invalid` | `ALERT_DRILL=0 scripts/monitoring-check.sh` against kind |
| k8s → alert drill | `alert drill (scripts/alert-drill.sh)` with its output indented above it: the staging alert never reached Alertmanager, or went to the wrong receiver. It ran in the background from step 3a, so it's reported at step 7 | `scripts/alert-drill.sh` against kind; check Prometheus → Alerts, then Alertmanager → Status → Config |
| test → `test_every_dashboard_query_matches_something_the_app_exports` | A dashboard query selects a metric or label the app doesn't export | Fix the query in `monitoring.dashboards` in `deploy/service/values.yaml` |
| test → `test_documented_release_verifies` | The Quick reference digest is wrong, or the registry or Sigstore is unreachable from CI | `../../../platform/scripts/verify-image.sh <that digest>`; fix the digest in the Quick reference, or re-run if it was a network blip |
| test → `test_ratelimit.py` | The limiter's semantics changed (burst, sustained rate, retry time), or the in-memory and Postgres limiters disagree | `uv run pytest tests/test_ratelimit.py -v`; the contract tests run both limiters on the same fake clock |
| test → other `test_deploy_gate.py` tests | `deploy.sh` stopped calling the platform's gate, or deployed what it refused | Read the failing case: each one names the image that must be refused |
| k8s → Lint and schema-validate | A chart manifest fails its schema | Run the step's `kubeconform` command locally; the error names the field |
| k8s → backup and restore | `prod's WAL … not archived after 120 s` (the plugin can't reach the bucket: the Cluster's `ContinuousArchiving` condition, the `shortly-db-backup` ExternalSecret), `the drill Cluster never became healthy` (its pods' logs print above: the recovery can't read the bucket, or no base backup completed yet), `restored schema at revision …` or `restored N links, expected M`, `link e2ewal1 … is not in the restored database` (WAL wasn't replayed), `a request without keys listed it` (the bucket admits anonymous reads: its S3 identity, in the platform's `scripts/lib/bucket.sh`) | `SOURCE=shortly-prod KEEP=1 scripts/restore-drill-cnpg.sh` against kind; see "The database: CloudNativePG" |
| k8s → expired-link cleanup | `index … missing or invalid` (the concurrent index build failed: see the migrate Job's logs), `the Job did not complete` (its logs print above: DB access, provenance, Pod Security), `left …, want e2efut1,e2enew1` (the cutoff or grace period changed) | `kubectl -n shortly-staging logs job/cleanup-e2e`; `uv run pytest tests/test_cleanup.py -v` |
| k8s → gateway | `prod /readyz via sho.rt.localhost` or `staging …` (the route isn't attached or the proxy isn't ready), `create through sho.rt.localhost failed`, `a prod link resolved through staging's hostname` (two routes claim one hostname), `an unknown hostname was routed somewhere` (a route without `hostnames`) | `kubectl -n gateway get gateway front-door`; `kubectl -n shortly-prod get httproute shortly -o yaml` (status: `Accepted`, `ResolvedRefs`); `kubectl -n envoy-gateway-system logs deploy/envoy-gateway --tail=50` |
| k8s → network policies | `a non-Prometheus pod scraped prod's metrics port` or `a pod that isn't shortly reached Postgres` (a policy missing, or the CNI not enforcing NetworkPolicy), or a `control:` line (the allowed path broke: check labels and `networkPolicy` values) | `kubectl -n shortly-prod get networkpolicy`; the step's commands in `scripts/k8s-e2e.sh` |
| k8s → admission checks | `was ADMITTED, expected refused` (the policy isn't enforcing), `was refused, expected admitted` (the release no longer verifies in-cluster: often no network to Sigstore), `not by the provenance policy` (Pod Security or a manifest error), `busybox:1.36 was ADMITTED` (the allowlist is Deny but not enforcing), or no allowlist results under Audit | `scripts/admission-check.sh` against kind; `kubectl -n kyverno logs deploy/kyverno-admission-controller` |
| k8s → HPA drill | `HPA has no CPU metrics` (metrics-server not ready); `load too light` (CPU never got 10% past the target: raise the drill's `RATE`); or no scale-up despite high CPU (a real HPA problem) | `IMAGE=shortly:e2e scripts/k8s-e2e.sh`, or just `scripts/hpa-drill.sh` against a running kind cluster |
| k8s → rate limit | `only N creates succeeded, the burst is 20` (limit lower than the chart says, or DB errors), `at most N allowed` or `none refused` (limit missing, or counted per pod instead of shared; the check allows for the tokens that refill while it runs), `another client was refused` (the limit isn't per client: check `forwardedAllowIps`) | `kubectl -n shortly-prod logs -l app.kubernetes.io/name=shortly \| grep 'rate limited'`; the step's `wget` command from the `client` pod |
| k8s → drill | Deploy, promotion or rollback broke | `../../../platform/scripts/cluster.sh up && docker build -t shortly:e2e . && IMAGE=shortly:e2e scripts/k8s-e2e.sh`; after step 12's canary every run prints the node's allocated CPU (free = allocatable − requests; prod runs at 400m in the e2e, `E2E_PROD_CPU`); diagnostics print on failure (the node's allocated CPU and memory and each running pod's CPU requests, for a Pod Pending on `Insufficient cpu`; a canary aborted by analysis: each metric's measurements, the synthetic traffic's log, and Prometheus's `up` and request rate per prod pod) |

The platform's own checks (admission policies and their Kyverno CLI verdicts, Alertmanager routing, the platform chart, the front door) run in easypeasyops/platform's CI, with its own `ci` gate; its README says what each job checks.

A test that fails with warnings as errors (`filterwarnings = error`) usually means a dependency deprecated something. Fix the call site; don't silence the warning globally.

## Local cluster operations

The local environments are disposable: `../../../platform/scripts/cluster.sh up` rebuilds them from nothing in a few minutes. The scripts take an environment (`staging`, `prod`) and look up its namespace in `scripts/lib/namespaces.sh`; a namespace argument (`NS=`, `SOURCE=`) is the namespace itself.

**Prerequisites:** Docker Desktop running, plus `brew install kind kubectl helm` (Helm 4 or newer).

| Task | Command |
| --- | --- |
| Create (idempotent) | `../../../platform/scripts/cluster.sh up` |
| Tear down everything | `../../../platform/scripts/cluster.sh down` |
| Reset one environment's data | `kubectl -n shortly-<env> delete cluster shortly-db` (its volumes go with it): Argo CD recreates it empty, and the migration recreates the schema. Its backups stay in the bucket, and a new Cluster refuses to archive into the same folder until they're deleted |
| Deploy a local build (kind only; tags are refused elsewhere) | `docker build -t shortly:dev . && scripts/deploy.sh staging shortly:dev` |
| Check an image's provenance | `../../../platform/scripts/verify-image.sh ghcr.io/easypeasyops/links/shortly@sha256:…` |
| Run the full e2e drill | `docker build -t shortly:e2e . && IMAGE=shortly:e2e scripts/k8s-e2e.sh` (`HPA_DRILL=0` skips the autoscaling step; `E2E_SUITE=platform` or `delivery` runs one CI half) |
| Autoscaling drill only | `scripts/hpa-drill.sh` (stops once the HPA adds a ready pod, then scales back to the HPA's floor by lowering `maxReplicas` and recreating the HPA; `RATE=1500 DURATION=240s FULL=1` for a longer push to the end, with k6's summary) |
| Watch autoscaling | `kubectl -n shortly-prod get hpa shortly -w` |
| Platform state | `kubectl -n argocd get applications -l app.kubernetes.io/part-of=platform`, or the Argo CD UI |
| Try a platform change before merging it | Push the branch, then `PLATFORM_REVISION=$(git rev-parse HEAD) ../../../platform/scripts/cluster.sh up`; `../../../platform/scripts/cluster.sh up` (back to `main`) when done |
| Create without the monitoring stack (saves about 1 GB of RAM) | `MONITORING=0 ../../../platform/scripts/cluster.sh up` (on a fresh cluster: switching it off later removes the Application but leaves its resources running, by design) |
| Create without Kyverno and the admission policies | `POLICIES=0 ../../../platform/scripts/cluster.sh up` |
| Create without the backup bucket and backup CronJobs | `BACKUPS=0 ../../../platform/scripts/cluster.sh up` |
| After the laptop slept (backup or cleanup alerts, gaps in Grafana) | `../../../platform/scripts/cluster.sh wake`. To stop it happening while plugged in: `caffeinate -s` in a spare terminal, or System Settings → Battery → prevent sleep on power adapter |
| Create without the front door (ports 8080 and 8090 left free) | `FRONT_DOOR=0 ../../../platform/scripts/cluster.sh up`; then port-forward by hand, e.g. `kubectl -n monitoring port-forward svc/grafana 3000:80` |
| Open the app through the Gateway | http://sho.rt.localhost:8080 (prod) or http://staging.sho.rt.localhost:8080, always on (the front door, below) |
| Front door down? (a UI or the app doesn't answer on 8080 / 8090) | `docker ps --filter name=shortly-front-door` (two, `Up`); `../../../platform/scripts/cluster.sh up` recreates them. A port taken by an old `kubectl port-forward` is the usual cause: it says so; stop that one |
| Is the Gateway routing? | `kubectl -n gateway get gateway front-door` (`PROGRAMMED True`); `kubectl get httproute -A` |
| Admission checks only | `scripts/admission-check.sh` (server-side dry runs; creates nothing) |
| Admission policies and their state | `kubectl get imagevalidatingpolicy,validatingpolicy`; reports: `kubectl get policyreport -A` |
| Prometheus UI (targets, rules, alerts) | http://prometheus.localhost:8090 |
| Alertmanager UI (routing, silences) | http://alertmanager.localhost:8090 |
| Grafana (dashboard "shortly / SLOs") | http://grafana.localhost:8090, user `admin` |
| Argo CD UI | http://argocd.localhost:8090, user `admin`; password: `kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' \| base64 -d` |
| Grafana password | `kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' \| base64 -d` |
| Rotate a platform secret (it leaked) | Delete its source in the store (it is immutable: deleting is the only way to replace it), `kubectl -n secret-store delete secret <grafana-admin\|seaweedfs-s3>`, and the generator makes a new one; then pull it out at once with `kubectl -n <monitoring\|backups> annotate externalsecret <name> force-sync=$(date +%s) --overwrite` and restart what reads it at start (`kubectl -n monitoring rollout restart deploy/grafana`, or `kubectl -n backups rollout restart statefulset/seaweedfs` plus `kubectl -n <app ns> delete secret backup-s3` and `../../../platform/scripts/cluster.sh up` to copy the new keys) |
| Back up a database now, and prove it restores | `BACKUP=1 SOURCE=shortly-prod scripts/restore-drill-cnpg.sh` (`KEEP=1` keeps the scratch Cluster) |
| List backups | `kubectl -n shortly-prod get backups` (base backups; WAL in between is archived continuously) |
| Run the expired-link cleanup now | `kubectl -n shortly-prod create job cleanup-manual-$(date +%s) --from=cronjob/shortly-cleanup` |
| Read a pod's metrics (port 9100) | `kubectl -n shortly-prod port-forward svc/shortly 9100` → http://localhost:9100/metrics |
| Monitoring checks only | `scripts/monitoring-check.sh` (includes the alert drill; `ALERT_DRILL=0` skips it) |
| Alert drill only | `scripts/alert-drill.sh` (scales staging to 0 for about 90 s, then restores it) |
| Open psql | `kubectl -n shortly-prod exec -it shortly-db-1 -c postgres -- psql -d shortly` (the primary: see Quick reference) |
| Show the app's DB URL | `kubectl -n shortly-prod get secret shortly-db-app -o jsonpath='{.data.uri}' \| base64 -d` |
| Which image is running | `kubectl -n shortly-prod get rollout shortly -o jsonpath='{.spec.template.spec.containers[0].image}'` (staging: `deploy`) |
| Uninstall the app only | Delete its Argo CD Application instead (`kubectl -n argocd delete application shortly-prod`; the ApplicationSet recreates it from git): Argo CD never deletes the Cluster. `helm uninstall` (a `deploy.sh` release) **deletes the database** with the release |

`cluster.sh up` bootstraps Argo CD with Helm (pinned by version and digest, values in `deploy/kind/argocd-values.yaml`) and makes none of the platform's secrets: they (`grafana-admin` in `monitoring`, the S3 identity `seaweedfs-s3` in `backups`) come from the secret store (namespace `secret-store`): External Secrets generates each value there once and copies it out. A cluster set up before platform plan 4.1 gets new values when it moves to 4.1: rotate the consumers as below (restart Grafana and SeaweedFS, recopy `backup-s3`). It then applies the platform's AppProject (to bootstrap: Argo CD keeps it in sync from git after that) and root Application (`deploy/argocd/platform-root.yaml`, with the node's architecture and `PLATFORM_REVISION`, default `main`) and waits until every platform Application is Synced and Healthy. Argo CD installs the rest from `deploy/argocd/platform/`, in four sync waves. On a fresh cluster they overlap: a child that has never synced doesn't hold its wave, and what orders them is each child's sync retry (every 5 s, doubling to 30 s):
- **Wave -2:** the platform's AppProject (`platform-project`): what the children may deploy, kept from git, so a change to it reaches a running cluster on its own.
- **Wave -1:** External Secrets Operator, cert-manager.
- **Wave 0:** the secret store (`secret-store`: the namespace, the `platform` ClusterSecretStore and the generated values), CloudNativePG and its Barman Cloud plugin (`cnpg-system`; dormant until an app's database moves to it), metrics-server, Envoy Gateway with the Gateway and the tool routes, Argo Rollouts with the Gateway API plugin for that architecture, kube-prometheus-stack, Kyverno, and the backup bucket.
- **Wave 1:** the Kyverno policies, and the alerts on Argo CD.

The `shortly-staging` and `shortly-prod` namespaces (one per app and environment; `scripts/lib/namespaces.sh`) enforce the restricted Pod Security Standard and have a default-deny network policy. Argo CD makes them, with each environment's Application (`CreateNamespace` in the platform's ApplicationSet, its baseline from `deploy/app-namespace/`); deleting an Application leaves its namespace. `cluster.sh up` makes none of them: with `ARGOCD_APPS=0` there are none until whatever deploys the app makes them (the e2e does, as the ApplicationSet would). Nothing else comes with the namespace: each environment's database comes with the app (the service chart's `database.cluster`, CloudNativePG), with its credentials (`shortly-db-app`, written by the operator) and its backups (the bucket's keys from the `backup-bucket` store).

**On a cluster set up before platform plan 4.3 finished**, the old Postgres and what went with it still run, unused: `cluster.sh` never deletes. Remove them once both environments run on CloudNativePG (`kubectl -n shortly-<env> get cluster shortly-db` healthy, the app reading `shortly-db-app`). Prod's old database was frozen read-only at the move, and its data is in the new one; this deletes it for good:

```bash
for ns in shortly-staging shortly-prod; do
  kubectl -n $ns delete statefulset postgres --ignore-not-found
  kubectl -n $ns delete service postgres --ignore-not-found
  kubectl -n $ns delete pvc data-postgres-0 --ignore-not-found
  kubectl -n $ns delete cronjob postgres-backup --ignore-not-found
  kubectl -n $ns delete jobs -l app.kubernetes.io/name=postgres-backup --ignore-not-found
  kubectl -n $ns delete networkpolicy postgres --ignore-not-found
  kubectl -n $ns delete secret postgres-auth shortly-db backup-s3 --ignore-not-found
done
```

The old dumps stay in the bucket (`shortly-backups/`) with nothing left to prune them; they're small, and deleting that folder is optional.

**On a cluster built before the platform moved under Argo CD** (PR #60), run `cluster.sh up` once. Argo CD adopts the running resources: each chart keeps its old Helm release name, so nothing is recreated. Once it has, `cluster.sh` deletes the old Helm records (`helm list -A` then shows no platform releases). Expect a minute or two of syncing, and `monitoring` restarting its pods once.

Without a cluster, the fastest full-stack check is Docker Compose: `docker compose --profile app up -d --build --wait && scripts/smoke.sh`.

## Load test and capacity check

Measure capacity before changing CPU requests, the HPA target or the pool, and after any change to the request path. The method and the current numbers are in DESIGN.md, Capacity.

1. Start the stack with the image under test, and write down the baseline you're comparing against:

   ```bash
   docker build -t shortly:dev .
   SHORTLY_IMAGE=shortly:dev docker compose --profile app up -d --no-build --wait
   ```
2. Run the step test. The app is pinned to `APP_CPUS` (default 1) so the result means "per core":

   ```bash
   scripts/loadtest.sh                                  # steps 100 … 1200 req/s, 30 s each
   RATES="200 250 300 350" DURATION=30s scripts/loadtest.sh
   SHORTLY_DB_POOL_SIZE=2 SHORTLY_IMAGE=shortly:dev docker compose --profile app up -d --no-build --wait  # vary the pool
   ```

   Each step prints achieved rate, **goodput** (successful requests/s), p50/p95/p99 of all redirects, `ok-p99` (successful redirects only), errors, cores used and CPU ms per request, and appends to `loadtest/results/<timestamp>-cpus<N>.csv` (git-ignored).
3. Read the result. **Capacity is the highest step that PASSes**. Past it, the pod sheds: errors are fast 503s, goodput levels off and `ok-p99` should stay near 100 ms. A FAIL with 0% errors and climbing p99 means queueing, so the concurrency limit is off or too high. Errors other than 503 are a bug, so investigate before trusting the numbers. To compare limits: `SHORTLY_MAX_CONCURRENT_REQUESTS=32 docker compose --profile app up -d --wait` (`0` turns the limit off).
4. Compare A/B on the same machine in the same session, and run each side twice: the noise between runs is about ±15%.
5. If capacity per pod changed, set `resources.requests.cpu` to the cores used at the new passing rate and keep the HPA target at about 70%. Then update DESIGN.md, Capacity, and the Quick reference above in the same PR.
6. Prove that autoscaling still works in-cluster: `scripts/hpa-drill.sh`.

Don't run load tests against prod. The drill runs against the kind `prod` namespace only because it is disposable.

## Change an SLO or an alert

1. SLOs: edit `deploy/prometheus/slos.yaml`, then run `uv run python scripts/gen_slo_rules.py`. Then the values file: `uv run --script ../../../platform/scripts/gen_slo_rules.py --spec deploy/prometheus/slos.yaml --values --out deploy/service/slo-rules.values.yaml`. Never edit either generated file by hand. Every selector, in an SLI or an alert, needs `namespace=~"shortly-.*"` (not `shortly-prod`: prod's rules cover staging too), or it reads and alerts on other apps' namespaces. Cause-based alerts: edit `deploy/prometheus/rules/shortly.yaml` and the same text in `deploy/service/values.yaml` (`monitoring.rules.shortly`; a test fails if they differ). Argo CD renders shortly from `main`, so a rule change reaches the cluster when it merges.
2. Add or update a promtool test in `deploy/prometheus/tests/alerts_test.yaml`. It needs one case where the alert fires and one where it must stay quiet. Input series carry `namespace="shortly-prod"` (or staging), or the scoped rules don't see them.
3. Give every alert a `runbook_url` pointing at a section of this runbook. Write the section first.
4. Run `uv run pytest tests/test_alert_rules.py`; it needs Docker for the promtool step.
5. Check it live: in kind, merge it (Argo CD deploys the prod release, which ships the rules) and watch Prometheus → Alerts, then Alertmanager. Or without Kubernetes: `docker compose --profile app --profile obs up -d` and `http://localhost:9090/alerts`. Cause the condition and watch the alert go from pending to firing.
6. Update DESIGN.md (SLOs and alerting) and the Quick reference above in the same PR.

## Incident process

Mitigate first (usually a rollback), then communicate, then find the root cause, then write it up within two working days.

| Severity | Definition | Response |
| --- | --- | --- |
| SEV1 | Redirects failing for most users, or data loss | Act now; roll back or fail over first; updates every 30 min |
| SEV2 | Creates failing, or redirects degraded (errors or p99 well above normal) | Act within the hour; updates every hour |
| SEV3 | No user impact yet (collisions rising, one pod crashlooping, CI broken on main) | Fix during working hours |

**During the incident**

- [ ] Note the start time and the current revision (`helm -n shortly-prod history shortly`).
- [ ] Mitigate: roll back if a release is involved; restore the DB if not.
- [ ] Capture evidence before it rotates: logs (`kubectl logs --previous`), events, a failing `request_id` and its trace.
- [ ] Post status updates at the cadence above: what's affected, what you're doing, next update time.
- [ ] Declare it resolved only when health checks pass and error rates are back to baseline for 15 minutes.

**Postmortem** (blameless; for every SEV1 and SEV2):

```markdown
# <date> — <one-line summary>
Severity · Duration (detected → mitigated → resolved) · User impact (requests failed, how many)
## Timeline (UTC)
## Root cause (the mechanism, not the person)
## What went well / what didn't
## Action items (owner, due date) — each one a test, alert, or guardrail that would have caught it
```

The build of this project already follows that last rule: every issue found during development (interpreter drift, silent tracing, a transitive CVE, the digest label) became a test or a CI gate. Do the same for production incidents.
