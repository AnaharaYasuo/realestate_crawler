# ruff: noqa: E402, F401, UP009, F811
"""Daily crawler orchestrator.

Operational note (Antigravity Remote VM):
- Turbo mode (outbound internet access) is enabled in this environment; do NOT
  stop execution assuming Turbo mode is disabled on transient boot DNS errors.
- Use ``--ensure-local-prod-infra --infra-backend=python`` with
  ``GCP_SA_KEY_JSON`` / ``GOOGLE_APPLICATION_CREDENTIALS`` instead of manual
  ``gcloud auth activate-service-account``.
"""
import os
import sys
import time
import subprocess
import logging
import datetime
import argparse
import json
import signal
import atexit
import asyncio
import contextlib
import socket
import threading
import tempfile

_cur = os.path.abspath(__file__)
while True:
    _parent = os.path.dirname(_cur)
    if _parent == _cur:
        break
    if os.path.exists(os.path.join(_parent, "setup_env.py")):
        if _parent not in sys.path:
            sys.path.insert(0, _parent)
        import setup_env
        break
    _cur = _parent

from package.utils.newrelic_helper import init_new_relic, record_crawler_metrics, record_container_sample, start_container_sample_thread, shutdown_new_relic
init_new_relic()
record_container_sample()
start_container_sample_thread(interval_sec=60)

from django.apps import apps
from django.db import connection
from django.db.models import Q
from django.utils import timezone
from package.utils.slack import send_crawling_summary_alert, send_dev_report, send_slack_message
from package.utils.task_distribution import (
    BIG_4_COMPANIES,
    BIG_3_COMPANIES,
    get_task_config,
    distribute_jobs,
    get_execution_date,
    get_execution_id,
)
from package.utils.crawler_scheduler import select_next_job, sort_jobs_by_priority
from package.models.crawler_task_execution import CrawlerTaskExecution
from package.utils.failure_reporter import FailureReporter, generate_auto_heal_trigger_message
from package.utils.db_timeouts import bound_mysql_timeouts
from package.utils.crawler_watchdog import (
    adjust_watchdog_for_clock_jump,
    check_job_hung,
    kill_hung_job_process,
    cleanup_crawler_progress,
    HANG_THRESHOLD_SEC,
    touch_crawler_progress,
    update_watchdog_progress,
)
from package.utils.crawler_diagnostics import (
    save_hang_diagnostic_snapshot,
    format_hang_diagnostic_summary,
)
from package.api.adaptive_concurrency import AdaptiveConcurrencyController

from package.utils.crawl_jobs import (  # noqa: E402  — SSOT for production + tests
    CRAWL_JOBS,
    LOCAL_PHASE3_WAF_SITES,
    PORTAL_COMPANIES,
    UNCRAWLED_COMPANIES,
    filter_crawl_jobs,
    is_cloud_environment,
)
from package.utils.resource_limiter import (
    apply_memory_safe_worker_env,
    get_resource_aware_concurrency,
)
from package.utils.job_metrics import read_job_metrics
from package.utils.stop_time import (
    DEFAULT_DAILY_STOP_TIME,
    compute_stop_deadline,
    is_stop_time_reached,
    parse_stop_time,
)
from package.utils.gcp_iap_tunnel import ensure_gcp_credentials_env

DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_RUN_MANAGES_ROUTER_PPPOE = False


def create_local_prod_infra_context(
    infra_backend: str = "python",
    stop_if_idle_on_exit: bool = True,
):
    """Create LocalProdInfraContext backed by pure-Python GCE REST API & IAP WebSocket tunnel."""
    from scripts.ops.run_ttl_expired_recrawl import LocalProdInfraContext

    return LocalProdInfraContext(
        infra_backend=infra_backend,
        stop_if_idle_on_exit=stop_if_idle_on_exit,
    )


def should_manage_router_pppoe(target_jobs: list[tuple[str, str]]) -> bool:
    """Return True only when target_jobs includes kenbiya (which uses router PPPoE proxies)."""
    return any(company.lower() == "kenbiya" for company, _ in target_jobs)


def disconnect_router_pppoe_if_managed() -> bool:
    """Disconnect router PPPoE sessions only if this run managed them for kenbiya."""
    if not _RUN_MANAGES_ROUTER_PPPOE:
        logger.info("Skipping router PPPoE disconnect (non-kenbiya run).")
        return False
    from package.utils.router_controller import ensure_router_pppoe_disconnected

    ensure_router_pppoe_disconnected()
    return True


def parse_args():
    """Parse CLI arguments for run_all_crawlers."""
    default_parallel = 7
    default_playwright_parallel = 3
    default_parallel, default_playwright_parallel, _ = get_resource_aware_concurrency(
        default_parallel=default_parallel,
        default_playwright_parallel=default_playwright_parallel,
    )
    parser = argparse.ArgumentParser(description="Run all crawler jobs in parallel or sequentially.")
    parser.add_argument("--dry-run", action="store_true", help="Print jobs without execution.")
    parser.add_argument("--parallel", "--standard-parallel", type=int, default=default_parallel, help="Number of parallel standard crawler processes (aiohttp/http).")
    parser.add_argument("--playwright-parallel", type=int, default=default_playwright_parallel, help="Number of parallel Playwright crawler processes (high memory usage).")
    is_cloud = is_cloud_environment()
    parser.add_argument("--skip-portals", dest="skip_portals", action="store_true", default=is_cloud, help="Skip large portal sites (athome, homes) for fast execution.")
    parser.add_argument("--no-skip-portals", dest="skip_portals", action="store_false", help="Do not skip portal sites even on Cloud environment.")
    parser.add_argument("--skip-uncrawled", action="store_true", help="Skip un-crawled/mid-tier broker sites (kenbiya, ietan, haseko, adcast, toho) for cloud schedule runs.")
    parser.add_argument("--company", type=str, default=None, help="Target company name(s), comma-separated (e.g. sumifu,mitsui).")
    parser.add_argument("--property-type", "--type", dest="property_type", type=str, default=None, help="Target property type(s), comma-separated (e.g. mansion,kodate).")
    parser.add_argument("--sites", type=str, default=None, help="Target site tokens, comma-separated (e.g. sumifu:mansion,tokyu).")
    parser.add_argument(
        "--phase3-local-waf",
        action="store_true",
        default=False,
        help="Run the permanent local Phase 3 WAF/Playwright sites (homes, smtrc, keikyu, reguide) with portals enabled.",
    )
    parser.add_argument(
        "--stop-time",
        type=str,
        default=os.getenv("CRAWLER_STOP_TIME", DEFAULT_DAILY_STOP_TIME),
        help="Daily cutoff time in HH:MM (JST). Use 'none' to disable. Default: 11:30.",
    )
    parser.add_argument(
        "--ensure-local-prod-infra",
        action="store_true",
        default=False,
        help="Ensure GCE proxysql-instance-prod is RUNNING, establish pure-Python IAP tunnel, verify SELECT 1, and clean up on exit.",
    )
    parser.add_argument(
        "--infra-backend",
        choices=("python",),
        default="python",
        help="Backend for --ensure-local-prod-infra (pure-Python Compute Engine REST API & IAP WebSocket v4).",
    )
    parser.add_argument(
        "--no-stop-proxysql-on-exit",
        action="store_true",
        default=False,
        help="Skip idle ProxySQL safe stop check on exit when --ensure-local-prod-infra is enabled.",
    )
    return parser.parse_args()

# ポータルサイトおよび Playwright を使用する高メモリ負荷サイトのリスト
PLAYWRIGHT_COMPANIES = ["athome"]


# ロギング設定
_current_dir = os.path.dirname(os.path.abspath(__file__)) # .../scripts/ops
_scripts_dir = os.path.dirname(_current_dir)              # .../scripts
_crawler_dir = os.path.dirname(_scripts_dir)              # .../crawler
_project_root = os.path.dirname(os.path.dirname(_crawler_dir)) # root
if _crawler_dir not in sys.path:
    sys.path.insert(0, _crawler_dir)
main_py_path = os.path.join(_crawler_dir, "main.py")

from package.utils.logging_config import configure_logging
configure_logging()

log_dir = os.path.join(_crawler_dir, "logs")
os.makedirs(log_dir, exist_ok=True)


logger = logging.getLogger(__name__)




cooldown_sec = int(os.getenv("CRAWL_COOLDOWN_SEC", "180"))
timeout_sec = int(os.getenv("CRAWL_TIMEOUT_SEC", "14400"))

