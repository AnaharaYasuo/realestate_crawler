#!/usr/bin/env python3
"""Antigravity Lifecycle Hook Guard (PreToolUse).

Mechanically enforces:
1. Principle 1 (Strictly Headless): Denies launching GUI applications such as Docker Desktop.exe.
2. Principle 3 (Always Worktree): Denies editing repository files (src/, docs/, terraform/, .github/)
   directly in the main working tree outside .worktrees/.
3. Principle 6 (2-Stage Release): Denies direct `git push origin production`.
"""
import json
import os
import re
import subprocess
import sys


def _is_protected_main_tree_path(path: str) -> bool:
    norm = path.replace("\\", "/")
    return (
        "/.worktrees/" not in norm
        and "/brain/" not in norm
        and bool(re.search(r"/realestate_crawler/(src|docs|terraform|\.github|\.agents)/", norm))
    )


def _extract_created_branch_name(cmd: str) -> str | None:
    """Return newly created/renamed branch name if cmd creates or renames a git branch."""
    git_prefix = r"\bgit\s+(?:-C\s+\S+\s+)*"
    patterns = (
        rf"{git_prefix}checkout\s+(?:[^\s;&|]+\s+)*-[bB]\s+([A-Za-z0-9._/-]+)",
        rf"{git_prefix}switch\s+(?:[^\s;&|]+\s+)*(?:-[cC]|--create|--force-create)\s+([A-Za-z0-9._/-]+)",
        rf"{git_prefix}worktree\s+add\s+(?:[^\s;&|]+\s+)*-[bB]\s+([A-Za-z0-9._/-]+)",
        rf"{git_prefix}branch\s+(?:-[mM]|--move)\s+(?:[A-Za-z0-9._/-]+\s+)?([A-Za-z0-9._/-]+)",
        rf"{git_prefix}branch\s+(?!-)([A-Za-z0-9._/-]+)",
    )
    for pat in patterns:
        m = re.search(pat, cmd)
        if m:
            return m.group(1)
    return None


def _extract_branch_issue_number(branch: str) -> str | None:
    """Extract a standalone numeric GitHub Issue token from branch name.

    Rejects trailing version suffixes like 'v2' in 'fix/foo-v2'.
    """
    m = re.search(r"(?:^|[-/_#])(\d+)(?:[-/_]|$)", branch)
    return m.group(1) if m else None


def _check_branch_creation_guard(cmd: str) -> dict | None:
    branch = _extract_created_branch_name(cmd)
    if branch and branch not in ("master", "production", "main", "HEAD") and not _extract_branch_issue_number(branch):
        return {
            "decision": "deny",
            "reason": (
                f"Principle 4 violation: Creating or renaming branch '{branch}' without a standalone GitHub Issue number "
                "in the branch name is forbidden (e.g. feat/<issue_num>-<slug>)."
            ),
        }
    return None


def _resolve_push_cwd(cmd: str) -> str | None:
    m = re.search(r"(?:Set-Location|cd)\s+['\"]?([^;'\"\s]+)['\"]?", cmd, re.IGNORECASE)
    if m and os.path.isdir(m.group(1)):
        return m.group(1)
    m2 = re.search(r"\bgit\s+-C\s+['\"]?([^;'\"\s]+)['\"]?", cmd)
    if m2 and os.path.isdir(m2.group(1)):
        return m2.group(1)
    return None


