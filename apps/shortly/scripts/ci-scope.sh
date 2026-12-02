#!/usr/bin/env bash
# Does this CI run need the full checks, and the kind e2e? Writes `full=true|false` and
# `e2e=true|false` to $GITHUB_OUTPUT.
#
# A pull request that changes only Markdown, other than shortly's docs/RUNBOOK.md, skips the work in
# every CI job: no code, chart, image or test input changed. The jobs still run and report
# success, because they are required checks: a workflow-level `paths` filter would leave
# them "expected" forever and block the merge.
#
# apps/shortly/docs/RUNBOOK.md is not docs-only: the tests, the admission checks and the e2e read the
# current release digest from it. Pushes to main always run everything.
#
# The kind e2e (about 21 minutes) runs on a pull request only when it changes what the e2e
# tests beyond `check` and `image` (E2E_PATHS: the platform pin, the workflows, the image's
# build, migrations, the chart values and rules, the scripts and drills, the k6 script the
# HPA drill runs), or is Renovate's. A change to the app's code or tests alone doesn't run
# it: `check` and `image` (its smoke test) cover those, and the push to main runs it (PT-135).
#
# Needs the PR merge commit and its first parent (actions/checkout fetch-depth: 2 or more).
set -euo pipefail

E2E_PATHS='^(platform\.lock|\.github/workflows/|apps/shortly/(Dockerfile|\.dockerignore|\.python-version|pyproject\.toml|uv\.lock|alembic\.ini|docs/RUNBOOK\.md|deploy/|scripts/|migrations/|loadtest/))'

out="${GITHUB_OUTPUT:-/dev/stdout}"
if [[ "${GITHUB_EVENT_NAME:-}" != pull_request ]]; then
  echo "full=true" >>"$out"
  echo "e2e=true" >>"$out"
  exit 0
fi
changed=$(git diff --name-only HEAD^1 HEAD)
echo "$changed"
if grep -qvE '\.md$' <<<"$changed" || grep -qx apps/shortly/docs/RUNBOOK.md <<<"$changed"; then
  echo "full=true" >>"$out"
else
  echo "full=false" >>"$out"
  echo "e2e=false" >>"$out"
  echo "::notice::Docs-only change: checks skipped (scripts/ci-scope.sh)"
  exit 0
fi
if [[ "${GITHUB_HEAD_REF:-}" == renovate/* ]] || grep -qE "$E2E_PATHS" <<<"$changed"; then
  echo "e2e=true" >>"$out"
else
  echo "e2e=false" >>"$out"
  echo "::notice::App code or tests only: kind e2e skipped, it runs on the push to main (scripts/ci-scope.sh)"
fi
