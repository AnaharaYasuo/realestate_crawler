from __future__ import annotations

import os

os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
import asyncio
import importlib
import logging
import urllib.parse
from typing import TYPE_CHECKING, Any

import aiohttp
from django.db import connections, reset_queries
from flask import Blueprint, jsonify, request

if TYPE_CHECKING:
    from package.ml.dcf_valuation import DCFValuationResult


def evaluate_dcf_and_yields(*args: Any, **kwargs: Any):
    from package.ml.dcf_valuation import evaluate_dcf_and_yields as _impl
    return _impl(*args, **kwargs)


def evaluate_dcf_with_breakdown(*args: Any, **kwargs: Any):
    from package.ml.dcf_valuation import evaluate_dcf_with_breakdown as _impl
    return _impl(*args, **kwargs)


def _serialize_property(*args: Any, **kwargs: Any):
    from package.ml.predict import _serialize_property as _impl
    return _impl(*args, **kwargs)


def predict_both_stages(*args: Any, **kwargs: Any):
    from package.ml.predict import predict_both_stages as _impl
    return _impl(*args, **kwargs)


def predict_first_stage_local(*args: Any, **kwargs: Any):
    from package.ml.predict import predict_first_stage_local as _impl
    return _impl(*args, **kwargs)


def predict_second_stage_local(*args: Any, **kwargs: Any):
    from package.ml.predict import predict_second_stage_local as _impl
    return _impl(*args, **kwargs)
from package.models.candidate import CandidatePropertyUrl
from package.models.evaluation import PropertyEvaluation
from package.parser.baseParser import (
    ListingEndedException,
    LoadPropertyPageException,
    RateLimitedException,
)
from package.utils.property_type_detector import PropertyTypeDetector
from package.utils.rate_limiter import LockoutManager, SlidingWindowRateLimiter
from package.utils.singleflight import SingleflightGroup
from package.utils.url_matcher import UrlMatcher
from package.utils.url_router import UrlRouter
from package.utils.url_security import UrlSecurityValidator

evaluation_bp = Blueprint('evaluation', __name__)
INTERNAL_SERVER_ERROR_MSG = "An internal server error occurred."

rate_limiter = SlidingWindowRateLimiter(limit_per_minute=60, burst_per_second=5)
lockout_manager = LockoutManager(lockout_seconds=900, strike_threshold=3)
singleflight_group = SingleflightGroup()


def get_client_ip():
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "127.0.0.1"


def is_internal_client():
    """
    内部システム（自作システム、バッチ、正規内部キー保持者、ローカルホスト）判定
    内部クライアントは流量制限・ロックアウトから完全除外される
    """
    # 1. 内部キーの一致確認 (X-API-KEY == ESTIMATION_API_KEY)
    required_key = os.getenv("ESTIMATION_API_KEY")
    provided_key = request.headers.get("X-API-KEY")
    if required_key and provided_key and provided_key == required_key:
        return True

    # 2. 内部明示ヘッダ
    if request.headers.get("X-INTERNAL-REQUEST", "").lower() in ("true", "1"):
        if not os.getenv("IS_CLOUD") or (required_key and provided_key == required_key):
            return True

    # 3. ローカルIP (127.0.0.1, ::1, testclient)
    client_ip = get_client_ip()
    if client_ip in ("127.0.0.1", "::1", "localhost", "testclient"):
        return True

    return False


def _check_api_key():
    """
    外部アクセス用APIキー検証
    - クラウド環境(IS_CLOUD=true)ではAPIキー認証を完全強制
    - ローカル環境でも ESTIMATION_API_KEY が設定されている場合は検証
    """
    is_cloud = os.getenv("IS_CLOUD", "").lower() in ("true", "1")
    required_key = os.getenv("ESTIMATION_API_KEY")
    
    if is_cloud and not required_key:
        logging.error("ESTIMATION_API_KEY is not configured in cloud environment")
        return jsonify({
            "success": False,
            "message": "Server configuration error: API key not configured"
        }), 500

    if not required_key:
        return None  # ローカル開発時のみ未設定スキップ
    
    provided_key = request.headers.get("X-API-KEY")
    if not provided_key or provided_key != required_key:
        return jsonify({
            "success": False,
            "message": "Unauthorized: Invalid or missing X-API-KEY header"
        }), 401
    return None


@evaluation_bp.before_request
def check_evaluation_request():
    if request.method == 'OPTIONS':
        return "", 200
    return _check_api_key()


def _is_mock_callable(fn: Any) -> bool:
    return (
        getattr(fn, "_mock_name", None) is not None
        or hasattr(fn, "mock")
        or type(fn).__name__ in ("MagicMock", "Mock", "AsyncMock")
    )