DB_HEALTH_CHECK_INTERVAL_SEC = max(1.0, float(os.getenv("DB_HEALTH_CHECK_INTERVAL_SEC", "15")))
DB_HEALTH_MAX_CONSECUTIVE_FAILURES = max(1, int(os.getenv("DB_HEALTH_MAX_CONSECUTIVE_FAILURES", "3")))
DB_HEALTH_SOCKET_TIMEOUT_SEC = 3.0
DB_LIVENESS_ABORT_SAVE_TIMEOUT_SEC = 10.0

active_processes = {}


_dns_executor = None


def _get_dns_executor():
    global _dns_executor
    if _dns_executor is None:
        import concurrent.futures

        _dns_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="dns_resolver")
    return _dns_executor


def _resolve_host_ips_with_timeout(host: str, timeout_sec: float = 3.0) -> list[str]:
    """有限タイムアウトでホスト名の IP アドレス一覧を取得する。未解決時は空リストを返す (Issue #892)"""
    try:
        # すでに IP アドレス表記の場合はそのまま返却
        socket.inet_aton(host)
        return [host]
    except OSError:
        pass

    executor = _get_dns_executor()
    future = executor.submit(lambda h: [addr[4][0] for addr in socket.getaddrinfo(h, None, socket.AF_INET)], host)
    try:
        ips = future.result(timeout=timeout_sec)
        # 重複を除去して保持
        seen = set()
        return [ip for ip in ips if not (ip in seen or seen.add(ip))]
    except Exception:
        return []


class DbLivenessMonitor:
    """ProxySQL / DB への TCP 疎通を定期監視し、連続失敗回数で応答喪失を判定する"""

    def __init__(
        self,
        host,
        port,
        interval_sec=DB_HEALTH_CHECK_INTERVAL_SEC,
        max_failures=DB_HEALTH_MAX_CONSECUTIVE_FAILURES,
        timeout_sec=DB_HEALTH_SOCKET_TIMEOUT_SEC,
        connector=socket.create_connection,
        clock=time.monotonic,
        infra_context=None,
    ):
        self.host = host
        self.target_ips = _resolve_host_ips_with_timeout(host, timeout_sec=2.0)
        self.port = int(port)
        self.interval_sec = interval_sec
        self.max_failures = max(1, int(max_failures))
        self.timeout_sec = timeout_sec
        self._connector = connector
        self._clock = clock
        self._infra_context = infra_context
        self._last_checked_at = None
        self.consecutive_failures = 0
        self.last_error = ""

    def is_lost(self) -> bool:
        now = self._clock()
        if self._last_checked_at is None or now - self._last_checked_at >= self.interval_sec:
            self._last_checked_at = now
            self._probe()
            if self.consecutive_failures >= self.max_failures:
                self._try_local_proxysql_recovery()
        return self.consecutive_failures >= self.max_failures

    def _try_local_proxysql_recovery(self) -> None:
        """Attempt ProxySQL VM/IAP tunnel auto-recovery for local 127.0.0.1:6033 before Fast-Fail."""
        if self.host not in ("127.0.0.1", "localhost") or self.port != 6033:
            return
        if self._infra_context is not None:
            try:
                logger.warning(
                    "DB/ProxySQL (%s:%s) 疎通喪失のため LocalProdInfraContext (ensure_tunnel_alive) で復旧を試行します...",
                    self.host,
                    self.port,
                )
                self._infra_context.ensure_tunnel_alive()
                self._probe()
                if self.consecutive_failures == 0:
                    return
            except Exception as ctx_err:
                logger.warning("LocalProdInfraContext によるトンネル復旧に失敗しました: %s", ctx_err)
        try:
            from package.api.kenbiya import _ensure_proxysql_tunnel_ready

            logger.warning(
                "DB/ProxySQL (%s:%s) 疎通喪失のため自動復旧 (_ensure_proxysql_tunnel_ready) を試行します...",
                self.host,
                self.port,
            )
            _ensure_proxysql_tunnel_ready()
            self._probe()
        except Exception as rec_err:
            logger.warning("DB/ProxySQL 自動復旧に失敗しました: %s", rec_err)

    def _probe(self) -> None:
        # IP が未解決の場合はまず再解決を試みる
        if not self.target_ips:
            self.target_ips = _resolve_host_ips_with_timeout(self.host, timeout_sec=2.0)

        # 解決済み IP 候補を順に試行
        for ip in list(self.target_ips):
            try:
                with self._connector((ip, self.port), timeout=self.timeout_sec):
                    pass
                # 成功した IP を先頭に優先保持
                if self.target_ips[0] != ip:
                    self.target_ips.remove(ip)
                    self.target_ips.insert(0, ip)
                self.consecutive_failures = 0
                return
            except OSError as e:
                self.last_error = str(e)

        # 全解決済み候補が失敗した場合は、ホスト名再解決を試行して新規 IP があれば再試行
        new_ips = _resolve_host_ips_with_timeout(self.host, timeout_sec=1.5)
        for ip in new_ips:
            if ip not in self.target_ips:
                try:
                    with self._connector((ip, self.port), timeout=self.timeout_sec):
                        pass
                    self.target_ips = [ip] + [x for x in new_ips if x != ip]
                    self.consecutive_failures = 0
                    return
                except OSError as e:
                    self.last_error = str(e)

        self.consecutive_failures += 1
        err_msg = self.last_error or "No resolved IP available or connection failed"
        logger.warning(
            f"DB/ProxySQL 疎通失敗 {self.host} (IPs: {self.target_ips}):{self.port} "
            f"({self.consecutive_failures}/{self.max_failures}): {err_msg}"
        )


def resolve_db_endpoint():
    """Django 設定 (未設定時は環境変数) から DB 接続先 (ProxySQL 経由時は 10.0.0.10:6033) を取得する"""
    settings_dict = getattr(connection, "settings_dict", None) or {}
    host = settings_dict.get("HOST") or os.getenv("DB_HOST", "127.0.0.1")
    port = int(settings_dict.get("PORT") or os.getenv("DB_PORT", "3306"))
    # MySQL クライアントは localhost / ソケットパス指定時に TCP を使わないため、TCP 監視では DB 正常時も誤検知する
    if host == "localhost" or host.startswith("/"):
        logger.warning(f"DB 接続先 {host} は UNIX ソケット接続のため TCP 疎通監視を無効化します")
        return None
    return host, port


def bound_db_connect_timeout():
    """ループ内の DB 処理が DB 不通時に OS 既定の TCP 待ちで長時間ブロックしないよう接続・読み書きタイムアウトを設ける"""
    bound_mysql_timeouts(getattr(connection, "settings_dict", None))

def cleanup_active_process():
    """現在アクティブなすべての子プロセスグループを安全かつ完全にキルする"""
    global active_processes
    for idx, (proc, company, ptype, *_) in list(active_processes.items()):
        if proc.poll() is None:
            try:
                if hasattr(os, "getpgid") and hasattr(os, "killpg"):
                    pgid = os.getpgid(proc.pid)
                    logging.info(f"親プロセスの終了を検知したため、子プロセスグループ {pgid} ({company} - {ptype}) を強制終了します...")
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    logging.info(f"親プロセスの終了を検知したため、子プロセス PID {proc.pid} ({company} - {ptype}) を強制終了します...")
                    proc.kill()
                proc.communicate()  # プロセスゾンビ化を防ぐための回収
            except Exception as e:
                logging.exception(f"子プロセスのクリーンアップ中にエラー: {e}")
    active_processes.clear()


def record_task_start(task_index, task_count, jobs_assigned):
    """自タスクの CrawlerTaskExecution を RUNNING で登録する (同日の別実行と区別するため実行 ID を記録)"""
    try:
        record, _ = CrawlerTaskExecution.objects.update_or_create(
            execution_date=get_execution_date(),
            task_index=task_index or 0,
            execution_id=get_execution_id(),
            defaults={
                "task_count": task_count,
                "status": "RUNNING",
                "jobs_assigned": jobs_assigned,
            },
        )
    except Exception as dbe:
        logger.warning(f"Failed to record CrawlerTaskExecution start: {dbe}")
        return None
    return record


