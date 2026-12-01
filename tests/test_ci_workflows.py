"""Verify GitHub Actions workflow contracts against punt-kit CI standards."""

import re
from pathlib import Path

WORKFLOWS_DIR = Path(__file__).resolve().parents[1] / ".github/workflows"
PINNED_USES_RE = re.compile(r"uses:\s+[^@\s]+@[0-9a-f]{40}\b")
ANY_USES_RE = re.compile(r"^\s*-?\s*uses:\s+\S+", re.MULTILINE)


def test_all_workflow_actions_are_pinned_to_full_commit_shas() -> None:
    workflows = sorted(WORKFLOWS_DIR.glob("*.yml"))
    assert len(workflows) >= 4
    for workflow in workflows:
        text = workflow.read_text()
        for match in ANY_USES_RE.finditer(text):
            line = match.group(0)
            assert PINNED_USES_RE.search(line), f"Unpinned action in {workflow}: {line}"


def test_ci_workflow_has_pr_only_cancel_and_fail_closed_gate() -> None:
    ci = (WORKFLOWS_DIR / "ci.yml").read_text()
    expected_group = (
        "group: ${{ github.workflow }}-"
        "${{ github.event.pull_request.number || github.run_id }}"
    )
    assert expected_group in ci
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in ci
    assert "fail-fast: false" in ci
    assert "os: [ubuntu-latest, macos-latest]" in ci
    assert "gitleaks git --redact --config .gitleaks.toml" in ci
    gate = ci.split("\n  ci-gate:\n", 1)[1]
    assert "name: CI Gate" in gate
    assert "needs: [check, gitleaks]" in gate
    assert "if: always()" in gate
    assert '"$CHECK_RESULT" != "success"' in gate
    assert '"$GITLEAKS_RESULT" != "success"' in gate


def test_docs_workflow_runs_markdownlint_with_pr_only_cancel() -> None:
    docs = (WORKFLOWS_DIR / "docs.yml").read_text()
    expected_group = (
        "group: ${{ github.workflow }}-"
        "${{ github.event.pull_request.number || github.run_id }}"
    )
    assert expected_group in docs
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in docs
    assert "DavidAnson/markdownlint-cli2-action@" in docs


def test_nightly_workflow_skips_only_on_last_success_and_alerts_biff() -> None:
    nightly = (WORKFLOWS_DIR / "nightly.yml").read_text()
    assert "status=completed" in nightly
    assert 'LAST_RUN_CONCLUSION" = "success"' in nightly
    assert "os: [ubuntu-latest, macos-latest]" in nightly
    assert "make coverage-ci" in nightly
    notify = nightly.split("\n  notify:\n", 1)[1]
    assert "actions/checkout@" in notify
    assert "biff --user github-actions wall" in notify


def test_release_workflow_covers_both_oses_and_post_release_smoke() -> None:
    release = (WORKFLOWS_DIR / "release.yml").read_text()
    smoke = release.split("\n  smoke:\n", 1)[1].split("\n  testpypi:\n", 1)[0]
    assert "os: [ubuntu-latest, macos-latest]" in smoke
    published = release.split("\n  published-smoke:\n", 1)[1].split(
        "\n  notify-published-smoke-failure:\n", 1
    )[0]
    assert "needs: pypi" in published
    assert "os: [ubuntu-latest, macos-latest]" in published
    assert "smoke/verify_release.py" in published
    assert "smoke/run_package.py" in published
    notify = release.split("\n  notify-published-smoke-failure:\n", 1)[1]
    assert "needs: [published-smoke]" in notify
    assert "actions/checkout@" in notify
    assert "biff --user github-actions wall" in notify
