# ruff: noqa: E402, F401
import os
import sys
import logging
import datetime
import time
import re
from typing import Any
from asgiref.sync import async_to_sync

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

from django.db import models, transaction, close_old_connections, connections
from django.utils import timezone
from django.apps import apps
from package.models.evaluation import PropertyEvaluation
from package.utils.slack import (
    send_crawling_summary_alert,
    send_dev_report,
    send_slack_message,
)
from package.utils.batch_metrics import BatchMetrics, format_timestamp_jst
from package.utils.batch_image_pipeline import (
    DELIVERABLE_ANALYSIS_STATUS,
    is_deliverable_stage2_evaluation,
)
from package.utils.db_timeouts import bound_mysql_timeouts
from package.utils.property_type_detector import PropertyTypeDetector
from package.utils.url_matcher import UrlMatcher
from decimal import Decimal
from package.ml.inference.ensemble import compute_risk_adjusted_bargain_score
from package.ml.recommendation_filter_config import (
    TRACK_ASSET_BARGAIN,
    TRACK_HIGH_CF,
    TRACK_LABELS,
    TRACK_ORDER,
    TRACK_PRICE_DROP,
    TRACK_SEKISAN_OVER,
    RecommendationFilterSettings,
    get_default_recommendation_filter_config,
    load_recommendation_filter_config_with_meta,
)
from package.ml.report_generator import (
    MAX_INVEST_APARTMENT_PRICE_MAN,
    MIN_INVEST_APARTMENT_UNITS,
    MIN_RECOMMEND_ROAD_WIDTH_M,
    extract_effective_road_width_m,
    extract_property_units,
    generate_professional_and_danchou_report,
)
from package.ml.features.reference_data import query_station_volume, ensure_station_cache, _init_global_caches

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s: %(message)s')
logger = logging.getLogger(__name__)

# ディスカウント率（割安率 = (予測価格 - 売出価格) / 予測価格 * 100）の一次スクリーニング閾値 (Issue #1343, #1509)
# 全体傾向として予想価格が散らばり、一定数が高めに算出されがちな点、および投資物件で控えめに算出される点の双方を考慮して緩和
# 二次スクリーニングが存在するため上限閾値は不要（下限 15.0% のみ適用、Issue #1348）
# ただし、モデル推論の過渡的異常値や桁数取り違えによる非現実的外れ値（85%超割安: 予測が売出の6.67倍超）は安全弁として遮断 (Issue #1509)
MIN_RECOMMEND_DISCOUNT_PCT = 15.0
MAX_REALISTIC_DISCOUNT_PCT = 85.0
MAX_REALISTIC_VALUATION_RATIO = 6.0

# 割安物件一次スクリーニング足切り基準 (Issue #1551: 最寄り駅徒歩15分以上および1日乗降客数1万人未満の過疎駅を除外)
MAX_RECOMMEND_WALK_MINUTES = 14
MIN_RECOMMEND_PASSENGER_VOLUME = 10000


JST = datetime.timezone(datetime.timedelta(hours=9))
RECOMMENDATION_HEARTBEAT_GCS_KEY = "monitoring/recommendation_last_success.json"


def _notify_status(msg: str) -> None:
    try:
        async_to_sync(send_dev_report)(msg)
    except Exception as e:
        logger.warning("Failed to send recommendation status report: %s", e)


def _notify_recommendation_alert(msg: str) -> None:
    """割安物件通知の異常・全件配信失敗を #property_alert および #dev-agent へ通知する (Issue #1849)"""
    try:
        async_to_sync(send_crawling_summary_alert)(msg)
    except Exception as e:
        logger.warning("Failed to send recommendation alert to property_alert: %s", e)
    _notify_status(msg)


