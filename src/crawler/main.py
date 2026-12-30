# ruff: noqa: E402
import os
import sys

_crawler_dir = os.path.dirname(os.path.abspath(__file__))
if _crawler_dir not in sys.path:
    sys.path.insert(0, _crawler_dir)

import logging
from package.utils.newrelic_helper import (
    init_new_relic,
    record_container_sample,
    start_container_sample_thread,
)
init_new_relic()
record_container_sample()

import sys
import signal
import traceback
import time
import inspect
import asyncio
import datetime
import hmac
import html
import uuid
from typing import Any
from flask import Flask, jsonify, request
from django.apps import apps
from django.db import close_old_connections
from django.db.models import Q

import realestateSettings
realestateSettings.configure()  # package.apiがインポートされる前に実施する。
from package.utils.logging_config import configure_logging, configure_job_file_logging
configure_logging()
logger = logging.getLogger(__name__)

# Import keys for remaining routes (if any) or shared usage
import threading
from package.api.api import (
    API_KEY_MANSION_ALL_START,
    API_KEY_KILL,
    _shutdown_local_worker_executor_nonblocking,
)
from package.models.crawler_task_execution import CrawlerTaskExecution
from package.utils.selector_loader import SelectorLoader
from package.utils.api_logger import setup_api_logging
from package.utils.failure_reporter import FailureReporter
from package.utils.task_distribution import STANDALONE_EXECUTION_PREFIX, get_execution_id
from package.utils.job_metrics import export_job_metrics
from package.utils.crawler_watchdog import (
    touch_crawler_progress,
    cleanup_crawler_progress,
    get_progress_file_mtime,
    HANG_THRESHOLD_SEC,
)
from package.utils.stop_time import (
    compute_stop_deadline,
    parse_stop_time,
    start_stop_time_watchdog,
)
from package.utils.crawler_diagnostics import (
    set_diagnostic_job_context,
    save_hang_diagnostic_snapshot,
    cleanup_job_diagnostic_dir,
)
from package.parser.baseParser import ServerBusyException, SkipPropertyException

# Import Blueprints
from routes.mitsui_routes import mitsui_bp
from routes.sumifu_routes import sumifu_bp
from routes.tokyu_routes import tokyu_bp
from routes.nomura_routes import nomura_bp
from routes.tokyu_investment_routes import tokyu_investment_bp
from routes.nomura_investment_routes import nomura_investment_bp
from routes.sumifu_investment_routes import sumifu_investment_bp
from routes.mitsui_investment_routes import mitsui_investment_bp
from routes.misawa_routes import misawa_bp
from routes.misawa_investment_routes import misawa_investment_bp
from routes.athome_routes import athome_bp
from routes.homes_routes import homes_bp
from routes.evaluation_routes import evaluation_bp
from routes.swagger_routes import swagger_bp
from routes.viewer_api_routes import viewer_api_bp