def is_last_completing_task(
    task_index: int | None,
    task_count: int,
    task_start_dt: datetime.datetime | None = None
) -> bool:
    """タスクアレイ実行において、自タスク以外の全タスクが終端状態 (COMPLETED/FAILED) かを判定し、原子的集約権を獲得する (Issue #823)"""
    if task_count <= 1 or task_index is None:
        return True

    execution_id = get_execution_id()
    execution_date = get_execution_date()
    if not execution_id:
        # 実行 ID が不明な場合は重複集約を防ぐため Coordinator (task 0) のみ True
        return task_index == 0

    from django.db import close_old_connections, transaction

    now = timezone.now() if timezone is not None else datetime.datetime.now(datetime.timezone.utc)
    start_dt = task_start_dt or now
    elapsed_since_start = (now - start_dt).total_seconds()
    stale_threshold_sec = timeout_sec

    max_retries = 3
    for attempt in range(max_retries):
        try:
            close_old_connections()
            records = list(CrawlerTaskExecution.objects.filter(
                execution_date=execution_date,
                execution_id=execution_id
            ))
            record_map = {r.task_index: r for r in records}

            pending = []
            for idx in range(task_count):
                if idx == task_index:
                    continue
                r = record_map.get(idx)
                if r is None:
                    # 自タスク開始から timeout_sec 未満の間は、未起動・未登録タスクを pending として待機
                    if elapsed_since_start < stale_threshold_sec:
                        pending.append(idx)
                    continue
                if r.status in ("COMPLETED", "FAILED", "AGGREGATING"):
                    continue
                # RUNNING の場合、updated_at が CRAWL_TIMEOUT_SEC 以上経過していれば stale とみなす
                if r.updated_at and (now - r.updated_at).total_seconds() > stale_threshold_sec:
                    logger.warning(f"Task {idx} is still RUNNING but stale (no update for >{stale_threshold_sec}s). Treating as finished.")
                    continue
                pending.append(idx)

            if len(pending) > 0:
                return False

            # 全他タスクが終了済みの場合、重複集約を防ぐため行ロック (select_for_update) を伴う atomic クレームを実行
            with transaction.atomic():
                qs_locked = CrawlerTaskExecution.objects.select_for_update().filter(
                    execution_date=execution_date,
                    execution_id=execution_id
                )
                locked_records = list(qs_locked)

                # 最新のロック下で他タスクが集約権を獲得済みか再検査
                if any(lr.task_index != task_index and lr.status == "AGGREGATING" for lr in locked_records):
                    logger.info("Another task already claimed aggregation. Skipping.")
                    return False

                claimed = CrawlerTaskExecution.objects.filter(
                    execution_date=execution_date,
                    execution_id=execution_id,
                    task_index=task_index
                ).update(status="AGGREGATING")
                return claimed > 0

        except Exception as e:
            logger.warning(f"Failed to check/claim aggregation status (attempt {attempt + 1}/{max_retries}): {e}")
            if attempt < max_retries - 1:
                time.sleep(2)

    logger.warning("All attempts to check other tasks status failed. Defaulting to False to avoid duplicate aggregation.")
    return False


def _mark_task_failed(task_exec_record):
    try:
        task_exec_record.status = "FAILED"
        task_exec_record.save()
    except Exception as dbe:
        logger.warning(f"Failed to mark CrawlerTaskExecution FAILED after DB liveness loss: {dbe}")


def abort_on_db_liveness_loss(monitor, task_exec_record=None):
    """DB 応答喪失時にクローラー子プロセス群を即時停止し、Slack 通知後に exit 1 で終了する (Fast-Fail)"""
    aborted_jobs = [f"{company} - {ptype}" for _, company, ptype, *_ in active_processes.values()]
    endpoint = f"{monitor.host}:{monitor.port}"
    logger.error(
        f"DB/ProxySQL ({endpoint}) の応答喪失を検知 (連続 {monitor.consecutive_failures} 回失敗)。"
        f"実行中クローラー {len(aborted_jobs)} 件を即時停止します。"
    )
    cleanup_active_process()

    msg = (
        f"🚨 【緊急停止: DB/ProxySQL 応答喪失】 クローリングを Fast-Fail 停止しました。\n"
        f"・接続先: {endpoint}\n"
        f"・判定: 連続 {monitor.consecutive_failures} 回の疎通失敗 (最終エラー: {monitor.last_error})\n"
        f"・停止ジョブ: {', '.join(aborted_jobs) if aborted_jobs else 'なし'}"
    )
    try:
        asyncio.run(send_crawling_summary_alert(msg))
    except Exception:
        logger.exception("Failed to post DB liveness loss alert")

    if task_exec_record is not None:
        # DB 不通時は save() が TCP 接続待ちでブロックし得るため、有限時間で見切って終了する
        saver = threading.Thread(target=_mark_task_failed, args=(task_exec_record,), daemon=True)
        saver.start()
        saver.join(DB_LIVENESS_ABORT_SAVE_TIMEOUT_SEC)
        if saver.is_alive():
            logger.warning(
                f"CrawlerTaskExecution の FAILED 更新が {DB_LIVENESS_ABORT_SAVE_TIMEOUT_SEC}s 以内に完了しないため待機を打ち切ります。"
            )

    raise SystemExit(1)


def signal_handler(signum, frame):
    logging.info(f"シグナル {signum} を受信しました。アクティブなクローラーを強制終了します。")
    cleanup_active_process()
    sys.exit(128 + signum)

# シグナルハンドラおよび atexit の登録
signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)
atexit.register(cleanup_active_process)

def clean_zombies():
    """自分自身以外の残留クローラープロセスを一掃する"""
    my_pid = os.getpid()
    cleaned = 0
    proc_dir = '/proc'
    if not os.path.exists(proc_dir):
        return
    for name in os.listdir(proc_dir):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == my_pid:
            continue
        try:
            with open(os.path.join(proc_dir, name, 'cmdline')) as f:
                cmdline = f.read().replace('\x00', ' ')
            if 'main.py' in cmdline and '--company=' in cmdline:
                logging.info(f"残留プロセスを検知: PID {pid} ({cmdline.strip()})")
                os.kill(pid, signal.SIGKILL)
                cleaned += 1
        except Exception:
            pass
    if cleaned > 0:
        logging.info(f"過去のゾンビプロセス {cleaned} 件を一掃しました。")

def format_duration(seconds: int) -> str:
    """Format duration seconds to readable string."""
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}時間{m}分{s}秒"
    elif m > 0:
        return f"{m}分{s}秒"
    else:
        return f"{s}秒"


def get_count_for_job(company: str, ptype: str, start_dt: datetime.datetime | None) -> tuple[int, int, int]:
    """
    指定会社・種別における指定日時以降の処理件数内訳を取得する。
    Returns:
        (detail_count, skipped_count, total_count)
    """
    if apps is None or start_dt is None:
        return 0, 0, 0
    try:
        target = ptype.lower().replace("_", "")
        valid_targets = {target, target.replace("invest", "investment")}
        if "investkodate" in target or "investmentkodate" in target:
            valid_targets.update({"investapartment", "investmentapartment"})

        total_detail_cnt = 0
        total_skip_cnt = 0
        matched_any = False

        for model in apps.get_models():
            m_name = model.__name__.lower()
            if m_name.startswith(company.lower()):
                rest = m_name[len(company):]
                if rest in valid_targets:
                    has_update = hasattr(model, "updateDateTime")
                    has_input = hasattr(model, "inputDateTime")

                    if not has_input and not has_update:
                        continue

                    matched_any = True
                    if has_input and has_update:
                        q_detail = Q(inputDateTime__gte=start_dt)
                        q_skip = Q(updateDateTime__gte=start_dt) & (Q(inputDateTime__lt=start_dt) | Q(inputDateTime__isnull=True))
                        detail_cnt = model.objects.filter(q_detail).count()
                        skip_cnt = model.objects.filter(q_skip).count()
                        total_detail_cnt += detail_cnt
                        total_skip_cnt += skip_cnt
                    elif has_input:
                        cnt = model.objects.filter(inputDateTime__gte=start_dt).count()
                        total_detail_cnt += cnt
                    else:
                        cnt = model.objects.filter(updateDateTime__gte=start_dt).count()
                        total_detail_cnt += cnt

        if matched_any:
            return total_detail_cnt, total_skip_cnt, total_detail_cnt + total_skip_cnt
    except Exception:
        logger.exception("Failed to get db count for %s - %s", company, ptype)
        return None, None, None
    return 0, 0, 0