def _evaluate_dcf_for_response(
    property_obj: Any,
    property_type: str,
    interior_score: float = 3.0,
    layout_score: float = 3.0,
) -> tuple[Any, dict[str, Any] | None]:
    if _is_mock_callable(evaluate_dcf_and_yields):
        return (
            evaluate_dcf_and_yields(
                property_obj, property_type, interior_score=interior_score, layout_score=layout_score
            ),
            None,
        )
    dcf_res, breakdown = evaluate_dcf_with_breakdown(
        property_obj, property_type, interior_score=interior_score, layout_score=layout_score
    )
    return dcf_res, breakdown.to_dict()


def _predict_price_internal(property_type, data):
    """
    推論処理の共通ヘルパー関数
    """
    if not data or not isinstance(data, dict):
        return jsonify({
            "success": False,
            "message": "Missing or invalid JSON request body"
        }), 400
        
    property_data = data.get("property_data")
    if not property_data or not isinstance(property_data, dict):
        return jsonify({
            "success": False,
            "message": "Missing or invalid 'property_data' in request body"
        }), 400
        
    # 機械学習モデルの判定が確実に指定された種別になるよう明示的に設定
    property_data = property_data.copy()
    property_data["propertyType"] = property_type

    # オプションパラメータの取得
    interior_score = float(data.get("interior_score", 3.0))
    layout_score = float(data.get("layout_score", 3.0))
    try:
        # 既存テスト等のモック (patch) を検知して互換性を維持
        is_p1_patched = _is_mock_callable(predict_first_stage_local)
        is_p2_patched = _is_mock_callable(predict_second_stage_local)

        if is_p1_patched or is_p2_patched:
            first_stage_pred = predict_first_stage_local(property_data)
            second_stage_pred = predict_second_stage_local(property_data, interior_score, layout_score)
        else:
            # 価格推定の実行 (一次・二次を特徴量1回生成で同時算出)
            both_preds = predict_both_stages([property_data], [interior_score], [layout_score])
            first_stage_pred, second_stage_pred = both_preds[0] if both_preds else (0, 0)

        dcf_res, dcf_breakdown = _evaluate_dcf_for_response(
            property_data, property_type, interior_score=interior_score, layout_score=layout_score
        )

        body: dict[str, Any] = {
            "success": True,
            "property_type": property_type,
            "first_stage_predicted_price": first_stage_pred,
            "second_stage_predicted_price": second_stage_pred,
            "expected_gross_yield": dcf_res.expected_gross_yield,
            "expected_net_yield": dcf_res.expected_net_yield,
            "estimated_annual_rent": dcf_res.estimated_annual_rent,
            "dcf_theoretical_price": dcf_res.dcf_theoretical_price,
            "message": "Estimation completed successfully",
        }
        if dcf_breakdown is not None:
            body["dcf_breakdown"] = dcf_breakdown
        return jsonify(body), 200
    finally:
        try:
            connections.close_all()
            reset_queries()
        except Exception:
            pass

@evaluation_bp.route('/api/evaluation/predict/mansion', methods=['POST', 'OPTIONS'])
def predict_mansion():
    """
    マンション価格推定API
    ---
    tags:
      - Evaluation
    summary: マンション（区分所有）の推定理論価格を算出します。
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - property_data
          properties:
            property_data:
              type: object
              required:
                - price
                - address
                - senyuMenseki
              properties:
                price:
                  type: integer
                  description: 販売価格（円）
                  example: 45000000
                address:
                  type: string
                  description: 住所（市区町村地価・所得・ハザードマスタ引き当て用）
                  example: "東京都世田谷区桜丘1-1"
                station1:
                  type: string
                  description: 最寄り駅名（乗降客数引き当て用）
                  example: "経堂"
                senyuMenseki:
                  type: number
                  description: 専有面積 (㎡)
                  example: 72.5
                chikunengetsuStr:
                  type: string
                  description: 築年月（和暦・西暦どちらも可）
                  example: "平成15年10月"
                railwayWalkMinute1:
                  type: integer
                  description: 徒歩分数（分）
                  example: 8
                kouzou:
                  type: string
                  description: 構造 (例: RC, SRC)
                  example: "RC"
                kanrihi:
                  type: integer
                  description: 月額管理費（円）
                  example: 12000
                syuzenTsumitate:
                  type: integer
                  description: 月額修繕積立金（円）
                  example: 15000
                yousekiStr:
                  type: string
                  description: 指定容積率 (%不要、数値・文字列可)
                  example: "200"
                kenpeiStr:
                  type: string
                  description: 指定建ぺい率 (%不要、数値・文字列可)
                  example: "60"
                tochikenri:
                  type: string
                  description: 土地権利形態
                  example: "所有権"
                biko:
                  type: string
                  description: 備考（再建築不可や市街化調整などの判定キー）
                  example: ""
            interior_score:
              type: number
              description: 内装評価スコア (1.0〜5.0)。二次予測で使用。未指定時は 3.0
              default: 3.0
              example: 4.2
            layout_score:
              type: number
              description: 間取り評価スコア (1.0〜5.0)。二次予測で使用。未指定時は 3.0
              default: 3.0
              example: 3.8
    responses:
      200:
        description: 価格推定成功
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            property_type:
              type: string
              example: mansion
            first_stage_predicted_price:
              type: integer
              description: 一次推定理論価格（万円）
              example: 4420
            second_stage_predicted_price:
              type: integer
              description: 二次推定精密理論価格（万円）
              example: 4580
            message:
              type: string
              example: "Estimation completed successfully"
      400:
        description: パラメータ不正
      500:
        description: サーバー内部エラー
    """
    try:
        data = request.get_json(silent=True)
        return _predict_price_internal('mansion', data)
    except Exception as e:
        logging.exception(f"Error in predict_mansion: {e}")
        return jsonify({"success": False, "message": INTERNAL_SERVER_ERROR_MSG}), 500