# Import specific functions needed for dispatch and allMansionStart
from routes.mitsui_routes import mitsuiMansionStart, mitsuiKodateStart, mitsuiTochiStart
from routes.sumifu_routes import sumifuMansionStart, sumifuKodateStart, sumifuTochiStart
from routes.tokyu_routes import tokyuMansionStart, tokyuKodateStart, tokyuTochiStart
from routes.nomura_routes import nomuraMansionStart, nomuraKodateStart, nomuraTochiStart
from routes.misawa_routes import misawaMansionStart, misawaKodateStart, misawaTochiStart
from routes.mitsui_investment_routes import mitsuiInvestKodateStart, mitsuiInvestApartmentStart
from routes.sumifu_investment_routes import sumifuInvestKodateStart, sumifuInvestApartmentStart
from routes.tokyu_investment_routes import tokyuInvestKodateStart, tokyuInvestApartmentStart
from routes.nomura_investment_routes import nomuraInvestKodateStart, nomuraInvestApartmentStart
from routes.misawa_investment_routes import misawaInvestStart, misawaInvestKodateStart, misawaInvestApartmentStart
from routes.athome_routes import athomeMansionStart, athomeKodateStart, athomeInvestApartmentStart, athomeTochiStart
from routes.homes_routes import homesMansionStart, homesKodateStart, homesInvestApartmentStart, homesTochiStart
from routes.smtrc_routes import smtrcMansionStart, smtrcKodateStart, smtrcTochiStart, smtrcInvestmentStart, smtrc_bp
from routes.sumai1_routes import sumai1MansionStart, sumai1KodateStart, sumai1TochiStart, sumai1InvestmentStart, sumai1_bp
from routes.sekisui_routes import sekisuiMansionStart, sekisuiKodateStart, sekisuiTochiStart, sekisui_bp
from routes.afr_routes import afrMansionStart, afrKodateStart, afrTochiStart, afr_bp
from routes.mizuho_routes import mizuhoMansionStart, mizuhoKodateStart, mizuhoTochiStart, mizuhoInvestmentStart, mizuho_bp
from routes.odakyu_routes import odakyuMansionStart, odakyuKodateStart, odakyuTochiStart, odakyuInvestmentStart, odakyu_bp
from routes.totate_routes import totateMansionStart, totateKodateStart, totateTochiStart, totate_bp
from routes.daiwa_routes import daiwaMansionStart, daiwaKodateStart, daiwaTochiStart, daiwa_bp
from routes.sumirin_routes import sumirinMansionStart, sumirinKodateStart, sumirinTochiStart, sumirinInvestmentStart, sumirin_bp
from routes.heim_routes import heimMansionStart, heimKodateStart, heimTochiStart, heim_bp
from routes.rearie_routes import rearieMansionStart, rearieKodateStart, rearieTochiStart, rearie_bp
from routes.keio_routes import keioMansionStart, keioKodateStart, keioTochiStart, keio_bp
from routes.seibu_routes import seibuMansionStart, seibuKodateStart, seibuTochiStart, seibu_bp
from routes.keikyu_routes import keikyuMansionStart, keikyuKodateStart, keikyuTochiStart, keikyu_bp
from routes.sotetsu_routes import sotetsuMansionStart, sotetsuKodateStart, sotetsuTochiStart, sotetsu_bp
from routes.keisei_routes import keiseiMansionStart, keiseiKodateStart, keiseiTochiStart, keisei_bp
from routes.daikyo_routes import daikyoMansionStart, daikyoKodateStart, daikyoTochiStart, daikyo_bp
from routes.kenbiya_routes import (
    kenbiya_bp,
    kenbiyaInvestApartmentStart,
    kenbiyaInvestBuildingStart,
    kenbiyaKodateStart,
    kenbiyaMansionStart,
    kenbiyaTochiStart,
)
from routes.mid_brokers_routes import (
    adcastKodateStart,
    adcastTochiStart,
    hasekoMansionStart,
    ietanKodateStart,
    ietanMansionStart,
    ietanTochiStart,
    mid_brokers_bp,
    tohoKodateStart,
    tohoMansionStart,
    tohoTochiStart,
)
from routes.reguide_routes import reguide_bp, reguideInvestmentStart
from routes.ohkuraya_routes import ohkuraya_bp, ohkurayaMansionStart
from routes.mec_routes import (
    mec_bp,
    mecInvestmentStart,
    mecKodateStart,
    mecMansionStart,
    mecTochiStart,
)
from routes.polus_routes import (
    polus_bp,
    polusKodateStart,
    polusMansionStart,
    polusTochiStart,
)
from routes.century21_routes import (
    century21_bp,
    century21KodateStart,
    century21MansionStart,
    century21TochiStart,
)
from routes.fukuya_routes import (
    fukuya_bp,
    fukuyaKodateStart,
    fukuyaMansionStart,
    fukuyaTochiStart,
)


app = Flask(__name__)  # NOSONAR

# Register Blueprints
app.register_blueprint(mitsui_bp)
app.register_blueprint(sumifu_bp)
app.register_blueprint(tokyu_bp)
app.register_blueprint(nomura_bp)
app.register_blueprint(tokyu_investment_bp)
app.register_blueprint(nomura_investment_bp)
app.register_blueprint(sumifu_investment_bp)
app.register_blueprint(mitsui_investment_bp)
app.register_blueprint(misawa_bp)
app.register_blueprint(misawa_investment_bp)
app.register_blueprint(athome_bp)
app.register_blueprint(homes_bp)
app.register_blueprint(smtrc_bp)
app.register_blueprint(sumai1_bp)
app.register_blueprint(sekisui_bp)
app.register_blueprint(afr_bp)
app.register_blueprint(mizuho_bp)
app.register_blueprint(odakyu_bp)
app.register_blueprint(totate_bp)
app.register_blueprint(daiwa_bp)
app.register_blueprint(sumirin_bp)
app.register_blueprint(heim_bp)
app.register_blueprint(rearie_bp)
app.register_blueprint(keio_bp)
app.register_blueprint(seibu_bp)
app.register_blueprint(keikyu_bp)
app.register_blueprint(sotetsu_bp)
app.register_blueprint(keisei_bp)
app.register_blueprint(daikyo_bp)
app.register_blueprint(kenbiya_bp)
app.register_blueprint(mid_brokers_bp)
app.register_blueprint(reguide_bp)
app.register_blueprint(ohkuraya_bp)
app.register_blueprint(mec_bp)
app.register_blueprint(polus_bp)
app.register_blueprint(century21_bp)
app.register_blueprint(fukuya_bp)
app.register_blueprint(evaluation_bp)
app.register_blueprint(swagger_bp)
app.register_blueprint(viewer_api_bp)

# リクエスト・レスポンスの送受信ペイロード構造化ログ出力設定
setup_api_logging(app)

_PUBLIC_API_EXACT_PATHS = frozenset(("/", "/health", "/api/health", "/docs", "/api/openapi.yaml"))
_PUBLIC_API_PREFIXES = ("/docs/", "/api/evaluation/", "/api/viewer/")


def _is_truthy_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("true", "1")


