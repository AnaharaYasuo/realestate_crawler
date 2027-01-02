# ruff: noqa: E402, F401
"""
Cloud Run ML Pipeline Job (クローラージョブ終了後に Cloud Scheduler から日次 1 回起動):
0. Cloud SQL 稼働確認・ProxySQL 起動・疎通確認・DB 待機
1. クローラータスク完了確認 (Barrier Check) & 全タスク集約レポート Slack 送信
2. 不正データ検証 & クレンジング (validate_data.py)
3. MLモデル再学習 (package/ml/train.py)
4. バルクML価格推定・投資評価 (run_bulk_ml_evaluation.py)
5. お宝物件レコメンド Slack 通知 (send_recommendations.py)
6. 日次予測精度診断 (run_daily_prediction_diagnostics.py)
7. finally ブロックで ProxySQL MIG を確実に停止 (size: 1 -> 0)
"""

import os
import sys
import json
import time
import asyncio
import logging
import argparse
import datetime
import subprocess

_cur = os.path.abspath(__file__)
while True:
    _parent = os.path.dirname(_cur)
    if _parent == _cur:
        break
    if os.path.exists(os.path.join(_parent, "setup_env.py")):
        if _parent not in sys.path:
            sys.path.insert(0, _parent)
        import setup_env  # noqa: F401

        break
    _cur = _parent

from package.utils.logging_config import configure_logging
from package.utils.newrelic_helper import init_new_relic, shutdown_new_relic
from package.models.crawler_task_execution import CrawlerTaskExecution
from package.utils.task_distribution import STANDALONE_EXECUTION_PREFIX
from package.utils.crawl_jobs import CRAWL_JOBS, filter_crawl_jobs, is_cloud_environment
from package.utils.pipeline_coordinator import aggregate_task_array_reports
from package.utils.slack import send_crawling_summary_alert, send_dev_report
from package.utils.gcp_resources import (
    check_cloud_sql_status,
    patch_proxysql_autoscaler,
    wait_for_proxysql_health,
    scale_proxysql_mig as _gcp_scale_proxysql_mig,
    has_active_other_cloud_run_executions,
    get_gcp_access_token as _get_gcp_access_token,
)

try:
    from google.cloud import compute_v1
except ImportError:
    compute_v1 = None

configure_logging()
logger = logging.getLogger(__name__)


SEPARATOR = "============================================================="
SLACK_REPORT_TIMEOUT_SEC = 10  # NFR-021: 外部 API 呼び出しの有限タイムアウト上限
ML_PIPELINE_STATUS_GCS_KEY = "monitoring/ml_pipeline_last_status.json"