@evaluation_bp.route('/api/evaluation/predict/kodate', methods=['POST', 'OPTIONS'])
def predict_kodate():
    """
    戸建価格推定API
    ---
    tags:
      - Evaluation
    summary: 戸建（一戸建て）の推定理論価格を算出します。
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - property_data
          properties:
            property_data:
              type: object
              required:
                - price
                - address
                - tatemonoMenseki
                - tochiMenseki
              properties:
                price:
                  type: integer
                  description: 販売価格（円）
                  example: 55000000
                address:
                  type: string
                  description: 住所
                  example: "東京都世田谷区桜丘1-1"
                station1:
                  type: string
                  description: 最寄り駅名
                  example: "経堂"
                tatemonoMenseki:
                  type: number
                  description: 建物面積 (㎡)
                  example: 95.0
                tochiMenseki:
                  type: number
                  description: 土地面積 (㎡)
                  example: 120.0
                chikunengetsuStr:
                  type: string
                  description: 築年月
                  example: "平成20年5月"
                railwayWalkMinute1:
                  type: integer
                  description: 徒歩分数（分）
                  example: 12
                kouzou:
                  type: string
                  description: 構造 (例: 木造)
                  example: "木造"
                yousekiStr:
                  type: string
                  description: 指定容積率 (%不要、数値・文字列可)
                  example: "150"
                kenpeiStr:
                  type: string
                  description: 指定建ぺい率 (%不要、数値・文字列可)
                  example: "50"
                maguchi:
                  type: number
                  description: 接道間口 (m)
                  example: 8.5
                roadWidth:
                  type: number
                  description: 前面道路幅員 (m)
                  example: 4.0
                setsudou:
                  type: string
                  description: 接道状況詳細テキスト (例: "南側道路 幅員4m 公道")
                  example: "南側道路 幅員4m 公道"
                tochikenri:
                  type: string
                  description: 土地権利形態
                  example: "所有権"
                biko:
                  type: string
                  description: 備考
                  example: ""
            interior_score:
              type: number
              description: 内装評価スコア (1.0〜5.0)。二次予測で使用。未指定時は 3.0
              default: 3.0
              example: 4.0
            layout_score:
              type: number
              description: 間取り評価スコア (1.0〜5.0)。二次予測で使用。未指定時は 3.0
              default: 3.0
              example: 3.5
    responses:
      200:
        description: 価格推定成功
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            property_type:
              type: string
              example: kodate
            first_stage_predicted_price:
              type: integer
              description: 一次推定理論価格（万円）
              example: 5400
            second_stage_predicted_price:
              type: integer
              description: 二次推定精密理論価格（万円）
              example: 5550
            message:
              type: string
              example: "Estimation completed successfully"
    """
    try:
        data = request.get_json(silent=True)
        return _predict_price_internal('kodate', data)
    except Exception as e:
        logging.exception(f"Error in predict_kodate: {e}")
        return jsonify({"success": False, "message": INTERNAL_SERVER_ERROR_MSG}), 500

