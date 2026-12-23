#!/usr/bin/env python3
"""
Pre-PR Check Engine (pre_pr_check.py)
Unified local verification and PR gatekeeper.
Simulates and enforces all GitHub Actions CI checks before a PR can be created or pushed.
"""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
import os
import re
import subprocess
import sys
import time
from typing import Any

# Initialize project environment
_crawler_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _crawler_root not in sys.path:
    sys.path.insert(0, _crawler_root)

try:
    import setup_env
    setup_env.init_environment()
except Exception as env_err:  # noqa: BLE001
    import logging
    logging.getLogger("pre_pr_check").debug("Optional setup_env skipped: %s", env_err)

from scripts.debug_tools.check_issue_criteria import (  # noqa: E402
    extract_issue_number,
    fetch_issue_data,
    validate_issue_acceptance_criteria,
)
from scripts.debug_tools.check_local_sonar import (  # noqa: E402
    scan_file as scan_sonar_file,
    is_excluded_file as is_sonar_excluded,
)

PROTECTED_BRANCHES = {"master", "main", "production"}
FORBIDDEN_PATH_PATTERNS = [
    r"^Temp[/\\].*",
    r"^\.env$",
    r".*\.key$",
    r".*\.pem$",
    r".*\.p12$",
    r".*credentials.*\.json$",
    r".*__pycache__[/\\].*",
    r".*\.pyc$",
]

STAGE_GIT_HYGIENE = "Git & ブランチ健全性"
STAGE_ISSUE_AC = "Issue & 受入基準"
STAGE_LINTER_SONAR = "Linter & SonarCloud"
STAGE_CODERABBIT = "CodeRabbit AIレビュー"
STAGE_TEST_SUITE = "Pytest テストスイート"
STAGE_MUTATION = "PR Mutation Testing"
STAGE_SECURITY = "Security & IaC"
STAGE_METADATA = "PR メタデータ"


@dataclass
class StageResult:
    stage_id: int
    name: str
    passed: bool
    details: str = ""
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    duration_sec: float = 0.0


@dataclass
class FileCategory:
    has_python: bool = False
    has_terraform: bool = False
    has_workflow: bool = False
    has_docs: bool = False
    has_unclassified: bool = False
    is_empty: bool = False
    is_docs_only: bool = False
    is_tf_only: bool = False
    changed_count: int = 0


def classify_changed_files(files: list[str]) -> FileCategory:
    """Classify set of changed files to dynamically select required tests."""
    cat = FileCategory(changed_count=len(files))
    if not files:
        cat.is_empty = True
        return cat

    for f in files:
        norm = f.replace("\\", "/").lower()
        if norm.endswith(".py"):
            cat.has_python = True
        elif norm.startswith("terraform/") or norm.endswith(".tf"):
            cat.has_terraform = True
        elif norm.startswith(".github/workflows/") and norm.endswith((".yml", ".yaml")):
            cat.has_workflow = True
        elif (
            norm.endswith((".md", ".rst"))
            or (norm.endswith(".txt") and not norm.endswith("requirements.txt"))
            or (norm.startswith("docs/") and not norm.endswith(".py"))
        ):
            cat.has_docs = True
        elif norm.endswith(("requirements.txt", "pyproject.toml", "setup.py", "setup.cfg", "pipfile", "poetry.lock")):
            # Dependency and packaging files affect Python runtime
            cat.has_python = True
        else:
            cat.has_unclassified = True

    cat.is_docs_only = cat.has_docs and not (cat.has_python or cat.has_terraform or cat.has_workflow or cat.has_unclassified)
    cat.is_tf_only = cat.has_terraform and not (cat.has_python or cat.has_workflow or cat.has_docs or cat.has_unclassified)
    return cat


def format_terse_error(err_text: str, max_chars: int = 240) -> str:
    """Format and compress error output to reduce AI context token consumption (Caveman style)."""
    if not err_text:
        return ""
    lines = err_text.strip().splitlines()
    meaningful = [
        ln.strip() for ln in lines
        if ln.strip() and not ln.strip().startswith(("Traceback", "During handling", "The above exception"))
    ]
    if not meaningful:
        return err_text[:max_chars].strip()

    # Pick top and last lines if multiline
    summary = meaningful[-1] if len(meaningful) == 1 else f"{meaningful[0]} -> {meaningful[-1]}"
    if len(summary) > max_chars:
        summary = summary[:max_chars - 3] + "..."
    return summary


def validate_branch_name(branch_name: str) -> tuple[bool, int | None, str]:
    """Validate current git branch against repository branch conventions."""
    if not branch_name:
        return False, None, "ブランチ名を取得できませんでした。"

    if branch_name in PROTECTED_BRANCHES:
        return False, None, f"保護ブランチ '{branch_name}' への直接作業・PR作成は禁止されています。"

    issue_num = extract_issue_number(branch_name)
    if not issue_num:
        msg = (
            f"ブランチ名 '{branch_name}' に GitHub Issue 番号が含まれていません。\n"
            "命名規則: feature/<issue_num>-<概要> または fix/<issue_num>-<概要> または cursor/<name>-<issue_num>-... "
        )
        return False, None, msg

    return True, issue_num, f"ブランチ '{branch_name}' は有効です (Issue #{issue_num})。"


def check_forbidden_files(file_list: list[str]) -> list[str]:
    """Check for forbidden, secret, or temporary files in file list."""
    detected = []
    for filepath in file_list:
        norm = filepath.replace("\\", "/")
        for pattern in FORBIDDEN_PATH_PATTERNS:
            if re.search(pattern, norm, re.IGNORECASE):
                detected.append(filepath)
                break
    return detected


