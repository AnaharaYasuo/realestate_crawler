# -*- coding: utf-8 -*-
"""Unit tests for pre_pr_check file categorization and optimization (Issue #579)."""
from scripts.ops.pre_pr_check import (
    FileCategory,
    classify_changed_files,
    format_terse_error,
)


def test_classify_docs_only():
    files = ["README.md", "docs/requirements/spec.md", "docs/basic_design/design.md"]
    cat = classify_changed_files(files)
    assert isinstance(cat, FileCategory)
    assert cat.is_docs_only is True
    assert cat.has_python is False
    assert cat.has_terraform is False
    assert cat.has_workflow is False


def test_classify_terraform_only():
    files = ["terraform/main.tf", "terraform/variables.tf"]
    cat = classify_changed_files(files)
    assert cat.is_tf_only is True
    assert cat.has_terraform is True
    assert cat.has_python is False
    assert cat.is_docs_only is False


def test_classify_python_and_docs():
    files = ["src/crawler/package/parser/mitsui.py", "docs/spec.md"]
    cat = classify_changed_files(files)
    assert cat.has_python is True
    assert cat.has_docs is True
    assert cat.is_docs_only is False
    assert cat.is_tf_only is False


def test_classify_empty():
    cat = classify_changed_files([])
    assert cat.is_empty is True
    assert cat.is_docs_only is False
    assert cat.changed_count == 0


def test_classify_requirements_txt():
    cat = classify_changed_files(["requirements.txt"])
    assert cat.is_docs_only is False
    assert cat.has_python is True


def test_classify_workflow_file():
    files = [".github/workflows/test.yml"]
    cat = classify_changed_files(files)
    assert cat.has_workflow is True
    assert cat.has_python is False

    # Non-workflow YAML should not be marked as workflow
    non_wf = classify_changed_files(["Taskfile.yml", "docker-compose.yaml"])
    assert non_wf.has_workflow is False
    assert non_wf.has_unclassified is True


def test_format_terse_error():
    first = "File '/app/test.py', line 45, in <module>"
    last = "ValueError: invalid value provided for test case"
    long_error = f"Traceback (most recent call last):\n  {first}\n    some_func()\n{last}"
    compressed = format_terse_error(long_error)
    assert compressed == f"{first} -> {last}"

    boundary_error = "ValueError: " + "x" * 300
    assert format_terse_error(boundary_error) == boundary_error[:237] + "..."


def test_ci_workflows_have_pr_concurrency_cancel_in_progress():
    """Verify PR CI workflows cancel superseded runs for the same PR (Issue #2686)."""
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    workflows = [
        ".github/workflows/test.yml",
        ".github/workflows/sonar.yml",
        ".github/workflows/security-scan.yml",
        ".github/workflows/codeql.yml",
    ]
    for rel in workflows:
        text = (repo_root / rel).read_text(encoding="utf-8")
        assert "\nconcurrency:\n" in text or text.startswith("concurrency:\n"), f"{rel} missing concurrency block"
        assert "cancel-in-progress:" in text, f"{rel} missing cancel-in-progress"


def test_test_yml_matrix_prioritizes_heavy_and_high_failure_jobs():
    """Verify test.yml schedules 3 unit shards and high-failure/longest jobs first (Issue #2686)."""
    import re
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    text = (repo_root / ".github/workflows/test.yml").read_text(encoding="utf-8")
    groups = re.findall(r"-\s+group:\s+([a-z0-9-]+)", text)
    assert len(groups) >= 13, f"Expected at least 13 matrix groups, got {groups}"
    priority_front = [
        "unit",
        "unit-2",
        "unit-3",
        "unit-4",
        "unit-5",
        "unit-6",
        "integration",
        "ml-pipeline",
        "live-pw-athome",
        "live-pw-mizuho-sekisui",
    ]
    assert groups[: len(priority_front)] == priority_front, (
        f"Expected high-failure/longest jobs first {priority_front}, got {groups}"
    )


def test_pre_pr_check_fail_fast_skips_heavy_stages_when_sonar_fails(monkeypatch):
    """Verify PrePRChecker aborts before heavy stages when local Sonar/Linter fails (Issue #2686)."""
    from scripts.ops.pre_pr_check import (
        PrePRChecker,
        STAGE_GIT_HYGIENE,
        STAGE_ISSUE_AC,
        STAGE_LINTER_SONAR,
        StageResult,
    )

    checker = PrePRChecker(diff_mode=False, skip_coderabbit=True)
    heavy_called = []

    monkeypatch.setattr(checker, "stage1_git_and_branch", lambda: StageResult(1, STAGE_GIT_HYGIENE, True))
    monkeypatch.setattr(checker, "stage2_issue_acceptance_criteria", lambda: StageResult(2, STAGE_ISSUE_AC, True))
    monkeypatch.setattr(checker, "get_changed_files", lambda: (["src/crawler/package/utils/foo.py"], []))
    monkeypatch.setattr(checker, "check_has_open_pr", lambda: True)
    monkeypatch.setattr(
        checker,
        "stage3_linter_and_sonar",
        lambda: StageResult(3, STAGE_LINTER_SONAR, False, errors=["Sonar S3776 complexity > 15"]),
    )
    monkeypatch.setattr(checker, "stage5_tests", lambda: heavy_called.append("tests"))
    monkeypatch.setattr(checker, "stage7_security", lambda: heavy_called.append("security"))

    passed = checker.run_all()
    assert passed is False
    assert heavy_called == [], f"Heavy stages should not run after Sonar/Linter failure: {heavy_called}"