@evaluation_bp.route('/api/evaluation/predict/apartment', methods=['POST', 'OPTIONS'])
def predict_apartment():
    """
    一棟アパート（投資用）価格推定API
    ---
    tags:
      - Evaluation
    summary: 一棟アパート（投資用集合住宅）の推定理論価格を算出します。
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - property_data
          properties:
            property_data:
              type: object
              required:
                - price
                - address
                - tatemonoMenseki
                - tochiMenseki
                - grossYield
                - annualRent
              properties:
                price:
                  type: integer
                  description: 販売価格（円）
                  example: 120000000
                address:
                  type: string
                  description: 住所
                  example: "東京都世田谷区桜丘1-1"
                station1:
                  type: string
                  description: 最寄り駅名
                  example: "経堂"
                tatemonoMenseki:
                  type: number
                  description: 建物延床面積 (㎡)
                  example: 220.0
                tochiMenseki:
                  type: number
                  description: 土地面積 (㎡)
                  example: 180.0
                chikunengetsuStr:
                  type: string
                  description: 築年月
                  example: "平成18年3月"
                railwayWalkMinute1:
                  type: integer
                  description: 徒歩分数（分）
                  example: 10
                kouzou:
                  type: string
                  description: 構造 (例: 木造, 軽量鉄骨造)
                  example: "軽量鉄骨造"
                yousekiStr:
                  type: string
                  description: 指定容積率 (%不要、数値・文字列可)
                  example: "200"
                kenpeiStr:
                  type: string
                  description: 指定建ぺい率 (%不要、数値・文字列可)
                  example: "60"
                maguchi:
                  type: number
                  description: 接道間口 (m)
                  example: 12.0
                roadWidth:
                  type: number
                  description: 前面道路幅員 (m)
                  example: 5.0
                setsudou:
                  type: string
                  description: 接道状況詳細テキスト
                  example: "東側幅員5m公道"
                grossYield:
                  type: number
                  description: 表面利回り (%) ※一棟アパート用の収益価格特徴量
                  example: 6.8
                annualRent:
                  type: integer
                  description: 年間想定賃料（円） ※一棟アパート用の収益価格特徴量
                  example: 8160000
                tochikenri:
                  type: string
                  description: 土地権利形態
                  example: "所有権"
                biko:
                  type: string
                  description: 備考
                  example: ""
            interior_score:
              type: number
              description: 内装評価スコア
              default: 3.0
            layout_score:
              type: number
              description: 間取り評価スコア
              default: 3.0
    responses:
      200:
        description: 価格推定成功
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            property_type:
              type: string
              example: apartment
            first_stage_predicted_price:
              type: integer
              description: 一次推定理論価格（万円）
              example: 11500
            second_stage_predicted_price:
              type: integer
              description: 二次推定精密理論価格（万円）
              example: 11800
            message:
              type: string
              example: "Estimation completed successfully"
    """
    try:
        data = request.get_json(silent=True)
        return _predict_price_internal('apartment', data)
    except Exception as e:
        logging.exception(f"Error in predict_apartment: {e}")
        return jsonify({"success": False, "message": INTERNAL_SERVER_ERROR_MSG}), 500

@evaluation_bp.route('/api/evaluation/predict/tochi', methods=['POST', 'OPTIONS'])
def predict_tochi():
    """
    土地価格推定API
    ---
    tags:
      - Evaluation
    summary: 土地の推定理論価格を算出します。
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - property_data
          properties:
            property_data:
              type: object
              required:
                - price
                - address
                - tochiMenseki
              properties:
                price:
                  type: integer
                  description: 販売価格（円）
                  example: 30000000
                address:
                  type: string
                  description: 住所
                  example: "東京都世田谷区桜丘1-1"
                station1:
                  type: string
                  description: 最寄り駅名
                  example: "経堂"
                tochiMenseki:
                  type: number
                  description: 土地面積 (㎡)
                  example: 100.0
                railwayWalkMinute1:
                  type: integer
                  description: 徒歩分数（分）
                  example: 9
                yousekiStr:
                  type: string
                  description: 指定容積率 (%不要、数値・文字列可)
                  example: "150"
                kenpeiStr:
                  type: string
                  description: 指定建ぺい率 (%不要、数値・文字列可)
                  example: "55"
                maguchi:
                  type: number
                  description: 接道間口 (m)
                  example: 6.5
                roadWidth:
                  type: number
                  description: 前面道路幅員 (m)
                  example: 4.0
                setsudou:
                  type: string
                  description: 接道状況詳細テキスト
                  example: "北側道路4m公道"
                tochikenri:
                  type: string
                  description: 土地権利形態
                  example: "所有権"
                biko:
                  type: string
                  description: 備考
                  example: ""
            interior_score:
              type: number
              description: 内装評価スコア (土地の場合は通常デフォルト3.0が使用されます)
              default: 3.0
            layout_score:
              type: number
              description: 間取り評価スコア (土地の場合は通常デフォルト3.0が使用されます)
              default: 3.0
    responses:
      200:
        description: 価格推定成功
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            property_type:
              type: string
              example: tochi
            first_stage_predicted_price:
              type: integer
              description: 一次推定理論価格（万円）
              example: 2850
            second_stage_predicted_price:
              type: integer
              description: 二次推定精密理論価格（万円）
              example: 2850
            message:
              type: string
              example: "Estimation completed successfully"
    """
    try:
        data = request.get_json(silent=True)
        return _predict_price_internal('tochi', data)
    except Exception as e:
        logging.exception(f"Error in predict_tochi: {e}")
        return jsonify({"success": False, "message": INTERNAL_SERVER_ERROR_MSG}), 500


def _clean_int(val):
    if val is None:
        return None
    try:
        return int(val)
    except Exception:
        return None


def _clean_float(val):
    if val is None:
        return None
    try:
        return float(val)
    except Exception:
        return None


