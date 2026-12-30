# Hooks Pre-PR Gate (#1819)

`hook_guard.py` enforces the following checks before `gh pr create` to prevent CI-time rejections:
1. **SDD Gate**: `docs/1_...` through `docs/7_.../*.md` specification update must be included.
2. **TDD Gate**: When modifying non-test files under `src/`, unit test additions/updates under `src/crawler/tests/**/*.py` must be included.
3. **Issue Acceptance Criteria Gate**: The linked GitHub Issue must define at least one Acceptance Criteria checkbox (`- [ ]` or `- [x]`).
4. **Cognitive Complexity Pre-Push Gate (Issue #1905)**: Before allowing `git push`, `.agents/scripts/hook_guard.py` invokes `.agents/scripts/static_audit_gate.py` on changed Python files (`origin/master...HEAD`) and denies the push if any function exceeds SonarCloud S3776 cognitive complexity threshold (`> 15`).
5. **CI Priority, Concurrency Cancellation & Fail-Fast Local Pre-Check (Issue #2686)**:
   - **PR Concurrency Cancellation**: `test.yml`, `sonar.yml`, `security-scan.yml`, and `codeql.yml` configure `concurrency` (`cancel-in-progress: ${{ github.event_name == 'pull_request' }}`) so superseded PR commits stop consuming runners immediately while `production` push runs are never cancelled.
   - **High-Failure & Longest-First Matrix Ordering**: `test.yml` schedules high-failure and long-running matrix jobs (`unit`, `integration`, `ml-pipeline`, `live-pw-athome`, `live-pw-mizuho-sekisui`) ahead of lighter jobs (`mutation`, `live-static-1`, `live-static-2`).
   - **Local Fail-Fast Ordering**: `pre_pr_check.py` runs `Stage 3 (Linter & Local Sonar S3776/S8786)` synchronously immediately after `Stage 1-2` and aborts before launching heavy parallel stages (`Pytest`, `CodeRabbit`, `Security`) when Sonar or Linter fails.
   - **Ahead-PR Queue Gate (`wait-for-ahead-pr`, `strict: true` maintained)**: `master` branch protection keeps `required_status_checks.strict = true`. Before launching heavy `test-matrix` jobs, `test.yml` waits for active earlier non-draft, non-bot PRs targeting `master` (updated within 15 min, max wait 20 min) to complete, and exits early if `master` advances during the wait so runners are not wasted on stale base commits.