def test_test_yml_has_wait_for_ahead_pr_gate():
    """Verify test.yml gates heavy test-matrix behind wait-for-ahead-pr (Issue #2686)."""
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    text = (repo_root / ".github/workflows/test.yml").read_text(encoding="utf-8")
    assert "wait-for-ahead-pr:" in text
    assert "needs: [changes, wait-for-ahead-pr]" in text
    assert "needs: [changes, wait-for-ahead-pr, test-matrix]" in text


def test_run_unit_shard_covers_all_files_exactly_once():
    """Verify run_unit_shard partitions unit test files with zero overlap and zero drops."""
    from scripts.ops.run_unit_shard import select_shard_files

    sample = [f"test_{i:03d}.py" for i in range(10)]
    s1 = select_shard_files(sample, "1/3")
    s2 = select_shard_files(sample, "2/3")
    s3 = select_shard_files(sample, "3/3")
    combined = s1 + s2 + s3
    assert len(combined) == len(sample)
    assert sorted(combined) == sample
    assert len(s1) == 4 and len(s2) == 3 and len(s3) == 3


def test_test_yml_single_writer_docker_cache_and_per_pr_toggle():
    """Verify only one matrix job writes Docker cache-to and per-PR ON/OFF toggles are wired."""
    from pathlib import Path
    import yaml

    repo_root = Path(__file__).resolve().parents[4]
    wf = yaml.safe_load((repo_root / ".github/workflows/test.yml").read_text(encoding="utf-8"))
    includes = wf["jobs"]["test-matrix"]["strategy"]["matrix"]["include"]
    writers = [item["group"] for item in includes if item.get("write_cache") is True]
    assert writers == ["unit"], f"Expected only 'unit' to write Docker cache, got {writers}"
    assert all("category" in item for item in includes)
    changes_outputs = wf["jobs"]["changes"]["outputs"]
    for key in ("run_unit", "run_integration", "run_ml", "run_live_crawl", "run_mutation"):
        assert key in changes_outputs, f"Missing changes output: {key}"


def test_githooks_pre_commit_and_pre_push_are_executable_and_run_sonar():
    """Verify .githooks/pre-commit and pre-push are executable and enforce local Sonar (Issue #2719)."""
    import os
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    pre_commit = repo_root / ".githooks" / "pre-commit"
    pre_push = repo_root / ".githooks" / "pre-push"
    assert pre_commit.is_file(), ".githooks/pre-commit must exist"
    assert os.access(pre_commit, os.X_OK), ".githooks/pre-commit must be executable"
    assert os.access(pre_push, os.X_OK), ".githooks/pre-push must be executable"
    assert "check_local_sonar.py" in pre_commit.read_text(encoding="utf-8")


def test_hook_guard_enforces_local_sonar_on_commit_and_push(tmp_path):
    """Verify .agents/scripts/hook_guard.py blocks complex Python code via _scan_files_with_local_sonar."""
    import importlib.util
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    guard_path = repo_root / ".agents" / "scripts" / "hook_guard.py"
    spec = importlib.util.spec_from_file_location("crawler_hook_guard", guard_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    bad_py = tmp_path / "bad_complex.py"
    bad_py.write_text(
        "def too_complex(a, b, c, d):\n"
        "    if a:\n"
        "        for i in range(b):\n"
        "            if c:\n"
        "                while d > 0:\n"
        "                    if a and b or c:\n"
        "                        if i % 2 == 0:\n"
        "                            d -= 1\n"
        "    return d\n",
        encoding="utf-8",
    )
    verdict = mod._scan_files_with_local_sonar(str(tmp_path), ["bad_complex.py"], "git commit")
    assert verdict is not None and verdict["decision"] == "deny"
    assert "git commit" in verdict["reason"]


def test_official_sonar_cli_wired_in_crawler_hooks():
    """Verify official SonarQube CLI (sonar analyze secrets) is wired in pre-commit and hook_guard (Issue #2727)."""
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    pre_commit_text = (repo_root / ".githooks" / "pre-commit").read_text(encoding="utf-8")
    guard_text = (repo_root / ".agents" / "scripts" / "hook_guard.py").read_text(encoding="utf-8")
    assert "analyze secrets" in pre_commit_text
    assert "_run_official_sonar_cli_scan" in guard_text