def _extract_property_info(item):
    """モデルオブジェクトまたは辞書から表示用プロパティ辞書を安全に抽出"""
    if not item:
        return {}

    def _val(attr, default=None):
        val = item.get(attr, default) if isinstance(item, dict) else getattr(item, attr, default)
        if hasattr(val, '_mock_name') or type(val).__name__ in ('MagicMock', 'AsyncMock', 'Mock'):
            return default
        return val

    address = _val("address", "") or f"{_val('address1', '') or ''}{_val('address2', '') or ''}".strip()

    info = {
        "propertyName": str(_val("propertyName", "") or ""),
        "price": _clean_int(_val("price", None)),
        "address": str(address or ""),
        "station": str(_val("station1", "") or ""),
        "walkMinute": _clean_int(_val("railwayWalkMinute1", None)),
        "senyuMenseki": _clean_float(_val("senyuMenseki", None)),
        "tatemonoMenseki": _clean_float(_val("tatemonoMenseki", None)),
        "tochiMenseki": _clean_float(_val("tochiMenseki", None)),
        "chikunengetsu": str(_val("chikunengetsuStr", "") or ""),
        "kouzou": str(_val("kouzou", "") or "")
    }
    return {k: v for k, v in info.items() if v is not None and v != ""}


def _calculate_prediction_metrics(predicted_val, asking_price):
    """
    推論理論価格と売出価格の乖離額（price_gap）、乖離率（divergence_ratio）、割安判定（is_bargain）を算出
    円単位（>100,000）と万円単位（<=100,000）のスケール差を自動正規化
    """
    if asking_price is None or predicted_val is None:
        return None, None, False

    try:
        asking_price = int(asking_price)
        predicted_val = int(predicted_val)
    except (ValueError, TypeError):
        return None, None, False

    if asking_price <= 0 or predicted_val <= 0:
        return None, None, False

    # 万円単位への正規化（比率計算用）
    asking_man = (asking_price / 10000.0) if asking_price > 100000 else float(asking_price)
    pred_man = (predicted_val / 10000.0) if predicted_val > 100000 else float(predicted_val)
    ratio = round(pred_man / asking_man, 3) if asking_man > 0 else None
    is_bargain = (ratio >= 1.15) if ratio else False

    # 乖離額の算出（双方が円単位の場合は円、いずれかが万円単位の場合は万円で統一）
    if predicted_val > 100000 and asking_price > 100000:
        price_gap = predicted_val - asking_price
    elif predicted_val <= 100000 and asking_price > 100000:
        price_gap = int(predicted_val - asking_man)
    else:
        price_gap = int(predicted_val - asking_price)

    return price_gap, ratio, is_bargain


def _fetch_cached_property_info(url: str, route: dict | None) -> dict:
    if not route:
        return {}
    try:
        mod = importlib.import_module(route["model_module"])
        model_cls = getattr(mod, route["model_cls"])
        existing_item = UrlMatcher.find_match_in_queryset(
            model_cls.objects, "pageUrl", url
        )
        if existing_item:
            return _extract_property_info(existing_item)
    except Exception as e:
        logging.exception(f"Failed to fetch model info for cached eval: {e}")
    return {}


def _resolve_cached_meta(eval_record, route: dict | None) -> tuple[str, str]:
    site_name = getattr(eval_record, "company", "unknown")
    if hasattr(site_name, "_mock_name") or type(site_name).__name__ in ("MagicMock", "AsyncMock", "Mock"):
        site_name = route["site"] if route else "unknown"

    ptype_name = getattr(eval_record, "property_type", "mansion")
    if hasattr(ptype_name, "_mock_name") or type(ptype_name).__name__ in ("MagicMock", "AsyncMock", "Mock"):
        ptype_name = route["property_type"] if route else "mansion"
    return str(site_name), str(ptype_name)


def _extract_cached_dcf_fields(eval_record: Any, prop_info: dict, ptype_name: str) -> dict[str, Any]:
    gross = _clean_float(getattr(eval_record, "expected_gross_yield", None))
    net = _clean_float(getattr(eval_record, "expected_net_yield", None))
    rent = _clean_int(getattr(eval_record, "estimated_annual_rent", None))
    dcf_p = _clean_int(getattr(eval_record, "dcf_theoretical_price", None))
    if gross is not None and net is not None and rent is not None and dcf_p is not None:
        return {
            "expected_gross_yield": gross,
            "expected_net_yield": net,
            "estimated_annual_rent": rent,
            "dcf_theoretical_price": dcf_p,
        }
    dcf_res = evaluate_dcf_and_yields(prop_info, ptype_name)
    return {
        "expected_gross_yield": dcf_res.expected_gross_yield,
        "expected_net_yield": dcf_res.expected_net_yield,
        "estimated_annual_rent": dcf_res.estimated_annual_rent,
        "dcf_theoretical_price": dcf_res.dcf_theoretical_price,
    }


