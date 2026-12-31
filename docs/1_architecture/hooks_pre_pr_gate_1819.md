# Hooks Pre-PR Gate (#1819)

`hook_guard.py` enforces the following checks before `gh pr create` to prevent CI-time rejections:
1. **SDD Gate**: `docs/1_...` through `docs/7_.../*.md` specification update must be included.
2. **TDD Gate**: When modifying non-test files under `src/`, unit test additions/updates under `src/crawler/tests/**/*.py` must be included.
3. **Issue Acceptance Criteria Gate**: The linked GitHub Issue must define at least one Acceptance Criteria checkbox (`- [ ]` or `- [x]`).
4. **Cognitive Complexity Pre-Push Gate (Issue #1905)**: Before allowing `git push`, `.agents/scripts/hook_guard.py` invokes `.agents/scripts/static_audit_gate.py` on changed Python files (`origin/master...HEAD`) and denies the push if any function exceeds SonarCloud S3776 cognitive complexity threshold (`> 15`).
5. **CI Priority, Concurrency Cancellation & Fail-Fast Local Pre-Check (Issue #2686)**:
   - **PR Concurrency Cancellation**: `test.yml`, `sonar.yml`, `security-scan.yml`, and `codeql.yml` configure `concurrency` (`cancel-in-progress: ${{ github.event_name == 'pull_request' }}`) so superseded PR commits stop consuming runners immediately while `production` push runs are never cancelled.
   - **High-Failure, Longest-First & 3-Shard Unit Parallelization**: `test.yml` splits `src/crawler/tests/unit/` across 3 deterministic shards (`unit`, `unit-2`, `unit-3` via `run_unit_shard.py`) and schedules high-failure/longest jobs first (`unit`, `unit-2`, `unit-3`, `integration`, `ml-pipeline`, `live-pw-athome`, `live-pw-mizuho-sekisui`). Only `unit` (1/3) writes `cache-to` to eliminate 8-way GHA cache export contention.
   - **Per-PR Automatic & Label-Based Check ON/OFF**: `changes` uses granular `paths-filter` categories (`unit`, `integration`, `ml`, `live_crawl`, `mutation`) so unmodified subsystems skip Docker build & execution in ~2s. PR labels (`ci:full`, `ci:run-<cat>`, `ci:skip-<cat>`) override per-PR, while `production` push always runs all categories.
   - **Local Fail-Fast Ordering**: `pre_pr_check.py` runs `Stage 3 (Linter & Local Sonar S3776/S8786)` synchronously immediately after `Stage 1-2` and aborts before launching heavy parallel stages (`Pytest`, `CodeRabbit`, `Security`) when Sonar or Linter fails.
   - **Ahead-PR Queue Gate (`wait-for-ahead-pr`, `strict: true` maintained)**: `master` branch protection keeps `required_status_checks.strict = true`. Before launching heavy `test-matrix` jobs, `test.yml` waits for active earlier non-draft, non-bot PRs targeting `master` (updated within 15 min, max wait 20 min) to complete, and exits early if `master` advances during the wait so runners are not wasted on stale base commits.
6. **Local SonarLint Enforcement via Git Hooks & Agent Hooks (Issue #2719)**:
   - **Git `pre-commit` Hook (`.githooks/pre-commit`, mode `100755`)**: Runs `src/crawler/scripts/debug_tools/check_local_sonar.py` (S3776 cognitive complexity `<= 15` and S8786 ReDoS) on all staged Python files before every `git commit`.
   - **Executable Git Hooks (`100755`)**: `.githooks/pre-commit`, `.githooks/pre-push`, `.githooks/post-checkout`, and `.githooks/post-merge` are committed with executable permissions so Linux/macOS/remote VMs never ignore them.
   - **Agent PreToolUse Hook (`.agents/scripts/hook_guard.py`)**: Enforces local Sonar checks (S3776 + S8786) and official SonarQube CLI (`sonar analyze secrets`, Issue #2727) on both `git commit` (staged files) and `git push` (`origin/master...HEAD`) and denies the tool call on any violation.
   - **Official SonarQube CLI Integration (Issue #2727)**: `.githooks/pre-commit` and `.agents/scripts/hook_guard.py` invoke SonarSource's official `sonar analyze secrets` (auto-loading `SONARQUBE_CLI_TOKEN` / `SONAR_TOKEN` / `~/.config/sonar/token` with `SONARQUBE_CLI_ORG=anaharayasuo`) alongside `check_local_sonar.py`.