def _is_public_api_path(path: str) -> bool:
    return path in _PUBLIC_API_EXACT_PATHS or path.startswith(_PUBLIC_API_PREFIXES)


def _verify_api_key(is_cloud: bool):
    api_key = os.getenv("ESTIMATION_API_KEY", "")
    request_key = request.headers.get("X-API-KEY", "")

    if is_cloud and not api_key:
        return {
            "success": False,
            "message": "Server configuration error: ESTIMATION_API_KEY is not configured"
        }, 500

    if api_key and not hmac.compare_digest(request_key, api_key):
        return {
            "success": False,
            "message": "Unauthorized: Invalid or missing X-API-KEY header"
        }, 401

    return None


@app.before_request
def enforce_api_authentication():
    # OPTIONS は CORS プリフライトのため無条件で許可
    if request.method == 'OPTIONS':
        return "", 200

    # 外部公開専用モード (realestate-api-*): 推論・ビューワー・ヘルスチェック以外のルートを遮断
    if _is_truthy_env("API_PUBLIC_ONLY") and not _is_public_api_path(request.path):
        return {
            "success": False,
            "message": "Forbidden: Endpoint is not available on public API service"
        }, 403

    # ヘルスチェックエンドポイント
    if request.path in ('/', '/health', '/api/health'):
        return None

    is_cloud = _is_truthy_env("IS_CLOUD")
    is_docs_path = request.path in ('/docs', '/api/openapi.yaml') or request.path.startswith('/docs/')

    # ドキュメント（Swagger UI, OpenAPI spec）はローカル開発時のみ無認証許可（本番 IS_CLOUD=true では認証必須）
    if is_docs_path and not is_cloud:
        return None

    # すべての /api/ エンドポイント（および本番環境の Swagger/OpenAPI）に API キー認証を適用
    if request.path.startswith('/api/') or (is_docs_path and is_cloud):
        return _verify_api_key(is_cloud)

    return None


@app.after_request
def add_cors_headers(response):
    allowed_origins_raw = os.getenv("CORS_ALLOWED_ORIGINS", "").strip()
    if allowed_origins_raw:
        allowed_origins = {o.strip() for o in allowed_origins_raw.split(",") if o.strip()}
        origin = request.headers.get("Origin", "").strip()
        if origin and origin in allowed_origins:
            response.headers['Access-Control-Allow-Origin'] = origin
            response.headers['Vary'] = 'Origin'
    else:
        response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, PATCH, DELETE, OPTIONS'
    response.headers['Access-Control-Allow-Headers'] = (
        'Content-Type, Authorization, X-API-KEY, X-Viewer-User-Email, X-Goog-IAP-JWT-Assertion'
    )
    return response


# cloud functionsとComputeEngineはサーバーレスVPCで接続

# デバッグ方法
# PythonRunよりデバッグを開始するとflaskが起動。
# そのうえで、http://127.0.0.1:8000/api/sumifu/mansion/startにアクセス


# Cloud Function entry points wrapper (if needed for GCP environment looking for these specific names in main.py)
# If GCP is configured to look for "parseMitsuiStartMansionAsyncPubSub" in main.py, we need wrappers.
# The original main.py had these.
def parse_mitsui_start_mansion_async_pubsub(event, context):
    return mitsuiMansionStart()

parseMitsuiStartMansionAsyncPubSub = parse_mitsui_start_mansion_async_pubsub


def parse_sumifu_start_mansion_async_pubsub(event, context):
    return sumifuMansionStart()

parseSumifuStartMansionAsyncPubSub = parse_sumifu_start_mansion_async_pubsub


@app.route('/health', methods=['GET'])
@app.route('/', methods=['GET'])
def health_check():
    return jsonify({
        "status": "ok",
        "service": "realestate-api",
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
    }), 200


@app.route(API_KEY_MANSION_ALL_START, methods=['OPTIONS', 'POST', 'GET'])
def all_mansion_start():
    mitsuiMansionStart()
    sumifuMansionStart()
    tokyuMansionStart()
    misawaMansionStart()
    return "OK"

allMansionStart = all_mansion_start


@app.route(API_KEY_KILL, methods=['OPTIONS', 'POST', 'GET'])
def seriouslykill():
    # セキュリティ保護: リモートからの不正シャットダウン（DoS）を防止
    if os.getenv("ALLOW_REMOTE_SHUTDOWN", "false").lower() != "true":
        return ("Forbidden: Remote shutdown is disabled.", 403)
    func = request.environ.get('werkzeug.server.shutdown')
    if func is None:
        raise RuntimeError('Not running with the Werkzeug Server')
    func()
    return "Shutting down..."