def resolve_job_counts(
    company: str,
    ptype: str,
    start_dt: datetime.datetime | None,
    today_str: str | None = None,
) -> tuple[int, int, int, bool, bool]:
    """
    ジョブの処理件数を回収する (Issue #952, #959)。
    1. 子プロセスが出力したメトリクス JSON からの直接回収を優先試行 (DB クエリゼロ)。
    2. JSON が見つからない場合のみ DB COUNT(*) へフォールバック。
    Returns:
        (detail_cnt, skipped_cnt, total_cnt, is_empty_result, is_from_metrics_file)
    """
    file_counts = read_job_metrics(company, ptype, run_date=today_str)
    if file_counts is not None:
        detail, skip, tot, is_empty = file_counts
        logger.info(
            "Direct metrics collected for %s - %s: detail=%d, skipped=%d, total=%d, is_empty_result=%s (DB query bypassed)",
            company, ptype, detail, skip, tot, is_empty,
        )
        return detail, skip, tot, is_empty, True

    db_counts = get_count_for_job(company, ptype, start_dt)
    if db_counts[0] is None:
        return 0, 0, 0, False, False
    return db_counts[0], db_counts[1], db_counts[2], False, False


def format_job_success_message(
    company: str,
    ptype: str,
    idx: int,
    total_jobs: int,
    detail_cnt: int,
    skipped_cnt: int,
    total_cnt: int,
    duration_job_str: str
) -> str:
    """ジョブ正常終了時のSlack通知文面をフォーマット"""
    return (
        f"✅ 【成功】 {company} - {ptype} (Job {idx}/{total_jobs}) | "
        f"詳細処理: {detail_cnt} 件 / 未変更スキップ: {skipped_cnt} 件 (計: {total_cnt} 件) | "
        f"処理時間: {duration_job_str}"
    )


def format_summary_item_message(
    company: str,
    ptype: str,
    detail_cnt: int,
    skipped_cnt: int,
    total_cnt: int,
    timing_str: str = ""
) -> str:
    """24時間サマリーレポート内の各行をフォーマット"""
    return f"• {company} - {ptype}: 詳細処理 {detail_cnt} 件 / 未変更スキップ {skipped_cnt} 件 (計: {total_cnt} 件){timing_str}"


def main():
    """Run or list crawler jobs and report execution results.

    Executed runs post Slack and database status and write a dated JSON report.
    """
    args = parse_args()
    _, _, resource_reason = get_resource_aware_concurrency()
    logger.info(f"🧠 [Resource Awareness] Concurrency config: parallel={args.parallel}, playwright_parallel={args.playwright_parallel} ({resource_reason})")
    if not args.dry_run and args.parallel <= 0:
        logger.error(f"❌ [Resource Limit Fast-Fail] Cannot start crawling because parallel concurrency is {args.parallel} ({resource_reason}). Aborting.")
        sys.exit(1)
    if args.dry_run:
        target_jobs = [
            j for j in CRAWL_JOBS
            if not (args.skip_portals and j[0].lower() in PORTAL_COMPANIES)
            and not (args.skip_uncrawled and j[0].lower() in UNCRAWLED_COMPANIES)
        ]
        logging.info(f"--- Dry Run Mode: List of Crawling Jobs ({len(target_jobs)} jobs) ---")
        for i, (company, ptype) in enumerate(target_jobs, 1):
            logging.info(f"{i:02d}. Company: {company}, Type: {ptype}")
        logging.info("Dry run finished.")
        return

    ensure_gcp_credentials_env()
    with contextlib.ExitStack() as infra_stack:
        infra_context = None
        if getattr(args, "ensure_local_prod_infra", False):
            infra_context = infra_stack.enter_context(
                create_local_prod_infra_context(
                    infra_backend=getattr(args, "infra_backend", "python"),
                    stop_if_idle_on_exit=not getattr(args, "no_stop_proxysql_on_exit", False),
                )
            )
            prev_parent_tunnel_env = os.environ.get("CRAWLER_PARENT_MANAGES_PROXYSQL_TUNNEL")
            os.environ["CRAWLER_PARENT_MANAGES_PROXYSQL_TUNNEL"] = "1"
            infra_stack.callback(
                lambda old=prev_parent_tunnel_env: (
                    os.environ.__setitem__("CRAWLER_PARENT_MANAGES_PROXYSQL_TUNNEL", old)
                    if old is not None
                    else os.environ.pop("CRAWLER_PARENT_MANAGES_PROXYSQL_TUNNEL", None)
                )
            )
        from package.utils.periodic_progress_reporter import PeriodicProgressReporter

        infra_stack.enter_context(
            PeriodicProgressReporter(
                job_name="run_all_crawlers",
                status_provider=lambda: {
                    "stop_time": getattr(args, "stop_time", None),
                    "parallel": getattr(args, "parallel", None),
                },
            )
        )
        _run_main_body(args, infra_context=infra_context)