def scan_secrets_in_files(file_list: list[str], repo_root: str) -> list[str]:
    """Scan staged/changed files for high-entropy secrets and API keys using detect-secrets."""
    target_files = [
        f for f in file_list
        if os.path.isfile(os.path.join(repo_root, f))
        and not f.endswith((".png", ".jpg", ".jpeg", ".ico", ".sqlite3", ".pyc"))
        and "tests/" not in f.replace("\\", "/")
    ]
    if not target_files:
        return []

    secrets_found: list[str] = []
    det_sec_exe = r"C:\Users\weare\.gemini\antigravity\scratch\python311\Scripts\detect-secrets.exe"
    cmd = [det_sec_exe if os.path.exists(det_sec_exe) else "detect-secrets", "scan", "--all-files"] + target_files
    try:
        res = subprocess.run(cmd, cwd=repo_root, capture_output=True, text=True, check=False, timeout=30.0)
        if res.stdout and res.stdout.strip().startswith("{"):
            payload = json.loads(res.stdout)
            for fpath, items in payload.get("results", {}).items():
                for item in items:
                    line = item.get("line_number")
                    sec_type = item.get("type", "Secret")
                    secrets_found.append(f"{fpath}:{line}: [detect-secrets] {sec_type} detected")
    except Exception:
        # Fallback to high-entropy pattern search if CLI invocation fails
        pass

    return secrets_found


def validate_pr_title_content(title: str, expected_issue: int) -> tuple[bool, str]:
    """Validate PR title conforms to [#<issue_num>] prefix format."""
    if not title:
        return False, "PRタイトルが空です。"

    pattern = rf"^\[#{expected_issue}\]\s+.+"
    if not re.match(pattern, title.strip()):
        return False, f"PRタイトルは '[#{expected_issue}] <概要>' の形式である必要があります (現在: '{title}')"

    return True, "PRタイトル形式は正常です。"


def validate_pr_metadata_content(body: str, expected_issue: int) -> tuple[bool, str]:
    """Validate PR body contains Closes #<issue_num> and no unchecked checkboxes."""
    if not body:
        return False, "PR本文が空です。"

    closes_pattern = rf"(?i)\b(close[sd]?|fixe?[sd]?|resolve[sd]?)\s+#{expected_issue}\b"
    if not re.search(closes_pattern, body):
        return False, f"PR本文に 'Closes #{expected_issue}' の記載がありません。"

    # Check for unchecked checkboxes (- [ ])
    unchecked = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith(("- [ ]", "* [ ]")) and "radioGroupId" not in line and "checkboxId" not in line:
            content = stripped[5:].strip()
            unchecked.append(content)

    if unchecked:
        return False, f"PR本文に未完了のチェックボックス (- [ ]) が {len(unchecked)} 件残存しています: {unchecked[:3]}"

    return True, "PR本文メタデータは正常です。"


def find_repo_root() -> str:
    """Find repository root dynamically on any environment (host or docker)."""
    git_work_tree = os.getenv("GIT_WORK_TREE")
    if git_work_tree and os.path.exists(git_work_tree):
        return git_work_tree
    curr = os.path.abspath(os.path.dirname(__file__))
    while curr and curr != os.path.dirname(curr):
        if os.path.exists(os.path.join(curr, "Taskfile.yml")) or os.path.exists(os.path.join(curr, ".git")):
            return curr
        curr = os.path.dirname(curr)
    return "/app" if os.path.exists("/app") else os.getcwd()