def get_dispatch_map():
    SelectorLoader.clear_cache()

    return {
        ("sumifu", "mansion"): sumifuMansionStart,
        ("sumifu", "kodate"): sumifuKodateStart,
        ("sumifu", "tochi"): sumifuTochiStart,
        ("sumifu", "investment"): sumifuInvestKodateStart,
        ("sumifu", "invest_kodate"): sumifuInvestKodateStart,
        ("sumifu", "invest_apartment"): sumifuInvestApartmentStart,
        ("mitsui", "mansion"): mitsuiMansionStart,
        ("mitsui", "kodate"): mitsuiKodateStart,
        ("mitsui", "tochi"): mitsuiTochiStart,
        ("mitsui", "investment"): mitsuiInvestKodateStart,
        ("mitsui", "invest_kodate"): mitsuiInvestKodateStart,
        ("mitsui", "invest_apartment"): mitsuiInvestApartmentStart,
        ("tokyu", "mansion"): tokyuMansionStart,
        ("tokyu", "kodate"): tokyuKodateStart,
        ("tokyu", "tochi"): tokyuTochiStart,
        ("tokyu", "investment"): tokyuInvestKodateStart,
        ("tokyu", "invest_kodate"): tokyuInvestKodateStart,
        ("tokyu", "invest_apartment"): tokyuInvestApartmentStart,
        ("nomura", "mansion"): nomuraMansionStart,
        ("nomura", "kodate"): nomuraKodateStart,
        ("nomura", "tochi"): nomuraTochiStart,
        ("nomura", "investment"): nomuraInvestKodateStart,
        ("nomura", "invest_kodate"): nomuraInvestKodateStart,
        ("nomura", "invest_apartment"): nomuraInvestApartmentStart,
        ("misawa", "mansion"): misawaMansionStart,
        ("misawa", "kodate"): misawaKodateStart,
        ("misawa", "tochi"): misawaTochiStart,
        ("misawa", "investment"): misawaInvestStart,
        ("misawa", "invest_kodate"): misawaInvestKodateStart,
        ("misawa", "invest_apartment"): misawaInvestApartmentStart,
        ("athome", "mansion"): athomeMansionStart,
        ("athome", "kodate"): athomeKodateStart,
        ("athome", "tochi"): athomeTochiStart,
        ("athome", "invest_apartment"): athomeInvestApartmentStart,
        ("athome", "investment"): athomeInvestApartmentStart,
        ("homes", "mansion"): homesMansionStart,
        ("homes", "kodate"): homesKodateStart,
        ("homes", "tochi"): homesTochiStart,
        ("homes", "invest_apartment"): homesInvestApartmentStart,
        ("homes", "investment"): homesInvestApartmentStart,
        ("smtrc", "mansion"): smtrcMansionStart,
        ("smtrc", "kodate"): smtrcKodateStart,
        ("smtrc", "tochi"): smtrcTochiStart,
        ("smtrc", "investment"): smtrcInvestmentStart,
        ("smtrc", "invest_apartment"): smtrcInvestmentStart,
        ("sumai1", "mansion"): sumai1MansionStart,
        ("sumai1", "kodate"): sumai1KodateStart,
        ("sumai1", "tochi"): sumai1TochiStart,
        ("sumai1", "investment"): sumai1InvestmentStart,
        ("sumai1", "invest_apartment"): sumai1InvestmentStart,
        ("sekisui", "mansion"): sekisuiMansionStart,
        ("sekisui", "kodate"): sekisuiKodateStart,
        ("sekisui", "tochi"): sekisuiTochiStart,
        ("afr", "mansion"): afrMansionStart,
        ("afr", "kodate"): afrKodateStart,
        ("afr", "tochi"): afrTochiStart,
        ("mizuho", "mansion"): mizuhoMansionStart,
        ("mizuho", "kodate"): mizuhoKodateStart,
        ("mizuho", "tochi"): mizuhoTochiStart,
        ("mizuho", "investment"): mizuhoInvestmentStart,
        ("mizuho", "invest_apartment"): mizuhoInvestmentStart,
        ("odakyu", "mansion"): odakyuMansionStart,
        ("odakyu", "kodate"): odakyuKodateStart,
        ("odakyu", "tochi"): odakyuTochiStart,
        ("odakyu", "investment"): odakyuInvestmentStart,
        ("odakyu", "invest_apartment"): odakyuInvestmentStart,
        ("totate", "mansion"): totateMansionStart,
        ("totate", "kodate"): totateKodateStart,
        ("totate", "tochi"): totateTochiStart,
        ("daiwa", "mansion"): daiwaMansionStart,
        ("daiwa", "kodate"): daiwaKodateStart,
        ("daiwa", "tochi"): daiwaTochiStart,
        ("sumirin", "mansion"): sumirinMansionStart,
        ("sumirin", "kodate"): sumirinKodateStart,
        ("sumirin", "tochi"): sumirinTochiStart,
        ("sumirin", "investment"): sumirinInvestmentStart,
        ("heim", "mansion"): heimMansionStart,
        ("heim", "kodate"): heimKodateStart,
        ("heim", "tochi"): heimTochiStart,
        ("rearie", "mansion"): rearieMansionStart,
        ("rearie", "kodate"): rearieKodateStart,
        ("rearie", "tochi"): rearieTochiStart,
        ("keio", "mansion"): keioMansionStart,
        ("keio", "kodate"): keioKodateStart,
        ("keio", "tochi"): keioTochiStart,
        ("seibu", "mansion"): seibuMansionStart,
        ("seibu", "kodate"): seibuKodateStart,
        ("seibu", "tochi"): seibuTochiStart,
        ("keikyu", "mansion"): keikyuMansionStart,
        ("keikyu", "kodate"): keikyuKodateStart,
        ("keikyu", "tochi"): keikyuTochiStart,
        ("sotetsu", "mansion"): sotetsuMansionStart,
        ("sotetsu", "kodate"): sotetsuKodateStart,
        ("sotetsu", "tochi"): sotetsuTochiStart,
        ("keisei", "mansion"): keiseiMansionStart,
        ("keisei", "kodate"): keiseiKodateStart,
        ("keisei", "tochi"): keiseiTochiStart,
        ("daikyo", "mansion"): daikyoMansionStart,
        ("daikyo", "kodate"): daikyoKodateStart,
        ("daikyo", "tochi"): daikyoTochiStart,
        ("kenbiya", "mansion"): kenbiyaMansionStart,
        ("kenbiya", "kodate"): kenbiyaKodateStart,
        ("kenbiya", "tochi"): kenbiyaTochiStart,
        ("kenbiya", "invest_apartment"): kenbiyaInvestApartmentStart,
        ("kenbiya", "invest_building"): kenbiyaInvestBuildingStart,
        ("kenbiya", "investment"): kenbiyaInvestApartmentStart,
        ("ietan", "mansion"): ietanMansionStart,
        ("ietan", "kodate"): ietanKodateStart,
        ("ietan", "tochi"): ietanTochiStart,
        ("haseko", "mansion"): hasekoMansionStart,
        ("adcast", "kodate"): adcastKodateStart,
        ("adcast", "tochi"): adcastTochiStart,
        ("toho", "mansion"): tohoMansionStart,
        ("toho", "kodate"): tohoKodateStart,
        ("toho", "tochi"): tohoTochiStart,
        ("reguide", "investment"): reguideInvestmentStart,
        ("ohkuraya", "mansion"): ohkurayaMansionStart,
        ("mec", "mansion"): mecMansionStart,
        ("mec", "kodate"): mecKodateStart,
        ("mec", "tochi"): mecTochiStart,
        ("mec", "investment"): mecInvestmentStart,
        ("mec", "invest_apartment"): mecInvestmentStart,
        ("polus", "mansion"): polusMansionStart,
        ("polus", "kodate"): polusKodateStart,
        ("polus", "tochi"): polusTochiStart,
        ("century21", "mansion"): century21MansionStart,
        ("century21", "kodate"): century21KodateStart,
        ("century21", "tochi"): century21TochiStart,
        ("fukuya", "mansion"): fukuyaMansionStart,
        ("fukuya", "kodate"): fukuyaKodateStart,
        ("fukuya", "tochi"): fukuyaTochiStart,
    }