def _write_ml_pipeline_status(payload: dict) -> bool:
    """日次 ML パイプライン実行ステータスを GCS へ永続化する (Issue #1849)"""
    try:
        from package.utils.storage import get_storage_manager

        storage = get_storage_manager()
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return bool(
            storage.upload_bytes(
                data, ML_PIPELINE_STATUS_GCS_KEY, content_type="application/json"
            )
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to persist ML pipeline status to GCS: %s", e)
        return False


def _notify_pipeline_failure_to_slack(
    stage: str, error_msg: str, recommendation_delivered: bool
) -> None:
    """MLパイプライン障害および割安物件通知の配信状況を #property_alert と #dev-agent へ即時通知する (Issue #1849)"""
    delivery_note = (
        "後続の割安物件通知（Step 4/5）は継続実行/完了対象です。"
        if recommendation_delivered
        else "🚨 **本日の割安物件通知（Step 4/5）が未配信または失敗しています。**"
    )
    msg = (
        f"🚨 *【MLパイプライン異常 / 割安物件通知アラート】*\n"
        f"• *障害ステージ*: {stage}\n"
        f"• *割安物件通知ステータス*: {delivery_note}\n"
        f"• *詳細*: `{error_msg[:500]}`"
    )
    for label, sender in (
        ("property_alert", send_crawling_summary_alert),
        ("dev-agent", send_dev_report),
    ):
        try:
            asyncio.run(asyncio.wait_for(sender(msg), timeout=SLACK_REPORT_TIMEOUT_SEC))
        except Exception as se:  # noqa: BLE001
            logger.warning("Failed to send ML failure alert to %s: %s", label, se)


def _sync_failed_steps_to_auto_heal(debug_tools_dir: str, failed_steps: list[str]) -> None:
    """失敗した ML/割安通知ステップを auto_heal_parsers.py へ引き渡し GCS 指示書を更新する (Issue #1849)"""
    if not failed_steps:
        return
    try:
        auto_heal_cmd = [
            sys.executable,
            os.path.join(debug_tools_dir, "auto_heal_parsers.py"),
            "--failed-steps",
            json.dumps(failed_steps, ensure_ascii=False),
        ]
        run_command(
            auto_heal_cmd,
            "Auto-Heal Instruction Update (ML Pipeline / Recommendation Failures)",
        )
    except Exception as err:  # noqa: BLE001
        logger.warning("Failed to update auto-heal instruction with ML failures: %s", err)


def _run_resilient_step(
    cmd: list[str],
    desc: str,
    failed_steps: list[str],
    *,
    recommendation_delivered: bool,
) -> bool:
    """ステップ失敗時に記録・Slack通知を行い、後続ステップをブロックしないヘルパー (Issue #1849)"""
    try:
        run_command(cmd, desc)
        return True
    except RuntimeError as step_err:
        err_str = str(step_err)
        failed_steps.append(err_str)
        logger.error("⚠️ Resilient step failed (continuing pipeline): %s", err_str)
        _notify_pipeline_failure_to_slack(
            desc, err_str, recommendation_delivered=recommendation_delivered
        )
        return False


def scale_proxysql_mig(
    target_size: int = 0,
    project_id: str | None = None,
    region: str | None = None,
    mig_name: str | None = None,
    dry_run: bool = False,
) -> bool:
    """ProxySQL MIG のサイズを変更 (バッチ終了時の停止 size: 1 -> 0)"""
    token_fn = getattr(
        sys.modules[__name__], "_get_gcp_access_token", _get_gcp_access_token
    )
    comp_mod = getattr(sys.modules[__name__], "compute_v1", compute_v1)
    return _gcp_scale_proxysql_mig(
        target_size=target_size,
        project_id=project_id,
        region=region,
        mig_name=mig_name,
        dry_run=dry_run,
        compute_module=comp_mod,
        get_token_callback=token_fn,
    )


def start_on_demand_resources(dry_run: bool = False) -> None:
    """クローラージョブ終了時に停止された Cloud SQL 経路 (ProxySQL) を起動し、疎通を確認する"""
    if not os.environ.get("IS_CLOUD"):
        return
    ok, status = check_cloud_sql_status()
    if not ok:
        raise RuntimeError(f"Cloud SQL pre-flight check failed: {status}")
    if not os.environ.get("PROXYSQL_INSTANCE_NAME") and not dry_run:
        logger.info("🚀 [Startup] Restoring ProxySQL Autoscaler (min=1, max=2)...")
        if not patch_proxysql_autoscaler(min_replicas=1, max_replicas=2):
            raise RuntimeError("ProxySQL Autoscaler restore failed.")
    logger.info("🚀 [Startup] Scaling ProxySQL (0 -> 1)...")
    if not scale_proxysql_mig(target_size=1, dry_run=dry_run):
        raise RuntimeError("ProxySQL startup failed.")
    if dry_run:
        return
    if not wait_for_proxysql_health(timeout_sec=240):
        raise RuntimeError("ProxySQL health check timed out during startup.")
    logger.info("✔ [Startup] ProxySQL is healthy and operational!")


def _latest_execution_tasks(target_date: datetime.date) -> list | None:
    """対象日で開始 (最初のタスク行登録) が最も新しいクローラー実行のタスク行を返す。

    空の実行 ID の行 (別実行同士で上書きされ得る) と単独実行 cloud-tasks-* の行 (日次クロール全体を表さない) は
    評価対象外とし、行が存在するのに識別可能な実行が無い場合は None を返す。
    """
    rows = list(CrawlerTaskExecution.objects.filter(execution_date=target_date))
    by_execution: dict[str, list] = {}
    for row in rows:
        if row.execution_id and not row.execution_id.startswith(
            STANDALONE_EXECUTION_PREFIX
        ):
            by_execution.setdefault(row.execution_id, []).append(row)
    if not by_execution:
        return None if rows else []
    latest_id = max(
        by_execution, key=lambda k: min(r.created_at for r in by_execution[k])
    )
    return by_execution[latest_id]


def verify_barrier_completion(
    execution_date: datetime.date | None = None, min_success_ratio: float = 0.85
) -> tuple[bool, list[str]]:
    """DB のタスク状況を点検し、ML 実行基準を満たしているか検証"""
    target_date = execution_date or datetime.datetime.now(datetime.UTC).date()
    try:
        tasks = _latest_execution_tasks(target_date)
        if tasks is None:
            logger.warning(
                f"Task records for {target_date} have no identifiable execution_id. Cannot verify barrier."
            )
            return False, []
        if not tasks:
            logger.warning(
                f"No task records found for {target_date}. Proceeding with existing DB data."
            )
            return True, []

        total = max(t.task_count for t in tasks)
        if total <= 0:
            logger.warning(
                f"Invalid task_count={total} for the latest execution on {target_date}."
            )
            return False, []
        missing = set(range(total)) - {t.task_index for t in tasks}
        failed_indexes = {
            t.task_index for t in tasks if t.status in ("FAILED", "PENDING")
        } | missing
        failed = [str(i) for i in sorted(failed_indexes)]
        if missing:
            logger.warning(
                f"Task registrations missing for indexes {sorted(missing)} (task_count={total})."
            )
            return False, failed

        completed = [t for t in tasks if t.status == "COMPLETED"]
        success_ratio = len(completed) / total
        logger.info(
            f"Barrier verification: {len(completed)}/{total} tasks completed (ratio: {success_ratio:.2%})."
        )

        if success_ratio >= min_success_ratio:
            return True, failed
        else:
            logger.warning(
                f"Completion ratio {success_ratio:.2%} is below threshold {min_success_ratio:.2%}."
            )
            return False, failed
    except Exception as e:
        logger.warning(f"Could not verify task status in DB: {e}. Proceeding.")
        return True, []


def send_aggregated_crawl_report(
    execution_date: datetime.date | None = None,
    total_jobs: int | None = None,
) -> bool:
    """最新クローラー実行の全タスク結果を集約し、全タスク集約レポートを Slack に 1 回送信する"""
    target_date = execution_date or datetime.datetime.now(datetime.UTC).date()
    try:
        tasks = _latest_execution_tasks(target_date)
        if not tasks:
            logger.warning(
                f"⚠️ [Aggregation] No identifiable crawler execution for {target_date}. Skipping aggregated report."
            )
            return False
        records = sorted(tasks, key=lambda t: t.task_index)
        expected_total = total_jobs if total_jobs is not None else len(CRAWL_JOBS)
        aggregated = aggregate_task_array_reports(records, total_jobs=expected_total)
        logger.info(
            f"📊 [Aggregation] Tasks: {len(records)}, Total: {aggregated['total_jobs']}, "
            f"Executed: {aggregated['executed_jobs']}, Success: {aggregated['success_jobs']}, Failed: {aggregated['failed_jobs']}"
        )
        msg = aggregated["slack_message"]
        failed_count = aggregated.get("failed_jobs", 0)

        # 1. 日次パイプライン運用レポートとして #dev-agent に送信
        send_ok = bool(
            asyncio.run(
                asyncio.wait_for(
                    send_dev_report(msg),
                    timeout=SLACK_REPORT_TIMEOUT_SEC,
                )
            )
        )

        # 2. 失敗タスクが存在する場合のみ、障害アラートとして #property_alert に警告発報
        if failed_count > 0:
            try:
                asyncio.run(
                    asyncio.wait_for(
                        send_crawling_summary_alert(msg),
                        timeout=SLACK_REPORT_TIMEOUT_SEC,
                    )
                )
            except Exception as ae:
                logger.warning(
                    f"⚠️ [Alert Warning] Failed to send failure alert to property_alert: {ae}"
                )

            # 機械的自動修復パイプライン連動 (Issue #1536):
            # 全タスク集約で失敗したジョブ一覧から auto_heal_parsers.py & sync_auto_heal_issues.py を自動実行
            try:
                failed_list = aggregated.get("failed_list", [])
                if failed_list:
                    failed_steps_payload = [
                        f"{f.get('company', 'unknown')}-{f.get('property_type', 'unknown')}"
                        for f in failed_list
                    ]
                    script_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
                    project_root = os.path.dirname(os.path.dirname(script_root))
                    auto_heal_script = os.path.join(script_root, "scripts", "debug_tools", "auto_heal_parsers.py")
                    sync_issues_script = os.path.join(script_root, "scripts", "ops", "sync_auto_heal_issues.py")
                    inst_path = os.path.join(project_root, "Temp", "auto_heal_instruction.json")

                    if os.path.exists(auto_heal_script):
                        logger.info("Executing auto_heal_parsers.py with aggregated failed_steps: %s", failed_steps_payload)
                        subprocess.run(
                            [sys.executable, auto_heal_script, "--failed-steps", json.dumps(failed_steps_payload)],
                            check=False,
                        )
                    if os.path.exists(sync_issues_script) and os.path.exists(inst_path):
                        logger.info("Synchronizing auto_heal issues to GitHub via sync_auto_heal_issues.py...")
                        subprocess.run(
                            [sys.executable, sync_issues_script, "--instruction-file", inst_path],
                            check=False,
                        )
            except Exception as ahe:  # noqa: BLE001
                logger.warning(f"Failed to execute automated issue sync from aggregated crawl report: {ahe}")

        return send_ok
    except Exception as e:
        logger.warning(
            f"⚠️ [Aggregation Warning] Failed to send aggregated crawl report: {e}"
        )
        return False


def _can_stop_shared_proxysql() -> bool:
    is_cloud_val = os.environ.get("IS_CLOUD", "").strip().lower()
    if not is_cloud_val or is_cloud_val in ("false", "0", "no"):
        logger.info(
            "Teardown Guard: Skipping shared ProxySQL teardown on non-cloud (local) environment"
        )
        return False

    current_execution = os.environ.get("CLOUD_RUN_EXECUTION", "").strip()
    if has_active_other_cloud_run_executions(current_execution_id=current_execution):
        logger.warning(
            "Teardown Guard: Other Cloud Run executions active. Delegating teardown to Safety-Net"
        )
        return False

    return True


def run_command(cmd: list[str], desc: str, timeout_sec: int | None = None):
    """リアルタイムログ付きで外部コマンドを実行 (timeout_sec 超過時は強制終了, Issue #1965)"""
    import threading

    logger.info(f"=== [START] {desc} ===")
    logger.info(f"Command: {' '.join(cmd)}")
    start_time = time.time()

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    def _stream_stdout() -> None:
        if proc.stdout is None:
            return
        for line in proc.stdout:
            print(line, end="", flush=True)

    reader = threading.Thread(target=_stream_stdout, daemon=True)
    reader.start()

    try:
        proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        reader.join(timeout=2)
        elapsed = time.time() - start_time
        logger.error(
            f"=== [TIMEOUT] {desc} (Timeout: {timeout_sec}s, Elapsed: {int(elapsed)}s) ==="
        )
        raise RuntimeError(f"Step '{desc}' timed out after {timeout_sec}s")

    reader.join(timeout=5)
    elapsed = time.time() - start_time

    if proc.returncode != 0:
        logger.error(
            f"=== [FAILED] {desc} (Exit Code: {proc.returncode}, Time: {int(elapsed)}s) ==="
        )
        raise RuntimeError(f"Step '{desc}' failed with exit code {proc.returncode}")

    logger.info(f"=== [SUCCESS] {desc} (Time: {int(elapsed)}s) ===")


JST = datetime.timezone(datetime.timedelta(hours=9))


def get_rotation_property_type_for_date(
    target_date: datetime.date | None = None,
) -> str | None:
    """曜日ごとの再学習対象種別を解決 (木: mansion, 金: kodate, 土: apartment, 日: tochi, 他: None) (Issue #1482)"""
    d = target_date or datetime.datetime.now(JST).date()
    wd = d.weekday()
    if wd == 3:
        return "mansion"
    if wd == 4:
        return "kodate"
    if wd == 5:
        return "apartment"
    if wd == 6:
        return "tochi"
    return None


def should_run_ml_training(
    cli_skip_train: bool,
    env_skip_train: bool,
    now_dt: datetime.datetime | None = None,
) -> bool:
    """日次パイプラインにおける MLモデル＋LocationEncoder 再学習の実行要否を判定する (Issue #1366, #1482)。

    - CLI `--skip-train` が明示指定された場合は常にスキップ (`False`)。
    - `env_skip_train` が `False`（例: `--train` 指定や `ML_PIPELINE_SKIP_TRAIN=false`）なら実行 (`True`)。
    - `env_skip_train` が `True` でも、曜日ローテーション対象日（木・金・土・日）は種別単位で自動実行する
      （ただし `ML_PIPELINE_DISABLE_WEEKLY_TRAIN=true` 設定時、または `now_dt` 未指定の pytest 実行時は除外）。
    """
    if cli_skip_train:
        return False
    if not env_skip_train:
        return True
    if os.getenv("ML_PIPELINE_DISABLE_WEEKLY_TRAIN", "").strip().lower() in (
        "1",
        "true",
        "yes",
    ):
        return False
    if now_dt is None and os.getenv("PYTEST_CURRENT_TEST"):
        return False
    ref_dt = now_dt or datetime.datetime.now(JST)
    return get_rotation_property_type_for_date(ref_dt.date()) is not None


def _resolve_skip_train_flag(args: argparse.Namespace) -> bool:
    if args.train:
        return False
    cli_skip = bool(args.skip_train)
    env_raw = os.getenv("ML_PIPELINE_SKIP_TRAIN", "").strip().lower()
    if env_raw in ("false", "0"):
        env_skip = False
    elif env_raw in ("true", "1"):
        env_skip = True
    else:
        env_skip = True
    return not should_run_ml_training(cli_skip_train=cli_skip, env_skip_train=env_skip)


def _build_potentials_sync_cmd(scripts_dir: str) -> list[str]:
    cmd = [
        sys.executable,
        os.path.join(scripts_dir, "sync_all_potentials.py"),
        "--workers",
        "2",
        "--respect-ttl",
    ]
    if (
        not os.getenv("PYTEST_CURRENT_TEST")
        and datetime.datetime.now(JST).weekday() == 6
    ):
        cmd.append("--live-crawl-rent")
    return cmd


def _build_stage2_queue_cmd(ops_dir: str) -> list[str]:
    return [
        sys.executable,
        os.path.join(ops_dir, "fetch_stage2_property_images.py"),
        "--build-queue",
    ]


def _build_teacher_import_cmd(ops_dir: str) -> list[str]:
    return [
        sys.executable,
        os.path.join(ops_dir, "import_teacher_feedback.py"),
        "--save-db",
        "--include-imported",
    ]


def _maybe_run_teacher_feedback_import(
    args: argparse.Namespace,
    ops_dir: str,
    pipeline_failed_steps: list[str],
) -> bool:
    if getattr(args, "skip_teacher_import", False):
        logger.info("⏩ [SKIP] Step 1.9/5: Teacher feedback sheet import skipped (--skip-teacher-import).")
        return False
    if not os.getenv("TEACHER_FEEDBACK_SHEET_ID", "").strip():
        logger.info("⏩ [SKIP] Step 1.9/5: TEACHER_FEEDBACK_SHEET_ID is not set; skipping teacher sheet sync.")
        return False
    return _run_resilient_step(
        _build_teacher_import_cmd(ops_dir),
        "Step 1.9/5: Teacher Feedback Sheet -> DB Synchronization",
        pipeline_failed_steps,
        recommendation_delivered=True,
    )


def _build_teacher_residual_vector_cmd(ops_dir: str) -> list[str]:
    return [
        sys.executable,
        os.path.join(ops_dir, "sync_teacher_residual_vectors.py"),
        "--sync-sheet",
        "--upload-gcs",
    ]


def _maybe_run_teacher_residual_vector_sync(
    args: argparse.Namespace,
    ops_dir: str,
    pipeline_failed_steps: list[str],
    recommendation_delivered: bool = True,
) -> bool:
    if getattr(args, "skip_teacher_import", False):
        logger.info("⏩ [SKIP] Step 5.5/5: Teacher residual vector sync skipped (--skip-teacher-import).")
        return False
    if not os.getenv("TEACHER_FEEDBACK_SHEET_ID", "").strip():
        logger.info("⏩ [SKIP] Step 5.5/5: TEACHER_FEEDBACK_SHEET_ID is not set; skipping residual vector sync.")
        return False
    return _run_resilient_step(
        _build_teacher_residual_vector_cmd(ops_dir),
        "Step 5.5/5: Semantic Residual Vector Sync & Cluster Update",
        pipeline_failed_steps,
        recommendation_delivered=recommendation_delivered,
    )


def _run_self_healing_recrawl_and_validation(
    maintenance_dir: str,
    debug_tools_dir: str,
    skip_url_check: bool,
    skip_recrawl: bool = False,
) -> None:
    """日次パイプライン内での異常レコードピンポイント再取得 → データ検証 → 耐障害Auto-Heal指示書生成を一貫実行する (Issue #1410, #1495)"""
    failed_steps: list[str] = []

    if not skip_recrawl:
        recrawl_cmd = [
            sys.executable,
            os.path.join(maintenance_dir, "recrawl_anomalies.py"),
            "--include-needs-recrawl",
            "--skip-same-sha",
            "--limit",
            "500",
        ]
        try:
            run_command(
                recrawl_cmd,
                "Step 0.9/5: Automated Self-Healing Anomaly Recrawl (SHA-Aware)",
            )
        except RuntimeError as recrawl_err:
            logger.warning(
                "⚠️ Anomaly recrawl finished with partial failures (continuing to validation): %s",
                recrawl_err,
            )
            failed_steps.append(str(recrawl_err))
    else:
        logger.info(
            "⏩ [SKIP] Step 0.9/5: Automated Self-Healing Anomaly Recrawl skipped (--skip-recrawl)."
        )

    validate_cmd = [sys.executable, os.path.join(maintenance_dir, "validate_data.py")]
    if skip_url_check:
        validate_cmd.append("--skip-url-check")

    validation_error: RuntimeError | None = None
    try:
        run_command(
            validate_cmd,
            f"Step 1/5: Scraping Data Validation & Automated Cleansing{' [Skip URL Check]' if skip_url_check else ''}",
        )
    except RuntimeError as val_err:
        validation_error = val_err
        failed_steps.append(str(val_err))

    auto_heal_cmd = [
        sys.executable,
        os.path.join(debug_tools_dir, "auto_heal_parsers.py"),
    ]
    if failed_steps:
        auto_heal_cmd.extend(
            ["--failed-steps", json.dumps(failed_steps, ensure_ascii=False)]
        )

    try:
        try:
            run_command(
                auto_heal_cmd,
                "Step 1.5/5: Auto-Heal Instruction Generation for AI Agent",
                timeout_sec=600,
            )
        except TypeError:
            run_command(
                auto_heal_cmd,
                "Step 1.5/5: Auto-Heal Instruction Generation for AI Agent",
            )
        ops_dir = os.path.dirname(os.path.abspath(__file__))
        sync_cmd = [
            sys.executable,
            os.path.join(ops_dir, "sync_auto_heal_issues.py"),
            "--pull-from-gcs",
        ]
        try:
            try:
                run_command(
                    sync_cmd,
                    "Step 1.6/5: Early Sync Auto-Heal Issues to GitHub",
                    timeout_sec=300,
                )
            except TypeError:
                run_command(
                    sync_cmd,
                    "Step 1.6/5: Early Sync Auto-Heal Issues to GitHub",
                )
        except Exception as sync_err:  # noqa: BLE001
            logger.warning(
                "⚠️ Early sync_auto_heal_issues.py skipped/failed (will retry at pipeline end): %s",
                sync_err,
            )
    except RuntimeError as heal_err:
        logger.warning(
            "⚠️ Step 1.5/5 Auto-heal instruction generation failed/timed out (continuing to ML & recommendations): %s",
            heal_err,
        )

    if validation_error is not None:
        raise validation_error


def main(argv=None):
    parser = argparse.ArgumentParser(description="Cloud Run ML Pipeline Job")
    is_cloud = is_cloud_environment()
    parser.add_argument(
        "--skip-portals",
        dest="skip_portals",
        action="store_true",
        default=is_cloud,
        help="Skip large portal sites (homes, athome)",
    )
    parser.add_argument(
        "--no-skip-portals",
        dest="skip_portals",
        action="store_false",
        help="Do not skip portal sites even on Cloud environment",
    )
    parser.add_argument(
        "--skip-uncrawled",
        action="store_true",
        help="Skip un-crawled/mid-tier broker sites (kenbiya, ietan, haseko, adcast, toho)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Dry run without modifying GCP resources"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force ML execution even if barrier ratio is low",
    )
    parser.add_argument(
        "--skip-url-check",
        action="store_true",
        help="Skip HTTP URL active checks in validate_data.py",
    )
    parser.add_argument(
        "--skip-train",
        action="store_true",
        default=None,
        help="Skip ML model training (deprecated: skipped by default, Issue #809)",
    )
    parser.add_argument(
        "--skip-potentials-sync",
        action="store_true",
        help="Skip nationwide potentials and statistics sync",
    )
    parser.add_argument(
        "--skip-recrawl",
        action="store_true",
        default=os.getenv("ML_PIPELINE_SKIP_RECRAWL", "").lower() in ("true", "1", "yes"),
        help="Skip anomaly recrawl in Step 0.9 (Issue #1495)",
    )
    parser.add_argument(
        "--property-type",
        type=str,
        default=None,
        choices=["all", "tochi", "mansion", "kodate", "apartment", "investmentapartment", "investmentkodate"],
        help="Explicitly specify property type for ML retraining ('all' trains mansion, kodate, apartment, tochi; overrides weekday rotation, Issue #1495, #1504)",
    )
    parser.add_argument(
        "--train",
        action="store_true",
        default=False,
        help="Explicitly enable ML model training (Issue #809)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=int(os.getenv("BULK_EVAL_CONCURRENCY", "1")),
        help="Concurrency for bulk ML evaluation in Step 4 (default: BULK_EVAL_CONCURRENCY or 1, Issue #1683)",
    )
    parser.add_argument(
        "--skip-viewer-index-sync",
        action="store_true",
        default=False,
        help="Skip ViewerPropertyIndex daily delta / weekly full sync step (Issue #2615)",
    )
    parser.add_argument(
        "--skip-validate",
        action="store_true",
        default=False,
        help="Skip Step 1/5 data validation & recrawl step (Issue #2713)",
    )
    parser.add_argument(
        "--skip-teacher-import",
        action="store_true",
        default=False,
        help="Skip Step 1.9/5 Google Sheet teacher feedback -> DB import before training (Issue #2904)",
    )
    args = parser.parse_args(argv)
    init_new_relic()

    skip_train = _resolve_skip_train_flag(args)

    current_dir = os.path.dirname(os.path.abspath(__file__))  # .../scripts/ops
    scripts_dir = os.path.dirname(current_dir)  # .../scripts
    crawler_dir = os.path.dirname(scripts_dir)  # .../crawler

    debug_tools_dir = os.path.join(scripts_dir, "debug_tools")
    maintenance_dir = os.path.join(scripts_dir, "maintenance")
    ops_dir = current_dir

    logger.info(SEPARATOR)
    logger.info(
        f"Starting ML ESTIMATION & RECOMMENDATION PIPELINE (skip_portals={args.skip_portals}, skip_url_check={args.skip_url_check}, skip_train={skip_train})"
    )
    logger.info(SEPARATOR)

    pipeline_failed_steps: list[str] = []
    recommendation_succeeded = False
    db_ready = False
    started_at_utc = datetime.datetime.now(datetime.UTC).isoformat()
    today_jst = datetime.datetime.now(JST).date().isoformat()
    _write_ml_pipeline_status(
        {
            "date_jst": today_jst,
            "status": "running",
            "started_at_utc": started_at_utc,
            "updated_at_utc": started_at_utc,
            "recommendation_succeeded": False,
            "failed_steps": [],
        }
    )

    from package.utils.periodic_progress_reporter import PeriodicProgressReporter

    periodic_reporter = PeriodicProgressReporter(
        job_name="run_ml_pipeline",
        status_provider=lambda: {
            "skip_train": skip_train,
            "failed_steps": len(pipeline_failed_steps),
        },
    ).start()

    try:
        # Step 0: Cloud SQL 確認・ProxySQL 起動・疎通確認・DB 待機

        start_on_demand_resources(dry_run=args.dry_run)
        run_command(
            [sys.executable, os.path.join(debug_tools_dir, "wait_for_db.py")],
            "Step 0/5: Database Readiness Pre-flight Check",
        )
        db_ready = True

        # Step 1: バリア完了検証
        ok, failed = verify_barrier_completion()
        active_jobs = filter_crawl_jobs(
            skip_portals=args.skip_portals,
            skip_uncrawled=args.skip_uncrawled,
        )
        try:
            send_aggregated_crawl_report(total_jobs=len(active_jobs))
        except TypeError:
            # テスト等で引数無しのモックが注入された場合の互換フォールバック
            send_aggregated_crawl_report()
        if not ok and not args.force:
            barrier_err = f"Barrier verification failed (failed tasks: {failed}); ML pipeline aborted before recommendations"
            logger.warning(
                f"⚠️ 一部タスク未完了/失敗のため ML パイプラインを中断します (失敗: {failed})。--force で強制実行可能。"
            )
            pipeline_failed_steps.append(barrier_err)
            _notify_pipeline_failure_to_slack(
                "Step 1/5: Barrier Verification",
                barrier_err,
                recommendation_delivered=False,
            )
            _write_ml_pipeline_status(
                {
                    "date_jst": today_jst,
                    "status": "failed",
                    "started_at_utc": started_at_utc,
                    "updated_at_utc": datetime.datetime.now(datetime.UTC).isoformat(),
                    "recommendation_succeeded": False,
                    "failed_steps": list(pipeline_failed_steps),
                }
            )
            _sync_failed_steps_to_auto_heal(debug_tools_dir, pipeline_failed_steps)
            return 1
        if not ok:
            logger.warning(
                f"⚠️ 一部タスク未完了/失敗 (失敗: {failed})。--force 指定のため完了分のデータで続行します。"
            )

        # Step 2: 自動異常再取得 & データ検証 & Auto-Heal指示書生成 (耐障害構造)
        if not args.skip_validate:
            _run_self_healing_recrawl_and_validation(
                maintenance_dir=maintenance_dir,
                debug_tools_dir=debug_tools_dir,
                skip_url_check=args.skip_url_check,
                skip_recrawl=args.skip_recrawl,
            )
        else:
            logger.info("⏩ [SKIP] Step 1/5: Data validation & recrawl skipped (--skip-validate).")

        # Step 2.5: 全統計データ・マスタの日次自動同期（全国自治体・駅・地価・ハザード・将来推計・マクロ指標・GSI/実成約等）
        if not args.skip_potentials_sync:
            _run_resilient_step(
                _build_potentials_sync_cmd(scripts_dir),
                "Step 1.8/5: Nationwide Statistics & Potentials Daily Synchronization",
                pipeline_failed_steps,
                recommendation_delivered=True,
            )
        else:
            logger.info(
                "⏩ [SKIP] Step 1.8/5: Nationwide Potentials sync skipped (--skip-potentials-sync)."
            )

        # Step 2.9: Google スプレッドシート教師フィードバックの DB 同期 (Issue #2904)
        _maybe_run_teacher_feedback_import(args, ops_dir, pipeline_failed_steps)

        # Step 3: 最新データによるMLモデル再学習 (失敗時も既存モデルで推論・割安通知を継続, Issue #1849)
        if not skip_train:
            train_cmd = [
                sys.executable,
                os.path.join(crawler_dir, "package", "ml", "train.py"),
            ]
            rot_type = args.property_type or get_rotation_property_type_for_date()
            if rot_type:
                if rot_type.lower() == "all":
                    # 全物件種別を明示的に直列学習 (Issue #1504)
                    for pt in ["mansion", "kodate", "apartment", "tochi"]:
                        train_cmd.extend(["--property-type", pt])
                    mode_desc = "Explicit specification"
                    logger.info("ML Model Re-Training: Applying Explicit specification for ALL property types: ['mansion', 'kodate', 'apartment', 'tochi']")
                else:
                    train_cmd.extend(["--property-type", rot_type])
                    mode_desc = "Explicit specification" if args.property_type else "Weekday rotation"
                    logger.info(
                        f"ML Model Re-Training: Applying {mode_desc} for property type: '{rot_type}'"
                    )
            _run_resilient_step(
                train_cmd,
                f"Step 2/5: ML Model Re-Training (LightGBM, XGBoost, CatBoost, RandomForest){f' [{rot_type}]' if rot_type else ''}",
                pipeline_failed_steps,
                recommendation_delivered=True,
            )
        else:
            logger.info(
                "⏩ [SKIP] Step 2/5: ML Model Re-Training skipped (--skip-train enabled). Running estimation only."
            )

        # Step 4: 一括価格予測・投資シミュレーション評価のDB更新 (バルクML推論)
        # 2GiB RAM コンテナ環境での OOM 防止のため、評価並行数はデフォルト 2、CLI/環境変数で動的指定可能 (Issue #1484, #1507, #1853)
        eval_concurrency = args.concurrency
        eval_cmd = [
            sys.executable,
            os.path.join(ops_dir, "run_bulk_ml_evaluation.py"),
            "--concurrency",
            str(eval_concurrency),
        ]
        if args.skip_portals:
            eval_cmd.append("--skip-portals")
        else:
            eval_cmd.append("--no-skip-portals")
        if args.skip_uncrawled:
            eval_cmd.append("--skip-uncrawled")
        _run_resilient_step(
            eval_cmd,
            f"Step 3/5: Batch Estimation & Investment Evaluation{' [Skip Portals]' if args.skip_portals else ''}{' [Skip Uncrawled]' if args.skip_uncrawled else ''}",
            pipeline_failed_steps,
            recommendation_delivered=True,
        )

        # Step 5: お宝物件のスクリーニング & Slack通知
        recommendation_succeeded = _run_resilient_step(
            [sys.executable, os.path.join(ops_dir, "send_recommendations.py")],
            "Step 4/5: Slack Notification (Hot Property Recommendation)",
            pipeline_failed_steps,
            recommendation_delivered=False,
        )

        # Step 4.5/5: viewer_active_property (7日ホットテーブル・単一正本) 同期 (Issue #2685, #2708, #2775)
        if not args.skip_viewer_index_sync:
            vap_cmd = [
                sys.executable,
                os.path.join(scripts_dir, "maintenance", "sync_viewer_active_properties.py"),
                "--batch-size",
                "100",
            ]
            _run_resilient_step(
                vap_cmd,
                "Step 4.5/5: ViewerActiveProperty 7d Sync",
                pipeline_failed_steps,
                recommendation_delivered=recommendation_succeeded,
            )
        else:
            logger.info(
                "⏩ [SKIP] Step 4.5/5: ViewerActiveProperty sync skipped (--skip-viewer-index-sync)."
            )

        # Step 4.6/5: Stage 2 画像取得・解析用 GCS 候補キューの日次生成 (Issue #2846, #2856)
        _run_resilient_step(
            _build_stage2_queue_cmd(ops_dir),
            "Step 4.6/5: Build Stage 2 Candidate Queue (GCS JSON)",
            pipeline_failed_steps,
            recommendation_delivered=recommendation_succeeded,
        )

        # 割安物件通知直後の材料探索・指示書更新・重複抑止付きIssue同期 (Issue #1498, #1849)
        try:
            logger.info("🔍 Post-Recommendation Instant Auto-Heal Inspection & Issue Sync")
            post_heal_cmd = [sys.executable, os.path.join(debug_tools_dir, "auto_heal_parsers.py")]
            if pipeline_failed_steps:
                post_heal_cmd.extend(
                    ["--failed-steps", json.dumps(pipeline_failed_steps, ensure_ascii=False)]
                )
            run_command(
                post_heal_cmd,
                "Post-Recommendation Anomaly Inspection & Instruction Generation",
            )
            run_command(
                [sys.executable, os.path.join(ops_dir, "sync_auto_heal_issues.py"), "--pull-from-gcs"],
                "Post-Recommendation Auto-Heal Issue Deduplicated Sync",
            )
        except Exception as heal_sync_err:
            logger.warning(
                f"⚠️ [Post-Recommendation Warning] Auto-heal inspection/sync encountered an error: {heal_sync_err}"
            )

        # Step 6: 日次予測精度診断 & AIインサイト分析
        _run_resilient_step(
            [
                sys.executable,
                os.path.join(ops_dir, "run_daily_prediction_diagnostics.py"),
                "--notify",
            ],
            "Step 5/5: Daily ML Prediction Diagnostics & AI Insights",
            pipeline_failed_steps,
            recommendation_delivered=recommendation_succeeded,
        )

        # Step 6.5: 意味的ズレベクトル再評価 & 教師スプレッドシート自動同期 (Issue #2940)
        _maybe_run_teacher_residual_vector_sync(
            args,
            ops_dir,
            pipeline_failed_steps,
            recommendation_delivered=recommendation_succeeded,
        )

        final_status = "failed" if pipeline_failed_steps else "succeeded"
        _write_ml_pipeline_status(
            {
                "date_jst": today_jst,
                "status": final_status,
                "started_at_utc": started_at_utc,
                "updated_at_utc": datetime.datetime.now(datetime.UTC).isoformat(),
                "recommendation_succeeded": recommendation_succeeded,
                "failed_steps": list(pipeline_failed_steps),
            }
        )
        if pipeline_failed_steps:
            logger.error(SEPARATOR)
            logger.error(
                "ML PIPELINE FINISHED WITH %d FAILED STEP(S): %s",
                len(pipeline_failed_steps),
                pipeline_failed_steps,
            )
            logger.error(SEPARATOR)
            return 1

        logger.info(SEPARATOR)
        logger.info("ML PIPELINE COMPLETED SUCCESSFULLY! All steps finished.")
        logger.info(SEPARATOR)
        return 0

    except Exception as fatal_err:
        err_str = str(fatal_err)
        if err_str not in pipeline_failed_steps:
            pipeline_failed_steps.append(err_str)
        _notify_pipeline_failure_to_slack(
            "ML Pipeline Fatal Error",
            err_str,
            recommendation_delivered=recommendation_succeeded,
        )
        _write_ml_pipeline_status(
            {
                "date_jst": today_jst,
                "status": "failed",
                "started_at_utc": started_at_utc,
                "updated_at_utc": datetime.datetime.now(datetime.UTC).isoformat(),
                "recommendation_succeeded": recommendation_succeeded,
                "failed_steps": list(pipeline_failed_steps),
            }
        )
        if db_ready:
            _sync_failed_steps_to_auto_heal(debug_tools_dir, pipeline_failed_steps)
        raise

    finally:
        periodic_reporter.stop()
        # Step 7: 終了フック (他ジョブやローカル本番実行稼働時は停止をスキップし Safety-Net に委譲)

        try:
            if _can_stop_shared_proxysql():
                logger.info(
                    "Executing teardown hook: stopping ProxySQL MIG (size: 1 -> 0)..."
                )
                scale_proxysql_mig(target_size=0, dry_run=args.dry_run)
            else:
                logger.info(
                    "Skipping teardown hook for ProxySQL MIG: safe guard active or delegated to Safety-Net"
                )
        except Exception:
            logger.exception("Failed to scale in ProxySQL MIG in finally block")
        shutdown_new_relic()


if __name__ == "__main__":
    sys.exit(main())