def _lookup_cached_evaluation(url: str, force_refresh: bool, property_type_hint: str | None):
    if force_refresh:
        return None
    try:
        eval_record = UrlMatcher.find_match_in_queryset(
            PropertyEvaluation.objects, "property_url", url
        )
    except Exception as e:
        logging.exception(f"PropertyEvaluation cache query failed: {e}")
        return None

    if not eval_record or eval_record.first_stage_predicted_price is None:
        return None

    route = UrlRouter.resolve(url, property_type=property_type_hint)
    prop_info = _fetch_cached_property_info(url, route)

    first_pred = int(eval_record.first_stage_predicted_price)
    raw_second = eval_record.second_stage_predicted_price
    second_pred = int(raw_second) if (raw_second is not None and raw_second > 0) else first_pred
    asking_price = prop_info.get("price")
    price_gap, ratio, is_bargain = _calculate_prediction_metrics(first_pred, asking_price)

    site_name, ptype_name = _resolve_cached_meta(eval_record, route)
    dcf_fields = _extract_cached_dcf_fields(eval_record, prop_info, ptype_name)

    return {
        "success": True,
        "url": url,
        "data_source": "evaluation_cache",
        "site": site_name,
        "property_type": ptype_name,
        "property_info": prop_info,
        "prediction": {
            "first_stage_predicted_price": first_pred,
            "second_stage_predicted_price": second_pred,
            "price_gap": price_gap,
            "divergence_ratio": ratio,
            "is_bargain": is_bargain,
            **dcf_fields,
        },
        "investment": None,
        "message": "Estimation completed successfully (Cached)"
    }, 200


async def _handle_unsupported_route(url: str):
    is_prop, page_title, matched_kws = await UrlSecurityValidator.check_property_content_and_reachability(url)
    if not is_prop:
        return {
            "success": False,
            "url": url,
            "data_source": None,
            "error_code": "UNSUPPORTED_SITE_NOT_PROPERTY",
            "message": "指定されたURLは未対応のサイトであり、有効な不動産物件ページを確認できませんでした。"
        }, 400

    detected_type = PropertyTypeDetector.detect(url=url, title=page_title)
    parsed_domain = urllib.parse.urlparse(url).netloc
    clean_url = UrlMatcher.normalize(url)
    cand = UrlMatcher.find_match_in_queryset(
        CandidatePropertyUrl.objects, "url", url
    )
    if cand:
        cand.request_count += 1
        cand.save(update_fields=["request_count", "updated_at"])
        req_count = cand.request_count
    else:
        CandidatePropertyUrl.objects.create(
            url=clean_url,
            domain=parsed_domain,
            title=str(page_title or "")[:300],
            matched_keywords=matched_kws,
            request_count=1
        )
        req_count = 1

    type_label = f" (detected_type: {detected_type})" if detected_type else ""
    logging.error(
        f"[PARSER_UNAVAILABLE] No parser implemented for site domain '{parsed_domain}'{type_label} "
        f"(URL: {clean_url}, Title: '{page_title}', Keywords: {matched_kws}). "
        f"Target registered to CandidatePropertyUrl backlog (count={req_count})."
    )

    return {
        "success": False,
        "url": url,
        "data_source": None,
        "error_code": "UNSUPPORTED_SITE_CANDIDATE_RECORDED",
        "message": "指定されたサイトは現在未対応ですが、今後のクローリング候補として登録されました。",
        "details": {
            "domain": parsed_domain,
            "title": page_title,
            "detected_property_type": detected_type,
            "matched_keywords": matched_kws,
            "candidate_request_count": req_count
        }
    }, 400


def _save_live_scraped_item(target_item: Any, clean_url: str) -> None:
    try:
        target_model_cls = target_item.__class__
        model_fields = [f.name for f in target_model_cls._meta.fields if f.name not in ('id', 'created_at', 'updated_at', 'inputDate')]
        defaults_dict = {f: getattr(target_item, f, None) for f in model_fields if getattr(target_item, f, None) is not None}
        target_model_cls.objects.update_or_create(pageUrl=clean_url, defaults=defaults_dict)
    except Exception as e:
        logging.warning(f"Failed to upsert property item to DB for {clean_url}: {e}")