def _execute_crawl_func(func: Any, company: str, prop_type: str) -> bool:
    try:
        if inspect.iscoroutinefunction(func):
            asyncio.run(func())
        else:
            func()
        return True
    except Exception as e:
        logging.exception(f"Error during crawl task for {company} - {prop_type}: {e}")
        return False


def _count_scraped_items(company: str, prop_type: str, start_dt: datetime.datetime) -> int:
    if not apps:
        return 0
    try:
        target = prop_type.lower().replace("_", "")
        for model in apps.get_models():
            m_name = model.__name__.lower()
            if m_name.startswith(company.lower()):
                rest = m_name[len(company):]
                if rest in (target, target.replace("invest", "investment")):
                    q = Q(updateDateTime__gte=start_dt) | Q(inputDateTime__gte=start_dt) if hasattr(model, "updateDateTime") else Q(inputDateTime__gte=start_dt)
                    return model.objects.filter(q).count()
    except Exception as ce:
        logging.exception(f"Failed to count scraped items: {ce}")
    return 0


def _update_task_record(task_rec: Any, success: bool) -> None:
    if not task_rec:
        return
    task_rec.status = "COMPLETED" if success else "FAILED"
    task_rec.jobs_success = 1 if success else 0
    task_rec.jobs_failed = 0 if success else 1
    task_rec.save()