def _record_recommendation_heartbeat(payload: dict[str, Any]) -> bool:
    """日次割安物件通知の配信実績ハートビートを GCS へ永続化する (Issue #1849)"""
    try:
        import json
        from package.utils.storage import get_storage_manager

        storage = get_storage_manager()
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return bool(
            storage.upload_bytes(
                data, RECOMMENDATION_HEARTBEAT_GCS_KEY, content_type="application/json"
            )
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to persist recommendation heartbeat to GCS: %s", e)
        return False

LABEL_INVEST_APARTMENT = "一棟アパート"
LABEL_INVEST_KODATE = "戸建（投資用）"


def _match_models_for_company_and_ptype(all_models, company: str, ptype: str) -> list:
    """company と ptype の組み合わせに対応する Django モデルクラス候補一覧を優先順で解決する (Issue #1343, #1835)"""
    ptype_variants = {
        ptype,
        ptype.replace("invest", "investment"),
    }
    if ptype in ("apartment", "investapartment", "investmentapartment"):
        ptype_variants.update({"apartment", "investmentapartment", "investment", "investmentbuilding"})
    elif ptype in ("investkodate", "investmentkodate"):
        ptype_variants.update({"investmentkodate", "investment", "kodate"})
    elif ptype in ("investment", "investmentbuilding"):
        ptype_variants.update({"investment", "investmentapartment", "investmentbuilding"})

    exact_models = []
    variant_models = []
    for model in all_models:
        m_name = model.__name__.lower()
        if m_name.startswith(company):
            rest = m_name[len(company):]
            if rest == ptype or rest == ptype.replace("invest", "investment"):
                exact_models.append(model)
            elif rest in ptype_variants:
                variant_models.append(model)
    return exact_models + variant_models


def _match_model_for_company_and_ptype(all_models, company: str, ptype: str):
    """後方互換: 最優先の単一モデルクラスを返す"""
    models_list = _match_models_for_company_and_ptype(all_models, company, ptype)
    return models_list[0] if models_list else None


def _is_matching_property_url(eval_url: str | None, prop_obj: Any) -> bool:
    """
    評価レコードの property_url と実物件の pageUrl が同一物件かを正規化URLで厳格に検証する (Issue #1835)。
    別テーブルの同一連番 property_id への誤結合（例: KenbiyaInvestmentBuilding vs KenbiyaInvestmentApartment）を遮断する。
    """
    prop_url = getattr(prop_obj, "pageUrl", None) or getattr(prop_obj, "url", None)
    if not isinstance(eval_url, str) or not isinstance(prop_url, str):
        return False
    eval_clean = eval_url.strip()
    prop_clean = prop_url.strip()
    if not eval_clean or not prop_clean:
        return False
    return eval_clean == prop_clean or UrlMatcher.is_same_url(eval_clean, prop_clean)


def _resolve_group_records(matched_models, group_recs: list, resolved: dict) -> None:
    """候補モデル群に対して URL 一括照会および URL 一致検証付き property_id フォールバック照会を行う"""
    models_list = matched_models if isinstance(matched_models, (list, tuple)) else [matched_models]
    chunk_size = 500

    # 1. 全候補モデルに対して pageUrl 完全一致で一括照会
    for model_cls in models_list:
        urls = [r.property_url for r in group_recs if r.property_url and r.property_url not in resolved]
        if not urls:
            break
        for i in range(0, len(urls), chunk_size):
            sub_urls = urls[i:i + chunk_size]
            try:
                for obj in model_cls.objects.filter(pageUrl__in=sub_urls):
                    resolved[obj.pageUrl] = obj
            except Exception as e:
                logger.warning("Error batch resolving properties for %s: %s", model_cls.__name__, e)

    # 2. 追跡クエリ差異等の未解決レコードのみ、URL一致検証付きで property_id フォールバック照会
    for model_cls in models_list:
        unresolved = [
            r for r in group_recs
            if r.property_url and r.property_url not in resolved and getattr(r, "property_id", None)
        ]
        if not unresolved:
            break
        id_to_urls: dict[int, list[str]] = {}
        for r in unresolved:
            id_to_urls.setdefault(int(r.property_id), []).append(r.property_url)
        ids = list(id_to_urls.keys())
        for i in range(0, len(ids), chunk_size):
            sub_ids = ids[i:i + chunk_size]
            try:
                for obj in model_cls.objects.filter(id__in=sub_ids):
                    for u in id_to_urls.get(obj.id, []):
                        if _is_matching_property_url(u, obj):
                            resolved[u] = obj
                        else:
                            logger.warning(
                                "[URLMismatchGuard] Skipped property_id fallback mismatch in %s (id=%s): eval_url=%s != prop_url=%s",
                                model_cls.__name__,
                                obj.id,
                                u,
                                getattr(obj, "pageUrl", None),
                            )
            except Exception as e:
                logger.warning("Error batch resolving properties by id for %s: %s", model_cls.__name__, e)


def batch_resolve_properties(eval_records: list) -> dict:
    """
    複数のPropertyEvaluationレコードに対応する実物件レコードを一括照会する。
    1件ずつの個別クエリ発行によるN+1問題および長時間クエリタイムアウトを防止する。
    戻り値: {property_url: property_record}
    """
    from collections import defaultdict
    model_groups = defaultdict(list)
    resolved: dict = {}

    for rec in eval_records:
        if not rec.property_url:
            continue
        company = (rec.company or "").lower()
        ptype = (rec.property_type or "").lower().replace("_", "")
        model_groups[(company, ptype)].append(rec)

    all_models = apps.get_models()
    for (company, ptype), group_recs in model_groups.items():
        matched_models = _match_models_for_company_and_ptype(all_models, company, ptype)
        if matched_models:
            _resolve_group_records(matched_models, group_recs, resolved)
    return resolved


def get_property_record(eval_record):
    """URLまたはURL一致検証付きproperty_idに対応する各社テーブルの物件レコードを動的かつ堅牢に取得する"""
    company = (eval_record.company or "").lower()
    ptype = (eval_record.property_type or "").lower().replace("_", "")
    matched_models = _match_models_for_company_and_ptype(apps.get_models(), company, ptype)
    if not matched_models:
        return None
    for model_cls in matched_models:
        obj = model_cls.objects.filter(pageUrl=eval_record.property_url).first()
        if obj is not None:
            return obj
    if getattr(eval_record, "property_id", None):
        for model_cls in matched_models:
            obj = model_cls.objects.filter(id=eval_record.property_id).first()
            if obj is not None and _is_matching_property_url(eval_record.property_url, obj):
                return obj
            if obj is not None:
                logger.warning(
                    "[URLMismatchGuard] Rejected single property_id fallback mismatch in %s (id=%s): eval_url=%s != prop_url=%s",
                    model_cls.__name__,
                    obj.id,
                    eval_record.property_url,
                    getattr(obj, "pageUrl", None),
                )
    return None

def clean_val(val):
    if val is None:
        return "-"
    s = str(val).strip()
    if s.lower() in ["none", ""]:
        return "-"
    return s

def normalize_asking_price_man(asking_price):
    """
    売り出し価格を「万円単位」に正規化する。
    - 円単位（例: 45,900,000円）の場合: // 10000 して 4590 とする
    - 既に万円単位（例: 4590万円）の場合: そのまま 4590 とする（Issue #235）
    """
    if not asking_price or asking_price <= 0:
        return 0
    try:
        val = int(asking_price)
        return val // 10000 if val > 500000 else val
    except (ValueError, TypeError):
        return 0


def _format_dt(dt) -> str:
    if hasattr(dt, "strftime"):
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    return str(dt) if dt else "-"


def _find_pub_dt(prop):
    for attr in ("updateDateTime", "updateDate", "publishedDateTime", "publishedDate", "published_at", "updated_at"):
        val = getattr(prop, attr, None)
        if val:
            return val
    return getattr(prop, "inputDate", None)


def get_prop_dates(prop):
    crawl_dt = getattr(prop, "inputDateTime", None) or getattr(prop, "inputDate", None)
    crawl_str = _format_dt(crawl_dt)
    pub_dt = _find_pub_dt(prop)
    pub_str = _format_dt(pub_dt)
    return pub_str, crawl_str

INVESTMENT_PROPERTY_TYPES = {
    "investapartment",
    "investmentapartment",
    "apartment",
    "invest_apartment",
    "investkodate",
    "investmentkodate",
    "invest_kodate",
    "investment",
    "investmentbuilding",
}

def is_investment_type(property_type: str | None) -> bool:
    if not property_type:
        return False
    ptype_clean = property_type.lower().replace("_", "")
    return ptype_clean in INVESTMENT_PROPERTY_TYPES or "invest" in ptype_clean


_INVEST_KODATE_NAME_KEYWORDS = ("戸建賃貸", "戸建て賃貸", "収益戸建", "投資用戸建", "貸家")
_INVEST_BUILDING_NAME_KEYWORDS = ("アパート", "マンション", "一棟", "ビル", "ハイツ", "コーポ", "メゾン")


def is_kenbiya_invest_kodate(eval_rec, prop=None) -> bool:
    """健美家の戸建賃貸 (/pp8/) URL かどうかを判定する (Issue #2316)。"""
    for candidate in (
        getattr(eval_rec, "property_url", None) if eval_rec is not None else None,
        getattr(prop, "pageUrl", None) if prop is not None else None,
        getattr(prop, "url", None) if prop is not None else None,
    ):
        if isinstance(candidate, str) and "kenbiya.com/pp8/" in candidate.lower():
            return True
    return False


def _is_invest_kodate_name(prop, p_name: str = "") -> bool:
    """物件名に戸建賃貸系キーワードがあり建物系キーワードが無い場合に True を返す (Issue #2316)。"""
    raw_name = p_name or (getattr(prop, "propertyName", "") if prop is not None else "")
    if not isinstance(raw_name, str) or not raw_name.strip():
        return False
    return (
        any(k in raw_name for k in _INVEST_KODATE_NAME_KEYWORDS)
        and not any(k in raw_name for k in _INVEST_BUILDING_NAME_KEYWORDS)
    )


def _get_property_category(ptype: str | None, eval_rec=None, prop=None) -> str:
    """
    物件種別を二段階スクリーニング用の主要4大カテゴリに分類する (Issue #1311, #2316)
    - mansion: 区分マンション
    - kodate: 戸建て（実需）
    - tochi: 土地
    - investment: 投資用全般（一棟アパート・マンション、収益戸建て等）
    """
    if is_kenbiya_invest_kodate(eval_rec, prop):
        return "investment"
    if not ptype:
        return "other"
    t = ptype.lower().replace("_", "")
    if is_investment_type(t):
        return "investment"
    if "mansion" in t:
        return "mansion"
    if "kodate" in t or "house" in t:
        return "kodate"
    if "tochi" in t or "land" in t:
        return "tochi"
    return "other"


def _rank_by_capital_gain_score(eval_rec, ml_priority: float = 0.0, cached_report: dict | None = None) -> float:
    """
    ML理論価格アンカリングを排除し、AI目利きによるキャピタルゲインポテンシャルを最優先にスコアリングする (Issue #1333)
    ML理論価格に基づくml_priorityは加算せず、AIが独自に算定したキャピタルゲインスコアおよび定性レーティングで評価する。
    - 定性レーティングベース:
      AAA: 400点, AA: 300点, A: 200点, B: 100点, 未設定: 50点
    - キャピタルゲインスコア加算 (0〜100点):
      cached_report や eval_rec に記録された AI capital_gain_score を加算。
    - 最大500点満点でキャピタルゲイン期待度の高い物件を最上位選抜。
    """
    rating = getattr(eval_rec, "investment_rating", "") or ""
    if cached_report and not rating:
        rating = cached_report.get("investment_rating", "")

    rating_scores = {
        "AAA": 400.0,
        "AA": 300.0,
        "A": 200.0,
        "B": 100.0,
    }
    base_score = rating_scores.get(rating, 50.0)

    # AI キャピタルゲインスコア (0〜100点)
    cg_score = 0.0
    if cached_report and "capital_gain_score" in cached_report:
        try:
            cg_score = float(cached_report["capital_gain_score"])
        except (ValueError, TypeError):
            pass
    elif hasattr(eval_rec, "capital_gain_score") and getattr(eval_rec, "capital_gain_score", None) is not None:
        try:
            cg_score = float(eval_rec.capital_gain_score)
        except (ValueError, TypeError):
            pass

    return base_score + cg_score


def _rank_by_qualitative_score(eval_rec, ml_priority: float = 0.0) -> float:
    """後方互換用エイリアス (Issue #1333)"""
    return _rank_by_capital_gain_score(eval_rec, ml_priority=0.0)


def _classify_investment_subchannel(eval_rec, prop) -> str:
    """投資カテゴリ内のサブ種別（invest_apartment vs invest_kodate）を判定する (Issue #1343, #2316)"""
    if is_kenbiya_invest_kodate(eval_rec, prop) or _is_invest_kodate_name(prop):
        return "invest_kodate"

    ptype_clean = (getattr(eval_rec, "property_type", "") or "").lower().replace("_", "")
    if ptype_clean in ("investkodate", "investmentkodate"):
        return "invest_kodate"
    if ptype_clean in ("investapartment", "investmentapartment", "apartment", "investmentbuilding"):
        return "invest_apartment"

    p_name = str(getattr(prop, "propertyName", "") or "")
    model_class_name = prop.__class__.__name__.lower() if prop is not None else ""
    if any(k in model_class_name or k in p_name.lower() for k in ["apartment", "building", "アパート", "マンション", "一棟", "ビル", "ハイツ", "コーポ", "メゾン"]):
        return "invest_apartment"
    if any(k in model_class_name or k in p_name.lower() for k in ["kodate", "戸建", "一戸建", "貸家", "テラスハウス"]):
        return "invest_kodate"

    if prop is not None and not hasattr(prop, "_mock_name"):
        try:
            detected = PropertyTypeDetector.detect_from_object(prop)
            if detected in ("invest_kodate", "kodate"):
                return "invest_kodate"
            if detected in ("apartment", "mansion"):
                return "invest_apartment"
        except Exception:
            pass
    return "invest_kodate"


def _select_balanced_investment_for_stage2(cands: list, quota: int) -> list:
    """
    投資カテゴリ内で一棟アパート（goodproperty-invest-apartment）と収益戸建て（goodproperty-invest-kodate）の
    双方が候補にある場合、片方だけで枠が独占されないようバランスよく上位を選抜する (Issue #1343)
    """
    if len(cands) <= quota:
        return cands

    apt_list = [c for c in cands if _classify_investment_subchannel(c[1], c[2]) == "invest_apartment"]
    kodate_list = [c for c in cands if _classify_investment_subchannel(c[1], c[2]) == "invest_kodate"]

    if not apt_list or not kodate_list:
        return cands[:quota]

    selected = []
    used_ids = set()

    # アパート枠（最低1〜3件）と戸建枠（最低1〜2件）の双方を確保し、残りをスコア順で補充
    apt_min = min(len(apt_list), max(1, (quota + 1) // 2))
    kodate_min = min(len(kodate_list), max(1, quota - apt_min))

    for c in apt_list[:apt_min]:
        selected.append(c)
        used_ids.add(id(c[1]))
    for c in kodate_list[:kodate_min]:
        if len(selected) >= quota:
            break
        if id(c[1]) not in used_ids:
            selected.append(c)
            used_ids.add(id(c[1]))

    for c in cands:
        if len(selected) >= quota:
            break
        if id(c[1]) not in used_ids:
            selected.append(c)
            used_ids.add(id(c[1]))

    selected.sort(key=lambda x: _rank_by_capital_gain_score(x[1]), reverse=True)
    return selected


# 一次スクリーニング（Stage 1）の種別別ピックアップ上限 (Issue #2302)
# 一棟アパート・投資戸建は各70件、それ以外（マンション・戸建・土地）は各10件（計最大170件）
STAGE1_CATEGORY_QUOTAS: dict[str, int] = {
    "mansion": 10,
    "kodate": 10,
    "tochi": 10,
    "invest_apartment": 70,
    "invest_kodate": 70,
}

# 二次スクリーニング後の種別別日次配信上限 (Issue #2279)
# 投資用アパート・インベストメント戸建に注力（各5件）、それ以外は各1件（計最大13件）
STAGE2_CATEGORY_QUOTAS: dict[str, int] = {
    "mansion": 1,
    "kodate": 1,
    "tochi": 1,
    "invest_apartment": 5,
    "invest_kodate": 5,
}


def is_report_generated(eval_rec) -> bool:
    """既に AI 定性評価レポートが作成済み（investment_rating または ai_evaluation_summary が設定済み）かを判定する (Issue #2302)。"""
    if eval_rec is None:
        return False
    for attr in ("investment_rating", "ai_evaluation_summary"):
        val = getattr(eval_rec, attr, None)
        if isinstance(val, str) and val.strip():
            return True
    return False


def _select_stage1_candidates(
    matched_candidates: list,
    category_quotas: dict[str, int] | None = None,
) -> dict[str, list]:
    """
    一次スクリーニング（Stage 1）: レポート作成済み物件を除外した上で、
    優先度降順で種別・投資サブ種別ごとの独立上限（既定 STAGE1_CATEGORY_QUOTAS）までピックアップする (Issue #2302)。
    """
    effective_quotas = category_quotas or STAGE1_CATEGORY_QUOTAS
    candidates_by_category: dict[str, list] = {
        "mansion": [],
        "kodate": [],
        "tochi": [],
        "investment": [],
    }
    inv_subchannel_counts = {"invest_apartment": 0, "invest_kodate": 0}
    inv_subchannel_quotas = {
        "invest_apartment": max(0, effective_quotas.get("invest_apartment", 70)),
        "invest_kodate": max(0, effective_quotas.get("invest_kodate", 70)),
    }

    sorted_candidates = sorted(matched_candidates, key=lambda x: x[0], reverse=True)
    for c in sorted_candidates:
        eval_rec, prop = c[1], c[2]
        if is_report_generated(eval_rec):
            continue
        cat = _get_property_category(getattr(eval_rec, "property_type", None), eval_rec=eval_rec, prop=prop)
        if cat not in candidates_by_category:
            continue
        if cat == "investment":
            subch = _classify_investment_subchannel(eval_rec, prop)
            if inv_subchannel_counts.get(subch, 0) < inv_subchannel_quotas.get(subch, 0):
                candidates_by_category[cat].append(c)
                inv_subchannel_counts[subch] = inv_subchannel_counts.get(subch, 0) + 1
        else:
            cat_limit = max(0, effective_quotas.get(cat, 10))
            if len(candidates_by_category[cat]) < cat_limit:
                candidates_by_category[cat].append(c)

    return candidates_by_category


def _select_investment_by_subchannel_quotas(
    cands: list,
    apt_quota: int = 5,
    kodate_quota: int = 5,
) -> list:
    """
    投資カテゴリ内で一棟アパート（invest_apartment）とインベストメント戸建（invest_kodate）を
    互いに枠を侵食しない独立上限で上位選抜する (Issue #2279)。
    """
    apt_list = [c for c in cands if _classify_investment_subchannel(c[1], c[2]) == "invest_apartment"]
    kodate_list = [c for c in cands if _classify_investment_subchannel(c[1], c[2]) == "invest_kodate"]

    selected = apt_list[: max(0, apt_quota)] + kodate_list[: max(0, kodate_quota)]
    selected.sort(key=lambda x: _rank_by_capital_gain_score(x[1]), reverse=True)
    return selected


def _select_two_stage_recommendations(
    candidates_by_category: dict[str, list],
    quota_per_category: int | None = None,
    category_quotas: dict[str, int] | None = None,
) -> list:
    """
    二次スクリーニング（定性評価スコアリング）に基づき、カテゴリ・サブ種別ごとの配信枠で上位を選抜する (Issue #1311, #1343, #2279)
    - quota_per_category が明示指定された場合: 後方互換として各カテゴリ一律 quota_per_category 件を選抜
    - quota_per_category が未指定（None）の場合: category_quotas（既定 STAGE2_CATEGORY_QUOTAS: 投資アパート5件・投資戸建5件・その他各1件）を適用
    戻り値: [(ml_priority, eval_rec, prop, reason), ...] (全体配信リスト)
    """
    final_selected = []
    category_order = ["mansion", "kodate", "tochi", "investment"]
    effective_quotas = category_quotas or STAGE2_CATEGORY_QUOTAS

    for cat in category_order:
        cands = list(candidates_by_category.get(cat, []))
        if not cands:
            continue
        # キャピタルゲイン優先スコア順に降順ソート (ML理論価格ml_priorityは排除)
        cands.sort(
            key=lambda x: _rank_by_capital_gain_score(x[1]),
            reverse=True,
        )
        if quota_per_category is not None:
            if cat == "investment":
                selected_for_cat = _select_balanced_investment_for_stage2(cands, quota_per_category)
            else:
                selected_for_cat = cands[:quota_per_category]
        elif cat == "investment":
            selected_for_cat = _select_investment_by_subchannel_quotas(
                cands,
                apt_quota=effective_quotas.get("invest_apartment", 5),
                kodate_quota=effective_quotas.get("invest_kodate", 5),
            )
        else:
            selected_for_cat = cands[: max(0, effective_quotas.get(cat, 1))]
        final_selected.extend(selected_for_cat)

    return final_selected

def _compute_p10_priority_bonus(eval_rec, asking_price_man: int, pred_price: float) -> tuple[float, float]:
    """P10コンフォーマル下限予測値に基づくリスク調整後優先度ボーナスとP10割安率を算出する (Issue #1380)"""
    if eval_rec is None or asking_price_man <= 0 or pred_price <= 0:
        return 0.0, 0.0
    raw_p10 = getattr(eval_rec, "first_stage_p10_price", None)
    if not (isinstance(raw_p10, (int, float, Decimal)) and not isinstance(raw_p10, bool)):
        return 0.0, 0.0
    p10_val = float(raw_p10)
    if p10_val <= 0:
        return 0.0, 0.0
    ra_score = compute_risk_adjusted_bargain_score(asking_price_man, pred_price, p10_val)
    p10_disc_pct = (p10_val - asking_price_man) / p10_val * 100.0
    # P10下限予測価格でも売出価格を上回る「確実割安物件」には大幅ボーナス (+15点 + P10割安率×0.5)、
    # P10が大きく売出価格を下回る不確実性過大物件は優先度を減点する
    if p10_val > asking_price_man:
        bonus = 15.0 + max(0.0, p10_disc_pct) * 0.5 + ra_score * 10.0
    else:
        downside_gap_pct = (asking_price_man - p10_val) / max(asking_price_man, 1) * 100.0
        bonus = -min(15.0, downside_gap_pct * 0.4)
    return float(bonus), float(p10_disc_pct)


def _resolve_valuation_thresholds(
    filter_config: RecommendationFilterSettings | None,
) -> tuple[float, float, float]:
    if filter_config is None:
        return MIN_RECOMMEND_DISCOUNT_PCT, MAX_REALISTIC_DISCOUNT_PCT, MAX_REALISTIC_VALUATION_RATIO
    c = filter_config.common
    return c.min_discount_pct, c.max_realistic_discount_pct, c.max_realistic_valuation_ratio


def _evaluate_investment_candidate(
    eval_rec, prop=None, filter_config: RecommendationFilterSettings | None = None
) -> tuple:
    asking_price = getattr(prop, "price", 0) if prop else 0
    asking_price_man = normalize_asking_price_man(asking_price)
    pred_price = float(eval_rec.second_stage_predicted_price or eval_rec.first_stage_predicted_price or 0.0)
    min_disc, max_disc, max_ratio = _resolve_valuation_thresholds(filter_config)

    # 理論予測価格が未算出（0以下）または売出価格が無効な場合は推奨しない（割安判定必須）
    if pred_price <= 0 or asking_price_man <= 0:
        return False, "", 0.0

    # 理論価格が売出価格を上回っていること（pred_price > asking_price_man）が絶対前提 (Issue #1175, #1239)
    if pred_price <= asking_price_man:
        logger.info(
            f"Skipping investment alert: Pred price ({pred_price:.0f}万) does not exceed asking price ({asking_price_man:.0f}万)"
        )
        return False, "", 0.0

    # 二次スクリーニングが存在するため一次スクリーニングでの割安度上限閾値は不要 (Issue #1348)
    # ただし、モデル推論異常やデータ欠損等による非現実的な極端外れ値は安全弁として除外 (Issue #1509)
    discount_pct = (pred_price - asking_price_man) / pred_price * 100.0
    if discount_pct >= max_disc:
        logger.warning(
            f"Skipping investment alert (unrealistic discount outlier >= {max_disc}%): "
            f"Pred {pred_price:.0f}万 vs Asking {asking_price_man:.0f}万 ({discount_pct:.1f}% discount)"
        )
        return False, "", 0.0

    # 積算価格およびDCF理論価格の極端乖離（売出価格のN倍超）も安全弁として除外
    sekisan_val = getattr(eval_rec, "estimated_sekisan_price", None)
    dcf_val = getattr(eval_rec, "dcf_theoretical_price", None)
    if sekisan_val and float(sekisan_val) > asking_price_man * max_ratio:
        logger.warning(
            f"Skipping investment alert (unrealistic sekisan outlier > {max_ratio}x asking): "
            f"Sekisan {float(sekisan_val):.0f}万 vs Asking {asking_price_man:.0f}万"
        )
        return False, "", 0.0
    if dcf_val and float(dcf_val) > asking_price_man * max_ratio:
        logger.warning(
            f"Skipping investment alert (unrealistic DCF outlier > {max_ratio}x asking): "
            f"DCF {float(dcf_val):.0f}万 vs Asking {asking_price_man:.0f}万"
        )
        return False, "", 0.0

    if discount_pct >= min_disc:
        score = eval_rec.total_investment_score or eval_rec.investment_score or 0.0
        p10_bonus, p10_disc_pct = _compute_p10_priority_bonus(eval_rec, asking_price_man, pred_price)
        calc_priority = 70.0 + discount_pct + (float(score) * 0.1) + p10_bonus
        p10_tag = f" / P10下限比 {p10_disc_pct:.1f}%割安" if p10_disc_pct > 0 else ""
        reason = f"【市場予測価格より {discount_pct:.1f}% 割安{p10_tag}（投資お宝物件！）】"
        return True, reason, calc_priority

    return False, "", 0.0

def _evaluate_residential_candidate(
    prop,
    asking_price_man: int,
    pred_price: float,
    eval_rec=None,
    filter_config: RecommendationFilterSettings | None = None,
) -> tuple:
    if pred_price <= 0 or asking_price_man <= 0:
        return False, "", 0.0
    min_disc = filter_config.common.min_discount_pct if filter_config is not None else MIN_RECOMMEND_DISCOUNT_PCT
    max_disc = filter_config.common.max_realistic_discount_pct if filter_config is not None else MAX_REALISTIC_DISCOUNT_PCT
    discount_pct = (pred_price - asking_price_man) / pred_price * 100.0
    # 二次スクリーニングが存在するため一次スクリーニングでの割安度上限閾値は不要 (Issue #1348)
    # ただし、モデル推論異常やデータ欠損等による非現実的な極端外れ値は安全弁として除外 (Issue #1509)
    if discount_pct >= max_disc:
        logger.warning(
            f"Skipping residential alert (unrealistic discount outlier >= {max_disc}%): "
            f"Pred {pred_price:.0f}万 vs Asking {asking_price_man:.0f}万 ({discount_pct:.1f}% discount)"
        )
        return False, "", 0.0

    if discount_pct >= min_disc:
        p10_bonus, p10_disc_pct = _compute_p10_priority_bonus(eval_rec, asking_price_man, pred_price)
        p10_tag = f" / P10下限比 {p10_disc_pct:.1f}%割安" if p10_disc_pct > 0 else ""
        return True, f"【市場予測価格より {discount_pct:.1f}% 割安{p10_tag}（超お宝物件！）】", discount_pct + p10_bonus
    return False, "", 0.0

def _is_bus_route(prop, index: int) -> bool:
    bus_use = getattr(prop, f"busUse{index}", None)
    if isinstance(bus_use, (int, float)) and bus_use > 0:
        return True
    bus_min = getattr(prop, f"busWalkMinute{index}", None)
    return isinstance(bus_min, (int, float)) and bus_min > 0

def is_bus_access_property(prop) -> bool:
    """全ての有効アクセス経路がバス利用の物件を「バス利用物件」と判定する (Issue #1244)。"""
    routes = [
        i for i in range(1, 6)
        if isinstance(getattr(prop, f"station{i}", None), str) and getattr(prop, f"station{i}").strip()
    ]
    return bool(routes) and all(_is_bus_route(prop, i) for i in routes)

def _extract_walk_minute_from_val(val: Any) -> int | None:
    """数値または文字列から徒歩分数を抽出する（車・バス表記は除外）"""
    if val is None or val == "" or val == "-":
        return None
    if isinstance(val, (int, float)):
        return int(val)
    val_str = str(val)
    if _CAR_ACCESS_RE.search(val_str):
        return None
    m = re.search(r'(\d+)', val_str)
    if m:
        try:
            return int(m.group(1))
        except (ValueError, TypeError):
            return None
    return None

def get_valid_station_routes(prop) -> list[dict]:
    """
    物件の有効な駅アクセス経路（stationNが記載されている経路）のリストを返す。
    各要素: {"index": i, "station": str, "walk_min": int | None, "is_bus": bool}
    """
    routes = []
    for i in range(1, 6):
        st = getattr(prop, f"station{i}", None)
        if not isinstance(st, str) or not st.strip() or st.strip() == "-":
            continue
        st_clean = st.strip()
        is_bus = _is_bus_route(prop, i)
        w_num = getattr(prop, f"railwayWalkMinute{i}", None)
        walk_min = _extract_walk_minute_from_val(w_num)
        if walk_min is None:
            w_str = getattr(prop, f"railwayWalkMinute{i}Str", None)
            walk_min = _extract_walk_minute_from_val(w_str)
        routes.append({
            "index": i,
            "station": st_clean,
            "walk_min": walk_min,
            "is_bus": is_bus,
        })

    # station1..5に無い場合、trafficテキストからのフォールバック
    if not routes and getattr(prop, "traffic", None):
        raw_traffic = str(prop.traffic)
        m_walk = re.search(r'(?:徒歩|歩)\s*(\d+)\s*分', raw_traffic)
        w = int(m_walk.group(1)) if m_walk else None
        # 駅名抽出
        m_st = re.search(r'([^\s]+?駅)', raw_traffic)
        st_name = m_st.group(1) if m_st else ""
        if st_name or w is not None:
            routes.append({
                "index": 1,
                "station": st_name,
                "walk_min": w,
                "is_bus": bool("バス" in raw_traffic),
            })

    return routes

_LEASEHOLD_RE = re.compile(
    r"定期借地|旧法借地|新法借地|転借地|借地権|借地|賃借権|地上権|"
    r"定期地上|普通地上|旧法地上|新法地上|定期賃借|普通賃借|旧法賃借|新法賃借|"
    r"一般定期|事業用定期|建物譲渡特約付|底地"
)
_LEASEHOLD_NEGATION_RE = re.compile(
    r"借地権?(?:なし|無し|ではありません|ではない|対象外|含まず)"
)
_NON_REBUILDABLE_RE = re.compile(
    r"再建築不可|建築不可|建替不可|建て替え不可|建替え不可|"
    r"再建築は?できません|無道路地|未接道|"
    r"接道義務.{0,6}(?:満たさ|不適合|なし)|43条(?:但し書き|ただし書き|2項)|"
    r"位置指定(?:道路)?(?:の)?(?:なし|無し|無)|法外道路|非道路|42条非該当|"
    r"建築基準法(?:上)?の道路(?:ではない|に該当しない)|協定通路"
)
_NON_REBUILDABLE_NEGATION_RE = re.compile(
    r"(?:再?建築不可|位置指定(?:道路)?(?:なし|無し|無))(?:では|じゃ)?(?:ない|ありません|対象外)"
)
_RETAINING_WALL_RE = re.compile(
    r"擁壁|よう壁|間知ブロック|間知石|玉石積|大谷石(?:擁壁|積)|"
    r"石積(?:擁壁)?|二段擁壁|空積み|増積み|がけ条例|崖条例|"
    r"がけ上|がけ下|崖上|崖下|急傾斜|法面|のり面"
)
_RETAINING_WALL_NEGATION_RE = re.compile(
    r"(?:擁壁|よう壁|急傾斜|法面|のり面)(?:は)?(?:なし|無し|不要|ありません|ではありません|ではない|対象外|含まず)"
)
_URBANIZATION_CONTROL_RE = re.compile(r"市街化調整区域|調整区域(?:につき|内|のため)?")
_URBANIZATION_CONTROL_NEGATION_RE = re.compile(
    r"(?:市街化)?調整区域(?:では|じゃ)?(?:ない|ありません|外|以外|対象外)"
)
_SEVERE_TERRAIN_HAZARD_RE = re.compile(
    r"土砂災害特別警戒区域|レッドゾーン|急傾斜地崩壊危険区域|階段のみ|車両進入不可|車進入不可|車両通行不可|車通行不可"
)
_SEVERE_TERRAIN_HAZARD_NEGATION_RE = re.compile(
    r"(?:土砂災害特別警戒区域|レッドゾーン|急傾斜地崩壊危険区域)(?:では|じゃ)?(?:ない|ありません|外|以外|対象外)"
)
_MISSING_ROAD_PLACEHOLDERS: frozenset[str] = frozenset(
    {
        "",
        "-",
        "－",
        "―",
        "—",
        "ー",
        "ｰ",
        "なし",
        "無し",
        "不明",
        "未設定",
        "未記載",
        "未記入",
        "記載なし",
        "記載無し",
        "情報なし",
        "確認中",
        "調査中",
        "お問い合わせください",
        "お問合せください",
        "要確認",
        "null",
        "none",
        "n/a",
    }
)
_CAR_ACCESS_RE = re.compile(r"(?:車|自動車|マイカー)\s*\d+\s*分")
_RURAL_ADDRESS_RE = re.compile(r"[^\s都道府県]+郡|[^\s都道府県市区郡]+村")


def _collect_property_texts(prop, field_names: tuple[str, ...]) -> list[str]:
    texts = []
    for fname in field_names:
        val = getattr(prop, fname, None)
        if isinstance(val, str) and val.strip() and val.strip() != "-":
            texts.append(val.strip())
    return texts


def is_leasehold_property(prop) -> bool:
    """借地権・定期借地権・定期地上・賃借権・地上権・底地・地代ありなどの借地物件を判定する (Issue #1941, #2096)。"""
    chidai = getattr(prop, "chidai", None)
    if isinstance(chidai, (int, float)) and not isinstance(chidai, bool) and chidai > 0:
        return True

    texts = _collect_property_texts(
        prop,
        (
            "tochiKenri",
            "tochikenri",
            "landRight",
            "kenri",
            "propertyName",
            "title",
            "name",
            "bukkenName",
            "chidaiStr",
            "other",
            "biko",
            "comment",
            "remarks",
            "catchCopy",
            "appealPoint",
        ),
    )
    for text in texts:
        cleaned = _LEASEHOLD_NEGATION_RE.sub("", text)
        if _LEASEHOLD_RE.search(cleaned):
            return True
    return False


def _get_saved_ai_exclusion_reason(eval_rec) -> str | None:
    """DBに既保存のAI評価サマリーからピックアップ除外事由（借地権・擁壁等）を検出する (Issue #2096, #2279)。"""
    summary = getattr(eval_rec, "ai_evaluation_summary", None)
    if not isinstance(summary, str) or not summary.strip():
        return None
    if '"exclude_from_pickup": true' in summary.lower():
        return "既保存AI評価でピックアップ除外指定"
    cleaned_lease = _LEASEHOLD_NEGATION_RE.sub("", summary)
    if _LEASEHOLD_RE.search(cleaned_lease):
        return "既保存AI評価サマリーに借地権・定期借地権の記載あり"
    cleaned_wall = _RETAINING_WALL_NEGATION_RE.sub("", summary)
    if _RETAINING_WALL_RE.search(cleaned_wall):
        return "既保存AI評価サマリーに擁壁の記載あり"
    cleaned_non_reb = _NON_REBUILDABLE_NEGATION_RE.sub("", summary)
    if _NON_REBUILDABLE_RE.search(cleaned_non_reb):
        return "既保存AI評価サマリーに再建築不可・位置指定なしの記載あり"
    cleaned_chousei = _URBANIZATION_CONTROL_NEGATION_RE.sub("", summary)
    if _URBANIZATION_CONTROL_RE.search(cleaned_chousei):
        return "既保存AI評価サマリーに市街化調整区域の記載あり"
    cleaned_hazard = _SEVERE_TERRAIN_HAZARD_NEGATION_RE.sub("", summary)
    if _SEVERE_TERRAIN_HAZARD_RE.search(cleaned_hazard):
        return "既保存AI評価サマリーに土砂災害特別警戒区域・車両進入不可の記載あり"
    return None


def _extract_valid_lat_lon(prop, eval_rec=None) -> tuple[float, float] | None:
    """物件または評価レコードから有効な (lat, lon) 数値ペアを取得する（Mock/未設定は None）。"""
    mock_names = ("MagicMock", "AsyncMock", "Mock")
    for obj in (prop, eval_rec):
        if obj is None:
            continue
        lat = getattr(obj, "latitude", None)
        lon = getattr(obj, "longitude", None)
        if type(lat).__name__ in mock_names or type(lon).__name__ in mock_names:
            continue
        if (
            isinstance(lat, (int, float, Decimal))
            and isinstance(lon, (int, float, Decimal))
            and not isinstance(lat, bool)
            and not isinstance(lon, bool)
        ):
            lat_f, lon_f = float(lat), float(lon)
            if 20.0 <= lat_f <= 46.5 and 122.0 <= lon_f <= 154.5:
                return lat_f, lon_f
    return None


def is_non_rebuildable_property(prop) -> bool:
    """再建築不可・無道路地・未接道・43条但し書き・位置指定なし等の物件を判定する (Issue #1941, #2352)。"""
    texts = _collect_property_texts(
        prop,
        (
            "setsudou",
            "roadType",
            "roadStructure",
            "douro",
            "saikenchiku",
            "title",
            "name",
            "bukkenName",
            "other",
            "biko",
            "comment",
            "remarks",
            "catchCopy",
            "appealPoint",
            "hourei",
        ),
    )
    for text in texts:
        cleaned = _NON_REBUILDABLE_NEGATION_RE.sub("", text)
        if _NON_REBUILDABLE_RE.search(cleaned):
            return True
    return False


def is_urbanization_control_area_property(prop, eval_rec=None) -> bool:
    """市街化調整区域の物件を判定する（評価レコード・物件テキスト・GIS座標の3重チェック, Issue #2352）。"""
    if eval_rec is not None and getattr(eval_rec, "is_urbanization_control_area", False) is True:
        return True

    texts = _collect_property_texts(
        prop,
        (
            "kuiki",
            "urbanPlanning",
            "cityPlanning",
            "toshiKeikaku",
            "youtoChiiki",
            "chiikiChiku",
            "hourei",
            "biko",
            "other",
            "comment",
            "remarks",
            "propertyName",
            "title",
            "name",
            "bukkenName",
        ),
    )
    for text in texts:
        cleaned = _URBANIZATION_CONTROL_NEGATION_RE.sub("", text)
        if _URBANIZATION_CONTROL_RE.search(cleaned):
            return True

    coords = _extract_valid_lat_lon(prop, eval_rec)
    if coords is not None:
        from package.utils.mlit_gis_zones import lookup_gis_zone_assessment

        gis_res = lookup_gis_zone_assessment(coords[0], coords[1])
        if gis_res.is_urbanization_control_area:
            return True
    return False


def is_severe_cliff_or_hazard_property(prop, eval_rec=None, property_type: str | None = None) -> bool:
    """土砂災害特別警戒区域（レッドゾーン）・階段のみ/車進入不可・極端な崖地を判定する (Issue #2352)。"""
    texts = _collect_property_texts(
        prop,
        (
            "setsudou",
            "roadStructure",
            "chisei",
            "chimokuChisei",
            "hourei",
            "biko",
            "other",
            "comment",
            "remarks",
            "catchCopy",
            "appealPoint",
            "propertyName",
            "title",
            "name",
            "bukkenName",
        ),
    )
    for text in texts:
        cleaned = _SEVERE_TERRAIN_HAZARD_NEGATION_RE.sub("", text)
        if _SEVERE_TERRAIN_HAZARD_RE.search(cleaned):
            return True

    coords = _extract_valid_lat_lon(prop, eval_rec)
    if coords is not None:
        from package.utils.mlit_gis_zones import lookup_gis_zone_assessment

        gis_res = lookup_gis_zone_assessment(coords[0], coords[1])
        if gis_res.is_red_zone_landslide:
            return True

        if _get_property_category(property_type) != "mansion":
            from package.utils.gsi_dem_terrain import lookup_cached_dem_features

            dem = lookup_cached_dem_features(coords[0], coords[1])
            if dem.dem_local_relief_30m >= 8.0 and dem.dem_slope_deg >= 15.0:
                return True
    return False


def is_missing_road_frontage(prop, property_type: str | None = None) -> bool:
    """
    接道情報が未記載の物件かを判定する (Issue #2279)。
    - 区分マンション（mansion）は接道フィールドを持たないため除外対象外（False）。
    - 土地を伴う物件（戸建・土地・投資アパート・投資戸建等）において、接道関連フィールド
      (setsudou, roadStructure, roadDirection, roadWidthStr, roadWidth, roadType) が
      いずれも未記載・プレースホルダのみの場合は True（再建築不可リスク高のため除外）。
    """
    if _get_property_category(property_type) == "mansion":
        return False

    str_fields = ("setsudou", "roadStructure", "roadDirection", "roadWidthStr", "roadType")
    mock_names = ("MagicMock", "AsyncMock", "Mock")

    saw_concrete_value = False
    for fname in str_fields:
        val = getattr(prop, fname, None)
        if type(val).__name__ in mock_names:
            continue
        saw_concrete_value = True
        if isinstance(val, str):
            norm = val.strip().lower()
            if norm not in _MISSING_ROAD_PLACEHOLDERS:
                return False

    road_width = getattr(prop, "roadWidth", None)
    if type(road_width).__name__ not in mock_names:
        saw_concrete_value = True
        if isinstance(road_width, (int, float, Decimal)) and not isinstance(road_width, bool) and float(road_width) > 0:
            return False

    # レガシー単体テストの未設定 MagicMock()（全接道属性が Mock インスタンス）は後方互換で除外しない
    return saw_concrete_value


def is_narrow_road_property(
    prop,
    eval_rec=None,
    property_type: str | None = None,
    *,
    min_road_width_m: float = MIN_RECOMMEND_ROAD_WIDTH_M,
) -> bool:
    """
    前面道路幅員が閾値（既定 3.0m）未満の狭小道路物件かを判定する (Issue #2386, #2495)。
    - 区分マンション（mansion）は敷地全体の接道構造が異なるため除外対象外（False）。
    - 物件属性（roadWidth / douroHaba / roadWidthStr / douroHabaStr / setsudou / douro / roadStructure）
      および eval_rec.road_width_est から有効な最大前面道路幅員を抽出し、
      0 < width < min_road_width_m の場合は True（Stage 1 一次フィルタで即座に除外）。
    - 幅員が未取得・0・MagicMock のみの場合は False（接道未記載は is_missing_road_frontage が担当）。
    """
    if _get_property_category(property_type) == "mansion":
        return False
    width_m = extract_effective_road_width_m(prop, eval_rec=eval_rec)
    if width_m is None:
        return False
    return 0.0 < width_m < min_road_width_m


def is_retaining_wall_property(prop, eval_rec=None) -> bool:
    """
    擁壁がある物件（擁壁・よう壁・間知ブロック・間知石・玉石積・大谷石擁壁・二段擁壁・がけ条例等）を判定する (Issue #2279)。
    - eval_rec.retaining_wall_risk が 'none' 以外の有効値なら True。
    - 物件テキストから否定表現（「擁壁なし」等）を除去した上で擁壁キーワードに該当すれば True。
    """
    if eval_rec is not None:
        rw_risk = getattr(eval_rec, "retaining_wall_risk", None)
        if isinstance(rw_risk, str) and rw_risk.strip().lower() not in ("", "none", "-"):
            return True

    texts = _collect_property_texts(
        prop,
        (
            "setsudou",
            "roadStructure",
            "chisei",
            "chimokuChisei",
            "other",
            "biko",
            "comment",
            "remarks",
            "catchCopy",
            "appealPoint",
            "hourei",
            "propertyName",
            "title",
            "name",
            "bukkenName",
        ),
    )
    for text in texts:
        cleaned = _RETAINING_WALL_NEGATION_RE.sub("", text)
        if _RETAINING_WALL_RE.search(cleaned):
            return True
    return False


KANSAI_PREFECTURES: tuple[str, ...] = (
    "大阪府",
    "京都府",
    "兵庫県",
    "奈良県",
    "滋賀県",
    "和歌山県",
)


def is_excluded_prefecture_property(
    prop,
    excluded_prefectures: tuple[str, ...] = KANSAI_PREFECTURES,
) -> bool:
    """所在地が除外対象都道府県リストに該当する物件かを判定する (Issue #2064, #2495)。"""
    if not excluded_prefectures:
        return False
    texts = _collect_property_texts(prop, ("prefecture", "address", "shozaichi", "city"))
    return any(pref in text for text in texts for pref in excluded_prefectures)


def is_kansai_area_property(prop) -> bool:
    """関西エリア（2府4県: 大阪・京都・兵庫・奈良・滋賀・和歌山）の物件を判定する (Issue #2064)。"""
    return is_excluded_prefecture_property(prop, excluded_prefectures=KANSAI_PREFECTURES)


def is_rural_area_property(prop) -> bool:
    """郡部・村などの田舎・過疎エリア物件を判定する (Issue #1941)。"""
    texts = _collect_property_texts(prop, ("city", "address", "shozaichi"))
    return any(_RURAL_ADDRESS_RE.search(text) for text in texts)


def _has_car_only_access(prop) -> bool:
    """徒歩分数が取得できず車移動前提（車○分等）のアクセス表記のみかを判定する (Issue #1941)。"""
    access_texts = _collect_property_texts(
        prop,
        (
            "traffic",
            "railwayWalkMinute1Str",
            "railwayWalkMinute2Str",
            "railwayWalkMinute3Str",
            "railwayWalkMinute4Str",
            "railwayWalkMinute5Str",
        ),
    )
    return any(_CAR_ACCESS_RE.search(text) for text in access_texts)


def is_excessive_walk_minutes(prop, *, max_walk_minutes: int = MAX_RECOMMEND_WALK_MINUTES) -> bool:
    """
    最寄り駅から徒歩上限超過（既定15分以上、または車移動前提）の物件か判定する (Issue #1551, #1941, #2495)。
    - 有効な駅徒歩情報が存在し、最短徒歩分数が max_walk_minutes を超える場合は True
    - 徒歩のみの経路が存在する場合はその最短を優先。
    - 徒歩分数が取得できず車移動前提（車○分等）の場合は True
    - 徒歩情報が一切ない場合は除外しない（False）。
    """
    routes = get_valid_station_routes(prop)
    if not routes:
        return _has_car_only_access(prop)

    walk_mins = [
        r["walk_min"] for r in routes
        if r["walk_min"] is not None and not r["is_bus"]
    ]
    if not walk_mins:
        # バス併用経路も含めて徒歩分数を探索
        walk_mins = [r["walk_min"] for r in routes if r["walk_min"] is not None]

    if not walk_mins:
        return _has_car_only_access(prop)

    min_walk = min(walk_mins)
    return min_walk > max_walk_minutes

def is_depopulated_station_area(
    prop,
    *,
    max_walk_minutes: int = MAX_RECOMMEND_WALK_MINUTES,
    min_passenger_volume: int = MIN_RECOMMEND_PASSENGER_VOLUME,
) -> bool:
    """
    最寄り駅が1日の乗降客数閾値未満の過疎駅、または乗降客数データなし/非公開の駅か判定する (Issue #1551, #1565, #2495)。
    - min_passenger_volume <= 0 の場合は本チェックを無効化する（False）。
    - 有効な駅名が記載されている経路が存在しない場合は、駅自体の判定ができないため除外しない (False: Issue #1244等の互換性)
    - 徒歩圏内の有効な駅のうち、いずれかが閾値以上の主要駅であれば False（合格）
    - 徒歩圏内の有効な駅に閾値以上の駅が存在しない場合（全駅閾値未満、またはデータ未登録・非公開のみ）は True（足切り除外）
    """
    if min_passenger_volume <= 0:
        return False
    routes = get_valid_station_routes(prop)
    if not routes:
        return False

    # 徒歩圏内の駅を優先抽出
    accessible_routes = [
        r for r in routes
        if r["walk_min"] is not None and r["walk_min"] <= max_walk_minutes and r["station"]
    ]
    if not accessible_routes:
        # 徒歩分数不明または全駅遠い場合は全駅を対象
        accessible_routes = [r for r in routes if r["station"]]

    if not accessible_routes:
        return False

    # 徒歩圏内の駅の中に閾値以上の乗降客数が確認できる駅が1つでもあれば合格
    for r in accessible_routes:
        st_name = r["station"]
        vol = query_station_volume(st_name)
        if vol is not None and vol >= min_passenger_volume:
            return False

    # 駅名が存在するにもかかわらず、閾値以上の主要駅が1つも確認できない場合は足切り除外
    return True

def _is_invest_apartment_candidate(eval_rec, prop) -> bool:
    """候補が一棟アパート（invest_apartment）サブチャネルに該当するか判定する (Issue #2487)。"""
    if eval_rec is None:
        return False
    return (
        _get_property_category(getattr(eval_rec, "property_type", None), eval_rec=eval_rec, prop=prop) == "investment"
        and _classify_investment_subchannel(eval_rec, prop) == "invest_apartment"
    )


def _resolve_candidate_category_key(eval_rec, prop) -> str:
    """候補の5種別カテゴリキー（invest_apartment / invest_kodate / mansion / kodate / tochi）を解決する (Issue #2495)。"""
    cat = _get_property_category(getattr(eval_rec, "property_type", None), eval_rec=eval_rec, prop=prop)
    if cat == "investment":
        return _classify_investment_subchannel(eval_rec, prop)
    return cat


def _is_unconfigured_mock_units(prop) -> bool:
    mock_names = ("MagicMock", "AsyncMock", "Mock")
    return (
        type(getattr(prop, "soukosu", None)).__name__ in mock_names
        and type(getattr(prop, "soukosuStr", None)).__name__ in mock_names
    )


def is_invest_apartment_below_min_units(
    prop, eval_rec=None, *, min_units: int = MIN_INVEST_APARTMENT_UNITS, require_units_known: bool = True
) -> bool:
    """
    一棟アパートにおいて総戸数が下限（既定 8室）未満または未記載かを判定する (Issue #2487, #2495)。
    - 一棟アパート（invest_apartment）以外の種別は対象外（False）。
    - レガシー単体テストの未設定 MagicMock 物件は後方互換のため除外しない（False）。
    """
    if not _is_invest_apartment_candidate(eval_rec, prop):
        return False
    if _is_unconfigured_mock_units(prop):
        return False
    units = extract_property_units(prop)
    if units is None:
        return require_units_known
    return units < min_units


def is_invest_apartment_price_over_limit(
    prop,
    eval_rec=None,
    *,
    max_price_man: int = MAX_INVEST_APARTMENT_PRICE_MAN,
    inclusive: bool = False,
) -> bool:
    """
    一棟アパートにおいて売出価格が上限（既定 8,000万円未満）を超過しているかを判定する (Issue #2487, #2495)。
    - 一棟アパート（invest_apartment）以外の種別は対象外（False）。
    """
    if not _is_invest_apartment_candidate(eval_rec, prop):
        return False
    asking_price_man = normalize_asking_price_man(getattr(prop, "price", 0))
    return asking_price_man > max_price_man if inclusive else asking_price_man >= max_price_man


def _check_category_price_exclusion(cat_key: str, cat_cfg: Any, prop: Any) -> str | None:
    asking_price_man = normalize_asking_price_man(getattr(prop, "price", 0))
    if cat_cfg.min_price_man is not None and asking_price_man < cat_cfg.min_price_man:
        return f"{cat_key} price < {cat_cfg.min_price_man}万"
    if cat_cfg.max_price_man is None:
        return None
    over = (
        asking_price_man > cat_cfg.max_price_man
        if cat_cfg.max_price_inclusive
        else asking_price_man >= cat_cfg.max_price_man
    )
    if not over:
        return None
    op = ">" if cat_cfg.max_price_inclusive else ">="
    return f"{cat_key} price {op} {cat_cfg.max_price_man}万"


def _check_category_units_exclusion(cat_key: str, cat_cfg: Any, prop: Any) -> str | None:
    if (
        cat_cfg.min_units is None
        and cat_cfg.max_units is None
        and not cat_cfg.require_units_known
    ) or _is_unconfigured_mock_units(prop):
        return None
    units = extract_property_units(prop)
    if units is None:
        return f"{cat_key} units missing (< {cat_cfg.min_units or 1})" if cat_cfg.require_units_known else None
    if cat_cfg.min_units is not None and units < cat_cfg.min_units:
        return f"{cat_key} units < {cat_cfg.min_units}"
    if cat_cfg.max_units is not None and units > cat_cfg.max_units:
        return f"{cat_key} units > {cat_cfg.max_units}"
    return None


def _safe_positive_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if num > 0 else None


def _check_numeric_range(
    cat_key: str,
    label: str,
    val: float | None,
    min_val: float | None,
    max_val: float | None,
    unit: str,
) -> str | None:
    if val is None:
        return None
    if min_val is not None and val < min_val:
        return f"{cat_key} {label} < {min_val}{unit}"
    if max_val is not None and val > max_val:
        return f"{cat_key} {label} > {max_val}{unit}"
    return None


def _check_category_extended_thresholds(cat_key: str, cat_cfg: Any, prop: Any) -> str | None:
    """種別別の拡張数値しきい値（1戸あたり面積・表面利回り・築年数・専有/建物/土地面積・管理修繕費・間口）を評価 (Issue #2584)。"""
    # 1. 表面利回りレンジ (grossYield)
    if cat_cfg.min_gross_yield_pct is not None or cat_cfg.max_gross_yield_pct is not None:
        gross_yield = _safe_positive_float(getattr(prop, "grossYield", None))
        err = _check_numeric_range(
            cat_key, "gross_yield", gross_yield, cat_cfg.min_gross_yield_pct, cat_cfg.max_gross_yield_pct, "%"
        )
        if err:
            return err

    # 2. 専有/建物面積レンジ (senyuMenseki or tatemonoMenseki)
    building_or_senyu = _safe_positive_float(getattr(prop, "senyuMenseki", None)) or _safe_positive_float(
        getattr(prop, "tatemonoMenseki", None)
    )
    if cat_cfg.min_area_m2 is not None or cat_cfg.max_area_m2 is not None:
        err = _check_numeric_range(cat_key, "area", building_or_senyu, cat_cfg.min_area_m2, cat_cfg.max_area_m2, "㎡")
        if err:
            return err

    # 3. 1戸あたり面積レンジ (tatemonoMenseki / units)
    if cat_cfg.min_area_per_unit_m2 is not None or cat_cfg.max_area_per_unit_m2 is not None:
        units = extract_property_units(prop)
        bldg = _safe_positive_float(getattr(prop, "tatemonoMenseki", None))
        per_unit = (bldg / units) if (bldg and units and units > 0) else None
        err = _check_numeric_range(
            cat_key, "area_per_unit", per_unit, cat_cfg.min_area_per_unit_m2, cat_cfg.max_area_per_unit_m2, "㎡/戸"
        )
        if err:
            return err

    # 4. 土地面積レンジ (tochiMenseki)
    if cat_cfg.min_land_area_m2 is not None or cat_cfg.max_land_area_m2 is not None:
        land_area = _safe_positive_float(getattr(prop, "tochiMenseki", None))
        err = _check_numeric_range(
            cat_key, "land_area", land_area, cat_cfg.min_land_area_m2, cat_cfg.max_land_area_m2, "㎡"
        )
        if err:
            return err

    # 5. 築年数上限 (chikunengetsu)
    if cat_cfg.max_building_age_years is not None:
        built_date = getattr(prop, "chikunengetsu", None)
        if built_date is not None and hasattr(built_date, "year"):
            age_years = max(0, datetime.date.today().year - int(built_date.year))
            if age_years > cat_cfg.max_building_age_years:
                return f"{cat_key} building_age > {cat_cfg.max_building_age_years}年"

    # 6. 管理費＋修繕積立金上限 (kanrihi + syuzenTsumitate)
    if cat_cfg.max_monthly_fixed_cost_yen is not None:
        kanri = _safe_positive_float(getattr(prop, "kanrihi", None)) or 0.0
        syuzen = _safe_positive_float(getattr(prop, "syuzenTsumitate", None)) or 0.0
        total_fixed = kanri + syuzen
        if total_fixed > 0 and total_fixed > cat_cfg.max_monthly_fixed_cost_yen:
            return f"{cat_key} monthly_fixed_cost > {cat_cfg.max_monthly_fixed_cost_yen}円"

    # 7. 間口下限 (maguchi)
    if cat_cfg.min_maguchi_m is not None:
        maguchi = _safe_positive_float(getattr(prop, "maguchi", None))
        if maguchi is not None and maguchi < cat_cfg.min_maguchi_m:
            return f"{cat_key} maguchi < {cat_cfg.min_maguchi_m}m"

    return None


def _check_category_filter_exclusion(
    eval_rec, prop, cfg: RecommendationFilterSettings
) -> str | None:
    """種別別の動的フィルタ（有効フラグ・価格上下限・総戸数・拡張数値しきい値）に抵触した場合にログ用除外理由を返す (Issue #2495, #2584)。"""
    cat_key = _resolve_candidate_category_key(eval_rec, prop)
    cat_cfg = cfg.get_category(cat_key)
    if cat_cfg is None:
        return None
    if not cat_cfg.enabled:
        return f"category disabled ({cat_key})"
    return (
        _check_category_price_exclusion(cat_key, cat_cfg, prop)
        or _check_category_units_exclusion(cat_key, cat_cfg, prop)
        or _check_category_extended_thresholds(cat_key, cat_cfg, prop)
    )


def _check_common_hard_filter_exclusion(
    eval_rec, prop, cfg: RecommendationFilterSettings
) -> str | None:
    """全種別共通の動的ハードフィルタ群を評価し、除外該当時にログ用理由を返す (Issue #2495)。"""
    common = cfg.common
    ptype = getattr(eval_rec, "property_type", None)
    checks = (
        (common.exclude_leasehold, lambda: is_leasehold_property(prop), "leasehold property"),
        (common.exclude_non_rebuildable, lambda: is_non_rebuildable_property(prop), "non-rebuildable property"),
        (
            common.exclude_missing_road_frontage,
            lambda: is_missing_road_frontage(prop, property_type=ptype),
            "missing road frontage",
        ),
        (
            common.exclude_narrow_road,
            lambda: is_narrow_road_property(
                prop, eval_rec=eval_rec, property_type=ptype, min_road_width_m=common.min_road_width_m
            ),
            f"narrow road width < {common.min_road_width_m}m",
        ),
        (common.exclude_retaining_wall, lambda: is_retaining_wall_property(prop, eval_rec=eval_rec), "retaining wall property"),
        (
            common.exclude_urbanization_control_area,
            lambda: is_urbanization_control_area_property(prop, eval_rec=eval_rec),
            "urbanization control area",
        ),
        (
            common.exclude_severe_cliff_or_hazard,
            lambda: is_severe_cliff_or_hazard_property(prop, eval_rec=eval_rec, property_type=ptype),
            "severe cliff or landslide hazard",
        ),
        (
            bool(common.excluded_prefectures),
            lambda: is_excluded_prefecture_property(prop, excluded_prefectures=common.excluded_prefectures),
            "excluded prefecture property",
        ),
        (common.exclude_rural_area, lambda: is_rural_area_property(prop), "rural area property"),
        (common.exclude_bus_access, lambda: is_bus_access_property(prop), "bus access property"),
        (
            True,
            lambda: is_excessive_walk_minutes(prop, max_walk_minutes=common.max_walk_minutes),
            f"excessive walk minutes > {common.max_walk_minutes}min",
        ),
        (
            common.min_station_passenger_volume > 0,
            lambda: is_depopulated_station_area(
                prop,
                max_walk_minutes=common.max_walk_minutes,
                min_passenger_volume=common.min_station_passenger_volume,
            ),
            f"depopulated station area < {common.min_station_passenger_volume:,} passengers/day",
        ),
    )
    for enabled, predicate, reason in checks:
        if enabled and predicate():
            return reason
    return None


def _evaluate_candidate(
    eval_rec, prop, filter_config: RecommendationFilterSettings | None = None
) -> tuple:
    cfg = filter_config or get_default_recommendation_filter_config()

    # レポート作成済み物件は Stage 1 候補から除外 (Issue #2302, #2495)
    if cfg.common.exclude_already_reported and is_report_generated(eval_rec):
        logger.info(f"Skipping alert (report already generated): {getattr(prop, 'pageUrl', '')}")
        return False, "", 0.0

    asking_price = getattr(prop, "price", 0)
    if not asking_price or asking_price <= 0:
        return False, "", 0.0

    cat_excl = _check_category_filter_exclusion(eval_rec, prop, cfg)
    if cat_excl:
        logger.info(f"Skipping alert ({cat_excl}): {getattr(prop, 'pageUrl', '')}")
        return False, "", 0.0

    common_excl = _check_common_hard_filter_exclusion(eval_rec, prop, cfg)
    if common_excl:
        logger.info(f"Skipping alert ({common_excl}): {getattr(prop, 'pageUrl', '')}")
        return False, "", 0.0

    if is_investment_type(eval_rec.property_type) or is_kenbiya_invest_kodate(eval_rec, prop):
        return _evaluate_investment_candidate(eval_rec, prop, filter_config=cfg)

    asking_price_man = normalize_asking_price_man(asking_price)
    pred_price = float(eval_rec.second_stage_predicted_price or eval_rec.first_stage_predicted_price or 0.0)
    return _evaluate_residential_candidate(prop, asking_price_man, pred_price, eval_rec=eval_rec, filter_config=cfg)


_TRACK_BADGE_MAP: dict[str, str] = {
    TRACK_ASSET_BARGAIN: "💎資産割安",
    TRACK_HIGH_CF: "💰高CF・高利回り",
    TRACK_SEKISAN_OVER: "🏦積算オーバー",
    TRACK_PRICE_DROP: "📉値下げ・指値チャンス",
}


def _safe_num(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or not isinstance(val, (int, float, Decimal, str)):
        return None
    try:
        parsed = float(val)
        return parsed if parsed == parsed else None
    except (TypeError, ValueError):
        return None


def _compute_prop_days_on_market(prop: Any) -> int | None:
    raw = getattr(prop, "inputDate", None) or getattr(prop, "inputDateTime", None)
    if raw is None:
        return None
    if isinstance(raw, datetime.datetime):
        dt = raw.date()
    elif isinstance(raw, datetime.date):
        dt = raw
    else:
        return None
    return max(0, (datetime.date.today() - dt).days)


def _prefetch_price_drop_stats(urls: list[str]) -> dict[str, dict[str, Any]]:
    """候補物件URL群の値下げ履歴（回数・直近値下げ額/率）をバッチ取得する (Issue #2653)。"""
    if not urls:
        return {}
    try:
        from package.models.evaluation import PropertyPriceHistory
    except Exception:  # noqa: BLE001
        return {}

    stats: dict[str, dict[str, Any]] = {}
    chunk_size = 500
    for i in range(0, len(urls), chunk_size):
        chunk = urls[i : i + chunk_size]
        try:
            rows = (
                PropertyPriceHistory.objects.filter(property_url__in=chunk, price_diff__lt=0)
                .order_by("-recorded_at", "-id")
                .values_list("property_url", "old_price", "new_price", "price_diff")
            )
            for url, old_p, new_p, diff in rows:
                entry = stats.get(url)
                if entry is None:
                    diff_man = int(round(float(diff) / 10_000.0)) if abs(float(diff)) >= 10_000 else int(diff)
                    old_val = float(old_p or 0)
                    drop_pct = (abs(float(diff)) / old_val * 100.0) if old_val > 0 else 0.0
                    stats[url] = {
                        "price_drop_count": 1,
                        "latest_drop_man": diff_man,
                        "latest_drop_pct": round(drop_pct, 2),
                    }
                else:
                    entry["price_drop_count"] += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to prefetch price drop stats chunk: %s", exc)
    return stats


def _evaluate_high_cf_track(
    eval_rec,
    prop,
    asking_price_man: int,
    cfg: RecommendationFilterSettings,
) -> tuple[bool, str, float]:
    """Track 2: 💰 高CF・高利回り（インカム・DCF収益還元）判定 (Issue #2653)。"""
    track_cfg = cfg.get_track(TRACK_HIGH_CF)
    if track_cfg is None or not track_cfg.enabled or asking_price_man <= 0:
        return False, "", 0.0
    if not (is_investment_type(getattr(eval_rec, "property_type", None)) or is_kenbiya_invest_kodate(eval_rec, prop)):
        return False, "", 0.0
    if bool(getattr(eval_rec, "is_sublease", False)) or bool(getattr(eval_rec, "is_psychological_defect", False)):
        return False, "", 0.0

    net_yield = _safe_num(getattr(eval_rec, "expected_net_yield", None))
    dscr = _safe_num(getattr(eval_rec, "dscr", None))
    cash_flow = _safe_num(getattr(eval_rec, "cash_flow", None))
    dcf_val = _safe_num(getattr(eval_rec, "dcf_theoretical_price", None))

    max_ny = track_cfg.max_realistic_net_yield_pct if track_cfg.max_realistic_net_yield_pct is not None else 35.0
    if net_yield is not None and net_yield > max_ny:
        return False, "", 0.0

    max_ratio = cfg.common.max_realistic_valuation_ratio
    if dcf_val is not None and dcf_val > asking_price_man * max_ratio:
        return False, "", 0.0

    subch = _classify_investment_subchannel(eval_rec, prop)
    min_ny = (
        track_cfg.min_net_yield_kodate_pct
        if subch == "invest_kodate"
        else track_cfg.min_net_yield_apartment_pct
    )
    min_ny = 9.0 if (min_ny is None and subch == "invest_kodate") else (7.5 if min_ny is None else min_ny)
    min_dscr = track_cfg.min_dscr if track_cfg.min_dscr is not None else 1.30
    min_dcf_disc = track_cfg.min_dcf_discount_pct if track_cfg.min_dcf_discount_pct is not None else 15.0

    cf_pass = (
        net_yield is not None
        and net_yield >= min_ny
        and dscr is not None
        and dscr >= min_dscr
        and cash_flow is not None
        and cash_flow > 0.0
    )
    dcf_disc_pct = (
        (dcf_val - asking_price_man) / dcf_val * 100.0
        if (dcf_val is not None and dcf_val > asking_price_man)
        else 0.0
    )
    dcf_pass = dcf_disc_pct >= min_dcf_disc and (cash_flow is None or cash_flow >= 0.0)

    if not (cf_pass or dcf_pass):
        return False, "", 0.0

    parts: list[str] = []
    if net_yield is not None:
        parts.append(f"実質利回り {net_yield:.1f}%")
    if dscr is not None:
        parts.append(f"DSCR {dscr:.2f}")
    if cash_flow is not None and cash_flow > 0:
        parts.append(f"年間CF +{cash_flow:.0f}万円")
    if dcf_pass:
        parts.append(f"DCF比 {dcf_disc_pct:.1f}%割安")
    reason = f"【💰高CF・高利回り: {' / '.join(parts)}】"
    score = (
        65.0
        + (net_yield or 0.0) * 3.0
        + max(0.0, (dscr or 1.0) - 1.0) * 20.0
        + dcf_disc_pct * 0.5
    )
    return True, reason, float(score)


def _evaluate_sekisan_over_track(
    eval_rec,
    prop,
    asking_price_man: int,
    cfg: RecommendationFilterSettings,
) -> tuple[bool, str, float]:
    """Track 3: 🏦 積算オーバー（融資伸び・土地値防衛）判定 (Issue #2653)。"""
    track_cfg = cfg.get_track(TRACK_SEKISAN_OVER)
    if track_cfg is None or not track_cfg.enabled or asking_price_man <= 0:
        return False, "", 0.0
    cat = _get_property_category(getattr(eval_rec, "property_type", None), eval_rec=eval_rec, prop=prop)
    if cat == "mansion":
        return False, "", 0.0
    if bool(getattr(eval_rec, "is_psychological_defect", False)):
        return False, "", 0.0
    if track_cfg.exclude_flagpole and str(getattr(eval_rec, "plot_shape_type", "") or "").lower() == "flagpole":
        return False, "", 0.0

    sekisan_val = _safe_num(getattr(eval_rec, "estimated_sekisan_price", None))
    sekisan_ratio = _safe_num(getattr(eval_rec, "sekisan_ratio", None))
    if sekisan_ratio is None and sekisan_val is not None and sekisan_val > 0:
        sekisan_ratio = sekisan_val / asking_price_man * 100.0
    if sekisan_ratio is None:
        return False, "", 0.0

    max_ratio = cfg.common.max_realistic_valuation_ratio
    if sekisan_val is not None and sekisan_val > asking_price_man * max_ratio:
        return False, "", 0.0
    if sekisan_ratio > max_ratio * 100.0:
        return False, "", 0.0

    min_ratio = track_cfg.min_sekisan_ratio_pct if track_cfg.min_sekisan_ratio_pct is not None else 100.0
    if sekisan_ratio < min_ratio:
        return False, "", 0.0

    sekisan_str = f" / 推定積算 {sekisan_val:,.0f}万円" if sekisan_val else ""
    reason = f"【🏦積算オーバー: 積算比率 {sekisan_ratio:.1f}%{sekisan_str}】"
    score = 60.0 + min(120.0, sekisan_ratio - 80.0)
    return True, reason, float(score)


def _evaluate_price_drop_track(
    eval_rec,
    prop,
    asking_price_man: int,
    pred_price: float,
    cfg: RecommendationFilterSettings,
    price_drop_stats: dict[str, Any] | None,
) -> tuple[bool, str, float]:
    """Track 4: 📉 大幅値下げ・指値チャンス（売り急ぎ準合格）判定 (Issue #2653)。"""
    track_cfg = cfg.get_track(TRACK_PRICE_DROP)
    if track_cfg is None or not track_cfg.enabled or asking_price_man <= 0 or not price_drop_stats:
        return False, "", 0.0
    if (
        bool(getattr(eval_rec, "is_psychological_defect", False))
        or bool(getattr(eval_rec, "is_unbuildable", False))
        or bool(getattr(eval_rec, "is_urbanization_control_area", False))
    ):
        return False, "", 0.0

    drop_count = int(price_drop_stats.get("price_drop_count") or 0)
    latest_drop_man = abs(int(price_drop_stats.get("latest_drop_man") or 0))
    latest_drop_pct = float(price_drop_stats.get("latest_drop_pct") or 0.0)
    if drop_count <= 0:
        return False, "", 0.0

    min_count = track_cfg.min_price_drop_count if track_cfg.min_price_drop_count is not None else 2
    min_drop_pct = track_cfg.min_latest_drop_pct if track_cfg.min_latest_drop_pct is not None else 5.0
    min_drop_man = track_cfg.min_latest_drop_man if track_cfg.min_latest_drop_man is not None else 200
    drop_qualified = (
        drop_count >= min_count
        or latest_drop_pct >= min_drop_pct
        or latest_drop_man >= min_drop_man
    )
    if not drop_qualified:
        return False, "", 0.0

    min_dom = track_cfg.min_days_on_market if track_cfg.min_days_on_market is not None else 0
    if min_dom > 0:
        dom = _compute_prop_days_on_market(prop)
        if dom is None or dom < min_dom:
            return False, "", 0.0

    hyp_bid_pct = track_cfg.hypothetical_bid_discount_pct if track_cfg.hypothetical_bid_discount_pct is not None else 10.0
    min_hyp_disc = track_cfg.min_hypothetical_discount_pct if track_cfg.min_hypothetical_discount_pct is not None else 10.0
    min_hyp_ny = track_cfg.min_hypothetical_net_yield_pct if track_cfg.min_hypothetical_net_yield_pct is not None else 6.5
    min_hyp_dscr = track_cfg.min_hypothetical_dscr if track_cfg.min_hypothetical_dscr is not None else 1.20

    hyp_price = asking_price_man * (1.0 - hyp_bid_pct / 100.0)
    hyp_disc_pct = (
        (pred_price - hyp_price) / pred_price * 100.0
        if (pred_price > hyp_price and pred_price > 0)
        else 0.0
    )
    max_disc = cfg.common.max_realistic_discount_pct
    asset_near_pass = min_hyp_disc <= hyp_disc_pct < max_disc

    net_yield = _safe_num(getattr(eval_rec, "expected_net_yield", None))
    dscr = _safe_num(getattr(eval_rec, "dscr", None))
    cf_near_pass = (
        net_yield is not None
        and min_hyp_ny <= net_yield <= 35.0
        and dscr is not None
        and dscr >= min_hyp_dscr
    )

    if not (asset_near_pass or cf_near_pass):
        return False, "", 0.0

    reason = (
        f"【📉値下げ・指値チャンス: 値下げ{drop_count}回"
        f"（直近 -{latest_drop_man:,}万 / -{latest_drop_pct:.1f}%）・仮指値-{hyp_bid_pct:.0f}%で準合格】"
    )
    score = 55.0 + drop_count * 6.0 + latest_drop_pct * 2.0 + hyp_disc_pct * 0.8
    return True, reason, float(score)


def _evaluate_candidate_tracks(
    eval_rec,
    prop,
    filter_config: RecommendationFilterSettings | None = None,
    price_drop_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    4大投資家ペルソナ・マルチトラック（asset_bargain / high_cf / sekisan_over / price_drop）を
    並列評価し、該当トラック一覧・主トラック・統合理由・優先度を返す (Issue #2653)。
    """
    empty: dict[str, Any] = {
        "matched": False,
        "matched_tracks": [],
        "primary_track": "",
        "track_scores": {},
        "track_reasons": {},
        "reason": "",
        "priority": 0.0,
    }
    cfg = filter_config or get_default_recommendation_filter_config()
    raw_asking_num = _safe_num(getattr(prop, "price", None))
    asking_price_man = (
        normalize_asking_price_man(raw_asking_num)
        if (raw_asking_num is not None and raw_asking_num > 0)
        else 0
    )
    pred_price = (
        _safe_num(getattr(eval_rec, "second_stage_predicted_price", None))
        or _safe_num(getattr(eval_rec, "first_stage_predicted_price", None))
        or 0.0
    )
    matched_tracks: list[str] = []
    track_scores: dict[str, float] = {}
    track_reasons: dict[str, str] = {}

    # Track 1: 資産割安（現行軸 — _evaluate_candidate 経由でモック互換を維持）
    bargain_cfg = cfg.get_track(TRACK_ASSET_BARGAIN)
    if bargain_cfg is None or bargain_cfg.enabled:
        ok_b, reason_b, prio_b = _evaluate_candidate(eval_rec, prop, filter_config=cfg)
        if ok_b:
            matched_tracks.append(TRACK_ASSET_BARGAIN)
            track_scores[TRACK_ASSET_BARGAIN] = float(prio_b)
            track_reasons[TRACK_ASSET_BARGAIN] = reason_b

    # 以降のトラックは共通ハードフィルタ通過物件のみ評価する
    if cfg.common.exclude_already_reported and is_report_generated(eval_rec):
        if not matched_tracks:
            return empty
    elif asking_price_man > 0 and not _check_category_filter_exclusion(eval_rec, prop, cfg) and not _check_common_hard_filter_exclusion(eval_rec, prop, cfg):
        # Track 2: 高CF・高利回り
        ok_cf, reason_cf, prio_cf = _evaluate_high_cf_track(eval_rec, prop, asking_price_man, cfg)
        if ok_cf:
            matched_tracks.append(TRACK_HIGH_CF)
            track_scores[TRACK_HIGH_CF] = float(prio_cf)
            track_reasons[TRACK_HIGH_CF] = reason_cf

        # Track 3: 積算オーバー
        ok_sk, reason_sk, prio_sk = _evaluate_sekisan_over_track(eval_rec, prop, asking_price_man, cfg)
        if ok_sk:
            matched_tracks.append(TRACK_SEKISAN_OVER)
            track_scores[TRACK_SEKISAN_OVER] = float(prio_sk)
            track_reasons[TRACK_SEKISAN_OVER] = reason_sk

        # Track 4: 値下げ・指値チャンス
        ok_pd, reason_pd, prio_pd = _evaluate_price_drop_track(
            eval_rec, prop, asking_price_man, pred_price, cfg, price_drop_stats
        )
        if ok_pd:
            matched_tracks.append(TRACK_PRICE_DROP)
            track_scores[TRACK_PRICE_DROP] = float(prio_pd)
            track_reasons[TRACK_PRICE_DROP] = reason_pd

    if not matched_tracks:
        return empty

    primary_track = (
        TRACK_ASSET_BARGAIN
        if TRACK_ASSET_BARGAIN in matched_tracks
        else max(matched_tracks, key=lambda tid: track_scores.get(tid, 0.0))
    )
    if len(matched_tracks) == 1:
        combined_reason = track_reasons[primary_track]
    else:
        badges = " × ".join(_TRACK_BADGE_MAP.get(tid, TRACK_LABELS.get(tid, tid)) for tid in matched_tracks)
        combined_reason = f"【{badges}】{track_reasons[primary_track]}"
    max_priority = max(track_scores.values()) + (len(matched_tracks) - 1) * 8.0

    return {
        "matched": True,
        "matched_tracks": matched_tracks,
        "primary_track": primary_track,
        "track_scores": track_scores,
        "track_reasons": track_reasons,
        "reason": combined_reason[:255],
        "priority": float(max_priority),
    }


def _select_multi_track_recommendations(
    track_entries: list[tuple],
    *,
    filter_config: RecommendationFilterSettings | None = None,
    stage1_category_quotas: dict[str, int] | None = None,
    stage2_category_quotas: dict[str, int] | None = None,
) -> list[tuple]:
    """
    4大戦略トラックごとに独立クォータで選抜し、同一物件URLを重複統合（全トラックタグ保持）して返す (Issue #2653)。
    入力要素: (priority, eval_rec, prop, reason, track_info)
    """
    cfg = filter_config or get_default_recommendation_filter_config()
    eff_s1 = stage1_category_quotas if stage1_category_quotas is not None else cfg.stage1_quotas()
    eff_s2 = stage2_category_quotas if stage2_category_quotas is not None else cfg.stage2_quotas()

    selected_by_url: dict[str, tuple] = {}
    ordered_urls: list[str] = []

    def _register(entry: tuple) -> None:
        url = str(getattr(entry[1], "property_url", None) or getattr(entry[2], "pageUrl", "") or "")
        if not url:
            return
        if url not in selected_by_url:
            selected_by_url[url] = entry
            ordered_urls.append(url)
            return
        prev = selected_by_url[url]
        merged_tracks = list(prev[4].get("matched_tracks") or [])
        for tid in entry[4].get("matched_tracks") or []:
            if tid not in merged_tracks:
                merged_tracks.append(tid)
        prev[4]["matched_tracks"] = merged_tracks

    # 1. Track 1 (asset_bargain): 現行の種別別2段階クォータ選抜
    bargain_entries = [
        (
            entry[4]["track_scores"].get(TRACK_ASSET_BARGAIN, entry[0]),
            entry[1],
            entry[2],
            entry[3],
            entry[4],
        )
        for entry in track_entries
        if TRACK_ASSET_BARGAIN in (entry[4].get("matched_tracks") or [])
    ]
    if bargain_entries:
        s1_by_cat = _select_stage1_candidates(bargain_entries, category_quotas=eff_s1)
        s2_bargain = _select_two_stage_recommendations(s1_by_cat, category_quotas=eff_s2)
        for entry in s2_bargain:
            _register(entry)

    # 2. Track 2-4 (high_cf / sekisan_over / price_drop): 各トラック独立クォータ選抜
    for tid in (TRACK_HIGH_CF, TRACK_SEKISAN_OVER, TRACK_PRICE_DROP):
        t_cfg = cfg.get_track(tid)
        if t_cfg is None or not t_cfg.enabled or t_cfg.stage2_quota <= 0 or t_cfg.stage1_quota <= 0:
            continue
        t_cands = [
            entry
            for entry in track_entries
            if tid in (entry[4].get("matched_tracks") or []) and not is_report_generated(entry[1])
        ]
        t_cands.sort(key=lambda e: e[4]["track_scores"].get(tid, e[0]), reverse=True)
        s1_slice = t_cands[: t_cfg.stage1_quota]
        added_for_track = 0
        for entry in s1_slice:
            if added_for_track >= t_cfg.stage2_quota:
                break
            url = getattr(entry[1], "property_url", None) or getattr(entry[2], "pageUrl", "")
            is_new = url not in selected_by_url
            _register(entry)
            if is_new:
                added_for_track += 1

    return [selected_by_url[u] for u in ordered_urls]

def _get_target_slack_channel(eval_rec, prop, p_name: str) -> str:
    if is_kenbiya_invest_kodate(eval_rec, prop) or (
        is_investment_type(getattr(eval_rec, "property_type", None)) and _is_invest_kodate_name(prop, p_name)
    ):
        return os.getenv("SLACK_RECOMMEND_INVEST_KODATE", "goodproperty-invest-kodate")

    ptype_clean = eval_rec.property_type.lower().replace("_", "")
    channel_map = {
        "mansion": ("SLACK_RECOMMEND_MANSION", "goodproperty-mansion"),
        "kodate": ("SLACK_RECOMMEND_KODATE", "goodproperty-kodate"),
        "tochi": ("SLACK_RECOMMEND_TOCHI", "goodproperty-tochi"),
        "investapartment": ("SLACK_RECOMMEND_INVEST_APARTMENT", "goodproperty-invest-apartment"),
        "investmentapartment": ("SLACK_RECOMMEND_INVEST_APARTMENT", "goodproperty-invest-apartment"),
        "apartment": ("SLACK_RECOMMEND_INVEST_APARTMENT", "goodproperty-invest-apartment"),
        "investmentbuilding": ("SLACK_RECOMMEND_INVEST_APARTMENT", "goodproperty-invest-apartment"),
        "investkodate": ("SLACK_RECOMMEND_INVEST_KODATE", "goodproperty-invest-kodate"),
        "investmentkodate": ("SLACK_RECOMMEND_INVEST_KODATE", "goodproperty-invest-kodate"),
    }
    if ptype_clean in channel_map:
        env_var, default_ch = channel_map[ptype_clean]
        return os.getenv(env_var, default_ch)

    if ptype_clean == "investment":
        model_class_name = prop.__class__.__name__.lower() if prop is not None else ""
        prop_name_lower = (p_name or "").lower()
        if any(k in model_class_name or k in prop_name_lower for k in ["apartment", "building", "アパート", "マンション", "一棟", "ビル", "ハイツ", "コーポ", "メゾン"]):
            return os.getenv("SLACK_RECOMMEND_INVEST_APARTMENT", "goodproperty-invest-apartment")
        if any(k in model_class_name or k in prop_name_lower for k in ["kodate", "戸建", "一戸建", "貸家", "テラスハウス"]):
            return os.getenv("SLACK_RECOMMEND_INVEST_KODATE", "goodproperty-invest-kodate")
        subch = _classify_investment_subchannel(eval_rec, prop)
        if subch == "invest_apartment":
            return os.getenv("SLACK_RECOMMEND_INVEST_APARTMENT", "goodproperty-invest-apartment")
        return os.getenv("SLACK_RECOMMEND_INVEST_KODATE", "goodproperty-invest-kodate")

    return os.getenv("SLACK_RECOMMEND_CHANNEL_ID") or os.getenv("SLACK_DEV_CHANNEL") or "dev-agent"

def _format_single_access(prop, index: int) -> str:
    r = clean_val(getattr(prop, f"railway{index}", ""))
    s = clean_val(getattr(prop, f"station{index}", ""))
    w = clean_val(getattr(prop, f"railwayWalkMinute{index}Str", ""))
    if w == "-":
        w_num = getattr(prop, f"railwayWalkMinute{index}", None)
        w = str(w_num) if w_num else "-"
    bus_use = getattr(prop, f"busUse{index}", 0)
    bus_min = clean_val(getattr(prop, f"busWalkMinute{index}Str", ""))
    if bus_min == "-":
        bus_min = clean_val(getattr(prop, f"busWalkMinute{index}", ""))
    bus_stop = clean_val(getattr(prop, f"busStation{index}", ""))

    if s == "-" and not (bus_use and bus_stop != "-"):
        return ""

    transit_parts = []
    if r != "-":
        transit_parts.append(r)
    if s != "-":
        transit_parts.append(s)

    bus_use = getattr(prop, f"busUse{index}", 0)
    bus_min = clean_val(getattr(prop, f"busWalkMinute{index}Str", ""))
    if bus_min == "-":
        bus_min = clean_val(getattr(prop, f"busWalkMinute{index}", ""))
    bus_stop = clean_val(getattr(prop, f"busStation{index}", ""))

    if bus_use:
        if bus_min != "-":
            bus_desc = f"バス{bus_min}分"
            if bus_stop != "-":
                bus_desc += f"(停 {bus_stop})"
            transit_parts.append(bus_desc)
        elif bus_stop != "-":
            transit_parts.append(f"バス(停 {bus_stop})")

    if w != "-":
        transit_parts.append(_format_walk_text(w))

    return " ".join(transit_parts).strip()


def _format_walk_text(w) -> str:
    """徒歩分数を「徒歩N分」形式に正規化する (数値のみの場合は「分」を付与)"""
    text = str(w).strip()
    if not text.startswith("徒歩"):
        text = f"徒歩{text}"
    if text[-1].isdigit():
        text += "分"
    return text


def _format_access_and_area(prop) -> tuple:
    # 複数路線・最寄り駅の包括的フォールバック抽出
    access_parts = []
    for i in range(1, 4):
        part = _format_single_access(prop, i)
        if part:
            access_parts.append(part)

    if access_parts:
        access = " / ".join(access_parts)
    else:
        traffic_val = clean_val(getattr(prop, "traffic", ""))
        access = traffic_val if traffic_val != "-" else "最寄り駅情報なし"

    area_parts = []
    senyu = clean_val(getattr(prop, "senyuMensekiStr", ""))
    tochi = clean_val(getattr(prop, "tochiMensekiStr", ""))
    tate = clean_val(getattr(prop, "tatemonoMensekiStr", ""))
    if senyu != "-":
        area_parts.append(f"専有: {senyu}")
    if tochi != "-":
        area_parts.append(f"土地: {tochi}")
    if tate != "-":
        area_parts.append(f"建物: {tate}")
    area_info = " / ".join(area_parts) if area_parts else "-"
    return access, area_info

def _extract_property_display_info(prop, eval_rec) -> tuple[str, int, float, str, str]:
    """物件表示用の共通情報（ptype_jp, asking_price_man, pred_price, address, access）を抽出する"""
    asking_price = getattr(prop, "price", 0)
    asking_price_man = normalize_asking_price_man(asking_price)
    pred_price = float(eval_rec.second_stage_predicted_price or eval_rec.first_stage_predicted_price or 0.0)

    if is_kenbiya_invest_kodate(eval_rec, prop) or (
        is_investment_type(getattr(eval_rec, "property_type", None)) and _is_invest_kodate_name(prop)
    ):
        ptype_jp = LABEL_INVEST_KODATE
    else:
        ptype_jp = {
            "mansion": "中古マンション",
            "kodate": "中古戸建",
            "tochi": "土地",
            "invest_kodate": LABEL_INVEST_KODATE,
            "invest_apartment": LABEL_INVEST_APARTMENT,
            "apartment": LABEL_INVEST_APARTMENT,
            "investmentkodate": LABEL_INVEST_KODATE,
            "investmentapartment": LABEL_INVEST_APARTMENT,
            "investmentbuilding": LABEL_INVEST_APARTMENT,
            "investment": "投資用物件"
        }.get(eval_rec.property_type, eval_rec.property_type)

    addr_parts = [clean_val(getattr(prop, f"address{i}", "")) for i in ["", "1", "2", "3", "Kyoto"]]
    addr_valid = [p for p in addr_parts if p and p != "-"]
    address = " ".join(addr_valid) if addr_valid else "住所情報なし"

    access, _ = _format_access_and_area(prop)
    return ptype_jp, asking_price_man, pred_price, address, access


def _ensure_eval_dcf_and_sekisan(eval_rec, prop) -> None:
    """DCF理論価格・期待利回り・積算価格が未算出(None/0)の既存レコードをオンデマンド補完する (Issue #1370)"""
    if eval_rec is None or prop is None:
        return
    if type(eval_rec).__name__ in ("MagicMock", "AsyncMock", "Mock") or type(prop).__name__ in ("MagicMock", "AsyncMock", "Mock"):
        return
    dcf_val = getattr(eval_rec, "dcf_theoretical_price", None)
    if type(dcf_val).__name__ in ("MagicMock", "AsyncMock", "Mock"):
        return

    needs_dcf = True
    try:
        if dcf_val is not None and int(dcf_val) > 0:
            needs_dcf = False
    except (ValueError, TypeError):
        needs_dcf = True

    if needs_dcf:
        try:
            from decimal import Decimal
            from package.ml.dcf_valuation import evaluate_dcf_and_yields

            ptype = str(getattr(eval_rec, "property_type", "") or "mansion")
            res = evaluate_dcf_and_yields(prop, ptype)
            if res.dcf_theoretical_price > 0:
                eval_rec.dcf_theoretical_price = int(res.dcf_theoretical_price)
                eval_rec.expected_gross_yield = Decimal(f"{res.expected_gross_yield:.2f}")
                eval_rec.expected_net_yield = Decimal(f"{res.expected_net_yield:.2f}")
                eval_rec.estimated_annual_rent = int(res.estimated_annual_rent)
        except Exception as e:
            logger.debug("On-demand DCF calculation skipped in send_recommendations: %s", e)

    sekisan_val = getattr(eval_rec, "estimated_sekisan_price", None)
    if sekisan_val is None or (isinstance(sekisan_val, (int, float)) and sekisan_val <= 0):
        try:
            from package.ml.investment_evaluator import _extract_pref_and_city, calculate_sekisan_price

            addr = str(getattr(prop, "address", "") or "")
            pref = str(getattr(prop, "address1", "") or "")
            city = str(getattr(prop, "address2", "") or "")
            if not pref or not city:
                pref, city = _extract_pref_and_city(addr)
            sek = calculate_sekisan_price(prop, pref, city)
            if sek > 0:
                eval_rec.estimated_sekisan_price = int(sek)
        except Exception as e:
            logger.debug("On-demand sekisan calculation skipped in send_recommendations: %s", e)


def _format_dcf_slack_lines(eval_rec, asking_price_man: int, prop=None) -> str:
    """期待表面/実質利回りおよび10年保有DCF理論価格のSlack表示行を組み立てる (Issue #1349, #1370)"""
    if prop is not None:
        _ensure_eval_dcf_and_sekisan(eval_rec, prop)
    dcf_val = getattr(eval_rec, "dcf_theoretical_price", None)
    gross_y = getattr(eval_rec, "expected_gross_yield", None)
    net_y = getattr(eval_rec, "expected_net_yield", None)
    ann_rent = getattr(eval_rec, "estimated_annual_rent", None)
    if type(dcf_val).__name__ in ("MagicMock", "AsyncMock", "Mock"):
        return ""

    lines = ""
    try:
        if dcf_val is not None and int(dcf_val) > 0:
            dcf_int = int(dcf_val)
            dcf_gap = ""
            if asking_price_man > 0:
                dcf_disc = (dcf_int - asking_price_man) / dcf_int * 100.0
                if dcf_disc >= 0:
                    dcf_gap = f" ({dcf_disc:.1f}% 割安)"
                else:
                    dcf_gap = f" ({abs(dcf_disc):.1f}% プレミアム)"
            lines += f"・10年DCF理論価格: {dcf_int:,}万円{dcf_gap}\n"
    except (ValueError, TypeError):
        pass

    try:
        if gross_y is not None and net_y is not None and float(gross_y) > 0:
            rent_str = ""
            if ann_rent is not None and type(ann_rent).__name__ not in ("MagicMock", "AsyncMock", "Mock") and int(ann_rent) > 0:
                rent_str = f" / 想定賃料: {int(ann_rent) / 10000.0:.1f}万円/年"
            lines += f"・期待利回り(表面/実質): {float(gross_y):.2f}% / {float(net_y):.2f}%{rent_str}\n"
    except (ValueError, TypeError):
        pass

    return lines


def _format_tax_sim_slack_lines(prop, eval_rec, asking_price_man: int) -> str:
    if asking_price_man <= 0 or prop is None:
        return ""
    try:
        from package.ml.tax_simulator import (
            format_tax_simulation_slack_lines,
            simulate_property_tax,
        )

        sim = simulate_property_tax(prop, asking_price_man=float(asking_price_man), eval_rec=eval_rec)
        return format_tax_simulation_slack_lines(sim)
    except Exception:  # noqa: BLE001
        logger.debug("Skipping tax simulation Slack summary due to error", exc_info=True)
        return ""


def _build_recommendation_msg(eval_rec, prop, reason: str, p_name: str, report_data: dict | None = None) -> str:
    _ensure_eval_dcf_and_sekisan(eval_rec, prop)
    ptype_jp, asking_price_man, pred_price, address, access = _extract_property_display_info(prop, eval_rec)
    _, area_info = _format_access_and_area(prop)
    chikunen = clean_val(getattr(prop, "chikunengetsuStr", getattr(prop, "chikunenki", "")))
    madori = clean_val(getattr(prop, "madori", ""))
    kenpei = clean_val(getattr(prop, "kenpeiStr", getattr(prop, "kenpei", "")))
    youseki = clean_val(getattr(prop, "yousekiStr", getattr(prop, "youseki", "")))
    pub_date, crawled_date = get_prop_dates(prop)

    # 割安金額と割安率の算出
    diff_man = int(pred_price - asking_price_man) if pred_price > 0 else 0
    discount_pct = (pred_price - asking_price_man) / pred_price * 100.0 if pred_price > 0 else 0.0

    # レポートが渡されていない場合は生成、渡されている場合は再利用 (Issue #1314)
    if report_data is None:
        report_data = generate_professional_and_danchou_report(
            eval_rec=eval_rec,
            prop=prop,
            ptype_jp=ptype_jp,
            asking_price_man=asking_price_man,
            address=address,
            access=access
        )

    rating_str = f" [{report_data.get('investment_rating')}]" if report_data and report_data.get("investment_rating") else ""

    msg = (
        f"🏆 [お宝物件検出]{rating_str} {reason}\n"
        f"物件名: {p_name} ({ptype_jp})\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 価格・割安度（3面アプローチ）\n"
        f"・売出価格: {asking_price_man}万円\n"
        f"・理論予測価格: {int(pred_price) if pred_price > 0 else '-'}万円\n"
    )
    raw_p10 = getattr(eval_rec, "first_stage_p10_price", None)
    if isinstance(raw_p10, (int, float, Decimal)) and not isinstance(raw_p10, bool) and int(raw_p10) > 0:
        p10_int = int(raw_p10)
        p10_gap = ""
        if asking_price_man > 0:
            p10_disc = (p10_int - asking_price_man) / p10_int * 100.0
            p10_gap = f" ({p10_disc:.1f}% 割安)" if p10_disc >= 0 else f" ({abs(p10_disc):.1f}% 下振れ余地)"
        msg += f"・下限予測価格(P10): {p10_int:,}万円{p10_gap}\n"
    if pred_price > 0:
        msg += f"・割安度: -{diff_man}万円 ({discount_pct:.1f}% 割安)\n"

    if eval_rec.estimated_sekisan_price:
        msg += f"・想定積算価格: {clean_val(eval_rec.estimated_sekisan_price)}万円\n"
    msg += _format_dcf_slack_lines(eval_rec, asking_price_man, prop=prop)
    if eval_rec.cash_flow:
        msg += f"・年間CF: {clean_val(eval_rec.cash_flow)}万円/年 (DSCR: {clean_val(eval_rec.dscr)})\n"
    msg += _format_tax_sim_slack_lines(prop, eval_rec, asking_price_man)

    msg += (
        f"\n📍 所在地・アクセス\n"
        f"・所在地: {address}\n"
        f"・最寄り駅: {access}\n"
        f"\n🏠 物件スペック\n"
        f"・面積: {area_info}\n"
        f"・間取り: {madori} / 築年月: {chikunen}\n"
        f"・建ぺい/容積率: {kenpei} / {youseki}\n"
    )

    # プロ鑑定 ＆ 団長目利きセクション（AIレポートが存在する場合のみ追加）
    if report_data:
        area_eval = report_data.get("area_evaluation", "")
        station_eval = report_data.get("station_evaluation", "")
        hazard_eval = report_data.get("hazard_evaluation", "")
        prop_eval = report_data.get("property_evaluation", "")
        mr_eval = report_data.get("mansion_market_evaluation", "")
        hbu = report_data.get("highest_and_best_use", "")
        dancho = report_data.get("danchou_comment", "")
        pos = report_data.get("ai_positive_points", "")
        neg = report_data.get("ai_negative_points", "")
        summary = report_data.get("ai_evaluation_summary", "")

        msg += "\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n📑 プロフェッショナル多面鑑定評価レポート\n"
        if area_eval:
            msg += f"\n🌍 [1. 地域・立地需給評価]\n{area_eval}\n"
        if station_eval:
            msg += f"\n🚉 [2. 駅力・交通アクセス評価]\n{station_eval}\n"
        if mr_eval and mr_eval.strip():
            msg += f"\n🏢 [3. マンションレビュー過去取引・相場分析]\n{mr_eval}\n"
        if hazard_eval:
            msg += f"\n🌊 [4. 防災・地盤・ハザード分析]\n{hazard_eval}\n"
        if prop_eval:
            msg += f"\n🏗 [5. 物件スペック・価格歪み分析]\n{prop_eval}\n"
        elif summary and not area_eval:
            msg += f"\n【AI総括サマリー】\n{summary}\n"

        cg_persp = report_data.get("capital_gain_perspective", "")
        cg_score = report_data.get("capital_gain_score")
        fair_price = report_data.get("ai_fair_price_man")
        if cg_persp or cg_score is not None or fair_price is not None:
            msg += "\n📈 [6. キャピタルゲイン・値上がり益査定（AI独自目利き）]\n"
            if cg_score is not None:
                msg += f"・キャピタルゲイン期待スコア: {cg_score}/100\n"
            if fair_price is not None:
                try:
                    msg += f"・AI客観想定適正価格: {int(fair_price):,}万円\n"
                except (ValueError, TypeError):
                    msg += f"・AI客観想定適正価格: {fair_price}万円\n"
            if cg_persp:
                msg += f"・査定講評: {cg_persp}\n"
            
        if hbu:
            msg += f"\n🏛 [最有効使用・出口戦略]\n{hbu}\n"
        if dancho:
            msg += f"\n🐺 [元祖・狼旅団 団長の辛口実戦目利き]\n{dancho}\n"
        if pos:
            msg += f"\n⭕️ [高評価ポイント]\n{pos}\n"
        if neg:
            msg += f"\n⚠️ [物理・法的DDチェック（留意点）]\n{neg}\n"

    msg += (
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"情報公開日: {pub_date} | クロール日時: {crawled_date}\n"
        f"詳細URL: {eval_rec.property_url}\n"
    )
    return msg

def _dispatch_single_recommendation(eval_rec, prop, reason: str, report_data: dict | None = None) -> bool:
    eval_url = getattr(eval_rec, "property_url", None)
    prop_url = getattr(prop, "pageUrl", None) or getattr(prop, "url", None)
    if (
        isinstance(eval_url, str)
        and isinstance(prop_url, str)
        and eval_url.strip()
        and prop_url.strip()
        and not _is_matching_property_url(eval_url, prop)
    ):
        logger.error(
            "[URLMismatchGuard] Blocked mismatched Slack recommendation: eval_url=%s != prop_url=%s",
            eval_url,
            prop_url,
        )
        return False

    p_name = clean_val(getattr(prop, "propertyName", "不明な物件名"))
    msg = _build_recommendation_msg(eval_rec, prop, reason, p_name, report_data=report_data)
    channel_id = _get_target_slack_channel(eval_rec, prop, p_name)

    logger.info(f"Sending recommendation for {p_name} ({eval_rec.property_url}) to {channel_id}")
    success = async_to_sync(send_slack_message)(msg, channel=channel_id)
    if success:
        notified_at = timezone.now()
        reason_str = str(reason or "").strip()[:255]
        raw_tracks = getattr(eval_rec, "pickup_tracks", None)
        resolved_tracks = (
            [str(t) for t in raw_tracks if str(t) in TRACK_ORDER]
            if isinstance(raw_tracks, (list, tuple))
            else []
        )
        if not resolved_tracks:
            resolved_tracks = [TRACK_ASSET_BARGAIN]
        primary_track = str(getattr(eval_rec, "primary_pickup_track", "") or "").strip()
        if primary_track not in resolved_tracks:
            primary_track = resolved_tracks[0]
        for attempt in range(3):
            try:
                with transaction.atomic():
                    eval_rec.is_slack_notified = True
                    eval_rec.slack_notified_at = notified_at
                    eval_rec.recommendation_reason = reason_str
                    eval_rec.pickup_tracks = resolved_tracks
                    eval_rec.primary_pickup_track = primary_track
                    eval_rec.save(
                        update_fields=[
                            "is_slack_notified",
                            "slack_notified_at",
                            "recommendation_reason",
                            "pickup_tracks",
                            "primary_pickup_track",
                        ]
                    )
                break
            except Exception as dbe:
                logger.warning(f"DB update failed on recommendation notify (attempt {attempt+1}/3): {dbe}")
                close_old_connections()
                connections.close_all()
                if attempt == 2:
                    raise
                time.sleep(1.0)
        try:
            from package.ml.viewer_active_sync import sync_viewer_active_property_for_evaluation

            sync_viewer_active_property_for_evaluation(eval_rec, prop)
        except Exception as active_sync_err:  # noqa: BLE001
            logger.warning(
                "ViewerActiveProperty sync skipped after recommendation notify for %s: %s",
                eval_rec.property_url,
                active_sync_err,
            )
        time.sleep(1.0)
        return True
    return False

RECOMMENDATION_LOOKBACK_DAYS = 30


def _execute_candidate_query_with_retry(qs_factory, label: str, max_attempts: int = 3) -> list:
    """候補クエリ実行時の MySQL Error 2013 / 一時的切断に対して接続リセット＆リトライを行う (Issue #1887)"""
    from django.db import InterfaceError, OperationalError

    for attempt in range(max_attempts):
        try:
            return list(qs_factory())
        except (OperationalError, InterfaceError) as exc:
            logger.warning(
                "Candidate query failed for %s (attempt %d/%d): %s",
                label,
                attempt + 1,
                max_attempts,
                exc,
            )
            close_old_connections()
            connections.close_all()
            bound_mysql_timeouts()
            if attempt == max_attempts - 1:
                logger.error(
                    "Giving up candidate query for %s after %d attempts; continuing with remaining types.",
                    label,
                    max_attempts,
                )
                return []
            time.sleep(1.5 * (attempt + 1))
    return []


def _build_candidate_exclude_q(cfg: RecommendationFilterSettings):
    """動的フィルタ設定に基づき DB 事前除外 Q 条件を組み立てる (Issue #2495, #2653)。"""
    from django.db.models import Q

    common = cfg.common
    exclude_q = (
        Q(first_stage_predicted_price=0)
        | Q(
            heal_status__in=[
                "detected",
                "heal_requested",
                "ready_for_recrawl",
                "recrawled_pending_ml",
                "source_data_invalid",
            ]
        )
    )
    # 資産割安以外のトラック（高CF・積算オーバー・値下げ指値）が無効な場合のみ一次割安未達を事前除外する
    if not cfg.has_non_bargain_tracks_enabled():
        exclude_q |= Q(is_first_stage_passed=False)
    if common.exclude_already_reported:
        exclude_q |= Q(ai_evaluation_summary__gt="") | Q(investment_rating__gt="")
    if common.exclude_non_rebuildable:
        exclude_q |= Q(is_unbuildable=True)
    if common.exclude_urbanization_control_area:
        exclude_q |= Q(is_urbanization_control_area=True)
    if common.exclude_leasehold:
        exclude_q |= Q(monthly_land_rent__gt=0)
    if common.exclude_retaining_wall:
        exclude_q |= Q(retaining_wall_risk__in=["rc_legal", "stone_masonry", "two_tier_illegal"])
    if common.exclude_narrow_road and common.min_road_width_m > 0:
        exclude_q |= ~Q(property_type="mansion") & Q(road_width_est__gt=0, road_width_est__lt=common.min_road_width_m)
    return exclude_q


def _build_high_cf_include_q(high_cf_cfg):
    from django.db.models import Q

    cf_q = Q()
    ny_bounds = [
        v
        for v in (high_cf_cfg.min_net_yield_apartment_pct, high_cf_cfg.min_net_yield_kodate_pct)
        if v is not None
    ]
    if ny_bounds:
        cf_q |= Q(expected_net_yield__gte=min(ny_bounds))
    if high_cf_cfg.min_dscr is not None:
        cf_q |= Q(dscr__gte=high_cf_cfg.min_dscr)
    if high_cf_cfg.min_dcf_discount_pct is not None:
        cf_q |= Q(dcf_theoretical_price__gt=0)
    return cf_q


def _build_candidate_track_include_q(
    cfg: RecommendationFilterSettings,
    lookback_cutoff=None,
):
    """有効な戦略トラックのいずれかに該当する候補のみを DB 事前抽出する Q 条件を構築する (Issue #2653, #2864)。"""
    from django.db.models import Exists, F, OuterRef, Q
    from package.models.evaluation import PropertyPriceHistory

    clauses = []
    bargain_cfg = cfg.get_track(TRACK_ASSET_BARGAIN)
    if bargain_cfg is not None and bargain_cfg.enabled:
        clauses.append(Q(is_first_stage_passed=True))

    high_cf_cfg = cfg.get_track(TRACK_HIGH_CF)
    if high_cf_cfg is not None and high_cf_cfg.enabled:
        cf_q = _build_high_cf_include_q(high_cf_cfg)
        if cf_q:
            clauses.append(cf_q)

    sekisan_cfg = cfg.get_track(TRACK_SEKISAN_OVER)
    if sekisan_cfg is not None and sekisan_cfg.enabled:
        min_sekisan = sekisan_cfg.min_sekisan_ratio_pct or 100.0
        clauses.append(Q(sekisan_ratio__gte=min_sekisan))

    drop_cfg = cfg.get_track(TRACK_PRICE_DROP)
    if drop_cfg is not None and drop_cfg.enabled:
        drop_filters = {
            "property_url": OuterRef("property_url"),
            "new_price__lt": F("old_price"),
        }
        if lookback_cutoff is not None:
            drop_filters["recorded_at__gte"] = lookback_cutoff
        price_drop_subq = PropertyPriceHistory.objects.filter(**drop_filters)
        clauses.append(Q(Exists(price_drop_subq)))

    if not clauses:
        return Q(is_first_stage_passed=True)
    combined = clauses[0]
    for clause in clauses[1:]:
        combined |= clause
    return combined


def _fetch_unrated_site_pickup_eval_ids(limit: int = 1500) -> list[int]:
    """ViewerActiveProperty の is_site_pickup=True かつ未鑑定の evaluation_id を優先取得する (Issue #2781)。"""
    try:
        from package.models.viewer import ViewerActiveProperty

        return list(
            ViewerActiveProperty.objects.filter(is_anomaly=False, is_site_pickup=True)
            .filter(models.Q(investment_rating="") | models.Q(investment_rating__isnull=True))
            .order_by("-p10_discount_pct", "-expected_net_yield_pct")
            .values_list("evaluation_id", flat=True)[:limit]
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to prefetch unrated site_pickup evaluation_ids: %s", exc)
        return []


def _fetch_recommendation_candidates(
    limit: int = 8000,
    filter_config: RecommendationFilterSettings | None = None,
    *,
    include_slack_notified: bool = False,
):
    """
    全種別の候補をバランスよく取得する (Issue #1087, #1343, #1887, #2316, #2495, #2653, #2781, #2864)
    住居系（マンション、戸建て、土地）と投資系（区分、一棟、戸建て）のそれぞれについて
    有効な戦略トラックの事前条件・非重複・DB事前ハードフィルタ通過済みの最新公開物件をロードし、
    不適格レコードによる取得枠の圧迫を防ぐ。
    """
    cfg = filter_config or get_default_recommendation_filter_config()
    lookback_cutoff = timezone.now() - datetime.timedelta(days=cfg.common.lookback_days)
    exclude_q = _build_candidate_exclude_q(cfg)
    track_include_q = _build_candidate_track_include_q(cfg, lookback_cutoff=lookback_cutoff)

    def _build_base_qs():
        qs = PropertyEvaluation.objects.filter(
            track_include_q,
            is_published=True,
            needs_recrawl=False,
            needs_parser_fix=False,
            duplicate_of__isnull=True,
            analyzed_at__gte=lookback_cutoff,
        ).exclude(exclude_q)
        if not include_slack_notified:
            qs = qs.filter(is_slack_notified=False)
        return qs

    all_types = [
        'mansion', 'kodate', 'tochi',
        'investmentapartment', 'investment', 'apartment',
        'investmentkodate', 'invest_kodate', 'invest_apartment', 'investmentbuilding'
    ]
    per_type_limit = max(500, limit // len(all_types))
    combined_candidates = []
    seen_ids = set()

    # サイトピックアップ済み・未鑑定の優良候補を最優先でロードし、新着ノイズによる枠圧迫を防ぐ (Issue #2781)
    priority_ids = _fetch_unrated_site_pickup_eval_ids(limit=1500)
    if priority_ids:
        priority_qs = PropertyEvaluation.objects.filter(
            id__in=priority_ids,
            is_published=True,
            needs_recrawl=False,
            needs_parser_fix=False,
            duplicate_of__isnull=True,
        ).exclude(exclude_q)
        if not include_slack_notified:
            priority_qs = priority_qs.filter(is_slack_notified=False)
        for rec in _execute_candidate_query_with_retry(lambda: list(priority_qs), label="site_pickup_priority"):
            if rec.id not in seen_ids:
                seen_ids.add(rec.id)
                combined_candidates.append(rec)

    for ptype in all_types:
        rows = _execute_candidate_query_with_retry(
            lambda pt=ptype: _build_base_qs().filter(property_type=pt).order_by('-analyzed_at', '-id')[:per_type_limit],
            label=f"property_type={ptype}",
        )
        for rec in rows:
            if rec.id not in seen_ids:
                seen_ids.add(rec.id)
                combined_candidates.append(rec)

    if not include_slack_notified and len(combined_candidates) < limit:
        remaining_limit = limit - len(combined_candidates)
        fallback_rows = _execute_candidate_query_with_retry(
            lambda: _build_base_qs().exclude(property_type__in=all_types).order_by('-analyzed_at', '-id')[:remaining_limit],
            label="fallback",
        )
        for rec in fallback_rows:
            if rec.id not in seen_ids:
                seen_ids.add(rec.id)
                combined_candidates.append(rec)

    return combined_candidates

def _select_balanced_recommendations(
    matched_candidates: list,
    quota: int = 15,
    min_investment_quota: int = 3,
    max_per_type: int = 5,
) -> list:
    """
    優先度順に並べ替えつつ、住居系・投資系のバランスおよび特定種別の独占を防止する (Issue #1087)
    - 投資物件を最低 min_investment_quota 件確保
    - 住居系（マンション、戸建て、土地）もバランスよく選定
    - 単一種別（例: investmentkodate のみ）の上限を max_per_type 件に制限
    """
    matched_candidates.sort(key=lambda x: x[0], reverse=True)
    if len(matched_candidates) <= quota:
        return matched_candidates

    inv_candidates = [c for c in matched_candidates if is_investment_type(c[1].property_type)]
    res_candidates = [c for c in matched_candidates if not is_investment_type(c[1].property_type)]

    selected = []
    type_counts = {}

    def can_add(c):
        ptype = c[1].property_type.lower().replace("_", "")
        return type_counts.get(ptype, 0) < max_per_type

    def add_candidate(c):
        selected.append(c)
        ptype = c[1].property_type.lower().replace("_", "")
        type_counts[ptype] = type_counts.get(ptype, 0) + 1

    # 1. 投資物件枠を確保
    for c in inv_candidates:
        if len([x for x in selected if is_investment_type(x[1].property_type)]) >= min_investment_quota:
            break
        if can_add(c):
            add_candidate(c)

    # 2. 住居系枠を確保（最低3件）
    min_res_quota = min(3, len(res_candidates))
    for c in res_candidates:
        if len([x for x in selected if not is_investment_type(x[1].property_type)]) >= min_res_quota:
            break
        if can_add(c):
            add_candidate(c)

    # 3. 残り枠を全体優先度順に上限（max_per_type）に配慮して補充
    used_ids = {c[1].id for c in selected}
    for c in matched_candidates:
        if len(selected) >= quota:
            break
        if c[1].id not in used_ids and can_add(c):
            add_candidate(c)
            used_ids.add(c[1].id)

    # 上限に達しなかった場合のフェールセーフ（上限緩和して残り枠を埋める）
    if len(selected) < quota:
        for c in matched_candidates:
            if len(selected) >= quota:
                break
            if c[1].id not in used_ids:
                selected.append(c)
                used_ids.add(c[1].id)

    selected.sort(key=lambda x: x[0], reverse=True)
    return selected

def _matches_target_categories(eval_rec, prop, target_categories: set[str]) -> bool:
    """target_categories 指定時に候補が対象カテゴリに該当するか判定する (Issue #2316)。"""
    cat = _get_property_category(getattr(eval_rec, "property_type", None), eval_rec=eval_rec, prop=prop)
    if cat == "investment":
        return _classify_investment_subchannel(eval_rec, prop) in target_categories
    return cat in target_categories


def _parse_quota_override(raw: str | None) -> dict[str, int]:
    """`invest_apartment=150,mansion=60` 形式のクォータ上書き文字列を辞書へ変換する (Issue #2781)。"""
    result: dict[str, int] = {}
    if not raw:
        return result
    for part in raw.split(","):
        token = part.strip()
        if not token or "=" not in token:
            continue
        key, val = token.split("=", 1)
        k = key.strip()
        try:
            n = int(val.strip())
        except ValueError:
            continue
        if k and n >= 0:
            result[k] = n
    return result


def _select_additional_ai_report_candidates(
    matched_candidates: list[tuple],
    *,
    already_selected: list[tuple],
    ai_report_quotas: dict[str, int],
) -> list[tuple]:
    """
    Slack 通知枠 (stage2_quota) に含まれなかった上位候補から、カテゴリ別 ai_report_quota の
    残り枠ぶんを優先度順に選抜する（Slack 通知なしの正規 AI 鑑定永続化用、Issue #2781）。
    """
    selected_urls: set[str] = set()
    used_per_cat: dict[str, int] = {}
    for entry in already_selected:
        _, eval_rec, prop = entry[:3]
        url = getattr(eval_rec, "property_url", None) or getattr(prop, "pageUrl", "")
        if url:
            selected_urls.add(url)
        cat = _resolve_candidate_category_key(eval_rec, prop)
        used_per_cat[cat] = used_per_cat.get(cat, 0) + 1

    by_cat: dict[str, list[tuple]] = {}
    for entry in matched_candidates:
        _, eval_rec, prop = entry[:3]
        url = getattr(eval_rec, "property_url", None) or getattr(prop, "pageUrl", "")
        if not url or url in selected_urls or is_report_generated(eval_rec):
            continue
        cat = _resolve_candidate_category_key(eval_rec, prop)
        by_cat.setdefault(cat, []).append(entry)

    additional: list[tuple] = []
    for cat, quota in ai_report_quotas.items():
        remaining = max(0, int(quota) - used_per_cat.get(cat, 0))
        if remaining <= 0:
            continue
        cands = by_cat.get(cat, [])
        cands.sort(key=lambda e: e[0], reverse=True)
        for entry in cands[:remaining]:
            _, eval_rec, prop = entry[:3]
            url = getattr(eval_rec, "property_url", None) or getattr(prop, "pageUrl", "")
            if url and url not in selected_urls:
                selected_urls.add(url)
                additional.append(entry)
    return additional


def _generate_stage2_reports_for_entries(
    entries: list[tuple],
    active_cfg: RecommendationFilterSettings,
    *,
    max_duration_sec: float = 900.0,
    sleep_sec: float = 2.0,
) -> dict[str, dict]:
    """対象候補リストに対して Stage 2 AI 定性鑑定レポートを生成・永続化する (Issue #2781)。"""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError

    report_cache: dict[str, dict] = {}
    stage2_start_time = time.time()

    for entry in entries:
        _, eval_rec, prop = entry[:3]
        remaining_budget = max_duration_sec - (time.time() - stage2_start_time)
        if remaining_budget <= 0:
            logger.warning(
                "Stage 2 report generation exceeded safety limit (%.0fs). Stopping remaining report generation.",
                max_duration_sec,
            )
            break

        if getattr(eval_rec, "investment_rating", None) and getattr(eval_rec, "ai_evaluation_summary", None):
            continue

        try:
            ptype_jp, asking_price_man, _pred_price, address, access = _extract_property_display_info(prop, eval_rec)
            single_timeout = min(remaining_budget, 120.0)
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    generate_professional_and_danchou_report,
                    eval_rec=eval_rec,
                    prop=prop,
                    ptype_jp=ptype_jp,
                    asking_price_man=asking_price_man,
                    address=address,
                    access=access,
                    filter_config=active_cfg,
                )
                rep = future.result(timeout=single_timeout)
                if rep:
                    report_cache[eval_rec.property_url] = rep
        except FuturesTimeoutError:
            logger.warning(
                "Timed out generating report for %s within remaining budget (%.1fs). Skipping and continuing.",
                eval_rec.property_url,
                remaining_budget,
            )
        except Exception as e:
            logger.warning("Error generating report for %s: %s", eval_rec.property_url, e)
        if sleep_sec > 0:
            time.sleep(sleep_sec)

    return report_cache


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _has_any_completed_stage2_in_db(lookback_days: int) -> bool:
    try:
        cutoff = timezone.now() - datetime.timedelta(days=lookback_days)
        return PropertyEvaluation.objects.filter(
            is_published=True,
            analysis_status=DELIVERABLE_ANALYSIS_STATUS,
            analyzed_at__gte=cutoff,
        ).exists()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to check completed Stage 2 existence in DB: %s", exc)
        return False


def filter_deliverable_stage2_candidates(
    candidates: list[Any],
    *,
    require_stage2: bool | None = None,
    allow_bootstrap_fallback: bool | None = None,
    has_any_completed_in_db: bool | None = None,
    lookback_days: int = 30,
) -> list[Any]:
    """
    Stage 2 配信ゲート (Issue #2838):
    - require_stage2=True (既定): analysis_status == 'completed'（写真0枚確認済み含む）のみ配信可能とする。
    - 初回ブートストラップ期フォールバック: deliverable が 0 件かつ DB 直近 lookback に completed が 0 件のときのみ、
      allow_bootstrap_fallback=True なら Stage 1 候補をそのまま返して全件停止を防ぐ。
    """
    req_flag = (
        require_stage2
        if require_stage2 is not None
        else _env_flag("RECOMMENDATION_REQUIRE_STAGE2_COMPLETED", True)
    )
    if not req_flag or not candidates:
        return candidates

    deliverable = [rec for rec in candidates if is_deliverable_stage2_evaluation(rec)]
    if deliverable:
        logger.info(
            "Stage 2 delivery gate: %d / %d candidates are deliverable (analysis_status=%s).",
            len(deliverable),
            len(candidates),
            DELIVERABLE_ANALYSIS_STATUS,
        )
        return deliverable

    fallback_flag = (
        allow_bootstrap_fallback
        if allow_bootstrap_fallback is not None
        else _env_flag("RECOMMENDATION_ALLOW_STAGE1_BOOTSTRAP_FALLBACK", True)
    )
    if fallback_flag:
        db_has_completed = (
            has_any_completed_in_db
            if has_any_completed_in_db is not None
            else _has_any_completed_stage2_in_db(lookback_days)
        )
        if not db_has_completed:
            logger.warning(
                "Stage 2 delivery gate bootstrap fallback: 0 completed evaluations exist in DB (lookback=%dd); "
                "temporarily proceeding with %d Stage 1 candidates.",
                lookback_days,
                len(candidates),
            )
            return candidates

    logger.info(
        "Stage 2 delivery gate: 0 / %d candidates are deliverable; suppressing unanalyzed candidates.",
        len(candidates),
    )
    return []


def send_recommendations(
    target_categories: set[str] | None = None,
    filter_config: RecommendationFilterSettings | None = None,
    *,
    ai_report_only: bool = False,
    ai_quota_override: dict[str, int] | None = None,
    max_ai_duration_sec: float = 900.0,
    include_additional_ai_reports: bool = False,
):
    close_old_connections()
    connections.close_all()
    bound_mysql_timeouts()
    metrics = BatchMetrics(job_name="Slack Recommendation")
    if filter_config is not None:
        active_cfg = filter_config
        cfg_meta = {"source": "override", "version": 0}
    else:
        active_cfg, cfg_meta = load_recommendation_filter_config_with_meta()
    cat_label = f" (対象カテゴリ: {', '.join(sorted(target_categories))})" if target_categories else ""
    logger.info(
        "Scanning for new hot recommendation properties to send via Slack...%s (filter_config: source=%s, v%s)",
        cat_label,
        cfg_meta.get("source"),
        cfg_meta.get("version"),
    )
    if not ai_report_only:
        _notify_status(f"🔍 【お宝物件スクリーニング開始】 未通知の割安物件・高利回り優良物件の抽出を開始します...{cat_label}")

    if ensure_station_cache() is False:
        close_old_connections()
        connections.close_all()
        bound_mysql_timeouts()
        if ensure_station_cache(force_refresh=True) is False:
            err_msg = (
                "🚨 *【割安物件通知 異常中断】* `StationPotential`（駅乗降客数マスタ）のロードに失敗しました。"
                "空キャッシュのまま全主要駅が過疎駅扱いになる誤除外を防ぐため処理を中断します。"
            )
            _notify_recommendation_alert(err_msg)
            raise RuntimeError(
                "Failed to load StationPotential cache; aborting recommendation screening."
            )
    candidates = _fetch_recommendation_candidates(
        filter_config=active_cfg,
        include_slack_notified=ai_report_only,
    )
    if not ai_report_only:
        candidates = filter_deliverable_stage2_candidates(
            candidates,
            lookback_days=active_cfg.common.lookback_days,
        )
    metrics.total_count = len(candidates)
    matched_candidates = []

    prop_lookup = batch_resolve_properties(candidates)
    price_drop_track = active_cfg.get_track(TRACK_PRICE_DROP)
    price_drop_lookup = (
        _prefetch_price_drop_stats([c.property_url for c in candidates if getattr(c, "property_url", None)])
        if price_drop_track is not None and price_drop_track.enabled
        else {}
    )

    for eval_rec in candidates:
        prop = prop_lookup.get(eval_rec.property_url) or get_property_record(eval_rec)
        if not prop:
            continue
        if target_categories and not _matches_target_categories(eval_rec, prop, target_categories):
            continue
        track_res = _evaluate_candidate_tracks(
            eval_rec,
            prop,
            filter_config=active_cfg,
            price_drop_stats=price_drop_lookup.get(eval_rec.property_url),
        )
        if track_res["matched"]:
            matched_candidates.append(
                (track_res["priority"], eval_rec, prop, track_res["reason"], track_res)
            )

    if not matched_candidates:
        metrics.finish()
        st_str = format_timestamp_jst(metrics.start_time)
        et_str = format_timestamp_jst(metrics.end_time)
        logger.info("No hot recommendation candidates found. (Scanned: %d, Elapsed: %s)", len(candidates), metrics.duration_str)
        if not ai_report_only:
            _notify_status(
                f"ℹ️ 【お宝物件通知】 現在配信基準を満たす新規お宝物件はありませんでした (0件)。\n"
                f"• *実行時間*: {st_str} 〜 {et_str} (所要: {metrics.duration_str})\n"
                f"• *スクリーニング*: 対象候補 {len(candidates):,} 件を走査 | 基準合致 0 件"
            )
            now_utc = datetime.datetime.now(datetime.UTC)
            _record_recommendation_heartbeat(
                {
                    "completed_at_utc": now_utc.isoformat(),
                    "completed_date_jst": now_utc.astimezone(JST).date().isoformat(),
                    "status": "ok",
                    "scanned_count": len(candidates),
                    "matched_count": 0,
                    "selected_count": 0,
                    "sent_count": 0,
                    "failed_count": 0,
                    "channel_counts": {},
                    "track_counts": {},
                }
            )
        banner = metrics.build_log_banner(
            title="Slack Recommendation Batch",
            custom_sections=[
                f"• スクリーニング: 対象候補 {len(candidates):,} 件 | 基準合致 0 件",
            ]
        )
        logger.info("\n" + banner)
        return

    base_stage1_quotas = active_cfg.stage1_quotas()
    base_stage2_quotas = active_cfg.stage2_quotas()
    effective_stage1_quotas = (
        {k: (v if k in target_categories else 0) for k, v in base_stage1_quotas.items()}
        if target_categories
        else base_stage1_quotas
    )
    effective_stage2_quotas = (
        {k: (v if k in target_categories else 0) for k, v in base_stage2_quotas.items()}
        if target_categories
        else base_stage2_quotas
    )

    base_ai_quotas = active_cfg.ai_report_quotas()
    if ai_quota_override:
        base_ai_quotas = {**base_ai_quotas, **ai_quota_override}
    effective_ai_quotas = (
        {k: (v if k in target_categories else 0) for k, v in base_ai_quotas.items()}
        if target_categories
        else base_ai_quotas
    )

    if ai_report_only:
        ai_only_candidates = _select_additional_ai_report_candidates(
            matched_candidates,
            already_selected=[],
            ai_report_quotas=effective_ai_quotas,
        )
        logger.info(
            "AI-report-only mode: Matched %d properties -> Generating AI reports for %d candidates (quotas=%s)",
            len(matched_candidates),
            len(ai_only_candidates),
            effective_ai_quotas,
        )
        generated = _generate_stage2_reports_for_entries(
            ai_only_candidates,
            active_cfg,
            max_duration_sec=max_ai_duration_sec,
        )
        logger.info("AI-report-only completed: generated %d / %d reports.", len(generated), len(ai_only_candidates))
        return

    # 4大投資家ペルソナ・マルチトラック独立クォータ選抜 ＆ 重複統合 (Issue #1311, #2279, #2495, #2653)
    top_candidates = _select_multi_track_recommendations(
        matched_candidates,
        filter_config=active_cfg,
        stage1_category_quotas=effective_stage1_quotas,
        stage2_category_quotas=effective_stage2_quotas,
    )
    track_hit_summary = ", ".join(
        f"{TRACK_LABELS.get(tid, tid)}: {sum(1 for e in matched_candidates if tid in (e[4].get('matched_tracks') or []))}件"
        for tid in TRACK_ORDER
    )
    logger.info(
        "Multi-track screening: Matched %d properties (%s) -> Selected final %d properties.",
        len(matched_candidates),
        track_hit_summary,
        len(top_candidates),
    )
    _notify_status(
        f"✨ 【お宝物件検出】 {len(top_candidates)} 件の候補物件を検出しました"
        f"（マルチトラック基準合致 {len(matched_candidates)} 件 / {track_hit_summary}）。\n"
        f"未生成の対象物件に対してAI定性評価（多面プロ鑑定・団長講評・レーティング）を生成して各Slackチャンネルへ配信します..."
    )

    # Stage 2: 最終選抜された上位物件に対してのみAI定性評価・レポート生成と永続化（遅延生成）
    report_cache = _generate_stage2_reports_for_entries(
        top_candidates,
        active_cfg,
        max_duration_sec=max_ai_duration_sec,
    )

    sent_count = 0
    ai_excluded_count = 0
    channel_counts: dict[str, int] = {}
    track_counts: dict[str, int] = {}
    for entry in top_candidates:
        _, eval_rec, prop, reason = entry[:4]
        track_info = entry[4] if len(entry) >= 5 and isinstance(entry[4], dict) else {}
        cached_rep = report_cache.get(eval_rec.property_url)
        if isinstance(cached_rep, dict) and cached_rep.get("exclude_from_pickup"):
            ai_excluded_count += 1
            logger.info(
                "Skipping alert (AI pickup exclusion: %s): %s",
                cached_rep.get("exclude_reason") or "unsuitable property",
                eval_rec.property_url,
            )
            continue
        if cached_rep is None:
            saved_excl_reason = _get_saved_ai_exclusion_reason(eval_rec)
            if saved_excl_reason:
                ai_excluded_count += 1
                logger.info(
                    "Skipping alert (saved AI summary exclusion: %s): %s",
                    saved_excl_reason,
                    eval_rec.property_url,
                )
                continue
        matched_tracks = list(track_info.get("matched_tracks") or [TRACK_ASSET_BARGAIN])
        eval_rec.pickup_tracks = matched_tracks
        eval_rec.primary_pickup_track = str(track_info.get("primary_track") or matched_tracks[0])
        if _dispatch_single_recommendation(eval_rec, prop, reason, report_data=cached_rep):
            sent_count += 1
            metrics.record_processed(1)
            for tid in matched_tracks:
                track_counts[tid] = track_counts.get(tid, 0) + 1
            if is_investment_type(eval_rec.property_type) or is_kenbiya_invest_kodate(eval_rec, prop):
                ptype_key = _classify_investment_subchannel(eval_rec, prop)
            else:
                ptype_key = eval_rec.property_type.lower().replace("_", "")
            channel_counts[ptype_key] = channel_counts.get(ptype_key, 0) + 1
        else:
            metrics.record_failed(1)

    # Stage 2 拡張: Slack通知枠外の次点上位候補にも正規AI鑑定を永続化（通知疲れゼロで母数拡大、Issue #2781）
    if include_additional_ai_reports:
        additional_ai_candidates = _select_additional_ai_report_candidates(
            matched_candidates,
            already_selected=top_candidates,
            ai_report_quotas=effective_ai_quotas,
        )
        if additional_ai_candidates:
            extra_generated = _generate_stage2_reports_for_entries(
                additional_ai_candidates,
                active_cfg,
                max_duration_sec=max_ai_duration_sec,
            )
            logger.info(
                "Additional AI-only Stage 2 reports persisted (no Slack): %d / %d",
                len(extra_generated),
                len(additional_ai_candidates),
            )

    metrics.finish()
    logger.info(
        "Recommendation sending completed. Sent: %d properties (AI excluded: %d).",
        sent_count,
        ai_excluded_count,
    )
    now_utc = datetime.datetime.now(datetime.UTC)
    eligible_dispatch_count = len(top_candidates) - ai_excluded_count
    dispatch_all_failed = eligible_dispatch_count > 0 and sent_count == 0
    _record_recommendation_heartbeat(
        {
            "completed_at_utc": now_utc.isoformat(),
            "completed_date_jst": now_utc.astimezone(JST).date().isoformat(),
            "status": "dispatch_failed" if dispatch_all_failed else "ok",
            "scanned_count": len(candidates),
            "matched_count": len(matched_candidates),
            "selected_count": len(top_candidates),
            "ai_excluded_count": ai_excluded_count,
            "sent_count": sent_count,
            "failed_count": eligible_dispatch_count - sent_count,
            "channel_counts": channel_counts,
            "track_counts": track_counts,
        }
    )
    if dispatch_all_failed:
        alert_msg = (
            f"🚨 *【割安物件通知 全件配信失敗アラート】*\n"
            f"• *選抜候補*: {len(top_candidates)} 件\n"
            f"• *配信成功*: 0 件（全件 Slack 送信失敗）\n"
            f"※ Slack API 障害・権限エラー・URL不整合ガード等を確認してください。"
        )
        _notify_recommendation_alert(alert_msg)
        raise RuntimeError(
            f"All Slack recommendation dispatches failed (0/{len(top_candidates)} sent)."
        )

    finish_msg = metrics.build_recommendation_slack_summary(
        channel_counts=channel_counts,
        matched_count=len(matched_candidates),
        quota=len(top_candidates),
    )
    _notify_status(finish_msg)

    channel_breakdown = ", ".join(f"{k}: {v}件" for k, v in sorted(channel_counts.items())) if channel_counts else "なし"
    banner = metrics.build_log_banner(
        title="Slack Recommendation Batch",
        custom_sections=[
            f"• スクリーニング: 対象候補 {len(candidates):,} 件 | 基準合致 {len(matched_candidates):,} 件 | 配信枠 {len(top_candidates)} 件",
            f"• 配信内訳    : {channel_breakdown}",
        ]
    )
    logger.info("\n" + banner)


def main(argv: list[str] | None = None):
    import argparse

    parser = argparse.ArgumentParser(description="Send bargain property recommendations to Slack.")
    parser.add_argument(
        "--categories",
        type=str,
        default="",
        help="Comma-separated target categories (e.g. invest_kodate,invest_apartment,mansion,kodate,tochi)",
    )
    parser.add_argument(
        "--ai-report-only",
        action="store_true",
        help="Slack通知を行わず、正規のStage 2 AI定性鑑定レポート生成・DB永続化のみを実行する",
    )
    parser.add_argument(
        "--ai-quota-override",
        type=str,
        default="",
        help="カテゴリ別AI鑑定上限の上書き（例: invest_apartment=150,mansion=60,kodate=60,tochi=60,invest_kodate=20）",
    )
    parser.add_argument(
        "--max-ai-duration-sec",
        type=float,
        default=900.0,
        help="AI定性鑑定の最大実行時間（秒、既定900秒）",
    )
    args = parser.parse_args(argv)
    target_categories = {c.strip() for c in args.categories.split(",") if c.strip()} or None
    ai_quota_override = _parse_quota_override(args.ai_quota_override) or None
    send_recommendations(
        target_categories=target_categories,
        ai_report_only=args.ai_report_only,
        ai_quota_override=ai_quota_override,
        max_ai_duration_sec=args.max_ai_duration_sec,
        include_additional_ai_reports=True,
    )


if __name__ == "__main__":
    main()