def _run_main_body(args, infra_context=None):
    # 起動時にゾンビプロセスを自動一掃
    clean_zombies()
    bound_db_connect_timeout()

    # 実行単位で独立した動的並行度状態ファイルを設定（子プロセスへ継承）
    if "CRAWLER_CONCURRENCY_STATE_FILE" not in os.environ:
        os.environ["CRAWLER_CONCURRENCY_STATE_FILE"] = os.path.join(
            tempfile.gettempdir(),
            f"crawler_concurrency_state_{os.getpid()}_{int(time.time())}.json"
        )

    def post_slack(msg):
        try:
            asyncio.run(send_crawling_summary_alert(msg))
        except Exception as se:
            logging.exception(f"Failed to post Slack status: {se}")

    today_str = datetime.date.today().strftime("%Y%m%d")
    report_path = os.path.join(log_dir, f"crawl_report_{today_str}.json")
    
    task_index, task_count = get_task_config()
    target_jobs = list(CRAWL_JOBS)
    if getattr(args, "skip_portals", False):
        target_jobs = [j for j in target_jobs if j[0].lower() not in PORTAL_COMPANIES]
        logger.info(f"Skipping portal sites ({', '.join(PORTAL_COMPANIES)}). Active jobs: {len(target_jobs)}/{len(CRAWL_JOBS)}")
    if getattr(args, "skip_uncrawled", False):
        target_jobs = [j for j in target_jobs if j[0].lower() not in UNCRAWLED_COMPANIES]
        logger.info(f"Skipping un-crawled/mid-tier broker sites ({', '.join(UNCRAWLED_COMPANIES)}). Active jobs: {len(target_jobs)}/{len(CRAWL_JOBS)}")

    company_arg = getattr(args, "company", None)
    prop_type_arg = getattr(args, "property_type", None)
    sites_arg = getattr(args, "sites", None)
    skip_portals_arg = getattr(args, "skip_portals", False)
    if getattr(args, "phase3_local_waf", False) and not sites_arg:
        sites_arg = ",".join(LOCAL_PHASE3_WAF_SITES)
        skip_portals_arg = False
    if company_arg or prop_type_arg or sites_arg:
        target_jobs = filter_crawl_jobs(
            target_jobs,
            sites=sites_arg,
            company=company_arg,
            property_type=prop_type_arg,
            skip_portals=skip_portals_arg,
        )
        logger.info(f"🎯 [Target Filter] Filtered jobs to {len(target_jobs)} jobs based on company={company_arg}, property_type={prop_type_arg}, sites={sites_arg}")

    global _RUN_MANAGES_ROUTER_PPPOE
    _RUN_MANAGES_ROUTER_PPPOE = should_manage_router_pppoe(target_jobs)
    if _RUN_MANAGES_ROUTER_PPPOE:
        try:
            from package.utils.router_controller import ensure_router_pppoe_reconnected

            ensure_router_pppoe_reconnected()
        except Exception as re_err:
            logger.warning(f"Router PPPoE reconnect helper error: {re_err}")
    else:
        logger.info("Skipping router PPPoE reconnect (non-kenbiya run).")

    if target_jobs and all(j[0] == "kenbiya" for j in target_jobs):
        parallel = 1
        logger.info("🐢 [Kenbiya Throttle] Enforcing parallel=1 for kenbiya jobs to avoid rate-limit/timeout.")

    if task_count > 1 and task_index is not None:
        target_jobs = distribute_jobs(target_jobs, task_index, task_count)
        logging.info(f"🎯 [Task Array] Task {task_index}/{task_count} に {len(target_jobs)} 件のジョブを割り当てました")

    if not target_jobs:
        logger.info(f"✔ [Fast Exit] Task {task_index if task_index is not None else 0}/{task_count}: 担当ジョブが0件のため即座に正常終了します。")
        if task_count > 1 and task_index is not None:
            try:
                CrawlerTaskExecution.objects.update_or_create(
                    execution_date=get_execution_date(),
                    task_index=task_index,
                    execution_id=get_execution_id(),
                    defaults={
                        "task_count": task_count,
                        "status": "COMPLETED",
                        "jobs_assigned": 0,
                        "jobs_success": 0,
                        "jobs_failed": 0,
                    },
                )
            except Exception as dbe:
                logger.warning(f"Failed to record fast exit CrawlerTaskExecution: {dbe}")
        return

    # DB にタスク実行状態を登録
    task_exec_record = record_task_start(task_index, task_count, len(target_jobs))

    if task_count > 1 and task_index is not None:
        post_slack(f"🚀 【分散クローリング開始】 Task {task_index}/{task_count} を開始します。(担当 {len(target_jobs)} ジョブ)")
    else:
        post_slack(f"🚀 【クローリング開始】 一括巡回処理を開始します。(全 {len(target_jobs)} ジョブ{' [ポータル割愛]' if args.skip_portals else ''})")
    
    results = []
    # 各端末で件数の多い大規模サイトから優先して先行処理 (Issue #985: Longest-Job-First / 主担当大手先行)
    host_company = None
    if task_count == 4 and task_index is not None and 0 <= task_index < len(BIG_4_COMPANIES):
        host_company = BIG_4_COMPANIES[task_index]
    elif task_count == 3 and task_index is not None and 0 <= task_index < len(BIG_3_COMPANIES):
        host_company = BIG_3_COMPANIES[task_index]
    job_queue = sort_jobs_by_priority(list(target_jobs), host_company=host_company)
    next_job_index = 1
    
    global active_processes

    batch_start_dt = datetime.datetime.now(datetime.timezone.utc)
    db_endpoint = resolve_db_endpoint()
    if db_endpoint:
        db_monitor = (
            DbLivenessMonitor(*db_endpoint, infra_context=infra_context)
            if infra_context is not None
            else DbLivenessMonitor(*db_endpoint)
        )
    else:
        db_monitor = None
    stop_time_obj = parse_stop_time(getattr(args, "stop_time", None))
    stop_deadline = compute_stop_deadline(stop_time_obj) if stop_time_obj is not None else None
    if stop_deadline is not None:
        logger.info(
            "[StopTimeCutoff] Daily cutoff enabled: %s (deadline: %s)",
            stop_time_obj.strftime("%H:%M"),
            stop_deadline.isoformat(),
        )

    def _terminate_active_processes_for_cutoff() -> None:
        for idx, entry in list(active_processes.items()):
            proc, company, ptype, start_t, start_dt, *_ = entry
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            except Exception as term_err:
                logger.warning("Failed to terminate %s - %s on cutoff: %s", company, ptype, term_err)
            elapsed = max(0.0, time.time() - start_t)
            end_dt = timezone.now() if timezone is not None else datetime.datetime.now()
            results.append({
                "company": company,
                "property_type": ptype,
                "status": "stopped_by_cutoff",
                "exit_code": 0,
                "scraped_count": 0,
                "start_time": start_dt.strftime(DATETIME_FORMAT),
                "end_time": end_dt.strftime(DATETIME_FORMAT),
                "elapsed_seconds": int(elapsed),
                "duration": format_duration(int(elapsed)),
                "error_message": f"Stopped by daily cutoff ({stop_time_obj.strftime('%H:%M')} JST)",
            })
            active_processes.pop(idx, None)

    prev_loop_now: float | None = None
    while job_queue or active_processes:
        if is_stop_time_reached(stop_deadline):
            logger.warning(
                "[StopTimeCutoff] Reached configured stop time %s; terminating %d active job(s) and skipping %d queued job(s).",
                stop_time_obj.strftime("%H:%M"),
                len(active_processes),
                len(job_queue),
            )
            _terminate_active_processes_for_cutoff()
            job_queue.clear()
            break

        if db_monitor is not None and db_monitor.is_lost():
            abort_on_db_liveness_loss(db_monitor, task_exec_record)

        now = time.time()
        adjust_watchdog_for_clock_jump(active_processes, prev_loop_now, now)
        prev_loop_now = now
        
        # 1. 終了プロセスの回収およびタイムアウトのキル
        active_indices = tuple(active_processes.keys())
        for idx in active_indices:
            proc, company, ptype, start_t, start_dt, *extra = active_processes[idx]
            last_act = extra[0] if extra else start_t
            poll_status = proc.poll()
            if poll_status is not None:
                # 正常・異常終了の回収
                exit_code = proc.returncode
                status = "success" if exit_code == 0 else "failed"
                error_msg = "" if exit_code == 0 else f"Job exited with code {exit_code}"
                elapsed = now - start_t
                end_dt = timezone.now() if timezone is not None else datetime.datetime.now()
                duration_job_str = format_duration(int(elapsed))
                
                scraped_cnt = 0
                detail_cnt = 0
                skipped_cnt = 0
                if exit_code == 0:
                    detail_cnt, skipped_cnt, scraped_cnt, is_empty_result, from_file = resolve_job_counts(company, ptype, start_dt, today_str)
                    if scraped_cnt > 0:
                        error_type = ""
                        post_slack(
                            format_job_success_message(
                                company=company,
                                ptype=ptype,
                                idx=idx,
                                total_jobs=len(CRAWL_JOBS),
                                detail_cnt=detail_cnt,
                                skipped_cnt=skipped_cnt,
                                total_cnt=scraped_cnt,
                                duration_job_str=duration_job_str,
                            )
                        )
                    elif from_file and is_empty_result:
                        status = "success"
                        error_type = ""
                        error_msg = ""
                        logger.info(
                            "[%d] %s - %s reported valid empty result (0 active listings on site). Treating as success.",
                            idx, company, ptype,
                        )
                        post_slack(
                            f"✅ 【成功 (掲載0件)】 {company} - {ptype} (Job {idx}/{len(CRAWL_JOBS)}) | "
                            f"掲載件数: 0 件 (有効な空結果) | 処理時間: {duration_job_str}"
                        )
                    elif from_file:
                        # 子プロセス正常終了でメトリクスファイルから0件の場合
                        status = "failed"
                        error_type = "ZeroCountFailure"
                        error_msg = "0 items scraped (Zero count failure)"
                        post_slack(f"❌ 【失敗: 0件取得】 {company} - {ptype} (Job {idx}/{len(CRAWL_JOBS)}) | 新規取得: 0 件 | 処理時間: {duration_job_str} (データが1件も取得できていません)")
                    else:
                        # フォールバックDBクエリで0件または取得エラーの場合: exit_code==0 なら成功扱い（DB件数取得スキップ）
                        status = "success"
                        error_type = ""
                        error_msg = ""
                        logger.warning(
                            "[%d] DB count query returned 0 or timed out for %s - %s, but process exited cleanly (exit_code=0). Treating as success without false alert.",
                            idx, company, ptype,
                        )
                        post_slack(
                            f"✅ 【成功 (件数確認スキップ)】 {company} - {ptype} (Job {idx}/{len(CRAWL_JOBS)}) | "
                            f"処理時間: {duration_job_str} (DB負荷回避のため件数取得スキップ)"
                        )
                else:
                    if exit_code in (-9, 137):
                        error_type = "WatchdogKillFailure"
                        error_msg = "Process terminated via SIGKILL (likely by Watchdog due to lack of progress)"
                        post_slack(f"❌ 【強制終了 (SIGKILL)】 {company} - {ptype} (Job {idx}/{len(CRAWL_JOBS)}) | Exit Code: {exit_code} (Watchdogによる打ち切り) | 処理時間: {duration_job_str}")
                    else:
                        error_type = "ProcessCrashFailure"
                        post_slack(f"❌ 【失敗】 {company} - {ptype} (Job {idx}/{len(CRAWL_JOBS)}) | Exit Code: {exit_code} | 処理時間: {duration_job_str}")

                if status != "success":
                    logging.error(f"[{idx}] Crawl job FAILED for {company} - {ptype}. Exit Code: {exit_code}, Scraped: {scraped_cnt} items, Error: {error_msg}")
                    try:
                        FailureReporter.record_job_failure(
                            company=company,
                            property_type=ptype,
                            error_type=error_type,
                            error_message=error_msg,
                            exit_code=exit_code,
                            duration_seconds=int(elapsed),
                            task_index=task_index,
                            task_count=task_count,
                            date_str=today_str
                        )
                    except Exception as fe:
                        logging.warning(f"Failed to record failure telemetry for {company} - {ptype}: {fe}")
                else:
                    logging.info(f"[{idx}] Crawl job finished for {company} - {ptype}. Status: {status}, Code: {exit_code}, Time: {duration_job_str}")
                results.append({
                    "index": idx,
                    "company": company,
                    "property_type": ptype,
                    "status": status,
                    "exit_code": exit_code,
                    "start_time": start_dt.strftime(DATETIME_FORMAT) if start_dt else "",
                    "end_time": end_dt.strftime(DATETIME_FORMAT) if end_dt else "",
                    "duration": duration_job_str,
                    "elapsed_seconds": int(elapsed),
                    "items_count": scraped_cnt,
                    "detail_count": detail_cnt,
                    "skipped_count": skipped_cnt,
                    "error_message": error_msg
                })

                try:
                    record_crawler_metrics(
                        site_name=company,
                        property_type=ptype,
                        count=scraped_cnt,
                        duration_sec=float(elapsed),
                        zero_count=(exit_code == 0 and scraped_cnt == 0),
                        status=status,
                        metadata={"exit_code": exit_code, "error_msg": error_msg or ""}
                    )
                except Exception as nre:
                    logger.warning(f"Failed to record New Relic metrics for {company} - {ptype}: {nre}")

                del active_processes[idx]
                AdaptiveConcurrencyController.set_active_jobs_count(len(active_processes))
                continue

        # 子プロセスの進捗監視（15秒経過ジョブのDB件数増分を確認し、公平に last_act を更新）
        # HANG_THRESHOLD_SEC <= 0 の場合はハング検知が無効化されているため進捗カウント取得をスキップ
        if HANG_THRESHOLD_SEC > 0:
            update_watchdog_progress(active_processes, now, None)  # Bypass heavy COUNT(*) full table scans (Issue #1054)

        for idx in tuple(active_processes.keys()):
            if idx not in active_processes:
                continue
            proc, company, ptype, start_t, start_dt, *extra = active_processes[idx]
            last_act = extra[0] if extra else start_t
            prev_db_cnt = extra[1] if len(extra) > 1 else 0
            if check_job_hung(last_act, now, threshold_sec=HANG_THRESHOLD_SEC, prev_db_cnt=prev_db_cnt, start_time=start_t):
                # 沈黙監視 (ハング検知): kill 前に必ず対象物件URL・フェーズ・NW/DB・リソーススナップショットを保存
                hang_snap = {}
                hang_summary = ""
                try:
                    hang_snap = save_hang_diagnostic_snapshot(
                        company,
                        ptype,
                        target_pid=getattr(proc, "pid", None),
                        in_process=False,
                        reason=f"HangSilentFailure({int(HANG_THRESHOLD_SEC)}s)",
                        date_str=today_str,
                    )
                    hang_summary = format_hang_diagnostic_summary(hang_snap)
                except Exception as diag_err:
                    logger.warning(f"Failed to capture pre-kill hang snapshot for {company} - {ptype}: {diag_err}")
                logger.error(
                    f"[{idx}] Crawl job silent/hung for {company} - {ptype} "
                    f"(no progress > {HANG_THRESHOLD_SEC}s). "
                    f"target_url={hang_snap.get('primary_target_url', '')} "
                    f"phases={hang_snap.get('active_phases', [])}. Killing process group..."
                )
                kill_hung_job_process(proc)
                elapsed = now - start_t
                end_dt = timezone.now() if timezone is not None else datetime.datetime.now(datetime.timezone.utc)
                duration_job_str = format_duration(int(elapsed))
                try:
                    FailureReporter.record_job_failure(
                        company=company,
                        property_type=ptype,
                        error_type="HangSilentFailure",
                        error_message=f"Process hung with no progress for {int(HANG_THRESHOLD_SEC)}s",
                        exit_code=-1,
                        duration_seconds=int(elapsed),
                        task_index=task_index,
                        task_count=task_count,
                        date_str=today_str,
                        target_url=hang_snap.get("primary_target_url") or None,
                        parent_list_url=hang_snap.get("primary_parent_list_url") or "",
                        traceback_str=hang_summary or None,
                        diagnostics=hang_snap or None,
                    )
                except Exception as hfe:
                    logger.warning(f"Failed to record hang telemetry for {company} - {ptype}: {hfe}")

                results.append({
                    "index": idx,
                    "company": company,
                    "property_type": ptype,
                    "status": "hung_timeout",
                    "exit_code": -1,
                    "start_time": start_dt.strftime(DATETIME_FORMAT) if start_dt else "",
                    "end_time": end_dt.strftime(DATETIME_FORMAT) if end_dt else "",
                    "duration": duration_job_str,
                    "elapsed_seconds": int(elapsed),
                    "items_count": 0,
                    "error_message": f"Process hung with no progress for {int(HANG_THRESHOLD_SEC)}s"
                })
                try:
                    record_crawler_metrics(
                        site_name=company,
                        property_type=ptype,
                        count=0,
                        duration_sec=float(elapsed),
                        zero_count=True,
                        status="hung_timeout",
                        metadata={"exit_code": -1, "error_msg": f"Process hung with no progress for {int(HANG_THRESHOLD_SEC)}s"}
                    )
                except Exception as nre:
                    logger.warning(f"Failed to record New Relic metrics for {company} - {ptype}: {nre}")

                post_slack(f"❌ 【ハング検知・強制終了】 {company} - {ptype} (Job {idx}/{len(CRAWL_JOBS)}) | {int(HANG_THRESHOLD_SEC)}秒間無進捗のため打ち切り")
                del active_processes[idx]

            elif timeout_sec > 0 and now - start_t > timeout_sec:
                # タイムアウト
                logger.error(f"[{idx}] Crawl job timed out for {company} - {ptype} after {timeout_sec} seconds. Killing process group...")
                try:
                    if hasattr(os, "getpgid") and hasattr(os, "killpg"):
                        pgid = os.getpgid(proc.pid)
                        os.killpg(pgid, signal.SIGKILL)
                    else:
                        proc.kill()
                    proc.communicate()
                except Exception:
                    logger.exception("Failed to kill")
                
                elapsed = now - start_t
                end_dt = timezone.now() if timezone is not None else datetime.datetime.now(datetime.timezone.utc)
                duration_job_str = format_duration(int(elapsed))
                try:
                    FailureReporter.record_job_failure(
                        company=company,
                        property_type=ptype,
                        error_type="TimeoutFailure",
                        error_message=f"Timeout expired ({timeout_sec}s)",
                        exit_code=-1,
                        duration_seconds=int(elapsed),
                        task_index=task_index,
                        task_count=task_count,
                        date_str=today_str
                    )
                except Exception as tfe:
                    logging.warning(f"Failed to record timeout failure for {company} - {ptype}: {tfe}")

                results.append({
                    "index": idx,
                    "company": company,
                    "property_type": ptype,
                    "status": "timeout",
                    "exit_code": -1,
                    "start_time": start_dt.strftime("%Y-%m-%d %H:%M:%S") if start_dt else "",
                    "end_time": end_dt.strftime("%Y-%m-%d %H:%M:%S") if end_dt else "",
                    "duration": duration_job_str,
                    "elapsed_seconds": int(elapsed),
                    "items_count": 0,
                    "error_message": f"Timeout expired ({timeout_sec}s)"
                })

                try:
                    record_crawler_metrics(
                        site_name=company,
                        property_type=ptype,
                        count=0,
                        duration_sec=float(elapsed),
                        zero_count=True,
                        status="timeout",
                        metadata={"exit_code": -1, "error_msg": f"Timeout expired ({timeout_sec}s)"}
                    )
                except Exception as nre:
                    logger.warning(f"Failed to record New Relic timeout metrics for {company} - {ptype}: {nre}")

                post_slack(f"❌ 【タイムアウト】 {company} - {ptype} (Job {idx}/{len(CRAWL_JOBS)}) | 制限時間 {timeout_sec}秒超過")
                del active_processes[idx]
        
        # 2. 新規ジョブの投入 (実行中の空きメモリに応じた動的並列上限 & Playwright/Standard 上限で制御)
        if job_queue:
            live_p, live_pw, live_reason = get_resource_aware_concurrency(
                default_parallel=args.parallel,
                default_playwright_parallel=args.playwright_parallel,
            )
            effective_parallel = min(args.parallel, live_p)
            effective_playwright_parallel = min(args.playwright_parallel, live_pw)
            if (effective_parallel, effective_playwright_parallel) != getattr(main, "_last_effective_parallel", None):
                logger.info(
                    "🧠 [DynamicParallel] Adjusted parent limits: parallel=%d (cap=%d), playwright_parallel=%d (cap=%d) | %s",
                    effective_parallel,
                    args.parallel,
                    effective_playwright_parallel,
                    args.playwright_parallel,
                    live_reason,
                )
                main._last_effective_parallel = (effective_parallel, effective_playwright_parallel)
        else:
            effective_parallel = args.parallel
            effective_playwright_parallel = args.playwright_parallel

        if job_queue and len(active_processes) < effective_parallel:
            active_playwright_cnt = sum(1 for proc_tuple in active_processes.values() if proc_tuple[1].lower() in PLAYWRIGHT_COMPANIES)

            # 現在実行中の会社別アクティブプロセス数を集計
            active_company_counts = {}
            for proc_tuple in active_processes.values():
                c_low = proc_tuple[1].lower()
                active_company_counts[c_low] = active_company_counts.get(c_low, 0) + 1

            job_select_res = select_next_job(
                job_queue=job_queue,
                active_company_counts=active_company_counts,
                max_playwright_parallel=effective_playwright_parallel,
                current_playwright_count=active_playwright_cnt,
                playwright_companies=PLAYWRIGHT_COMPANIES,
            )

            if job_select_res is not None:
                target_idx_in_queue, _ = job_select_res
                company, ptype = job_queue.pop(target_idx_in_queue)
                idx = next_job_index
                next_job_index += 1
                
                is_pw = company.lower() in PLAYWRIGHT_COMPANIES
                logger.info(f"[{idx}/{len(CRAWL_JOBS)}] Starting crawl for {company} - {ptype} (Playwright={is_pw})...")
                cmd = [
                    sys.executable,
                    main_py_path,
                    f"--company={company}",
                    f"--type={ptype}"
                ]

                
                try:
                    # クロール開始前のタイムスタンプを保存（INITIAL_DISCOVERY_GRACE_SEC維持のためPopen前にtouch）
                    touch_crawler_progress(company, ptype)
                    start_dt = timezone.now() if timezone is not None else None
                    child_env = os.environ.copy()
                    existing_pythonpath = child_env.get("PYTHONPATH", "")
                    if _crawler_dir not in existing_pythonpath.split(os.pathsep):
                        child_env["PYTHONPATH"] = (
                            f"{_crawler_dir}{os.pathsep}{existing_pythonpath}"
                            if existing_pythonpath
                            else _crawler_dir
                        )
                    apply_memory_safe_worker_env(
                        child_env,
                        active_jobs=len(active_processes) + 1,
                        is_playwright=(company in PLAYWRIGHT_COMPANIES),
                    )
                    logger.info(
                        "[DetailBudget] %s-%s active_jobs=%d detail=%s worker=%s global_limit=%s (config=%s)",
                        company,
                        ptype,
                        len(active_processes) + 1,
                        child_env.get("LOCAL_DETAIL_CONCURRENCY"),
                        child_env.get("LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY"),
                        child_env.get("EFFECTIVE_GLOBAL_DETAIL_CONCURRENCY_LIMIT"),
                        child_env.get("LOCAL_GLOBAL_DETAIL_CONCURRENCY_LIMIT"),
                    )
                    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                    proc = subprocess.Popen(
                        cmd,
                        env=child_env,
                        start_new_session=True  # replaces preexec_fn=os.setsid; safe with threads (CPython docs)
                    )
                    now_ts = time.time()
                    active_processes[idx] = (proc, company, ptype, now_ts, start_dt, now_ts, 0, now_ts)
                    AdaptiveConcurrencyController.set_active_jobs_count(len(active_processes))
                    post_slack(f"🚀 【開始】 {company} - {ptype} (Job {idx}/{len(CRAWL_JOBS)})")
                except Exception as e:
                    logger.exception(f"Failed to start crawl job for {company} - {ptype}")
                    results.append({
                        "index": idx,
                        "company": company,
                        "property_type": ptype,
                        "status": "error",
                        "exit_code": -1,
                        "start_time": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                        "end_time": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                        "duration": "0秒",
                        "elapsed_seconds": 0,
                        "items_count": 0,
                        "error_message": str(e)
                    })

                    try:
                        record_crawler_metrics(
                            site_name=company,
                            property_type=ptype,
                            count=0,
                            duration_sec=0.0,
                            zero_count=True,
                            status="error",
                            metadata={"exit_code": -1, "error_msg": str(e)}
                        )
                    except Exception as nre:
                        logger.warning(f"Failed to record New Relic error metrics for {company} - {ptype}: {nre}")
                
                # 並行起動時にPCへ一度に負荷を集中させないよう、わずかなスリープ
                time.sleep(2)
                continue

            
        time.sleep(1)
            
    # レポート保存
    batch_end_dt = datetime.datetime.now(datetime.timezone.utc)
    elapsed_delta = batch_end_dt - batch_start_dt
    duration_str = format_duration(int(elapsed_delta.total_seconds()))

    summary = {
        "timestamp": batch_end_dt.strftime(DATETIME_FORMAT),
        "start_time": batch_start_dt.strftime(DATETIME_FORMAT),
        "end_time": batch_end_dt.strftime(DATETIME_FORMAT),
        "duration": duration_str,
        "elapsed_seconds": int(elapsed_delta.total_seconds()),
        "total_jobs": len(CRAWL_JOBS),
        "success_jobs": sum(1 for r in results if r["status"] == "success"),
        "failed_jobs": sum(1 for r in results if r["status"] in ["failed", "timeout", "error", "hung_timeout"]),
        "results": results
    }
    
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
        
    logger.info(f"All crawl jobs finished. Report written to {report_path}")
    
    # DB にタスク完了状態を記録
    if task_exec_record is not None:
        try:
            task_exec_record.status = "COMPLETED" if summary["failed_jobs"] == 0 else "FAILED"
            task_exec_record.jobs_success = summary["success_jobs"]
            task_exec_record.jobs_failed = summary["failed_jobs"]
            task_exec_record.results_json = results
            task_exec_record.save()
            logger.info(f"✔ CrawlerTaskExecution updated: status={task_exec_record.status}, success={task_exec_record.jobs_success}, failed={task_exec_record.jobs_failed}")
        except Exception as dbe:
            logger.warning(f"Failed to update CrawlerTaskExecution finish: {dbe}")

    # 分散タスクアレイ実行時の全体集約・レポート委譲制御 (B案: Issue #823)
    # 他タスクがまだ実行中の場合は、全体DB集計・Slackレポート・エラー監視をスキップし即座に終了する
    if task_count > 1 and task_index is not None and not is_last_completing_task(task_index, task_count, task_start_dt=batch_start_dt):
        logger.info(
            f"✔ [Fast Exit] Task {task_index}/{task_count} finished all assigned jobs. "
            "Other tasks are still running. Skipping full aggregation/reporting and exiting immediately."
        )
        return

    logger.info(
        f"✔ [Final Aggregation] Task {task_index if task_index is not None else 0}/{task_count} is the final completing task. "
        "Executing full database aggregation, Slack crawl status reporting, and error monitoring..."
    )

    # 複数タスク構成の場合、同一 execution_id を持つ全タスクの実行結果を集約
    all_task_results = list(results)
    total_assigned_count = len(target_jobs)
    total_success_count = summary["success_jobs"]
    total_failed_count = summary["failed_jobs"]

    if task_count > 1:
        exec_id = get_execution_id()
        exec_dt = get_execution_date()
        if exec_id:
            try:
                task_records = CrawlerTaskExecution.objects.filter(
                    execution_date=exec_dt,
                    execution_id=exec_id
                )
                fetched_results = []
                seen_jobs = set()
                # まず自タスクの結果を登録
                for r in results:
                    key = (r["company"].lower(), r["property_type"].lower())
                    seen_jobs.add(key)
                    fetched_results.append(r)
                # 他タスクの結果を追加
                for tr in task_records:
                    if tr.task_index == task_index:
                        continue
                    if isinstance(tr.results_json, list):
                        for r in tr.results_json:
                            key = (r.get("company", "").lower(), r.get("property_type", "").lower())
                            if key not in seen_jobs:
                                seen_jobs.add(key)
                                fetched_results.append(r)
                all_task_results = fetched_results
                total_assigned_count = len(all_task_results)
                total_success_count = sum(1 for r in all_task_results if r.get("status") == "success")
                total_failed_count = sum(1 for r in all_task_results if r.get("status") in ["failed", "timeout", "error", "hung_timeout"])
                logger.info(f"✔ Aggregated all tasks results: total={total_assigned_count}, success={total_success_count}, failed={total_failed_count}")
            except Exception as e:
                logger.warning(f"Failed to aggregate multi-task results from DB: {e}. Falling back to current task results.")

    # Slack notifications for crawl statuses
    try:
        threshold_24h = timezone.now() - datetime.timedelta(hours=24)
        db_summary = []
        for model in apps.get_models():
            model_name = model.__name__
            if model_name in ["PropertyEvaluation", "Migration"] or "Potential" in model_name or model_name == "PropertyImage":
                continue
                
            company = "unknown"
            for c in ["mitsui", "sumifu", "tokyu", "nomura", "misawa", "athome", "homes", "smtrc", "sumai1", "mizuho", "sekisui", "afr", "daiwa", "totate", "odakyu", "sumirin", "keio", "seibu", "keikyu", "sotetsu", "keisei", "daikyo", "rearie", "heim"]:
                if model_name.lower().startswith(c):
                    company = c
                    break
            if company == "unknown":
                continue
                
            prop_type = model_name[len(company):].lower()
            if prop_type == "mansion":
                prop_type = "mansion"
            elif prop_type == "kodate":
                prop_type = "kodate"
            elif prop_type == "tochi":
                prop_type = "tochi"
            elif prop_type in ["investmentkodate", "investkodate"]:
                prop_type = "invest_kodate"
            elif prop_type in ["investmentapartment", "investapartment"]:
                prop_type = "invest_apartment"
            elif prop_type == "investment":
                prop_type = "investment"
                
            try:
                if hasattr(model, "updateDateTime"):
                    detail_24h = model.objects.filter(inputDateTime__gte=threshold_24h).count()
                    skip_24h = model.objects.filter(
                        Q(updateDateTime__gte=threshold_24h) & (Q(inputDateTime__lt=threshold_24h) | Q(inputDateTime__isnull=True))
                    ).count()
                    total_24h = detail_24h + skip_24h
                else:
                    detail_24h = model.objects.filter(inputDateTime__gte=threshold_24h).count()
                    skip_24h = 0
                    total_24h = detail_24h
                db_summary.append((company, prop_type, detail_24h, skip_24h, total_24h))
            except Exception:
                pass
                
        # Format Slack Message
        header_title = "📢 【クローリング実行状況レポート】"
        if task_count > 1:
            header_title = f"📢 【クローリング実行状況レポート (全体集約 / Task 0..{task_count - 1})】"
        msg_lines = [header_title]
        msg_lines.append(f"開始時間: {batch_start_dt.strftime(DATETIME_FORMAT)}")
        msg_lines.append(f"終了時間: {batch_end_dt.strftime(DATETIME_FORMAT)}")
        msg_lines.append(f"所要時間: {duration_str}")
        if task_count > 1:
            msg_lines.append(f"総ジョブ数: {len(CRAWL_JOBS)} (実行ジョブ: {total_assigned_count}, 成功: {total_success_count}, 失敗: {total_failed_count})")
        else:
            msg_lines.append(f"総ジョブ数: {len(CRAWL_JOBS)} (成功: {summary['success_jobs']}, 失敗: {summary['failed_jobs']})")
        
        # Build lookup from results for job timings
        job_timings = {}
        for r in all_task_results:
            key = (r["company"].lower(), r["property_type"].lower())
            job_timings[key] = r

        msg_lines.append("\n▼ 過去24時間の新規取得件数内訳:")
        has_new_items = False
        for comp, ptype, detail_cnt, skip_cnt, total_cnt in sorted(db_summary):
            if total_cnt > 0:
                timing = job_timings.get((comp.lower(), ptype.lower()))
                timing_str = ""
                if timing and timing.get("start_time") and timing.get("end_time"):
                    st = timing["start_time"].split(" ")[-1]
                    et = timing["end_time"].split(" ")[-1]
                    dur = timing.get("duration", format_duration(timing.get("elapsed_seconds", 0)))
                    timing_str = f" (開始: {st}, 終了: {et}, 所要: {dur})"
                item_line = format_summary_item_message(comp, ptype, detail_cnt, skip_cnt, total_cnt, timing_str)
                msg_lines.append(item_line)
                has_new_items = True
        if not has_new_items:
            msg_lines.append("• 新規取得物件なし")
            
        failed_list = [r for r in all_task_results if r["status"] in ["failed", "timeout", "error", "hung_timeout"]]
        if failed_list:
            msg_lines.append("\n⚠️ 異常が発生したクローラー:")
            for f in failed_list:
                st = f.get("start_time", "").split(" ")[-1]
                et = f.get("end_time", "").split(" ")[-1]
                dur = f.get("duration", format_duration(f.get("elapsed_seconds", 0)))
                timing_str = f" (開始: {st}, 終了: {et}, 所要: {dur})" if st and et else ""
                err_info = f" | {f['error_message']}" if f.get("error_message") else ""
                msg_lines.append(f"• {f['company']} - {f['property_type']}: {f['status']} (Code: {f['exit_code']}){timing_str}{err_info}")
            msg_lines.append(f"\n🛠️ Antigravity 一括修復コマンド:\npython src/crawler/scripts/debug_tools/fetch_run_failures.py --date {today_str}")
        else:
            msg_lines.append("\n✅ すべてのクローラーが正常終了しました。")
            
        summary_msg = "\n".join(msg_lines)
        if failed_list:
            # 異常ジョブが存在する場合はアラートとして #property_alert に警告発報
            asyncio.run(send_crawling_summary_alert(summary_msg))
        else:
            # 全件正常終了時は #dev-agent に運用レポートとして送信
            asyncio.run(send_dev_report(summary_msg))

        # 異常ジョブが存在する場合、#dev-agent 宛に @DevAgent ゼロタッチ自動修復トリガーを発信
        if failed_list:
            try:
                failed_job_tuples = [(f["company"], f["property_type"]) for f in failed_list]
                auto_heal_msg = generate_auto_heal_trigger_message(
                    date_str=today_str,
                    failed_count=len(failed_list),
                    failed_jobs=failed_job_tuples
                )
                asyncio.run(send_dev_report(auto_heal_msg))
                logger.info(f"Triggered Slack DevAgent auto-heal for {len(failed_list)} failed jobs.")
            except Exception as dte:  # noqa: BLE001
                logger.warning(f"Failed to send Slack DevAgent auto-heal trigger: {dte}")

            # 機械的自動修復パイプライン連動 (Issue #1536):
            # auto_heal_parsers.py に failed_steps を渡し、sync_auto_heal_issues.py で GitHub Issue を同期・再オープン
            try:
                failed_steps_payload = [f"{f['company']}-{f['property_type']}" for f in failed_list]
                auto_heal_script = os.path.join(_project_root, "src", "crawler", "scripts", "debug_tools", "auto_heal_parsers.py")
                sync_issues_script = os.path.join(_project_root, "src", "crawler", "scripts", "ops", "sync_auto_heal_issues.py")
                inst_path = os.path.join(_project_root, "Temp", "auto_heal_instruction.json")

                if os.path.exists(auto_heal_script):
                    logger.info("Executing auto_heal_parsers.py with failed_steps: %s", failed_steps_payload)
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
                logger.warning(f"Failed to execute automated issue sync pipeline: {ahe}")
    except Exception as ex:
        logging.exception(f"Failed to generate/send Slack crawl summary: {ex}")
        
    # monitor_error_pages.py のキック
    monitor_script = os.path.join(_project_root, "src", "crawler", "scripts", "ops", "monitor_error_pages.py")
    if os.path.exists(monitor_script):
        logging.info("Triggering monitor_error_pages.py...")
        subprocess.run([sys.executable, monitor_script])

if __name__ == "__main__":
    try:
        main()
    finally:
        try:
            disconnect_router_pppoe_if_managed()
        except Exception as disc_err:
            logger.warning(f"Router PPPoE disconnect helper error: {disc_err}")
        shutdown_new_relic()