def execute_crawl_task(
    company: str,
    prop_type: str,
    execution_date: str | None = None,
    execution_id: str | None = None,
    task_index: int = 0,
    task_count: int = 1,
):
    """ディスパッチャーが払い出した実行 ID / 連番でタスク行を登録してクロールする (未指定なら単独実行 0/1)"""
    dispatch = get_dispatch_map()
    func = dispatch.get((company.lower(), prop_type.lower()))
    if not func:
        return False, 0, 0

    start_t = time.time()
    start_dt = datetime.datetime.now()
    exec_dt = datetime.datetime.strptime(execution_date, "%Y-%m-%d").date() if execution_date else datetime.date.today()
    configure_job_file_logging(company, prop_type, exec_dt.strftime("%Y%m%d"))
    set_diagnostic_job_context(company, prop_type)

    task_rec, _ = CrawlerTaskExecution.objects.update_or_create(
        execution_date=exec_dt,
        task_index=task_index,
        execution_id=execution_id or get_execution_id() or f"{STANDALONE_EXECUTION_PREFIX}{uuid.uuid4().hex}",
        defaults={"task_count": task_count, "status": "RUNNING", "jobs_assigned": 1}
    )

    success = _execute_crawl_func(func, company, prop_type)
    elapsed = int(time.time() - start_t)
    scraped_count = _count_scraped_items(company, prop_type, start_dt)
    _update_task_record(task_rec, success)
    try:
        export_job_metrics(company, prop_type, detail_cnt=scraped_count)
    except Exception as me:
        logging.warning("Failed to export metrics in execute_crawl_task: %s", me)

    return success, scraped_count, elapsed


def _dispatch_position(data: dict) -> tuple[int, int] | None:
    """ペイロードの task_index / task_count を検証して返す (0 <= task_index < task_count でなければ None)"""
    try:
        task_index = int(data.get("task_index", 0))
        task_count = int(data.get("task_count", 1))
    except (TypeError, ValueError):
        return None
    if not 0 <= task_index < task_count:
        return None
    return task_index, task_count


@app.route('/api/crawl/task', methods=['POST'])
def handle_crawl_task():
    close_old_connections()
    try:
        data = request.get_json(silent=True) or {}
        company = data.get("company", "").lower()
        prop_type = (data.get("property_type") or data.get("type") or "").lower()
        execution_date = data.get("execution_date")

        safe_company = html.escape(company)
        safe_prop_type = html.escape(prop_type)

        if not company or not prop_type:
            return jsonify({"error": "Missing company or property_type"}), 400
        position = _dispatch_position(data)
        if position is None:
            return jsonify({"error": "Invalid task_index or task_count"}), 400

        dispatch = get_dispatch_map()
        if (company, prop_type) not in dispatch:
            return jsonify({"error": f"Unknown job: {safe_company} - {safe_prop_type}"}), 404

        success, count, elapsed = execute_crawl_task(
            company,
            prop_type,
            execution_date,
            execution_id=str(data.get("execution_id") or "")[:128] or None,
            task_index=position[0],
            task_count=position[1],
        )
        if success:
            return jsonify({"status": "success", "company": safe_company, "property_type": safe_prop_type, "scraped_count": count, "elapsed_seconds": elapsed}), 200
        else:
            # Cloud Tasks 無限リトライ防止: 0件取得・パース異常・連続タイムアウト等は HTTP 200 でタスク消化
            return jsonify({"status": "failed", "company": safe_company, "property_type": safe_prop_type, "error": "Crawl execution failed"}), 200
    finally:
        close_old_connections()


def _is_other_kenbiya_cmdline(pid: int | None, cmdline: str, my_pid: int) -> bool:
    if pid is None or pid == my_pid:
        return False
    lowered = cmdline.lower()
    return "main.py" in lowered and "kenbiya" in lowered


def _has_other_kenbiya_processes_psutil(my_pid: int) -> bool | None:
    try:
        import psutil  # noqa: PLC0415
    except ImportError:
        return None
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmdline = " ".join(proc.info.get("cmdline") or ())
            if _is_other_kenbiya_cmdline(proc.info.get("pid"), cmdline, my_pid):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _has_other_kenbiya_processes() -> bool:
    """自分以外に稼働中の kenbiya main.py プロセスが存在するか判定する。"""
    my_pid = os.getpid()
    psutil_result = _has_other_kenbiya_processes_psutil(my_pid)
    if psutil_result is not None:
        return psutil_result
    try:
        import subprocess  # noqa: PLC0415

        if os.name == "nt":
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*main.py*' -and $_.CommandLine -like '*kenbiya*' } | Select-Object -ExpandProperty ProcessId",
                ],
                text=True,
                timeout=10,
            )
            return any(int(x.strip()) != my_pid for x in out.splitlines() if x.strip().isdigit())
        out = subprocess.check_output(["ps", "-eo", "pid,args"], text=True, timeout=10)
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0].isdigit() and _is_other_kenbiya_cmdline(int(parts[0]), parts[1], my_pid):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _ensure_kenbiya_proxies_ready(company: str) -> None:
    """kenbiya 起動前に KENBIYA_LIST_PROXY / KENBIYA_DETAIL_PROXY の疎通を確認し、切断中なら自動再接続する。"""
    if str(company or "").lower() != "kenbiya":
        return
    from package.utils.kenbiya_config import (  # noqa: PLC0415
        get_proxy_interface_pairs,
        get_router_password,
    )

    if not get_router_password():
        return
    try:
        from package.utils.router_controller import ensure_proxy_pppoe_up  # noqa: PLC0415

        for proxy_url, interface in get_proxy_interface_pairs():
            if proxy_url:
                ensure_proxy_pppoe_up(proxy_url, interface)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[KenbiyaPreflight] Failed to verify/reconnect PPPoE proxies: {e}")


