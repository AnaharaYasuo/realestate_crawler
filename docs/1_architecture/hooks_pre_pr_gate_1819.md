# Hooks Pre-PR Gate (#1819)

`hook_guard.py` enforces the following checks before `gh pr create` to prevent CI-time rejections:
1. **SDD Gate**: `docs/1_...` through `docs/7_.../*.md` specification update must be included.
2. **TDD Gate**: When modifying non-test files under `src/`, unit test additions/updates under `src/crawler/tests/**/*.py` must be included.
3. **Issue Acceptance Criteria Gate**: The linked GitHub Issue must define at least one Acceptance Criteria checkbox (`- [ ]` or `- [x]`).
4. **Cognitive Complexity Pre-Push Gate (Issue #1905)**: Before allowing `git push`, `.agents/scripts/hook_guard.py` invokes `.agents/scripts/static_audit_gate.py` on changed Python files (`origin/master...HEAD`) and denies the push if any function exceeds SonarCloud S3776 cognitive complexity threshold (`> 15`).
