"""scripts/ci-scope.sh: which pull requests skip the CI work, and which the kind e2e
(docs/DESIGN.md, CI)."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _scope(
    tmp_path: Path, changed: list[str], event: str = "pull_request", head_ref: str = "pt-1"
) -> dict[str, str]:
    repo = tmp_path / "repo"
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    for name in changed:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "change"], check=True)
    out = tmp_path / "out"
    subprocess.run(
        [str(ROOT / "scripts/ci-scope.sh")],
        cwd=repo,
        env={
            **os.environ,
            "GITHUB_OUTPUT": str(out),
            "GITHUB_EVENT_NAME": event,
            "GITHUB_HEAD_REF": head_ref,
        },
        check=True,
        capture_output=True,
    )
    return dict(line.split("=", 1) for line in out.read_text().split())


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (["apps/shortly/docs/DESIGN.md"], "full=false"),
        (["README.md", "apps/shortly/docs/DESIGN.md"], "full=false"),
        # tests and the e2e read the release digest
        (["apps/shortly/docs/RUNBOOK.md"], "full=true"),
        (["apps/shortly/docs/DESIGN.md", "apps/shortly/src/shortly/app.py"], "full=true"),
        ([".github/workflows/ci.yml"], "full=true"),
    ],
)
def test_only_markdown_other_than_the_runbook_skips(
    tmp_path: Path, changed: list[str], expected: str
) -> None:
    assert f"full={_scope(tmp_path, changed)['full']}" == expected


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
def test_pushes_nightly_and_manual_runs_always_run_everything(tmp_path: Path, event: str) -> None:
    assert _scope(tmp_path, ["apps/shortly/docs/DESIGN.md"], event=event) == {
        "full": "true",
        "e2e": "true",
    }


@pytest.mark.parametrize(
    "changed",
    [
        ["apps/shortly/src/shortly/app.py"],
        ["apps/shortly/tests/test_api.py", "apps/shortly/src/shortly/app.py"],
        ["apps/shortly/src/shortly/app.py", "apps/shortly/docs/DESIGN.md"],
    ],
)
def test_app_code_or_tests_alone_skip_the_e2e_not_the_checks(
    tmp_path: Path, changed: list[str]
) -> None:
    assert _scope(tmp_path, changed) == {"full": "true", "e2e": "false"}


@pytest.mark.parametrize(
    "path",
    [
        "platform.lock",
        ".github/workflows/ci.yml",
        "apps/shortly/Dockerfile",
        "apps/shortly/.dockerignore",
        "apps/shortly/.python-version",
        "apps/shortly/pyproject.toml",
        "apps/shortly/uv.lock",
        "apps/shortly/alembic.ini",
        "apps/shortly/docs/RUNBOOK.md",
        "apps/shortly/deploy/envs/staging.yaml",
        "apps/shortly/scripts/k8s-e2e.sh",
        "apps/shortly/migrations/versions/0001_x.py",
        "apps/shortly/loadtest/k6/mixed.js",
    ],
)
def test_what_the_e2e_tests_runs_it(tmp_path: Path, path: str) -> None:
    assert _scope(tmp_path, ["apps/shortly/src/shortly/app.py", path])["e2e"] == "true"


def test_renovate_s_pull_requests_run_the_e2e(tmp_path: Path) -> None:
    changed = ["apps/shortly/src/shortly/app.py"]
    assert _scope(tmp_path, changed, head_ref="renovate/httpx-0.x")["e2e"] == "true"


def test_a_docs_only_change_skips_the_e2e_too(tmp_path: Path) -> None:
    assert _scope(tmp_path, ["apps/shortly/docs/DESIGN.md"]) == {"full": "false", "e2e": "false"}