def _release_kenbiya_pppoe_if_last_process(company: str) -> bool:
    """最後の kenbiya プロセス終了時に wan_pppoe を切断・解放する。"""
    if str(company or "").lower() != "kenbiya":
        return False
    if _has_other_kenbiya_processes():
        return False
    try:
        from package.utils.router_controller import ensure_router_pppoe_disconnected  # noqa: PLC0415

        logger.info("[KenbiyaExit] Last kenbiya crawler process exiting; disconnecting wan_pppoe...")
        ensure_router_pppoe_disconnected()
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[KenbiyaExit] Failed to disconnect wan_pppoe on exit: {e}")
        return False


if __name__ == "__main__":
    configure_logging()

    # CLI support for direct crawl execution
    args = sys.argv[1:]
    if args:
        company = ""
        prop_type = ""
        stop_time_raw = os.getenv("CRAWLER_STOP_TIME", "")
        for arg in args:
            if arg.startswith("--company="):
                company = arg.split("=")[1].lower()
            elif arg.startswith("--type="):
                prop_type = arg.split("=")[1].lower()
            elif arg.startswith("COMPANY="):
                company = arg.split("=")[1].lower()
            elif arg.startswith("TYPE="):
                prop_type = arg.split("=")[1].lower()
            elif arg.startswith("--stop-time="):
                stop_time_raw = arg.split("=", 1)[1]
            elif arg.startswith("STOP_TIME="):
                stop_time_raw = arg.split("=", 1)[1]

        dispatch = get_dispatch_map()

        func = dispatch.get((company, prop_type))

        if func:
            stop_flag_file = "stop.flag"
            # Clean up any existing stop flag
            if os.path.exists(stop_flag_file):
                try:
                    os.remove(stop_flag_file)
                except Exception:
                    pass

            # Set up signal handling globally before execution
            def handle_sigterm(signum, frame):
                try:
                    logging.info(f"Received signal {signum}, setting stop flag and forcing exit...")
                    print(f"Received signal {signum}, setting stop flag and forcing exit...", flush=True)
                    # Create stop flag for other threads/processes
                    with open(stop_flag_file, "w") as f:
                        f.write("STOP")
                finally:
                    # Force exit immediately
                    os._exit(0)

            signal.signal(signal.SIGTERM, handle_sigterm)
            signal.signal(signal.SIGINT, handle_sigterm)

            os.environ["CRAWLER_JOB_COMPANY"] = str(company).lower()
            os.environ["CRAWLER_JOB_TYPE"] = str(prop_type).lower()
            configure_job_file_logging(company, prop_type)
            set_diagnostic_job_context(company, prop_type)
            cleanup_job_diagnostic_dir(company, prop_type)
            start_container_sample_thread(interval_sec=60, service_name=f"crawler-{company}-{prop_type}")
            logger.info(f"Starting {company} {prop_type} crawl via CLI...")
            touch_file_path = os.path.join("logs", "progress", f"progress_{str(company).lower()}_{str(prop_type).lower()}.touch")
            if not os.path.exists(touch_file_path):
                touch_crawler_progress(company, prop_type)

            self_watchdog_stop = threading.Event()

            def _start_self_hang_dump_watchdog(comp_name: str, ptype_name: str, stop_event: threading.Event) -> None:
                if HANG_THRESHOLD_SEC <= 0:
                    return
                dump_threshold = max(5.0, min(max(5.0, float(HANG_THRESHOLD_SEC) - 10.0), float(HANG_THRESHOLD_SEC) * 0.75))

                def _try_dump(silent_sec: float) -> None:
                    try:
                        logger.error(
                            "[SelfWatchdog] %s_%s silent for %.1fs (threshold %.1fs); capturing in-process thread stacks & diagnostics before parent kill",
                            comp_name,
                            ptype_name,
                            silent_sec,
                            dump_threshold,
                        )
                        save_hang_diagnostic_snapshot(
                            comp_name,
                            ptype_name,
                            in_process=True,
                            reason=f"PreWatchdogSelfDump(silent={int(silent_sec)}s)",
                        )
                    except Exception as wd_err:
                        logger.warning("SelfWatchdog diagnostic dump failed: %s", wd_err)

                def _watch():
                    dumped_for_mtime = 0.0
                    start_watch_ts = time.time()
                    while not stop_event.wait(10.0):
                        mtime = get_progress_file_mtime(comp_name, ptype_name)
                        ref_ts = mtime if mtime > 0 else start_watch_ts
                        silent_sec = time.time() - ref_ts
                        if silent_sec >= dump_threshold and ref_ts != dumped_for_mtime:
                            dumped_for_mtime = ref_ts
                            _try_dump(silent_sec)

                t = threading.Thread(target=_watch, name="crawler-self-watchdog", daemon=True)
                t.start()

            _start_self_hang_dump_watchdog(company, prop_type, self_watchdog_stop)
            stop_time_obj = parse_stop_time(stop_time_raw)
            if stop_time_obj is not None:
                stop_deadline = compute_stop_deadline(stop_time_obj)
                logger.info(
                    "[StopTimeCutoff] Configured stop time %s (deadline: %s)",
                    stop_time_obj.strftime("%H:%M"),
                    stop_deadline.isoformat(),
                )

                def _handle_stop_time_reached() -> None:
                    logger.warning(
                        "[StopTimeCutoff] Reached configured stop time %s; terminating %s %s gracefully...",
                        stop_time_obj.strftime("%H:%M"),
                        company,
                        prop_type,
                    )
                    try:
                        with open(stop_flag_file, "w") as f:
                            f.write("STOP_TIME_CUTOFF")
                    except Exception:
                        pass
                    try:
                        _shutdown_local_worker_executor_nonblocking()
                    except Exception:
                        pass
                    try:
                        export_job_metrics(company, prop_type)
                    except Exception:
                        pass
                    try:
                        cleanup_crawler_progress(company, prop_type)
                    except Exception:
                        pass
                    _release_kenbiya_pppoe_if_last_process(company)
                    os._exit(0)

                start_stop_time_watchdog(stop_deadline, _handle_stop_time_reached)
            _ensure_kenbiya_proxies_ready(company)
            if company.lower() == "kenbiya":
                from package.utils.kenbiya_config import register_list_crawl_active  # noqa: PLC0415

                register_list_crawl_active()
            try:
                # If it's a co-routine function, run it with asyncio
                if inspect.iscoroutinefunction(func):
                    asyncio.run(func())
                else:
                    func()
            except SkipPropertyException as se:
                logger.warning(f"Crawl job skipped/terminated gracefully due to target site condition: {se}")
                _shutdown_local_worker_executor_nonblocking()
                try:
                    FailureReporter.record_job_failure(
                        company=company,
                        property_type=prop_type,
                        error_type=type(se).__name__,
                        error_message=str(se),
                        exit_code=0,
                        traceback_str=str(se)
                    )
                except Exception:
                    pass
                try:
                    export_job_metrics(company, prop_type, is_empty_result=True)
                except Exception:
                    pass
                self_watchdog_stop.set()
                cleanup_crawler_progress(company, prop_type)
                sys.exit(0)
            except Exception as e:
                from package.api.api import SiteCrawlAbortedException

                if isinstance(e, SiteCrawlAbortedException) and (
                    "503" in str(e) or "service unavailable" in str(e).lower()
                ):
                    logger.warning(
                        "Crawl job skipped/terminated gracefully due to target site maintenance (HTTP 503): %s",
                        e,
                    )
                    _shutdown_local_worker_executor_nonblocking()
                    try:
                        FailureReporter.record_job_failure(
                            company=company,
                            property_type=prop_type,
                            error_type=type(e).__name__,
                            error_message=str(e),
                            exit_code=0,
                            traceback_str=str(e),
                        )
                    except Exception as fre:  # noqa: BLE001
                        logger.debug("Ignoring telemetry record failure on 503 skip: %s", fre)
                    try:
                        export_job_metrics(company, prop_type, is_empty_result=True)
                    except Exception as me:  # noqa: BLE001
                        logger.debug("Ignoring metrics export failure on 503 skip: %s", me)
                    self_watchdog_stop.set()
                    cleanup_crawler_progress(company, prop_type)
                    sys.exit(0)
                tb = traceback.format_exc()
                logger.exception("Error during crawl execution")
                _shutdown_local_worker_executor_nonblocking()
                try:
                    FailureReporter.record_job_failure(
                        company=company,
                        property_type=prop_type,
                        error_type=type(e).__name__,
                        error_message=str(e),
                        exit_code=1,
                        traceback_str=tb
                    )
                except Exception as fre:  # noqa: BLE001
                    logger.warning(f"Failed to record failure telemetry: {fre}")
                sys.exit(1)
            finally:
                if company.lower() == "kenbiya":
                    from package.utils.kenbiya_config import unregister_list_crawl_active  # noqa: PLC0415

                    unregister_list_crawl_active()
                _release_kenbiya_pppoe_if_last_process(company)
            self_watchdog_stop.set()
            _shutdown_local_worker_executor_nonblocking()
            try:
                export_job_metrics(company, prop_type)
            except Exception as me:
                logger.warning(f"Failed to export job metrics on completion: {me}")
            cleanup_crawler_progress(company, prop_type)
            logger.info(f"Execution finished for {company} {prop_type}")
            sys.exit(0)
        else:
            logger.error(f"Unknown combination: company={company}, type={prop_type}")
            logger.info("Usage: python main.py --company=[sumifu|mitsui|tokyu|nomura|misawa] --type=[mansion|invest_kodate|invest_apartment|investment]")
            sys.exit(1)

    port = int(os.getenv('PORT', '8000'))
    flask_debug = os.getenv('FLASK_DEBUG', 'false').lower() in ('true', '1')
    host = os.getenv('FLASK_HOST', '0.0.0.0')
    app.run(host=host, port=port, debug=flask_debug)  # NOSONAR