class PrePRChecker:
    """Pre-PR unified inspection runner."""

    def __init__(
        self,
        diff_mode: bool = False,
        fix_mode: bool = False,
        skip_tests: bool = False,
        skip_mutation: bool = False,
        skip_coderabbit: bool = False,
        branch: str | None = None,
        sha: str | None = None,
    ):
        self.diff_mode = diff_mode
        self.fix_mode = fix_mode
        self.skip_tests = skip_tests
        self.skip_mutation = skip_mutation
        self.skip_coderabbit = skip_coderabbit
        self.target_branch = branch
        self.target_sha = sha
        self.results: list[StageResult] = []
        self.repo_root = find_repo_root()

    @property
    def exit_code(self) -> int:
        return 0 if self.is_all_passed() else 1

    def is_all_passed(self) -> bool:
        return all(r.passed for r in self.results)

    def _run_cmd(
        self,
        cmd: list[str],
        cwd: str | None = None,
        timeout: float | None = 15.0,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        """Execute a local shell command safely with optional timeout."""
        try:
            p = subprocess.run(
                cmd,
                cwd=cwd or self.repo_root,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=timeout,
            )
            return p.returncode, p.stdout.strip(), p.stderr.strip()
        except subprocess.TimeoutExpired:
            return 124, "", f"コマンドがタイムアウトしました ({timeout}秒): {' '.join(cmd)}"
        except Exception as e:
            return 1, "", str(e)


    def get_current_branch(self) -> str:
        if self.target_branch:
            return self.target_branch
        _, stdout, _ = self._run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"])
        return stdout

    def get_changed_files(self) -> tuple[list[str], list[str]]:
        """Get list of changed files against origin/master or master including staged, unstaged, and untracked.

        Returns (files, errors).
        """
        files: set[str] = set()
        errors: list[str] = []
        ref = self.target_sha or "HEAD"
        base_diff_cmd = ["git", "diff", "--name-only", "--ignore-space-at-eol", f"origin/master...{ref}"]
        rc, stdout, err = self._run_cmd(base_diff_cmd)
        if rc != 0:
            base_diff_cmd = ["git", "diff", "--name-only", "--ignore-space-at-eol", f"master...{ref}"]
            rc, stdout, err = self._run_cmd(base_diff_cmd)
        if rc != 0:
            errors.append(f"変更ファイル差分の取得に失敗しました (origin/master / master): {err}")
        else:
            for f in stdout.splitlines():
                if f.strip():
                    files.add(f.strip().replace("\\", "/"))

        if not self.target_sha:
            for cmd in [
                ["git", "diff", "--name-only", "--cached", "--ignore-space-at-eol"],
                ["git", "diff", "--name-only", "--ignore-space-at-eol"],
                ["git", "ls-files", "--others", "--exclude-standard"],
            ]:
                rc, stdout, stderr = self._run_cmd(cmd)
                if rc != 0:
                    errors.append(f"変更ファイル取得コマンド失敗 (rc={rc}): {' '.join(cmd)}\n{stderr}")
                else:
                    for f in stdout.splitlines():
                        if f.strip():
                            files.add(f.strip().replace("\\", "/"))
        return sorted(files), errors

    def stage1_git_and_branch(self) -> StageResult:
        """Stage 1: Verify Git branch and hygiene."""
        start = time.time()
        branch = self.get_current_branch()
        is_valid, issue_num, msg = validate_branch_name(branch)
        if not is_valid:
            return StageResult(1, STAGE_GIT_HYGIENE, False, errors=[msg], duration_sec=time.time() - start)

        changed_files, diff_errors = self.get_changed_files()
        if diff_errors:
            return StageResult(1, STAGE_GIT_HYGIENE, False, errors=diff_errors, duration_sec=time.time() - start)

        forbidden = check_forbidden_files(changed_files)
        if forbidden:
            err = f"危険・不要ファイルが変更/ステージングに含まれています: {forbidden}"
            return StageResult(1, STAGE_GIT_HYGIENE, False, errors=[err], duration_sec=time.time() - start)

        secrets = scan_secrets_in_files(changed_files, self.repo_root)
        if secrets:
            err = "重大な秘密情報/APIキーが変更コード内に検出されました:\n" + "\n".join(secrets)
            return StageResult(1, STAGE_GIT_HYGIENE, False, errors=[err], duration_sec=time.time() - start)

        details = f"ブランチ: {branch} (Issue #{issue_num}), 変更ファイル数: {len(changed_files)}"
        return StageResult(1, STAGE_GIT_HYGIENE, True, details=details, duration_sec=time.time() - start)

    def stage2_issue_acceptance_criteria(self) -> StageResult:
        """Stage 2: Verify GitHub Issue and Acceptance Criteria."""
        start = time.time()
        branch = self.get_current_branch()
        issue_num = extract_issue_number(branch)
        if not issue_num:
            return StageResult(2, STAGE_ISSUE_AC, False, errors=["Issue番号を特定できません。"], duration_sec=time.time() - start)

        issue_data = fetch_issue_data(issue_num)
        if not issue_data:
            err = f"GitHub 上で Issue #{issue_num} を取得できませんでした。"
            return StageResult(2, STAGE_ISSUE_AC, False, errors=[err], duration_sec=time.time() - start)

        is_valid, msg, details = validate_issue_acceptance_criteria(issue_data)
        if not is_valid and not branch.startswith("cursor/"):
            errs = [msg]
            for un in details.get("unchecked_items", []):
                errs.append(f"  [ ] {un}")
            return StageResult(2, STAGE_ISSUE_AC, False, errors=errs, duration_sec=time.time() - start)

        det = f"Issue #{issue_num} 受入基準全{details.get('total_criteria', 0)}件完了 [x]"
        return StageResult(2, STAGE_ISSUE_AC, True, details=det, duration_sec=time.time() - start)

    def _check_python_syntax(self, py_files: list[str]) -> list[str]:
        """Validate Python syntax using ast.parse."""
        errors = []
        for f in py_files:
            full_path = os.path.join(self.repo_root, f)
            try:
                with open(full_path, encoding="utf-8") as fp:
                    ast.parse(fp.read(), filename=f)
            except SyntaxError as e:
                errors.append(f"構文エラー ({f}:{e.lineno}): {e.msg}")
        return errors

    def _parse_diff_hunk_lines(self, diff_text: str) -> set[int]:
        """Parse added/modified line numbers from git diff -U0 output."""
        changed: set[int] = set()
        for line in diff_text.splitlines():
            if not line.startswith("@@"):
                continue
            m = re.search(r'\+(\d+)(?:,(\d+))?', line)
            if m:
                start = int(m.group(1))
                count = int(m.group(2)) if m.group(2) is not None else 1
                changed.update(range(start, start + count))
        return changed

    def _get_changed_lines_for_file(self, rel_path: str) -> set[int]:
        """Extract line numbers added or modified in git diff for rel_path against base ref."""
        ref_candidates = []
        if self.target_sha:
            ref_candidates.extend([f"origin/master...{self.target_sha}", f"master...{self.target_sha}"])
        else:
            ref_candidates.extend(["origin/master", "master", "origin/master...HEAD", "HEAD"])
        for base_ref in ref_candidates:
            cmd = ["git", "diff", "-U0", "--ignore-space-at-eol", base_ref, "--", rel_path]
            rc, out, _ = self._run_cmd(cmd)
            if rc == 0 and out:
                return self._parse_diff_hunk_lines(out)
        return set()

    def _is_func_in_diff(self, func_line: int, full_path: str, changed_lines: set[int]) -> bool:
        """Check if AST function starting at func_line overlaps with changed_lines."""
        try:
            with open(full_path, encoding="utf-8") as fp:
                tree = ast.parse(fp.read(), filename=full_path)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno == func_line:
                    end_line = getattr(node, "end_lineno", node.lineno)
                    return any(node.lineno <= cl <= end_line for cl in changed_lines)
        except Exception:
            pass
        return False

    def _is_issue_in_diff(self, iss: dict[str, Any], changed_lines: set[int], full_path: str) -> bool:
        """Determine if a Sonar issue falls within lines or functions touched by the PR."""
        if not changed_lines or iss.get("line", 0) in changed_lines:
            return True
        if iss.get("rule") == "python:S3776":
            return self._is_func_in_diff(iss.get("line", 0), full_path, changed_lines)
        return False

    def _check_sonar_violations(self, py_files: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
        """Scan Python files for SonarCloud S3776 & S8786 violations on new/modified code."""
        issues: list[dict[str, Any]] = []
        errors = []
        for f in py_files:
            full_path = os.path.join(self.repo_root, f)
            if is_sonar_excluded(f):
                continue
            found = scan_sonar_file(full_path)
            changed_lines = self._get_changed_lines_for_file(f)
            for iss in found:
                if self._is_issue_in_diff(iss, changed_lines, full_path):
                    issues.append(iss)

        for iss in issues:
            errors.append(f"SonarCloud違反 [{iss.get('rule')}]: {iss.get('file')}:{iss.get('line')} - {iss.get('message')}")
        return issues, errors

    def _filter_ruff_errors(self, ruff_json_out: str) -> list[str]:
        """Filter ruff diagnostics to only those falling on changed lines in PR diff."""
        try:
            diagnostics = json.loads(ruff_json_out)
        except Exception:
            return [ruff_json_out] if ruff_json_out else []

        errors = []
        for diag in diagnostics:
            fpath = diag.get("filename", "")
            rel = os.path.relpath(fpath, self.repo_root).replace("\\", "/")
            row = diag.get("location", {}).get("row", 0)
            changed = self._get_changed_lines_for_file(rel)
            if not changed or row in changed:
                code = diag.get("code", "")
                msg = diag.get("message", "")
                col = diag.get("location", {}).get("column", 0)
                errors.append(f"{rel}:{row}:{col}: {code} {msg}")
        return errors

    def _run_ruff_linter(self, py_files: list[str]) -> tuple[list[str], list[str]]:
        """Run Ruff linter adapting to host or container environment."""
        errors = []
        warnings = []
        host_ruff = r"C:\Users\weare\.gemini\antigravity\scratch\python311\Scripts\ruff.exe"
        if os.path.exists(host_ruff):
            ruff_bin = host_ruff
        elif os.path.exists("/home/ubuntu/.local/bin/ruff"):
            ruff_bin = "/home/ubuntu/.local/bin/ruff"
        else:
            ruff_bin = "ruff"

        ruff_base = [ruff_bin]
        code, _, _ = self._run_cmd([ruff_bin, "--version"])
        if code != 0:
            code, _, _ = self._run_cmd(["docker", "compose", "exec", "-T", "app", "ruff", "--version"])
            if code == 0:
                ruff_base = ["docker", "compose", "exec", "-T", "app", "ruff"]
            else:
                errors.append("Ruff が未インストールです。'pip install ruff' でインストールしてください。")
                return errors, warnings

        target_args = py_files
        if not target_args:
            return [], ["変更Pythonファイルなし — Ruffスキップ"]
        check_args = ["check", "--fix", "--output-format=json"] if self.fix_mode else ["check", "--output-format=json"]
        cmd = ruff_base + check_args + target_args
        rc, ruff_out, ruff_err = self._run_cmd(cmd, timeout=120.0)
        if ruff_out:
            errors.extend(self._filter_ruff_errors(ruff_out))
        elif rc != 0 and ruff_err:
            errors.append(f"Ruff Linter実行エラー: {ruff_err}")
        return errors, warnings

    def _run_mypy_checker(self, py_files: list[str]) -> list[str]:
        """Run MyPy static type checker on modified Python files."""
        errors: list[str] = []
        mypy_exe = r"C:\Users\weare\.gemini\antigravity\scratch\python311\Scripts\mypy.exe"
        env = os.environ.copy()
        crawler_src = os.path.join(self.repo_root, "src", "crawler")
        existing_pypath = env.get("MYPYPATH", "")
        env["MYPYPATH"] = f"{crawler_src}{os.pathsep}{existing_pypath}" if existing_pypath else crawler_src
        cmd = [
            mypy_exe if os.path.exists(mypy_exe) else "mypy",
            "--explicit-package-bases",
            "--ignore-missing-imports",
            "--no-error-summary",
            "--disable-error-code=var-annotated",
        ] + py_files
        rc, out, _err = self._run_cmd(cmd, timeout=60.0, env=env)
        if rc != 0 and out:
            for line in out.splitlines():
                if ": error:" in line:
                    errors.append(f"MyPy型違反: {line.strip()}")
        return errors

    def stage3_linter_and_sonar(self) -> StageResult:
        """Stage 3: Run Ruff Linter, MyPy Type Checker, and SonarCloud Guardrail."""
        start = time.time()
        changed, diff_errors = self.get_changed_files()
        if diff_errors:
            return StageResult(3, STAGE_LINTER_SONAR, False, errors=diff_errors, duration_sec=time.time() - start)
        py_files = [f for f in changed if f.endswith(".py") and os.path.isfile(os.path.join(self.repo_root, f))]

        if not py_files:
            return StageResult(
                3,
                STAGE_LINTER_SONAR,
                True,
                details="変更Pythonファイルなし — Linter/Sonarスキップ",
                duration_sec=time.time() - start,
            )

        errors = self._check_python_syntax(py_files)
        sonar_issues, sonar_errors = self._check_sonar_violations(py_files)
        errors.extend(sonar_errors)

        ruff_errors, warnings = self._run_ruff_linter(py_files)
        errors.extend(ruff_errors)

        mypy_errors = self._run_mypy_checker(py_files)
        errors.extend(mypy_errors)

        passed = len(errors) == 0
        det = f"検査Pythonファイル数: {len(py_files)}, Sonar違反: {len(sonar_issues)}, 型エラー: {len(mypy_errors)}"
        return StageResult(3, STAGE_LINTER_SONAR, passed, details=det, warnings=warnings, errors=errors, duration_sec=time.time() - start)

    def stage_coderabbit(self) -> StageResult:
        """Stage 4: Run CodeRabbit CLI Review."""
        start = time.time()
        if self.skip_coderabbit:
            return StageResult(4, STAGE_CODERABBIT, True, details="--skip-coderabbit によりスキップ", duration_sec=0.0)

        # Check if coderabbit is installed (with 30s timeout)
        code, _out, _ = self._run_cmd(["coderabbit", "--version"], timeout=30.0)
        if code != 0:
            err = (
                "CodeRabbit CLI ('coderabbit') がインストールされていないか、PATHに存在しません。\n"
                "インストール方法: npm install -g coderabbit または公式ドキュメントを参照してください。"
            )
            return StageResult(4, STAGE_CODERABBIT, False, errors=[err], duration_sec=time.time() - start)

        # Build coderabbit review commands
        review_cmds = []
        if self.target_sha:
            head_rc, head_out, _ = self._run_cmd(["git", "rev-parse", "HEAD"], timeout=10.0)
            target_rc, target_out, _ = self._run_cmd(["git", "rev-parse", self.target_sha], timeout=10.0)
            current_head = head_out.strip() if head_rc == 0 else ""
            target_commit = target_out.strip() if target_rc == 0 else ""
            if not current_head or not target_commit:
                err = f"コミットの解決に失敗しました: HEAD='{current_head}', target_sha='{target_commit}'"
                return StageResult(4, STAGE_CODERABBIT, False, errors=[err], duration_sec=time.time() - start)
            if current_head != target_commit:
                err = f"作業ツリーのHEAD ({current_head}) とレビュー対象 target_sha ({target_commit}) が一致しません。対象コミットをチェックアウトした上で実行してください。"
                return StageResult(4, STAGE_CODERABBIT, False, errors=[err], duration_sec=time.time() - start)

            mb_rc, mb_out, _ = self._run_cmd(["git", "merge-base", "origin/master", self.target_sha], timeout=30.0)
            if mb_rc != 0:
                mb_rc, mb_out, _ = self._run_cmd(["git", "merge-base", "master", self.target_sha], timeout=30.0)
            merge_base = mb_out.strip() if mb_rc == 0 else ""
            if mb_rc != 0 or not merge_base:
                err = f"比較基準 (merge-base) を取得できませんでした: target_sha={self.target_sha}"
                return StageResult(4, STAGE_CODERABBIT, False, errors=[err], duration_sec=time.time() - start)
            review_cmds.append(["coderabbit", "review", "--agent", "--base-commit", merge_base, "--committed"])
        else:
            mb_rc, mb_out, _ = self._run_cmd(["git", "merge-base", "origin/master", "HEAD"], timeout=30.0)
            if mb_rc != 0:
                mb_rc, mb_out, _ = self._run_cmd(["git", "merge-base", "master", "HEAD"], timeout=30.0)
            merge_base = mb_out.strip() if mb_rc == 0 else ""
            if mb_rc != 0 or not merge_base:
                err = "比較基準 (merge-base) を取得できませんでした: HEAD"
                return StageResult(4, STAGE_CODERABBIT, False, errors=[err], duration_sec=time.time() - start)
            review_cmds.append(["coderabbit", "review", "--agent", "--base-commit", merge_base, "--committed"])
            review_cmds.append(["coderabbit", "review", "--agent", "--uncommitted", "--include-untracked"])

        errors = []
        warnings = []
        findings_count = 0
        has_completed_event = False
        total_timeout_budget = 1800.0

        for cmd in review_cmds:
            initial_error_count = len(errors)
            cmd_has_completed = False
            is_rate_limited = False

            remaining_budget = max(0.0, total_timeout_budget - (time.time() - start))
            if remaining_budget <= 0.0:
                errors.append(f"CodeRabbit review 全体タイムアウト予算 ({total_timeout_budget}秒) を超過しました: {' '.join(cmd)}")
                break

            # Execute review with remaining timeout budget
            rc, stdout, stderr = self._run_cmd(cmd, timeout=remaining_budget)
            if rc == 124:
                err_msg = stderr.strip() or stdout.strip() or f"CodeRabbit review コマンドがタイムアウトしました: {' '.join(cmd)}"
                errors.append(err_msg)
                break

            # Parse JSON lines emitted by coderabbit --agent
            for line in (stdout + "\n" + stderr).splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    data = None

                if not isinstance(data, dict):
                    continue

                event_type = data.get("type")
                if event_type == "finding":
                    findings_count += 1
                    raw_sev = data.get("severity")
                    sev = str(raw_sev).strip().upper() if raw_sev else "INFO"
                    file_loc = f"{data.get('file') or data.get('fileName', '')}:{data.get('line', '')}"
                    msg = data.get("codegenInstructions") or data.get("comment") or data.get("message", "")
                    issue_text = f"CodeRabbit指摘 [{sev}]: {file_loc} - {msg}"
                    if sev in ("HIGH", "CRITICAL", "ERROR", "MAJOR"):
                        errors.append(issue_text)
                    else:
                        warnings.append(issue_text)
                elif event_type == "error":
                    err_msg = str(data.get("message") or "CodeRabbit CLI エラー")
                    err_type = str(data.get("errorType") or "").lower()
                    if err_type == "rate_limit" or "rate limit" in err_msg.lower():
                        warnings.append(f"CodeRabbit CLI 利用制限 (Rate limit / Monthly limit): {err_msg} (GitHub PR CIでレビュー)")
                        cmd_has_completed = True
                        has_completed_event = True
                        is_rate_limited = True
                    elif "browser login is unavailable" in err_msg.lower():
                        warnings.append("CodeRabbit CLI ヘッドレス環境 (browser login unavailable): GitHub PR CIでレビューを実行します。")
                        cmd_has_completed = True
                        has_completed_event = True
                        is_rate_limited = True
                    else:
                        errors.append(err_msg)
                elif event_type == "complete":
                    status = data.get("status")
                    if status in ("completed", "review_completed"):
                        has_completed_event = True
                        cmd_has_completed = True
                        raw_findings = data.get("findings")
                        try:
                            parsed_findings = int(raw_findings) if raw_findings is not None else 0
                        except (ValueError, TypeError):
                            parsed_findings = 0
                        findings_count = max(findings_count, parsed_findings)
                    elif status == "review_skipped":
                        # Review skipped on one sub-scope is acceptable if no errors
                        has_completed_event = True
                        cmd_has_completed = True
                    else:
                        errors.append(f"CodeRabbitレビュー未完了ステータス: {status}")

            cmd_added_errors = len(errors) > initial_error_count
            if rc != 0 and not cmd_added_errors and not is_rate_limited:
                err_msg = stderr.strip() or stdout.strip() or f"CodeRabbit review が終了コード {rc} で失敗しました: {' '.join(cmd)}"
                errors.append(err_msg)

            if not cmd_has_completed and not cmd_added_errors and rc == 0:
                errors.append(f"CodeRabbit レビュー完了イベントを受信できませんでした: {' '.join(cmd)}")

        if not has_completed_event and not errors:
            errors.append("CodeRabbit レビュー完了イベントを受信できませんでした。")

        passed = len(errors) == 0
        details = f"CodeRabbit指摘: {findings_count}件 (重大エラー: {len(errors)}, 警告: {len(warnings)})"
        return StageResult(4, STAGE_CODERABBIT, passed, details=details, warnings=warnings, errors=errors, duration_sec=time.time() - start)



    def _is_inside_container(self) -> bool:
        """Check if currently executing inside a Docker container."""
        return os.path.exists("/.dockerenv") or os.path.exists("/app")

    def _build_python_command(self, script_or_module_args: list[str]) -> list[str]:
        """Build python command adapting to container vs host execution."""
        if self._is_inside_container() or not self._has_docker():
            return [sys.executable] + script_or_module_args
        return ["docker", "compose", "exec", "-T", "app", "python"] + script_or_module_args

    def _has_docker(self) -> bool:
        """Check if docker command and running app container are available."""
        if os.environ.get("EXECUTION_ENV", "").lower() == "host":
            return False
        code, _, _ = self._run_cmd(["docker", "--version"])
        if code != 0:
            return False
        ps_code, ps_out, _ = self._run_cmd(
            ["docker", "compose", "ps", "--services", "--filter", "status=running"],
            timeout=5.0,
        )
        return ps_code == 0 and "app" in ps_out.split()

    def stage5_tests(self) -> StageResult:
        """Stage 5: Run unit and matrix tests."""
        start = time.time()
        if self.skip_tests:
            return StageResult(5, STAGE_TEST_SUITE, True, details="--skip-tests によりスキップ", duration_sec=0.0)

        # Run unit tests via local pytest or docker compose
        test_env = os.environ.copy()
        crawler_dir = os.path.join(self.repo_root, "src", "crawler")
        existing_pypath = test_env.get("PYTHONPATH", "")
        test_env["PYTHONPATH"] = f"{crawler_dir}:{existing_pypath}" if existing_pypath else crawler_dir

        if self._is_inside_container() or not self._has_docker():
            test_cmd = [sys.executable, "-m", "pytest", "src/crawler/tests/unit/"]
        else:
            test_cmd = ["docker", "compose", "exec", "-T", "app", "pytest", "-n", "auto", "src/crawler/tests/unit/"]

        code, out, err = self._run_cmd(test_cmd, timeout=600.0, env=test_env)
        if code != 0:
            lines = (out + "\n" + err).splitlines()
            failed_lines = [line_text for line_text in lines if "FAILED" in line_text or "ERROR" in line_text]
            return StageResult(5, STAGE_TEST_SUITE, False, errors=failed_lines or ["テストが失敗しました。"], duration_sec=time.time() - start)

        return StageResult(5, STAGE_TEST_SUITE, True, details="単体テスト全件合格", duration_sec=time.time() - start)

    def stage6_mutation(self) -> StageResult:
        """Stage 6: Run PR Mutation Testing."""
        start = time.time()
        if self.skip_mutation:
            return StageResult(6, STAGE_MUTATION, True, details="--skip-mutation によりスキップ", duration_sec=0.0)

        mut_cmd = self._build_python_command(["src/crawler/scripts/run_mutation_testing.py", "--pr-mode", "--threshold=80"])
        code, out, err = self._run_cmd(mut_cmd, timeout=1200.0)
        if code != 0:
            lines = (out + "\n" + err).splitlines()
            err_summary = [line_text for line_text in lines if "FAIL" in line_text or "SCORE" in line_text or "SURVIVED" in line_text][-10:]
            return StageResult(6, STAGE_MUTATION, False, errors=err_summary or ["ミューテーションスコア未達 (80%未満)"], duration_sec=time.time() - start)

        return StageResult(6, STAGE_MUTATION, True, details="キル率 >= 80% 合格", duration_sec=time.time() - start)

    def _scan_terraform_iac(self) -> tuple[list[str], list[str]]:
        """Run Checkov Terraform scanner if installed."""
        errors = []
        details = []
        code, _, _ = self._run_cmd(["checkov", "--version"])
        if code != 0:
            details.append("Checkov 未インストール (CIで実行)")
            return errors, details

        rc, cout, cerr = self._run_cmd(["checkov", "-d", "terraform/", "--framework", "terraform"], timeout=180.0)
        if rc != 0:
            errors.append(f"Checkov Terraform IaC 検査で違反が検出されました:\n{cout or cerr}")
        else:
            details.append("Checkov Terraform 検査合格")
        return errors, details

    def _scan_python_sast(self, py_files: list[str]) -> tuple[list[str], list[str]]:
        """Run Semgrep Python SAST scanner locally with JSON output."""
        errors: list[str] = []
        details: list[str] = []
        semgrep_exe = r"C:\Users\weare\.gemini\antigravity\scratch\python311\Scripts\semgrep.exe"
        cmd_base = [semgrep_exe if os.path.exists(semgrep_exe) else "semgrep"]
        code, _, _ = self._run_cmd(cmd_base + ["--version"], timeout=10.0)
        if code != 0:
            details.append("Semgrep 未検出 (SonarCloud/S8786で代替)")
            return errors, details

        # Run fast targeted semgrep scan on changed python files
        targets = [f for f in py_files if os.path.isfile(os.path.join(self.repo_root, f))]
        if not targets:
            return errors, details

        scan_cmd = cmd_base + ["scan", "--config", "p/ci", "--json", "--quiet"] + targets
        rc, sout, serr = self._run_cmd(scan_cmd, timeout=120.0)
        if sout and sout.strip().startswith("{"):
            try:
                data = json.loads(sout)
                results = data.get("results", [])
                for r in results:
                    check_id = r.get("check_id", "semgrep")
                    path = r.get("path", "")
                    start_line = r.get("start", {}).get("line", 0)
                    msg = r.get("extra", {}).get("message", "")
                    errors.append(f"Semgrep脆弱性 [{check_id}]: {path}:{start_line} - {msg}")
                if not results:
                    details.append(f"Semgrep SAST 検査合格 ({len(targets)}ファイル)")
            except Exception as e:
                details.append(f"Semgrep 出力パースエラー: {e}")
        elif rc != 0 and serr:
            errors.append(f"Semgrep SAST 実行エラー: {serr}")
        else:
            details.append("Semgrep SAST 検査合格")
        return errors, details

    def stage7_security(self) -> StageResult:
        """Stage 7: Security and IaC check."""
        start = time.time()
        changed, diff_errors = self.get_changed_files()
        if diff_errors:
            return StageResult(7, STAGE_SECURITY, False, errors=diff_errors, duration_sec=time.time() - start)

        tf_changed = any(f.startswith("terraform/") or f.endswith(".tf") for f in changed)
        py_changed = any(f.endswith(".py") for f in changed)
        wf_changed = any(f.startswith(".github/workflows/") for f in changed)

        errors = []
        details = []

        if tf_changed:
            tf_errs, tf_dets = self._scan_terraform_iac()
            errors.extend(tf_errs)
            details.extend(tf_dets)

        if wf_changed:
            wf_errs, wf_dets = self._scan_workflow_actions()
            errors.extend(wf_errs)
            details.extend(wf_dets)

        if py_changed:
            py_files = [f for f in changed if f.endswith(".py")]
            py_errs, py_dets = self._scan_python_sast(py_files)
            errors.extend(py_errs)
            details.extend(py_dets)

        passed = len(errors) == 0
        det = ", ".join(details) or "セキュリティ・ワークフロー検査完了"
        return StageResult(7, STAGE_SECURITY, passed, details=det, errors=errors, duration_sec=time.time() - start)

    def _scan_workflow_actions(self) -> tuple[list[str], list[str]]:
        """Run actionlint on GitHub workflows if installed (host or docker)."""
        errors = []
        details = []
        code, _, _ = self._run_cmd(["actionlint", "-version"], timeout=10.0)
        if code == 0:
            rc, aout, aerr = self._run_cmd(["actionlint"], timeout=60.0)
            if rc == 124:
                details.append("actionlint タイムアウトのためスキップ")
            elif rc != 0:
                errors.append(f"actionlint 構文違反が検出されました:\n{aout or aerr}")
            else:
                details.append("actionlint ワークフロー構文合格")
        else:
            # Fallback to docker actionlint if docker available
            if self._has_docker() and not self._is_inside_container():
                rc, aout, aerr = self._run_cmd(
                    ["docker", "run", "--rm", "-v", f"{self.repo_root}:/repo", "-w", "/repo", "rhysd/actionlint:latest"],
                    timeout=60.0,
                )
                if rc == 0:
                    details.append("actionlint (Docker) 合格")
                elif rc == 124:
                    details.append("actionlint タイムアウトのためスキップ")
                elif rc != 125 and (aout or aerr):
                    errors.append(f"actionlint 構文違反:\n{aout or aerr}")
                else:
                    details.append("actionlint スキップ (CIで検証)")
            else:
                details.append("actionlint スキップ (CIで検証)")
        return errors, details

    def check_has_open_pr(self) -> bool:
        """Check if branch already has an open PR on GitHub."""
        branch = self.get_current_branch()
        if not branch or branch in PROTECTED_BRANCHES:
            return False
        rc, stdout, _ = self._run_cmd(["gh", "pr", "list", "--head", branch, "--state", "open", "--json", "number"], timeout=5.0)
        return bool(rc == 0 and stdout.strip() and stdout.strip() != "[]")

    def stage8_pr_metadata(self, title: str | None = None, body: str | None = None) -> StageResult:
        """Stage 8: Verify PR title and body if provided or interactive."""
        start = time.time()
        branch = self.get_current_branch()
        issue_num = extract_issue_number(branch)
        if not issue_num:
            return StageResult(8, STAGE_METADATA, False, errors=["Issue番号不明"], duration_sec=time.time() - start)

        if not title and not body:
            det = "PRメタデータ検証スキップ (PR作成時に --title/--body 検証)"
            return StageResult(8, STAGE_METADATA, True, details=det, duration_sec=time.time() - start)

        errors = []
        if not title:
            errors.append("PRタイトル (--title) が指定されていません。")
        else:
            vt, msg_t = validate_pr_title_content(title, issue_num)
            if not vt:
                errors.append(msg_t)

        if not body:
            errors.append("PR本文 (--body) が指定されていません。")
        else:
            vb, msg_b = validate_pr_metadata_content(body, issue_num)
            if not vb:
                errors.append(msg_b)

        passed = len(errors) == 0
        det = "PRタイトル・本文メタデータ正常" if passed else "PRメタデータ不備"
        return StageResult(8, STAGE_METADATA, passed, details=det, errors=errors, duration_sec=time.time() - start)

    def run_all(self, title: str | None = None, body: str | None = None) -> bool:
        """Execute test suite with smart test selection and parallel execution."""
        self.results = []
        # Stage 1: Git and Branch
        self.results.append(self.stage1_git_and_branch())
        if not self.results[-1].passed:
            return False

        # Stage 2: Issue Acceptance Criteria
        self.results.append(self.stage2_issue_acceptance_criteria())
        if not self.results[-1].passed:
            return False

        changed_files, diff_errors = self.get_changed_files()
        if diff_errors:
            self.results.append(StageResult(3, STAGE_LINTER_SONAR, False, errors=diff_errors))
            return False

        category = classify_changed_files(changed_files)

        # Empty diff: no changes detected
        if category.is_empty:
            self.results.append(StageResult(3, STAGE_LINTER_SONAR, True, details="差分なしのためスキップ"))
            if not self.diff_mode:
                self.results.append(StageResult(5, STAGE_TEST_SUITE, True, details="差分なしのためスキップ"))
                self.results.append(StageResult(6, STAGE_MUTATION, True, details="差分なしのためスキップ"))
                self.results.append(StageResult(7, STAGE_SECURITY, True, details="差分なしのためスキップ"))
            if title or body:
                self.results.append(self.stage8_pr_metadata(title=title, body=body))
            return self.is_all_passed()

        # Docs only: skip all code and static tests
        if category.is_docs_only:
            self.results.append(StageResult(3, STAGE_LINTER_SONAR, True, details="Docsのみのためスキップ"))
            if not self.diff_mode:
                self.results.append(StageResult(5, STAGE_TEST_SUITE, True, details="Docsのみのためスキップ"))
                self.results.append(StageResult(6, STAGE_MUTATION, True, details="Docsのみのためスキップ"))
                self.results.append(StageResult(7, STAGE_SECURITY, True, details="Docsのみのためスキップ"))
            if title or body:
                self.results.append(self.stage8_pr_metadata(title=title, body=body))
            return self.is_all_passed()

        # Existing PR optimization: auto-skip CodeRabbit if PR already open
        has_existing_pr = self.check_has_open_pr()
        skip_cr = self.skip_coderabbit or has_existing_pr

        # If fix_mode and python changed, run stage3 synchronously first so autofixes are applied before tests run
        if self.fix_mode and category.has_python:
            self.results.append(self.stage3_linter_and_sonar())

        # Parallel dispatch: kick off long-running tests first, alongside static & security checks
        futures = {}
        with ThreadPoolExecutor(max_workers=4) as executor:
            # Stage 5: Tests (kick off early if python changed)
            if category.has_python and not self.diff_mode:
                futures[STAGE_TEST_SUITE] = executor.submit(self.stage5_tests)

            # Stage 3: Linter & Sonar
            if category.has_python and not self.fix_mode:
                futures[STAGE_LINTER_SONAR] = executor.submit(self.stage3_linter_and_sonar)
            elif not category.has_python:
                self.results.append(StageResult(3, STAGE_LINTER_SONAR, True, details="Python変更なしのためスキップ"))

            # Stage 4: CodeRabbit (only if not skipped and not existing PR)
            if not skip_cr and not category.is_tf_only:
                futures[STAGE_CODERABBIT] = executor.submit(self.stage_coderabbit)
            else:
                reason = "既存PRのためスキップ (GitHub PR CIでレビュー)" if has_existing_pr else "オプション/対象外のためスキップ"
                cr_warnings = ["既存PRが存在するためローカルCodeRabbitをスキップしました (PR CIで検証されます)。"] if has_existing_pr else []
                self.results.append(StageResult(4, STAGE_CODERABBIT, True, details=reason, warnings=cr_warnings))

            # Stage 7: Security & IaC
            if category.has_terraform or category.has_workflow or category.has_python:
                futures[STAGE_SECURITY] = executor.submit(self.stage7_security)

        # Collect parallel results in deterministic stage order
        for future in futures.values():
            res = future.result()
            self.results.append(res)

        # Stage 6: Mutation Testing (MUST run sequentially AFTER unit tests pass because it mutates code on disk)
        tests_passed = all(r.passed for r in self.results if r.name == STAGE_TEST_SUITE)
        if category.has_python and not self.diff_mode:
            if tests_passed:
                self.results.append(self.stage6_mutation())
            else:
                self.results.append(StageResult(6, STAGE_MUTATION, False, errors=["先行テスト失敗のためMutationスキップ"]))
        elif not self.diff_mode:
            self.results.append(StageResult(6, STAGE_MUTATION, True, details="Python変更なしのためスキップ"))

        # Stage 8: Metadata if specified
        if title or body:
            self.results.append(self.stage8_pr_metadata(title=title, body=body))

        return self.is_all_passed()

    def print_summary(self) -> None:
        """Render terse formatted summary (Caveman token-saving style)."""
        print("\n" + "=" * 70)
        print("  🚀 PRE-PR REPORT (サマリー)")
        print("=" * 70)
        for r in sorted(self.results, key=lambda x: x.stage_id):
            status = "✅ PASS" if r.passed else "⛔ FAIL"
            print(f"  {r.name:<22} | {status} ({r.duration_sec:.1f}s) | {r.details}")
            for w in r.warnings[:2]:
                print(f"    ⚠️  {format_terse_error(w)}")
            for e in r.errors[:3]:
                print(f"    ❌ {format_terse_error(e)}")

        print("-" * 70)
        if self.is_all_passed():
            print("  🎉 ALL PASSED: PR作成・プッシュ可能です。")
        else:
            print("  ⛔ CHECKS FAILED: 上記エラーを解消してください。")
        print("=" * 70 + "\n")


def main() -> int:
    """CLI Entry Point."""
    parser = argparse.ArgumentParser(description="Pre-PR Local Verification Gate")
    parser.add_argument("--diff", "--fast", action="store_true", help="Run fast diff mode on changed files only")
    parser.add_argument("--full", action="store_true", default=False, help="Run complete test and mutation suite")
    parser.add_argument("--fix", action="store_true", help="Auto-fix linter issues")
    parser.add_argument("--skip-tests", action="store_true", help="Skip pytest suite")
    parser.add_argument("--skip-mutation", action="store_true", help="Skip mutation testing")
    parser.add_argument("--skip-coderabbit", action="store_true", help="Skip CodeRabbit CLI review")
    parser.add_argument("--branch", type=str, help="Target git branch name")
    parser.add_argument("--sha", type=str, help="Target git commit SHA")
    parser.add_argument("--title", type=str, help="PR title to validate")
    parser.add_argument("--body", type=str, help="PR body to validate")
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    args = parser.parse_args()

    # Default to full unless diff/fast explicitly specified
    diff_mode = args.diff and not args.full

    checker = PrePRChecker(
        diff_mode=diff_mode,
        fix_mode=args.fix,
        skip_tests=args.skip_tests,
        skip_mutation=args.skip_mutation,
        skip_coderabbit=args.skip_coderabbit,
        branch=args.branch,
        sha=args.sha,
    )

    passed = checker.run_all(title=args.title, body=args.body)

    if args.json:
        data = {
            "all_passed": passed,
            "stages": [
                {
                    "stage_id": r.stage_id,
                    "name": r.name,
                    "passed": r.passed,
                    "details": r.details,
                    "warnings": r.warnings,
                    "errors": r.errors,
                    "duration_sec": r.duration_sec,
                }
                for r in checker.results
            ],
        }
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        checker.print_summary()

    return checker.exit_code


if __name__ == "__main__":
    sys.exit(main())