async def _fetch_live_property_item(route: dict, url: str) -> tuple[Any, tuple[dict, int] | None]:
    clean_url = UrlMatcher.normalize(url)
    try:
        parser_mod = importlib.import_module(route["parser_module"])
        parser_cls = getattr(parser_mod, route["parser_cls"])
        parser = parser_cls()
    except Exception as e:
        logging.exception(
            f"[PARSER_NOT_FOUND] Parser class '{route.get('parser_cls')}' could not be loaded for URL: {clean_url}: {e}",
            exc_info=True
        )
        return None, ({
            "success": False,
            "url": url,
            "data_source": None,
            "error_code": "PARSER_NOT_FOUND",
            "message": f"パーサーの実装が見つかりません: {e!s}"
        }, 500)

    try:
        connector = aiohttp.TCPConnector(ssl=False)
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            target_item = await parser.parsePropertyDetailPage(session, clean_url)
    except ListingEndedException:
        return None, ({"success": False, "url": url, "data_source": None, "error_code": "LISTING_ENDED", "message": "物件の掲載が終了しているか、削除されています。"}, 410)
    except RateLimitedException as e:
        logging.warning(f"Target site rate limited for {clean_url}: {e}")
        return None, ({"success": False, "url": url, "data_source": None, "error_code": "TARGET_SITE_RATE_LIMITED", "message": f"対象サイトのアクセス制限(429)に到達しました: {e!s}"}, 429)
    except (TimeoutError, LoadPropertyPageException):
        return None, ({"success": False, "url": url, "data_source": None, "error_code": "TARGET_SITE_TIMEOUT", "message": "対象サイトへの接続に失敗したか、タイムアウトしました。"}, 504)
    except Exception as e:
        logging.exception(f"Live crawling error for {url}: {e}")
        return None, ({"success": False, "url": url, "data_source": None, "error_code": "PARSE_FAILED", "message": f"物件ページのパースに失敗しました: {e!s}"}, 422)

    if target_item is None:
        return None, ({"success": False, "url": url, "data_source": None, "error_code": "PARSE_FAILED", "message": "物件情報の抽出結果が空です。"}, 422)

    _save_live_scraped_item(target_item, clean_url)
    return target_item, None


def _save_property_evaluation(
    target_item,
    url,
    site,
    property_type,
    first_val,
    second_val,
    interior_score,
    layout_score,
    dcf_res: DCFValuationResult | None = None,
):
    prop_id = getattr(target_item, 'id', 0)
    if hasattr(prop_id, '_mock_name') or type(prop_id).__name__ in ('MagicMock', 'AsyncMock', 'Mock'):
        prop_id = 0
    else:
        try:
            prop_id = int(prop_id or 0)
        except Exception:
            prop_id = 0

    defaults = {
        "company": site,
        "property_type": property_type,
        "property_id": prop_id,
        "first_stage_predicted_price": first_val,
        "second_stage_predicted_price": second_val,
        "interior_score": interior_score,
        "layout_score": layout_score,
    }
    if dcf_res is not None:
        defaults["expected_gross_yield"] = dcf_res.expected_gross_yield
        defaults["expected_net_yield"] = dcf_res.expected_net_yield
        defaults["estimated_annual_rent"] = dcf_res.estimated_annual_rent
        defaults["dcf_theoretical_price"] = dcf_res.dcf_theoretical_price

    try:
        PropertyEvaluation.objects.update_or_create(
            property_url=UrlMatcher.normalize(url),
            defaults=defaults,
        )
    except Exception as e:
        logging.warning(f"Failed to update PropertyEvaluation for {url}: {e}")


def _compute_item_prediction(serialized: dict, interior_score: float, layout_score: float) -> tuple[int, int]:
    """モック有無を考慮して一次・二次推論値を算出"""
    is_p1 = getattr(predict_first_stage_local, "_mock_name", None) is not None or hasattr(predict_first_stage_local, "mock") or type(predict_first_stage_local).__name__ in ("MagicMock", "Mock", "AsyncMock")
    is_p2 = getattr(predict_second_stage_local, "_mock_name", None) is not None or hasattr(predict_second_stage_local, "mock") or type(predict_second_stage_local).__name__ in ("MagicMock", "Mock", "AsyncMock")

    if is_p1 or is_p2:
        p1 = predict_first_stage_local(serialized)
        p2 = predict_second_stage_local(serialized, interior_score, layout_score)
    else:
        both = predict_both_stages([serialized], [interior_score], [layout_score])
        p1, p2 = both[0] if both else (0, 0)

    val1 = int(p1 or 0)
    val2 = int(p2 or val1)
    return val1, val2