def _load_static_audit_module():
    import importlib.util

    audit_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static_audit_gate.py")
    spec = importlib.util.spec_from_file_location("static_audit_gate", audit_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_local_sonar_module(cwd: str):
    import importlib.util

    sonar_path = os.path.join(cwd, "src", "crawler", "scripts", "debug_tools", "check_local_sonar.py")
    if not os.path.isfile(sonar_path):
        return None
    spec = importlib.util.spec_from_file_location("check_local_sonar", sonar_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _find_sonar_cli_and_env() -> tuple[str | None, dict[str, str]]:
    import shutil

    sonar_bin = shutil.which("sonar")
    if not sonar_bin:
        candidate = os.path.expanduser("~/.local/share/sonarqube-cli/bin/sonar")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            sonar_bin = candidate
    env = os.environ.copy()
    token = env.get("SONARQUBE_CLI_TOKEN") or env.get("SONAR_TOKEN")
    if not token:
        token_file = os.path.expanduser("~/.config/sonar/token")
        if os.path.isfile(token_file):
            with open(token_file, encoding="utf-8") as tf:
                token = tf.read().strip()
    if token:
        env["SONARQUBE_CLI_TOKEN"] = token
        env.setdefault("SONARQUBE_CLI_ORG", "anaharayasuo")
    return (sonar_bin if token else None), env


def _run_official_sonar_cli_scan(cwd: str, rel_files: list[str]) -> bool:
    """Invoke official SonarQube CLI (sonar analyze secrets) on target files; return True if blocked."""
    existing = [f.strip() for f in rel_files if f.strip() and os.path.isfile(os.path.join(cwd, f.strip()))]
    if not existing:
        return False
    sonar_bin, env = _find_sonar_cli_and_env()
    if not sonar_bin:
        return False
    try:
        proc = subprocess.run(
            [sonar_bin, "analyze", "secrets", *existing],
            cwd=cwd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        return proc.returncode != 0
    except Exception:  # noqa: BLE001
        return False


def _scan_files_with_local_sonar(cwd: str, rel_files: list[str], action_label: str) -> dict | None:
    """Run official SonarQube CLI scan + local Sonar S3776/S8786 checks on target files."""
    if _run_official_sonar_cli_scan(cwd, rel_files):
        return {
            "decision": "deny",
            "reason": (
                f"Official SonarQube CLI (sonar analyze secrets) blocked {action_label}: "
                "hardcoded credential or sensitive pattern detected. "
                "Run 'sonar analyze secrets <file>' locally to inspect and remove it."
            ),
        }

    py_files = [
        f.strip()
        for f in rel_files
        if f.strip().endswith(".py") and "/tests/" not in f.replace("\\", "/")
    ]
    if not py_files:
        return None
    violations: list[str] = []
    try:
        sonar_mod = _load_local_sonar_module(cwd)
        audit_mod = _load_static_audit_module()
        for rel in py_files:
            full = os.path.join(cwd, rel)
            if not os.path.isfile(full):
                continue
            if sonar_mod is not None and not sonar_mod.is_excluded_file(rel):
                for iss in sonar_mod.scan_file(full):
                    violations.append(
                        f"[{iss.get('rule')}] {rel}:{iss.get('line')} - {iss.get('message')}"
                    )
            elif audit_mod is not None:
                with open(full, encoding="utf-8", errors="ignore") as fh:
                    violations.extend(audit_mod.audit_cognitive_complexity(fh.read(), filename=full))
    except Exception:  # noqa: BLE001
        return None
    if violations:
        return {
            "decision": "deny",
            "reason": f"Local SonarLint guard (S3776/S8786) blocked {action_label}:\n" + "\n".join(violations[:5]),
        }
    return None


def _check_push_cognitive_complexity(cmd: str) -> dict | None:
    """Shift-left SonarCloud S3776/S8786 check before git push."""
    cwd = _resolve_push_cwd(cmd) or os.getcwd()
    try:
        out = subprocess.check_output(
            ["git", "diff", "--name-only", "origin/master...HEAD"],
            cwd=cwd,
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        )
    except Exception:  # noqa: BLE001
        return None
    return _scan_files_with_local_sonar(cwd, out.splitlines(), "git push")


def _check_commit_local_sonar(cmd: str) -> dict | None:
    """Shift-left SonarCloud S3776/S8786 check on staged files before git commit."""
    cwd = _resolve_push_cwd(cmd) or os.getcwd()
    try:
        out = subprocess.check_output(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
            cwd=cwd,
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        )
    except Exception:  # noqa: BLE001
        return None
    return _scan_files_with_local_sonar(cwd, out.splitlines(), "git commit")


def _check_issue_pr_and_push_guard(cmd: str) -> dict | None:
    branch_verdict = _check_branch_creation_guard(cmd)
    if branch_verdict is not None:
        return branch_verdict

    if re.search(r"\bgh\s+pr\s+create\b", cmd):
        is_release_pr = bool(re.search(r"(?:--base|-B)\s+['\"]?production\b", cmd))
        title_match = re.search(r"(?:--title|-t)\s+['\"]\[#(\d+)\]\s+", cmd)
        body_match = re.search(r"\b(?:close[sd]?|fixe?[sd]?|resolve[sd]?)\s+#(\d+)\b", cmd, re.IGNORECASE)
        same_issue = bool(title_match and body_match and title_match.group(1) == body_match.group(1))
        if not is_release_pr and not same_issue:
            return {
                "decision": "deny",
                "reason": "Principle 4 violation: Issue-less, untagged, or mismatched PR creation is forbidden. Prefix --title with '[#<IssueNumber>] ' and include matching 'Closes #<IssueNumber>' in --body.",
            }
        if not is_release_pr and not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                open_prs = subprocess.check_output(
                    ["gh", "pr", "list", "--author", "@me", "--state", "open", "--base", "master", "--json", "number,isDraft", "--jq", "[.[] | select(.isDraft | not)] | length"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                ).strip()
                if open_prs.isdigit() and int(open_prs) > 0:
                    return {
                        "decision": "deny",
                        "reason": "Single-PR guard: An open PR targeting 'master' already exists. Push additional commits to the existing PR branch instead of creating a new PR.",
                    }
            except (subprocess.SubprocessError, OSError):
                open_prs = ""
        if not is_release_pr and not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                diff_out = subprocess.check_output(
                    ["git", "diff", "--name-only", "origin/master...HEAD"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                )
                changed = [line.strip() for line in diff_out.splitlines() if line.strip()]
                if changed and not any(re.match(r"^docs/[1-7]_", f) for f in changed):
                    return {
                        "decision": "deny",
                        "reason": "Principle 4 (SDD) violation: PR to master must include a 7-domain SSOT specification update (docs/1_... through docs/7_.../*.md).",
                    }
                has_src_code = any(f.startswith("src/") and not _is_test_file_path(f) for f in changed)
                has_unit_test = any(re.match(r"^src/crawler/tests/.*\.py$", f) for f in changed)
                if has_src_code and not has_unit_test:
                    return {
                        "decision": "deny",
                        "reason": "Principle 4 (TDD) violation: PR modifying src/ must include unit test addition/update under src/crawler/tests/**/*.py.",
                    }
            except (subprocess.SubprocessError, OSError):
                open_prs = ""
        if not is_release_pr and title_match and not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                issue_body = subprocess.check_output(
                    ["gh", "issue", "view", title_match.group(1), "--json", "body", "--jq", ".body"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                )
                if not re.search(r"- \[[ xX]\]", issue_body or ""):
                    return {
                        "decision": "deny",
                        "reason": f"Principle 4 violation: Issue #{title_match.group(1)} does not define any Acceptance Criteria checkboxes ('- [ ]' or '- [x]').",
                    }
            except (subprocess.SubprocessError, OSError):
                pass

    if re.search(r"\bgit\s+(?:-C\s+\S+\s+)?commit\b", cmd):
        commit_verdict = _check_commit_local_sonar(cmd)
        if commit_verdict:
            return commit_verdict

    push_match = re.search(
        r"\bgit\s+(?:-C\s+\S+\s+)?push\s+(?:-[a-zA-Z-]+\s+)*origin\s+(?!--delete\b|-d\b|:)([A-Za-z0-9._/-]+)",
        cmd,
    )
    if push_match:
        branch = push_match.group(1)
        if branch not in ("master", "production", "HEAD"):
            issue_num = _extract_branch_issue_number(branch)
            if not issue_num:
                return {
                    "decision": "deny",
                    "reason": (
                        f"Principle 4 violation: Pushing branch '{branch}' without a standalone GitHub Issue number "
                        "in the branch name is forbidden (e.g. fix/<issue_num>-<slug>)."
                    ),
                }
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                try:
                    state = subprocess.check_output(
                        ["gh", "issue", "view", issue_num, "--json", "state", "--jq", ".state"],
                        text=True,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                    ).strip().upper()
                except (subprocess.SubprocessError, OSError):
                    state = ""
                if state != "OPEN":
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Principle 4 violation: Pushing branch '{branch}' requires an OPEN GitHub Issue "
                            f"#{issue_num} (detected state: {state or 'NOT FOUND / ERROR'})."
                        ),
                    }
        complexity_verdict = _check_push_cognitive_complexity(cmd)
        if complexity_verdict:
            return complexity_verdict
    return None


def _is_test_file_path(path: str) -> bool:
    norm = path.replace("\\", "/")
    return bool(re.search(r"/tests/(?:.+/)?test_[^/]+\.py$", norm))


def _check_test_tampering(path: str, args: dict) -> dict | None:
    """Prevent AI agents from weakening or skipping existing tests (Reward Hacking)."""
    if not _is_test_file_path(path):
        return None
    target = str(args.get("Target") or "")
    replacement = str(args.get("Replacement") or args.get("Content") or "")
    if not replacement:
        return None

    skip_pattern = re.compile(r"@pytest\.mark\.skip|pytest\.skip\(|@unittest\.skip")
    if skip_pattern.search(replacement) and not skip_pattern.search(target):
        return {
            "decision": "deny",
            "reason": "Test tampering guard: Adding skip/skipif to test files is forbidden.",
        }
    if re.search(r"^\s*#\s*assert\b", replacement, re.MULTILINE) and re.search(
        r"^\s*assert\b", target, re.MULTILINE
    ):
        return {
            "decision": "deny",
            "reason": "Test tampering guard: Commenting out assertions in test files is forbidden.",
        }
    if re.search(r"^\s*assert\s+True\b", replacement, re.MULTILINE) and not re.search(
        r"^\s*assert\s+True\b", target, re.MULTILINE
    ):
        return {
            "decision": "deny",
            "reason": "Test tampering guard: Replacing assertions with trivial 'assert True' is forbidden.",
        }
    return None


def _evaluate_run_command(cmd: str) -> dict | None:
    is_search_cmd = bool(re.search(r"^\s*(rg|grep|select-string|git\s+grep)\b", cmd, re.IGNORECASE))
    if re.search(r"Docker\s*Desktop\.exe", cmd, re.IGNORECASE) and not is_search_cmd:
        return {
            "decision": "deny",
            "reason": "Principle 1 violation: Launching GUI Docker Desktop.exe is strictly forbidden. Use headless daemon/CLI.",
        }
    if re.search(r"git\s+push\s+origin\s+production\b", cmd):
        return {
            "decision": "deny",
            "reason": "Principle 6 violation: Direct push to 'production' is forbidden. Use a release PR from 'master' to 'production'.",
        }
    # ProxySQL direct stop protection (Issue #2372: gcloud, REST API, or Python one-liner)
    is_safe_script = bool(re.search(r"ensure_resources_stopped\.py\b", cmd))
    is_test_run = bool(re.search(r"\bpytest\b", cmd))
    if not is_search_cmd and not is_safe_script and not is_test_run:
        gcloud_stop = bool(re.search(r"gcloud(?:\.cmd)?[\"']?\s+compute\s+instances\s+stop\b.*proxysql", cmd, re.IGNORECASE))
        rest_stop = bool(re.search(r"(?:compute\.googleapis\.com|/compute/v1).*/instances/[^/]*proxysql[^/]*/stop", cmd, re.IGNORECASE))
        python_stop = bool(
            re.search(r"stop_proxysql_instance\s*\(", cmd)
            or (re.search(r"stop_instance\b", cmd) and re.search(r"proxysql", cmd, re.IGNORECASE))
            or (re.search(r"/instances/.*(?:\{name\}|proxysql).*/stop", cmd, re.IGNORECASE) and re.search(r"\.post\(", cmd))
        )
        if gcloud_stop or rest_stop or python_stop:
            return {
                "decision": "deny",
                "reason": (
                    "ProxySQL protection (Issue #2372): Direct stopping of ProxySQL via gcloud, REST API, or Python is strictly forbidden. "
                    "Stopping ProxySQL must exclusively be performed through 'ensure_resources_stopped.py' which enforces the 3-condition safety gate "
                    "(no active Cloud Run jobs, <1MB network traffic in 10m, and zero external DB active connections)."
                ),
            }
        if re.search(r"\bgcloud(?:\.cmd)?\b", cmd, re.IGNORECASE):
            return {
                "decision": "deny",
                "reason": (
                    "Principle 1.1 violation: Direct execution of 'gcloud' CLI is strictly forbidden in this environment. "
                    "Do not rely on gcloud commands. Use Pure-Python GCP SDKs/APIs or 'python3 src/crawler/scripts/ops/check_proxysql_status.py'."
                ),
            }
    if re.search(r"gh\s+pr\s+checks\b.*--watch\b", cmd):
        return {
            "decision": "deny",
            "reason": "Infinite '--watch' on gh pr checks is forbidden. Use check_pr_ci_status.py with finite polling.",
        }
    issue_verdict = _check_issue_pr_and_push_guard(cmd)
    if issue_verdict is not None:
        return issue_verdict
    if re.search(r"(>|Set-Content|Out-File|Add-Content)", cmd, re.IGNORECASE) and _is_protected_main_tree_path(cmd):
        return {
            "decision": "deny",
            "reason": "Principle 3 violation: Direct file write on the main working tree via shell command is forbidden.",
        }
    return None


def evaluate_tool_call(payload: dict) -> dict:
    tool_call = payload.get("toolCall") or {}
    tool_name = (tool_call.get("name") or "").lower()
    args = tool_call.get("args") or {}

    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or "")
        verdict = _evaluate_run_command(cmd)
        if verdict is not None:
            return verdict

    elif tool_name in (
        "edit_file",
        "write_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
    ):
        raw_path = args.get("Path") or args.get("TargetFile") or ""
        if _is_protected_main_tree_path(str(raw_path)):
            return {
                "decision": "deny",
                "reason": "Principle 3 violation: Direct file modification on the main working tree is forbidden. Edit inside '.worktrees/<branch-name>/'.",
            }
        tamper_verdict = _check_test_tampering(str(raw_path), args)
        if tamper_verdict is not None:
            return tamper_verdict

    return {"decision": "allow"}


def main() -> None:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        result = evaluate_tool_call(payload)
    except Exception:  # noqa: BLE001
        result = {"decision": "allow"}
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
