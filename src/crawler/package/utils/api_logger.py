# -*- coding: utf-8 -*-
import os
import time
import logging
from typing import Any
from flask import Flask, request, g

from package.utils.newrelic_helper import notice_error

logger = logging.getLogger(__name__)

DEFAULT_SLOW_REQUEST_THRESHOLD_MS = 5000.0

SENSITIVE_KEY_SUBSTRINGS = (
    "password", "secret", "token", "api_key", "apikey", "authorization",
    "cookie", "credential", "auth"
)


def _get_slow_request_threshold_ms() -> float:
    """Resolve slow-request warning threshold in milliseconds."""
    raw = os.getenv("API_SLOW_REQUEST_THRESHOLD_MS", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_SLOW_REQUEST_THRESHOLD_MS


def _get_db_target_context() -> tuple[str, str]:
    """Return configured DB host and port for diagnostic log correlation."""
    return (
        os.getenv("DB_HOST", "unknown"),
        os.getenv("DB_PORT", "unknown"),
    )


def mask_sensitive_data(data: Any) -> Any:
    """
    リクエスト/レスポンス内の認証情報・機密データを再帰的にマスキングします。
    """
    if data is None:
        return None

    if isinstance(data, dict):
        masked_dict: dict[str, Any] = {}
        for k, v in data.items():
            k_lower = str(k).lower().replace("-", "_")
            if any(sub in k_lower for sub in SENSITIVE_KEY_SUBSTRINGS):
                masked_dict[k] = "***"
            elif isinstance(v, (dict, list)):
                masked_dict[k] = mask_sensitive_data(v)
            else:
                masked_dict[k] = v
        return masked_dict

    if isinstance(data, list):
        return [mask_sensitive_data(item) for item in data]

    return data


def get_logged_body_preview(body: Any, max_len: int = 2000) -> Any:
    """
    長大なレスポンスやバイナリデータをクランプしてプレビュー文字列を返します。
    改行・連続空白を圧縮して Cloud Logging での複数行分割を防ぎます。
    """
    if body is None:
        return None

    if isinstance(body, (dict, list)):
        body_str = str(mask_sensitive_data(body))
        body_str = " ".join(body_str.split())
        if len(body_str) > max_len:
            suffix = f"... (truncated, total {len(body_str)} chars)"
            avail = max_len - len(suffix)
            if avail > 0:
                return body_str[:avail] + suffix
            return body_str[:max_len]
        return body_str

    if isinstance(body, (str, bytes)):
        text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body)
        text = " ".join(text.split())
        if len(text) > max_len:
            suffix = f"... (truncated, total {len(text)} chars)"
            avail = max_len - len(suffix)
            if avail > 0:
                return text[:avail] + suffix
            return text[:max_len]
        return text

    return " ".join(str(body).split())[:max_len]


def _is_skip_path(path: str) -> bool:
    """ヘルスチェック・Swagger等の定常・静的アクセスパス判定"""
    return path in ('/', '/health', '/api/health') or path.startswith(('/docs', '/static'))


def _extract_request_body() -> Any:
    """リクエストボディの抽出とマスキング"""
    if request.is_json:
        return mask_sensitive_data(request.get_json(silent=True))
    if request.form:
        return mask_sensitive_data(request.form.to_dict())
    if request.data:
        return get_logged_body_preview(request.get_data(as_text=True), max_len=2000)
    return None


def _extract_response_body(response) -> Any:
    """レスポンスボディの抽出とマスキング・クランプ"""
    content_type = response.headers.get('Content-Type', '')
    if 'application/json' in content_type:
        try:
            return mask_sensitive_data(response.get_json())
        except Exception:
            return get_logged_body_preview(response.get_data(as_text=True), max_len=2000)
    if 'text/' in content_type:
        return get_logged_body_preview(response.get_data(as_text=True), max_len=1000)
    return None


def _get_response_log_level(status_code: int) -> int:
    """ステータスコードに応じたログレベル判定"""
    if status_code >= 500:
        return logging.ERROR
    if status_code >= 400:
        return logging.WARNING
    return logging.INFO


def log_api_request():
    """リクエスト受信時のログ出力フック"""
    g.request_start_time = time.time()
    if _is_skip_path(request.path):
        return None

    try:
        req_params = request.args.to_dict() if request.args else None
        req_body = _extract_request_body()
        logging.info(
            f"[API Request] {request.method} {request.path} | "
            f"Params: {req_params} | Body: {req_body}"
        )
    except Exception as e:
        logging.warning(f"Failed to log API request payload: {e}")

    return None


def log_api_response(response):
    """レスポンス返却時のログ出力フック"""
    if _is_skip_path(request.path):
        return response

    try:
        start_t = getattr(g, 'request_start_time', None)
        duration_ms = round((time.time() - start_t) * 1000, 2) if start_t else None
        resp_body = _extract_response_body(response)
        log_level = _get_response_log_level(response.status_code)

        logging.log(
            log_level,
            f"[API Response] {request.method} {request.path} | "
            f"Status: {response.status_code} | Duration: {duration_ms}ms | Body: {resp_body}"
        )

        threshold_ms = _get_slow_request_threshold_ms()
        if duration_ms is not None and duration_ms >= threshold_ms:
            db_host, db_port = _get_db_target_context()
            logging.warning(
                f"[API SlowRequest] {request.method} {request.path} | "
                f"Status: {response.status_code} | Duration: {duration_ms}ms "
                f"(threshold={threshold_ms}ms) | DB: {db_host}:{db_port}"
            )
    except Exception as e:
        logging.warning(f"Failed to log API response payload: {e}")

    return response


def log_api_exception(exc: BaseException | None) -> None:
    """未捕捉例外（DB接続タイムアウト・OperationalError等）発生時の診断ログ＆New Relic報告フック"""
    if exc is None or _is_skip_path(request.path):
        return

    try:
        start_t = getattr(g, 'request_start_time', None)
        duration_ms = round((time.time() - start_t) * 1000, 2) if start_t else None
        db_host, db_port = _get_db_target_context()
        err_type = type(exc).__name__
        err_msg = get_logged_body_preview(str(exc), max_len=1000)

        logging.error(
            f"[API Exception] {request.method} {request.path} | "
            f"Error: {err_type}: {err_msg} | Duration: {duration_ms}ms | DB: {db_host}:{db_port}"
        )
        if isinstance(exc, Exception):
            notice_error(
                exc,
                custom_params={
                    "endpoint": request.path,
                    "method": request.method,
                    "duration_ms": duration_ms,
                    "db_host": db_host,
                    "db_port": db_port,
                    "error_type": err_type,
                },
            )
    except Exception as e:
        logging.warning(f"Failed to log API exception diagnostic: {e}")


def setup_api_logging(app: Flask) -> None:
    """
    Flask アプリケーションに対してリクエスト・レスポンスおよび例外診断ログフックを登録します。
    """
    app.before_request(log_api_request)
    app.after_request(log_api_response)
    app.teardown_request(log_api_exception)

