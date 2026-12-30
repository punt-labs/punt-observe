"""Verify GitHub Actions workflow contracts against punt-kit CI standards."""

import re
from pathlib import Path

WORKFLOWS_DIR = Path(__file__).resolve().parents[1] / ".github/workflows"
PINNED_USES_RE = re.compile(r"uses:\s+[^@\s]+@[0-9a-f]{40}\b")
ANY_USES_RE = re.compile(r"^\s*-?\s*uses:\s+\S+", re.MULTILINE)
RUNS_TESTS_RE = re.compile(
    r"\bmake\b.*\s(check|test|coverage|coverage-ci)(\s|$)|\bpytest\b"
)


def test_all_workflow_actions_are_pinned_to_full_commit_shas() -> None:
    workflows = sorted(WORKFLOWS_DIR.glob("*.yml"))
    assert len(workflows) >= 4
    for workflow in workflows:
        text = workflow.read_text()
        for match in ANY_USES_RE.finditer(text):
            line = match.group(0)
            assert PINNED_USES_RE.search(line), f"Unpinned action in {workflow}: {line}"


def _commands(name: str, pattern: str) -> list[str]:
    text = (WORKFLOWS_DIR / name).read_text()
    lines = [line.strip() for line in text.splitlines()]
    return [
        line for line in lines if not line.startswith("#") and re.search(pattern, line)
    ]


def test_project_commands_use_the_lockfile_and_build_no_third_party_source() -> None:
    for name in ("ci.yml", "nightly.yml"):
        commands = _commands(name, r"\buv (sync|run)\b")
        assert len(commands) == 2, name
        for command in commands:
            assert "--frozen" in command.split(), f"{name}: {command}"
            assert "--no-build" in command.split(), f"{name}: {command}"


def test_every_job_that_runs_the_tests_installs_the_otlp_extra() -> None:
    # Without the extra the collector tests skip, and the job still passes.
    found: list[str] = []
    for workflow in sorted(WORKFLOWS_DIR.glob("*.yml")):
        jobs = workflow.read_text().split("\njobs:\n", 1)[1]
        for job in re.split(r"(?m)^(?=  [\w-]+:$)", jobs):
            lines = [line.strip() for line in job.splitlines()]
            lines = [line for line in lines if not line.startswith("#")]
            if any(RUNS_TESTS_RE.search(line) for line in lines):
                syncs = [line for line in lines if "uv sync" in line]
                assert syncs, workflow.name
                for sync in syncs:
                    assert "--extra otlp" in sync, f"{workflow.name}: {sync}"
                found.append(workflow.name)
    assert found == ["ci.yml", "nightly.yml"]


def test_make_targets_inherit_the_lockfile_and_no_build_settings() -> None:
    ci = (WORKFLOWS_DIR / "ci.yml").read_text()
    before_jobs = ci.split("\njobs:\n", 1)[0]
    assert '\nenv:\n  UV_FROZEN: "1"\n  UV_NO_BUILD: "1"\n' in before_jobs
    nightly = (WORKFLOWS_DIR / "nightly.yml").read_text()
    job = nightly.split("\n  nightly:\n", 1)[1].split("\n  notify:\n", 1)[0]
    assert '\n    env:\n      UV_FROZEN: "1"\n      UV_NO_BUILD: "1"\n' in job
    # punt-biff needs one source build (nkeys), so the notify jobs stay outside.
    assert "UV_NO_BUILD" not in nightly.split("\n  notify:\n", 1)[1]


def test_tools_run_with_uvx_are_pinned_to_one_version() -> None:
    sources = [
        *sorted(WORKFLOWS_DIR.glob("*.yml")),
        WORKFLOWS_DIR.parents[1] / "Makefile",
    ]
    found = 0
    for source in sources:
        for line in source.read_text().splitlines():
            if re.search(r"\buvx\b", line):
                found += 1
                assert re.search(r"\b[a-z][a-z0-9-]*==\d+(\.\d+)+(?=\s|$)", line), (
                    f"Unpinned tool in {source.name}: {line.strip()}"
                )
    assert found >= 4


def test_twine_runs_without_building_third_party_source() -> None:
    release = _commands("release.yml", r"\buvx\b.*\btwine\b")
    assert release == ["- run: uvx --no-build twine==7.0.0 check dist/*"]
    makefile = (WORKFLOWS_DIR.parents[1] / "Makefile").read_text()
    assert "\tuvx --no-build twine==7.0.0 check dist/*\n" in makefile


def test_every_pip_install_builds_no_third_party_source() -> None:
    root = WORKFLOWS_DIR.parents[1]
    sources = [*WORKFLOWS_DIR.glob("*.yml"), root / "Makefile"]
    sources += (root / "smoke").glob("*.py")
    shell = re.compile(r"^.*\buv pip install\b.*$", re.MULTILINE)
    listed = re.compile(r'"uv",\s*"pip",\s*"install"[^\]]*\]')
    found = 0
    for source in sources:
        text = re.sub(r"\\\n\s*", " ", source.read_text())
        for command in shell.findall(re.sub(r"(?m)^\s*#.*$", "", text)):
            found += 1
            assert "--no-build" in command.split(), f"{source.name}: {command}"
        for command in listed.findall(text):
            found += 1
            assert '"--no-build"' in command, f"{source.name}: {command}"
    assert found == 6


def test_release_smoke_job_uses_the_lockfile_and_builds_no_source() -> None:
    release = (WORKFLOWS_DIR / "release.yml").read_text()
    smoke = release.split("\n  smoke:\n", 1)[1].split("\n  testpypi:\n", 1)[0]
    assert '\n    env:\n      UV_FROZEN: "1"\n      UV_NO_BUILD: "1"\n' in smoke


def test_no_step_overrides_the_lockfile_and_no_build_settings() -> None:
    for name, expected in (("ci.yml", 1), ("nightly.yml", 1), ("release.yml", 1)):
        text = (WORKFLOWS_DIR / name).read_text()
        for setting in ("UV_FROZEN", "UV_NO_BUILD"):
            assert len(re.findall(rf"\b{setting}\b", text)) == expected, name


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