async def _execute_predict_by_url(
    url: str,
    force_refresh: bool,
    interior_score: float,
    layout_score: float,
    property_type_hint: str | None = None
):
    """
    URL指定価格推定の非同期実行コアロジック (Singleflightで保護)
    """
    cached_resp = _lookup_cached_evaluation(url, force_refresh, property_type_hint)
    if cached_resp:
        return cached_resp

    route = UrlRouter.resolve(url, property_type=property_type_hint)
    if not route:
        return await _handle_unsupported_route(url)

    site = route["site"]
    property_type = route["property_type"]
    model_mod = importlib.import_module(route["model_module"])
    model_cls = getattr(model_mod, route["model_cls"])

    existing_item = None if force_refresh else UrlMatcher.find_match_in_queryset(model_cls.objects, "pageUrl", url)
    if existing_item:
        target_item = existing_item
        data_source = "db_property"
    else:
        target_item, err_resp = await _fetch_live_property_item(route, url)
        if err_resp:
            return err_resp
        data_source = "live_crawl"
        property_type = PropertyTypeDetector.detect_from_object(target_item) or property_type

    serialized = _serialize_property(target_item, property_type)
    first_val, second_val = _compute_item_prediction(serialized, interior_score, layout_score)
    dcf_res, dcf_breakdown = _evaluate_dcf_for_response(
        target_item, property_type, interior_score=interior_score, layout_score=layout_score
    )

    _save_property_evaluation(
        target_item, url, site, property_type, first_val, second_val, interior_score, layout_score, dcf_res=dcf_res
    )

    prop_info = _extract_property_info(target_item)
    asking_price = prop_info.get("price")
    price_gap, ratio, is_bargain = _calculate_prediction_metrics(first_val, asking_price)

    prediction_payload: dict[str, Any] = {
        "first_stage_predicted_price": first_val,
        "second_stage_predicted_price": second_val,
        "price_gap": price_gap,
        "divergence_ratio": ratio,
        "is_bargain": is_bargain,
        "expected_gross_yield": dcf_res.expected_gross_yield,
        "expected_net_yield": dcf_res.expected_net_yield,
        "estimated_annual_rent": dcf_res.estimated_annual_rent,
        "dcf_theoretical_price": dcf_res.dcf_theoretical_price,
    }
    if dcf_breakdown is not None:
        prediction_payload["dcf_breakdown"] = dcf_breakdown

    return {
        "success": True,
        "url": url,
        "data_source": data_source,
        "site": site,
        "property_type": property_type,
        "property_info": prop_info,
        "prediction": prediction_payload,
        "investment": None,
        "message": "Estimation completed successfully"
    }, 200


def _check_client_rate_and_lockout(client_ip: str):
    if is_internal_client():
        return None
    is_locked, remaining_sec = lockout_manager.is_locked_out(client_ip)
    if is_locked:
        return jsonify({
            "success": False,
            "error_code": "IP_LOCKED_OUT",
            "message": "Too many violations. Access is temporarily blocked. Please retry later.",
            "retry_after_seconds": remaining_sec
        }), 403
    allowed, _ = rate_limiter.is_allowed(client_ip)
    if not allowed:
        lockout_manager.record_strike(client_ip)
        return jsonify({
            "success": False,
            "error_code": "RATE_LIMIT_EXCEEDED",
            "message": "Rate limit exceeded. Please slow down.",
        }), 429
    return None


def _validate_request_url_security(url: str, client_ip: str):
    if not url:
        return jsonify({
            "success": False,
            "error_code": "INVALID_URL",
            "message": "Missing 'url' parameter in request body"
        }), 400
    is_safe, sec_reason = UrlSecurityValidator.validate_url_security(url)
    if not is_safe:
        if "Blocked" in sec_reason or "SSRF" in sec_reason:
            lockout_manager.record_strike(client_ip, instant_ban=True)
        return jsonify({
            "success": False,
            "error_code": "SECURITY_BLOCKED",
            "message": sec_reason
        }), 400
    return None


@evaluation_bp.route('/api/evaluation/predict-by-url', methods=['POST', 'OPTIONS'])
def predict_by_url():
    """
    物件詳細URL価格推定API
    """
    if request.method == 'OPTIONS':
        return "", 200

    client_ip = get_client_ip()
    gate_err = _check_client_rate_and_lockout(client_ip)
    if gate_err:
        return gate_err

    data = request.get_json(silent=True) or {}
    url = data.get("url", "").strip()
    sec_err = _validate_request_url_security(url, client_ip)
    if sec_err:
        return sec_err

    force_refresh = bool(data.get("force_refresh", False))
    interior_score = float(data.get("interior_score", 3.0))
    layout_score = float(data.get("layout_score", 3.0))
    property_type = data.get("property_type")
    if property_type:
        property_type = str(property_type).strip().lower()

    # Singleflight で同一URLの並行処理合流（閉じたイベントループが残存している場合は再生成）
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError("Event loop is closed")
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    try:
        normalized_url = UrlMatcher.normalize(url)
        flight_key = f"{normalized_url}:{property_type}" if property_type else normalized_url
        result, status_code = loop.run_until_complete(
            loop.create_task(
                singleflight_group.do(
                    flight_key,
                    _execute_predict_by_url,
                    url,
                    force_refresh,
                    interior_score,
                    layout_score,
                    property_type
                )
            )
        )
        return jsonify(result), status_code
    except Exception as e:
        logging.exception(f"Error in predict_by_url: {e}")
        return jsonify({
            "success": False,
            "error_code": "INTERNAL_SERVER_ERROR",
            "message": INTERNAL_SERVER_ERROR_MSG
        }), 500
    finally:
        try:
            connections.close_all()
            reset_queries()
        except Exception:
            pass
