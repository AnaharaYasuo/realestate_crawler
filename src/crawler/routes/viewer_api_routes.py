"""Viewer API routes for fetching evaluated Cloud SQL properties (Issue #2152)."""

from __future__ import annotations

import datetime
import hmac
import logging
import os
import unicodedata
from dataclasses import dataclass
from typing import Any

from django.db import close_old_connections
from django.db.models import F
from flask import Blueprint, g, jsonify, request
from package.ml.features.parsers import _fallback_address
from package.models.evaluation import (
    MunicipalPotential,
    PropertyEvaluation,
    StationPotential,
)
from package.site_registry import SiteRegistry

logger = logging.getLogger(__name__)

viewer_api_bp = Blueprint("viewer_api", __name__)

MAX_VIEWER_LIMIT = 200
MIN_VIEWER_LIMIT = 1
SEARCH_SCAN_LIMIT = 1000
MAX_ROUTE_SLOTS = 5
INTERNAL_SERVER_ERROR_MSG = "An internal server error occurred."
JSON_PAYLOAD_REQUIRED_MSG = "JSON payload is required."
IAP_CERTS_URL = "https://www.gstatic.com/iap/verify/public_key-jwk"
DEFAULT_LOCAL_USER_EMAIL = "anonymous@local"

_TYPE_GROUPS: tuple[tuple[str, ...], ...] = (
    ("mansion",),
    ("kodate",),
    ("tochi",),
    ("invest_kodate", "investment_kodate", "investmentkodate"),
    (
        "apartment",
        "investmentapartment",
        "invest_apartment",
        "investment",
        "investmentbuilding",
        "invest_building",
    ),
)

PROPERTY_TYPE_ALIASES: dict[str, tuple[str, ...]] = {
    alias: group
    for group in _TYPE_GROUPS
    for alias in group
}
PROPERTY_TYPE_ALIASES["investment"] = (
    *PROPERTY_TYPE_ALIASES["apartment"],
    *PROPERTY_TYPE_ALIASES["invest_kodate"],
)


@dataclass
class _ResolvedRecord:
    evaluation: PropertyEvaluation
    prop: Any
    prefecture: str
    city: str
    routes: list[dict[str, Any]]


def _error_response(message: str, status: int) -> tuple[Any, int]:
    return jsonify({"success": False, "message": message}), status


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    return _to_optional_str(value)


def _to_iso_datetime(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    return _to_optional_str(value)


def _parse_allowed_emails() -> set[str]:
    raw = os.getenv("ALLOWED_GOOGLE_EMAILS", "")
    return {entry.strip().lower() for entry in raw.split(",") if entry.strip()}


GOOGLE_AUTH_UNAVAILABLE_MSG = "Server configuration error: google-auth is unavailable"


def _verify_firebase_id_token(token: str) -> tuple[dict[str, str] | None, tuple[Any, int] | None]:
    """Verify a Firebase Authentication ID token against FIREBASE_PROJECT_ID."""
    try:
        from google.auth import exceptions as google_exceptions
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token
    except ImportError:
        logger.error("google-auth is not installed; cannot verify Firebase ID token")
        return None, _error_response(GOOGLE_AUTH_UNAVAILABLE_MSG, 500)

    project_id = os.getenv("FIREBASE_PROJECT_ID", "").strip() or None
    try:
        claims = google_id_token.verify_firebase_token(
            token,
            google_requests.Request(),
            audience=project_id,
        )
    except (ValueError, google_exceptions.GoogleAuthError) as exc:
        logger.warning("Firebase ID token verification failed: %s", exc)
        return None, _error_response("Unauthorized: Invalid Firebase ID token", 401)

    uid = str(claims.get("user_id") or claims.get("sub") or "").strip()
    if not uid:
        return None, _error_response("Unauthorized: Firebase ID token missing uid claim", 401)

    email = str(claims.get("email") or "").strip().lower()
    raw_role = str(claims.get("role") or "").strip().lower()
    role = "owner" if raw_role == "owner" else "member"
    return {"uid": uid, "email": email, "role": role}, None


def _verify_google_id_token(token: str) -> tuple[str | None, tuple[Any, int] | None]:
    try:
        from google.auth import exceptions as google_exceptions
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token
    except ImportError:
        logger.error("google-auth is not installed; cannot verify Google ID token")
        return None, _error_response(GOOGLE_AUTH_UNAVAILABLE_MSG, 500)

    audience = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip() or None
    try:
        claims = google_id_token.verify_oauth2_token(
            token,
            google_requests.Request(),
            audience=audience,
        )
    except (ValueError, google_exceptions.GoogleAuthError) as exc:
        logger.warning("Google ID token verification failed: %s", exc)
        return None, _error_response("Unauthorized: Invalid Google ID token", 401)

    if not claims.get("email_verified"):
        return None, _error_response("Forbidden: Google account email is not verified", 403)

    email = str(claims.get("email", "")).strip().lower()
    if not email:
        return None, _error_response("Unauthorized: Google ID token missing email claim", 401)
    return email, None


def _verify_iap_jwt(token: str) -> tuple[str | None, tuple[Any, int] | None]:
    """Verify Cloud Run IAP signed JWT (`X-Goog-IAP-JWT-Assertion`) against IAP_AUDIENCE."""
    audience = os.getenv("IAP_AUDIENCE", "").strip()
    if not audience:
        logger.error("IAP_AUDIENCE is not configured; cannot verify IAP JWT")
        return None, _error_response("Server configuration error: IAP_AUDIENCE is not configured", 500)

    try:
        from google.auth import exceptions as google_exceptions
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token
    except ImportError:
        logger.error("google-auth is not installed; cannot verify IAP JWT")
        return None, _error_response(GOOGLE_AUTH_UNAVAILABLE_MSG, 500)

    try:
        claims = google_id_token.verify_token(
            token,
            google_requests.Request(),
            audience=audience,
            certs_url=IAP_CERTS_URL,
        )
    except (ValueError, google_exceptions.GoogleAuthError) as exc:
        logger.warning("IAP JWT verification failed: %s", exc)
        return None, _error_response("Unauthorized: Invalid IAP JWT assertion", 401)

    email = str(claims.get("email", "")).strip().lower()
    if not email:
        return None, _error_response("Unauthorized: IAP JWT missing email claim", 401)
    return email, None


def _extract_bearer_token() -> str | None:
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        return token or None
    return None


def _is_email_allowed(email: str, allowed_emails: set[str]) -> bool:
    return bool(email) and any(
        hmac.compare_digest(email, candidate) for candidate in allowed_emails
    )


def _authorize_token_identity(
    verified_email: str | None,
    err: tuple[Any, int] | None,
    allowed_emails: set[str],
    forbidden_message: str,
) -> tuple[str | None, tuple[Any, int] | None]:
    if err is not None:
        return None, err
    if allowed_emails and not _is_email_allowed(verified_email or "", allowed_emails):
        return None, _error_response(forbidden_message, 403)
    return verified_email, None


def _normalize_viewer_role(raw_role: str | None, *, default: str = "member") -> str:
    role = (raw_role or "").strip().lower()
    if role in ("guest", "member", "owner"):
        return role
    return default


def _build_email_identity(email: str) -> dict[str, str]:
    role = _normalize_viewer_role(request.headers.get("X-Viewer-Role"), default="member")
    return {"uid": email, "email": email, "role": role}


def _resolve_bearer_identity(
    bearer_token: str,
    allowed_emails: set[str],
    *,
    firebase_enabled: bool,
    require_firebase: bool,
) -> tuple[dict[str, str] | None, tuple[Any, int] | None]:
    if firebase_enabled:
        fb_identity, fb_err = _verify_firebase_id_token(bearer_token)
        if fb_identity is not None:
            return fb_identity, None
        if require_firebase:
            return None, fb_err

    email, err = _verify_google_id_token(bearer_token)
    verified_email, auth_err = _authorize_token_identity(
        email, err, allowed_emails, "Forbidden: Google account is not authorized"
    )
    if auth_err is not None:
        return None, auth_err
    return _build_email_identity(verified_email or ""), None


def _resolve_iap_identity(
    iap_jwt: str,
    allowed_emails: set[str],
) -> tuple[dict[str, str] | None, tuple[Any, int] | None]:
    email, err = _verify_iap_jwt(iap_jwt)
    verified_email, auth_err = _authorize_token_identity(
        email, err, allowed_emails, "Forbidden: IAP account is not authorized"
    )
    if auth_err is not None:
        return None, auth_err
    return _build_email_identity(verified_email or ""), None


def _resolve_viewer_identity(
    allowed_emails: set[str],
) -> tuple[dict[str, str] | None, tuple[Any, int] | None]:
    require_firebase = os.getenv("REQUIRE_FIREBASE_AUTH", "").lower() in ("true", "1")
    firebase_enabled = bool(os.getenv("FIREBASE_PROJECT_ID", "").strip()) or require_firebase

    bearer_token = _extract_bearer_token()
    if bearer_token is not None:
        return _resolve_bearer_identity(
            bearer_token,
            allowed_emails,
            firebase_enabled=firebase_enabled,
            require_firebase=require_firebase,
        )
    if require_firebase:
        return None, _error_response("Unauthorized: Missing Authorization Bearer Firebase ID token", 401)

    header_uid = request.headers.get("X-Viewer-User-Id", "").strip()[:128]
    if header_uid:
        header_email = request.headers.get("X-Viewer-User-Email", "").strip().lower()[:254]
        header_role = _normalize_viewer_role(request.headers.get("X-Viewer-Role"), default="member")
        return {"uid": header_uid, "email": header_email, "role": header_role}, None

    iap_jwt = request.headers.get("X-Goog-IAP-JWT-Assertion", "").strip()
    if iap_jwt:
        return _resolve_iap_identity(iap_jwt, allowed_emails)
    if os.getenv("REQUIRE_IAP_AUTH", "").lower() in ("true", "1"):
        return None, _error_response("Unauthorized: Missing X-Goog-IAP-JWT-Assertion header", 401)
    if os.getenv("REQUIRE_GOOGLE_ID_TOKEN", "").lower() in ("true", "1"):
        return None, _error_response("Unauthorized: Missing Authorization Bearer Google ID token", 401)

    user_email = request.headers.get("X-Viewer-User-Email", "").strip().lower()
    if allowed_emails and not _is_email_allowed(user_email, allowed_emails):
        return None, _error_response("Forbidden: X-Viewer-User-Email is not authorized", 403)
    return _build_email_identity(user_email or DEFAULT_LOCAL_USER_EMAIL), None


def _check_viewer_auth() -> tuple[Any, int] | None:
    is_cloud = os.getenv("IS_CLOUD", "").lower() in ("true", "1")
    required_key = os.getenv("ESTIMATION_API_KEY", "")

    if is_cloud and not required_key:
        logger.error("ESTIMATION_API_KEY is not configured in cloud environment")
        return _error_response("Server configuration error: ESTIMATION_API_KEY is not configured", 500)

    provided_key = request.headers.get("X-API-KEY", "")
    if required_key and not hmac.compare_digest(provided_key, required_key):
        return _error_response("Unauthorized: Invalid or missing X-API-KEY header", 401)

    identity, err = _resolve_viewer_identity(_parse_allowed_emails())
    if err is not None:
        return err

    resolved = identity or {"uid": DEFAULT_LOCAL_USER_EMAIL, "email": DEFAULT_LOCAL_USER_EMAIL, "role": "member"}
    g.viewer_user_id = resolved.get("uid") or DEFAULT_LOCAL_USER_EMAIL
    g.viewer_user_email = resolved.get("email", "")
    g.viewer_role = resolved.get("role") or "member"
    return None


def _current_viewer_user_id() -> str:
    return str(getattr(g, "viewer_user_id", "") or _current_viewer_email() or DEFAULT_LOCAL_USER_EMAIL).strip()


def _current_viewer_email() -> str:
    return str(getattr(g, "viewer_user_email", "") or "").strip().lower()


def _current_viewer_role() -> str:
    return str(getattr(g, "viewer_role", "") or "member").strip().lower()


@viewer_api_bp.before_request
def enforce_viewer_auth():
    if request.method == "OPTIONS":
        return "", 200
    return _check_viewer_auth()


def _parse_limit(raw_limit: str | None) -> int:
    if not raw_limit:
        return MAX_VIEWER_LIMIT
    try:
        parsed = int(raw_limit)
    except ValueError:
        return MAX_VIEWER_LIMIT
    return max(MIN_VIEWER_LIMIT, min(MAX_VIEWER_LIMIT, parsed))


def _extract_routes(prop: Any) -> list[dict[str, Any]]:
    routes: list[dict[str, Any]] = []
    for idx in range(1, MAX_ROUTE_SLOTS + 1):
        railway = str(getattr(prop, f"railway{idx}", "") or "").strip()
        station = str(getattr(prop, f"station{idx}", "") or "").strip()
        walk_min = _to_int(getattr(prop, f"railwayWalkMinute{idx}", None))
        if railway or station:
            routes.append({
                "railway": railway,
                "station": station,
                "walkMinute": walk_min,
            })
    return routes


def _extract_kaisu(prop: Any) -> str | None:
    raw_kaisu = getattr(prop, "kaisu", None)
    raw_kaisu_str = getattr(prop, "kaisuStr", None)
    if isinstance(raw_kaisu, str) and raw_kaisu.strip():
        return raw_kaisu.strip()
    if isinstance(raw_kaisu_str, str) and raw_kaisu_str.strip():
        return raw_kaisu_str.strip()
    if raw_kaisu is not None:
        text = str(raw_kaisu).strip()
        if text:
            return text
    return None


def _extract_prefecture_and_city(prop: Any) -> tuple[str, str]:
    pref = str(getattr(prop, "address1", "") or "").strip()
    city = str(getattr(prop, "address2", "") or "").strip()
    if not pref or not city:
        full_address = str(getattr(prop, "address", "") or "").strip()
        pref, city = _fallback_address(full_address, pref, city)
    return pref, city


def _normalize_station_name(station_name: str) -> str:
    cleaned = unicodedata.normalize("NFKC", station_name).strip()
    return cleaned.removesuffix("駅").strip()


def _group_evaluations(
    evaluations: list[PropertyEvaluation],
) -> dict[tuple[str, str], list[PropertyEvaluation]]:
    grouped: dict[tuple[str, str], list[PropertyEvaluation]] = {}
    for ev in evaluations:
        key = ((ev.company or "").strip().lower(), (ev.property_type or "").strip().lower())
        grouped.setdefault(key, []).append(ev)
    return grouped


def _resolve_model_properties(
    model_cls: Any,
    group_evals: list[PropertyEvaluation],
) -> dict[int, Any]:
    ids = [ev.property_id for ev in group_evals if ev.property_id is not None]
    by_pk = {obj.pk: obj for obj in model_cls.objects.filter(pk__in=ids)} if ids else {}

    resolved: dict[int, Any] = {}
    missing_evals: list[PropertyEvaluation] = []
    for ev in group_evals:
        prop = by_pk.get(ev.property_id)
        if prop is not None:
            resolved[ev.id] = prop
        elif ev.property_url:
            missing_evals.append(ev)

    if not missing_evals:
        return resolved

    missing_urls = [ev.property_url for ev in missing_evals]
    by_url = {obj.pageUrl: obj for obj in model_cls.objects.filter(pageUrl__in=missing_urls)}
    for ev in missing_evals:
        prop = by_url.get(ev.property_url)
        if prop is not None:
            resolved[ev.id] = prop
    return resolved


def _batch_fetch_properties(
    evaluations: list[PropertyEvaluation],
) -> dict[int, Any]:
    resolved: dict[int, Any] = {}
    for (company, prop_type), group_evals in _group_evaluations(evaluations).items():
        model_cls = SiteRegistry.resolve_model_class(company, prop_type)
        if model_cls is not None:
            resolved.update(_resolve_model_properties(model_cls, group_evals))
    return resolved


def _matches_search_query(record: _ResolvedRecord, needle: str) -> bool:
    prop = record.prop
    ev = record.evaluation
    haystack_parts = [
        getattr(prop, "propertyName", ""),
        getattr(prop, "address", ""),
        record.prefecture,
        record.city,
        getattr(prop, "traffic", ""),
        ev.company,
        ev.property_type,
        getattr(prop, "pageUrl", "") or ev.property_url,
    ]
    for route in record.routes:
        haystack_parts.append(route["railway"])
        haystack_parts.append(route["station"])
    combined = " ".join(str(part or "") for part in haystack_parts).lower()
    return needle in combined


def _batch_fetch_municipal_potentials(
    records: list[_ResolvedRecord],
) -> dict[tuple[str, str], MunicipalPotential]:
    prefs = {rec.prefecture for rec in records if rec.prefecture and rec.city}
    cities = {rec.city for rec in records if rec.prefecture and rec.city}
    if not prefs or not cities:
        return {}
    rows = MunicipalPotential.objects.filter(prefecture__in=prefs, city__in=cities)
    return {(row.prefecture, row.city): row for row in rows}


def _collect_station_candidates(records: list[_ResolvedRecord]) -> set[str]:
    candidates: set[str] = set()
    for rec in records:
        if not rec.routes:
            continue
        raw_station = rec.routes[0]["station"]
        if not raw_station:
            continue
        candidates.add(raw_station)
        normalized = _normalize_station_name(raw_station)
        if normalized:
            candidates.add(normalized)
            candidates.add(f"{normalized}駅")
    return candidates


def _batch_fetch_station_potentials(
    records: list[_ResolvedRecord],
) -> dict[str, list[StationPotential]]:
    candidates = _collect_station_candidates(records)
    if not candidates:
        return {}
    by_norm_name: dict[str, list[StationPotential]] = {}
    for row in StationPotential.objects.filter(station_name__in=candidates):
        norm = _normalize_station_name(row.station_name)
        by_norm_name.setdefault(norm, []).append(row)
    return by_norm_name


def _select_station_potential(
    routes: list[dict[str, Any]],
    station_map: dict[str, list[StationPotential]],
) -> StationPotential | None:
    if not routes:
        return None
    primary = routes[0]
    norm_station = _normalize_station_name(primary["station"])
    matches = station_map.get(norm_station)
    if not matches:
        return None

    railway = primary["railway"]
    if railway:
        for candidate in matches:
            if candidate.railway_line == railway or railway in candidate.railway_line or candidate.railway_line in railway:
                return candidate
    return max(matches, key=lambda item: item.passenger_volume or 0)


def _serialize_evaluation(ev: PropertyEvaluation) -> dict[str, Any]:
    return {
        "firstStagePredictedPrice": _to_float(ev.first_stage_predicted_price),
        "firstStageP10Price": _to_float(ev.first_stage_p10_price),
        "predictionUncertaintyRatio": _to_float(ev.prediction_uncertainty_ratio),
        "isFirstStagePassed": bool(ev.is_first_stage_passed),
        "secondStagePredictedPrice": _to_float(ev.second_stage_predicted_price),
        "interiorScore": _to_float(ev.interior_score),
        "layoutScore": _to_float(ev.layout_score),
        "maintenanceScore": _to_float(ev.maintenance_score),
        "maintenanceComment": ev.maintenance_comment or "",
        "investmentScore": _to_float(ev.investment_score),
        "cashflowScore": _to_float(ev.cashflow_score),
        "financeScore": _to_float(ev.finance_score),
        "totalInvestmentScore": _to_float(ev.total_investment_score),
        "monthlyLandRent": _to_int(ev.monthly_land_rent),
        "landRentLiability": _to_float(ev.land_rent_liability),
        "estimatedSekisanPrice": _to_float(ev.estimated_sekisan_price),
        "sekisanRatio": _to_float(ev.sekisan_ratio),
        "netOperatingIncome": _to_float(ev.net_operating_income),
        "debtService": _to_float(ev.debt_service),
        "cashFlow": _to_float(ev.cash_flow),
        "dscr": _to_float(ev.dscr),
        "cocReturn": _to_float(ev.coc_return),
        "expectedGrossYield": _to_float(ev.expected_gross_yield),
        "expectedNetYield": _to_float(ev.expected_net_yield),
        "estimatedAnnualRent": _to_int(ev.estimated_annual_rent),
        "dcfTheoreticalPrice": _to_int(ev.dcf_theoretical_price),
        "plotShapeType": ev.plot_shape_type or "unknown",
        "plotShapeDescription": ev.plot_shape_description or "",
        "shadowAreaRatio": _to_float(ev.shadow_area_ratio),
        "frontageLengthEst": _to_float(ev.frontage_length_est),
        "investmentRating": (getattr(ev, "investment_rating", "") or ""),
    }


def _serialize_municipal_potential(mp: MunicipalPotential | None) -> dict[str, Any] | None:
    if mp is None:
        return None
    return {
        "prefecture": mp.prefecture,
        "city": mp.city,
        "populationGrowthRate": _to_float(mp.population_growth_rate),
        "averageIncome": _to_int(mp.average_income),
        "totalPopulation": _to_int(mp.total_population),
        "incomeGrowthRate": _to_float(mp.income_growth_rate),
        "populationDensity": _to_float(mp.population_density),
    }


def _serialize_station_potential(sp: StationPotential | None) -> dict[str, Any] | None:
    if sp is None:
        return None
    return {
        "stationName": sp.station_name,
        "railwayLine": sp.railway_line,
        "passengerVolume": _to_int(sp.passenger_volume),
    }


def _serialize_item(
    record: _ResolvedRecord,
    muni_map: dict[tuple[str, str], MunicipalPotential],
    station_map: dict[str, list[StationPotential]],
    *,
    include_ai_report: bool = False,
) -> dict[str, Any]:
    from package.ml.viewer_service import serialize_ai_report

    ev = record.evaluation
    prop = record.prop
    muni = muni_map.get((record.prefecture, record.city))
    station = _select_station_potential(record.routes, station_map)
    current_status = _to_optional_str(getattr(prop, "currentStatus", None)) or _to_optional_str(
        getattr(prop, "genkyo", None)
    )
    ai_report = serialize_ai_report(ev) if include_ai_report else None
    notified_dt = getattr(ev, "slack_notified_at", None) or (
        getattr(ev, "analyzed_at", None) if getattr(ev, "is_slack_notified", False) else None
    )
    return {
        "id": ev.id,
        "propertyId": ev.property_id,
        "company": ev.company,
        "propertyType": ev.property_type,
        "propertyName": str(getattr(prop, "propertyName", "") or ""),
        "pageUrl": str(getattr(prop, "pageUrl", "") or ev.property_url or ""),
        "price": _to_int(getattr(prop, "price", None)),
        "priceStr": str(getattr(prop, "priceStr", "") or ""),
        "address": str(getattr(prop, "address", "") or ""),
        "prefecture": record.prefecture,
        "city": record.city,
        "traffic": str(getattr(prop, "traffic", "") or ""),
        "routes": record.routes,
        "senyuMenseki": _to_float(getattr(prop, "senyuMenseki", None)),
        "tochiMenseki": _to_float(getattr(prop, "tochiMenseki", None)),
        "tatemonoMenseki": _to_float(getattr(prop, "tatemonoMenseki", None)),
        "kenpei": _to_optional_str(getattr(prop, "kenpei", None)),
        "youseki": _to_optional_str(getattr(prop, "youseki", None)),
        "youtoChiiki": _to_optional_str(getattr(prop, "youtoChiiki", None)),
        "madori": _to_optional_str(getattr(prop, "madori", None)),
        "kouzou": _to_optional_str(getattr(prop, "kouzou", None)),
        "kaisu": _extract_kaisu(prop),
        "chikunengetsu": _to_iso_date(getattr(prop, "chikunengetsu", None)),
        "chikunengetsuStr": _to_optional_str(getattr(prop, "chikunengetsuStr", None)),
        "kanrihi": _to_int(getattr(prop, "kanrihi", None)),
        "syuzenTsumitate": _to_int(getattr(prop, "syuzenTsumitate", None)),
        "chidai": _to_int(getattr(prop, "chidai", None)),
        "grossYield": _to_float(getattr(prop, "grossYield", None)),
        "annualRent": _to_int(getattr(prop, "annualRent", None)),
        "currentStatus": current_status,
        "inputDate": _to_iso_date(getattr(prop, "inputDate", None)),
        "updateDateTime": _to_iso_datetime(getattr(prop, "updateDateTime", None)),
        "isDailyPick": bool(getattr(ev, "is_slack_notified", False)) or bool(_resolve_legacy_pickup_tracks(ev)),
        "isSlackNotified": bool(getattr(ev, "is_slack_notified", False)),
        "slackNotifiedAt": _to_iso_datetime(notified_dt),
        "recommendationReason": str(getattr(ev, "recommendation_reason", "") or ""),
        "pickupTracks": _resolve_legacy_pickup_tracks(ev),
        "primaryPickupTrack": _resolve_legacy_primary_track(ev),
        "aiReport": ai_report,
        "evaluation": _serialize_evaluation(ev),
        "municipalPotential": _serialize_municipal_potential(muni),
        "stationPotential": _serialize_station_potential(station),
    }


_LEGACY_VALID_PICKUP_TRACKS: frozenset[str] = frozenset(
    {"asset_bargain", "high_cf", "sekisan_over", "price_drop"}
)


def _resolve_legacy_pickup_tracks(ev: PropertyEvaluation) -> list[str]:
    tracks: list[str] = []
    raw = getattr(ev, "pickup_tracks", None)
    if isinstance(raw, (list, tuple)):
        for t in raw:
            ts = str(t or "").strip()
            if ts in _LEGACY_VALID_PICKUP_TRACKS and ts not in tracks:
                tracks.append(ts)
    primary = str(getattr(ev, "primary_pickup_track", "") or "").strip()
    if primary in _LEGACY_VALID_PICKUP_TRACKS and primary not in tracks:
        tracks.insert(0, primary)
    if not tracks and bool(getattr(ev, "is_slack_notified", False)):
        tracks = ["asset_bargain"]
    return tracks


def _resolve_legacy_primary_track(ev: PropertyEvaluation) -> str | None:
    tracks = _resolve_legacy_pickup_tracks(ev)
    primary = str(getattr(ev, "primary_pickup_track", "") or "").strip()
    if primary in tracks:
        return primary
    return tracks[0] if tracks else None


_VIEWER_DEFERRED_EVAL_FIELDS: tuple[str, ...] = (
    "ai_evaluation_summary",
    "area_evaluation",
    "station_evaluation",
    "hazard_evaluation",
    "property_spec_evaluation",
    "mansion_market_evaluation",
    "highest_and_best_use",
    "danchou_comment",
    "ai_positive_points",
    "ai_negative_points",
)


def _query_evaluations(
    company: str,
    property_type: str,
    scan_limit: int,
    *,
    recommended_only: bool = False,
) -> list[PropertyEvaluation]:
    qs = PropertyEvaluation.objects.filter(
        is_published=True,
        duplicate_of__isnull=True,
    )
    if recommended_only:
        qs = qs.filter(is_slack_notified=True)
    if company and company != "all":
        qs = qs.filter(company=company)
    if property_type and property_type != "all":
        aliases = PROPERTY_TYPE_ALIASES.get(property_type)
        if aliases:
            qs = qs.filter(property_type__in=aliases)
        else:
            qs = qs.filter(property_type=property_type)

    if recommended_only:
        ordered = qs.order_by(
            F("slack_notified_at").desc(nulls_last=True),
            F("analyzed_at").desc(nulls_last=True),
            "-id",
        )
    else:
        ordered = qs.order_by(F("total_investment_score").desc(nulls_last=True), "-id")
    # 2段階ID取得 (Deferred Join): ソート対象を id のみに絞り、未使用の長文 TEXT 10列を除外して本体を取得 (Issue #2200)
    eval_ids = list(ordered.values_list("id", flat=True)[:scan_limit])
    if not eval_ids:
        return []
    fetch_qs = PropertyEvaluation.objects.filter(id__in=eval_ids)
    if not recommended_only:
        fetch_qs = fetch_qs.defer(*_VIEWER_DEFERRED_EVAL_FIELDS)
    fetched = {ev.id: ev for ev in fetch_qs}
    return [fetched[eid] for eid in eval_ids if eid in fetched]


def _build_matching_legacy_record(
    ev: PropertyEvaluation,
    props_by_eval_id: dict[int, Any],
    *,
    has_track: bool,
    normalized_track: str,
    needle: str,
) -> _ResolvedRecord | None:
    if has_track and normalized_track not in _resolve_legacy_pickup_tracks(ev):
        return None
    prop = props_by_eval_id.get(ev.id)
    if prop is None:
        return None
    pref, city = _extract_prefecture_and_city(prop)
    rec = _ResolvedRecord(
        evaluation=ev,
        prop=prop,
        prefecture=pref,
        city=city,
        routes=_extract_routes(prop),
    )
    if needle and not _matches_search_query(rec, needle):
        return None
    return rec


def _fetch_viewer_properties(
    *,
    company: str,
    property_type: str,
    query_text: str,
    limit: int,
    recommended_only: bool = False,
    pickup_track: str = "",
) -> list[dict[str, Any]]:
    normalized_track = pickup_track.strip().lower() if pickup_track else ""
    has_track = normalized_track in _LEGACY_VALID_PICKUP_TRACKS
    effective_recommended = recommended_only or has_track
    scan_limit = SEARCH_SCAN_LIMIT if (query_text or has_track) else limit
    evaluations = _query_evaluations(
        company,
        property_type,
        scan_limit,
        recommended_only=effective_recommended,
    )
    if not evaluations:
        return []

    props_by_eval_id = _batch_fetch_properties(evaluations)
    records: list[_ResolvedRecord] = []
    needle = query_text.lower()

    for ev in evaluations:
        rec = _build_matching_legacy_record(
            ev,
            props_by_eval_id,
            has_track=has_track,
            normalized_track=normalized_track,
            needle=needle,
        )
        if rec is None:
            continue
        records.append(rec)
        if len(records) >= limit:
            break

    if not records:
        return []

    muni_map = _batch_fetch_municipal_potentials(records)
    station_map = _batch_fetch_station_potentials(records)
    return [
        _serialize_item(rec, muni_map, station_map, include_ai_report=effective_recommended)
        for rec in records
    ]


@viewer_api_bp.route("/api/viewer/properties", methods=["GET", "OPTIONS"])
def get_viewer_properties():
    """Return evaluated properties for the Next.js viewer (fast ViewerPropertyIndex or legacy fallback)."""
    close_old_connections()
    try:
        company = (request.args.get("company") or "").strip().lower()
        property_type = (request.args.get("property_type") or "").strip().lower()
        query_text = (request.args.get("q") or "").strip()
        limit = _parse_limit(request.args.get("limit"))
        tab = (request.args.get("tab") or "all").strip().lower()
        pickup_track = (request.args.get("pickup_track") or "").strip().lower()
        recommended_only = (request.args.get("recommended_only") or "").strip().lower() in (
            "true",
            "1",
        ) or tab == "daily_picks"

        from package.ml.viewer_service import (
            VIEWER_READ_SOURCE_FALLBACK,
            query_viewer_properties_indexed,
            resolve_viewer_api_source,
        )

        read_source = resolve_viewer_api_source()
        if read_source != VIEWER_READ_SOURCE_FALLBACK:
            cursor = (request.args.get("cursor") or "").strip() or None
            include_anomalies = (request.args.get("include_anomalies") or "").strip().lower() in (
                "true",
                "1",
            )
            profile_id = _to_int(request.args.get("profile_id"))

            result = query_viewer_properties_indexed(
                user_email=_current_viewer_email(),
                user_id=_current_viewer_user_id(),
                company=company,
                property_type=property_type,
                query_text=query_text,
                limit=limit,
                cursor=cursor,
                include_anomalies=include_anomalies,
                tab=tab,
                profile_id=profile_id,
                recommended_only=recommended_only,
                pickup_track=pickup_track,
                read_source=read_source,
            )
            return jsonify(result), 200

        items = _fetch_viewer_properties(
            company=company,
            property_type=property_type,
            query_text=query_text,
            limit=limit,
            recommended_only=recommended_only,
            pickup_track=pickup_track,
        )
        synced_at = datetime.datetime.now(datetime.UTC).isoformat()
        return jsonify({"items": items, "syncedAt": synced_at}), 200
    except Exception:
        logger.exception("Failed to fetch viewer properties")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/me", methods=["GET", "OPTIONS"])
def get_viewer_me():
    """Return authenticated viewer user profile and linked external identities (Issue #2711)."""
    close_old_connections()
    try:
        from package.ml.viewer_service import get_viewer_user_profile

        profile = get_viewer_user_profile(
            user_id=_current_viewer_user_id(),
            email=_current_viewer_email(),
            role=_current_viewer_role(),
        )
        return jsonify(profile), 200
    except Exception:
        logger.exception("Failed to fetch viewer user profile")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/users/sync", methods=["POST", "OPTIONS"])
def post_viewer_users_sync():
    """Upsert ViewerUser and link provider identity on authenticated login (Issue #2711)."""
    close_old_connections()
    try:
        from package.ml.viewer_service import sync_viewer_user

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error_response(JSON_PAYLOAD_REQUIRED_MSG, 400)
        synced = sync_viewer_user(
            user_id=_current_viewer_user_id(),
            role=_current_viewer_role(),
            email=str(payload.get("email") or _current_viewer_email() or ""),
            display_name=str(payload.get("displayName") or ""),
            provider=str(payload.get("provider") or ""),
            provider_sub=str(payload.get("providerSub") or ""),
        )
        return jsonify(synced), 200
    except ValueError as exc:
        logger.warning("Invalid viewer user sync payload: %s", exc)
        return _error_response("Invalid user sync payload.", 400)
    except Exception:
        logger.exception("Failed to sync viewer user")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/users/me", methods=["DELETE", "OPTIONS"])
def delete_viewer_user_me():
    """Delete all persisted user data and mark ViewerUser as deleted on account withdrawal (Issue #2711)."""
    close_old_connections()
    try:
        from package.ml.viewer_service import delete_viewer_user_data

        result = delete_viewer_user_data(
            user_id=_current_viewer_user_id(),
            user_email=_current_viewer_email(),
        )
        return jsonify(result), 200
    except ValueError as exc:
        logger.warning("Invalid viewer user delete request: %s", exc)
        return _error_response("Invalid user delete request.", 400)
    except Exception:
        logger.exception("Failed to delete viewer user data")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/identities/resolve", methods=["POST", "OPTIONS"])
def post_viewer_identities_resolve():
    """Resolve external provider identity (e.g. LINE) to canonical firebase_uid or link explicitly (Issue #2725)."""
    close_old_connections()
    try:
        from package.ml.viewer_service import (
            IdentityConflictError,
            resolve_or_link_viewer_identity,
        )

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error_response(JSON_PAYLOAD_REQUIRED_MSG, 400)
        resolved = resolve_or_link_viewer_identity(
            provider=str(payload.get("provider") or ""),
            provider_sub=str(payload.get("providerSub") or ""),
            email=str(payload.get("email") or ""),
            display_name=str(payload.get("displayName") or ""),
            link_to_user_id=str(payload.get("linkToUserId") or ""),
        )
        return jsonify(resolved), 200
    except IdentityConflictError as exc:
        logger.warning("Viewer identity link conflict: %s", exc)
        return _error_response("This external account is already linked to another user.", 409)
    except ValueError as exc:
        logger.warning("Invalid viewer identity resolve payload: %s", exc)
        return _error_response("Invalid identity resolve payload.", 400)
    except Exception:
        logger.exception("Failed to resolve viewer identity")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/identities/<string:provider>", methods=["DELETE", "OPTIONS"])
def delete_viewer_identity(provider: str):
    """Unlink a linked external identity provider from the authenticated user (Issue #2725)."""
    close_old_connections()
    try:
        from package.ml.viewer_service import unlink_viewer_identity

        result = unlink_viewer_identity(
            user_id=_current_viewer_user_id(),
            provider=provider,
        )
        return jsonify(result), 200
    except LookupError:
        return _error_response("Linked provider identity not found.", 404)
    except ValueError as exc:
        logger.warning("Invalid viewer identity unlink request: %s", exc)
        return _error_response("Cannot unlink the specified authentication provider.", 400)
    except Exception:
        logger.exception("Failed to unlink viewer identity")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/properties/count", methods=["POST", "OPTIONS"])
def post_viewer_properties_count():
    """Simulate hit counts (exact pass / near pass / quarantined anomaly) for a search profile (Issue #2504)."""
    close_old_connections()
    try:
        from package.ml.viewer_service import count_properties_for_profile

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error_response(JSON_PAYLOAD_REQUIRED_MSG, 400)
        counts = count_properties_for_profile(payload)
        return jsonify(counts), 200
    except Exception:
        logger.exception("Failed to simulate viewer property counts")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/profiles", methods=["GET", "POST", "OPTIONS"])
def handle_viewer_profiles():
    """List or create investor search profiles scoped to the authenticated user (Issue #2504)."""
    close_old_connections()
    try:
        from package.ml.viewer_service import create_user_profile, list_user_profiles

        user_email = _current_viewer_email()
        user_id = _current_viewer_user_id()
        if request.method == "GET":
            return jsonify({"profiles": list_user_profiles(user_email, user_id=user_id)}), 200

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error_response(JSON_PAYLOAD_REQUIRED_MSG, 400)
        created = create_user_profile(user_email, payload, user_id=user_id)
        return jsonify(created), 201
    except ValueError as exc:
        logger.warning("Invalid viewer profile payload: %s", exc)
        return _error_response("Invalid profile payload.", 400)
    except Exception:
        logger.exception("Failed to handle viewer profiles")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/profiles/<int:profile_id>", methods=["PUT", "DELETE", "OPTIONS"])
def handle_viewer_profile_detail(profile_id: int):
    """Update or delete an investor search profile owned by the authenticated user (Issue #2504)."""
    close_old_connections()
    try:
        from package.ml.viewer_service import delete_user_profile, update_user_profile

        user_email = _current_viewer_email()
        user_id = _current_viewer_user_id()
        if request.method == "DELETE":
            deleted = delete_user_profile(user_email, profile_id, user_id=user_id)
            if not deleted:
                return _error_response("Profile not found.", 404)
            return jsonify({"success": True, "id": profile_id}), 200

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error_response(JSON_PAYLOAD_REQUIRED_MSG, 400)
        updated = update_user_profile(user_email, profile_id, payload, user_id=user_id)
        if updated is None:
            return _error_response("Profile not found.", 404)
        return jsonify(updated), 200
    except ValueError as exc:
        logger.warning("Invalid viewer profile update payload: %s", exc)
        return _error_response("Invalid profile payload.", 400)
    except Exception:
        logger.exception("Failed to update/delete viewer profile")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/triage/<int:evaluation_id>", methods=["PUT", "OPTIONS"])
def put_viewer_triage(evaluation_id: int):
    """Upsert user triage decision (shortlisted / watching / passed / unreviewed) for a property (Issue #2504)."""
    close_old_connections()
    try:
        from package.ml.viewer_service import upsert_user_triage

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error_response(JSON_PAYLOAD_REQUIRED_MSG, 400)
        result = upsert_user_triage(
            _current_viewer_email(),
            evaluation_id,
            payload,
            user_id=_current_viewer_user_id(),
        )
        if result is None:
            return _error_response("Property evaluation not found.", 404)
        return jsonify(result), 200
    except ValueError as exc:
        logger.warning("Invalid viewer triage payload: %s", exc)
        return _error_response("Invalid triage payload.", 400)
    except Exception:
        logger.exception("Failed to upsert viewer triage")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


@viewer_api_bp.route("/api/viewer/tax-profile/schema", methods=["GET", "OPTIONS"])
def get_viewer_tax_profile_schema():
    """Return UI form schema metadata and active investor tax profile (Issue #2490)."""
    try:
        from package.ml.tax_simulator import (
            get_investor_tax_profile_schema,
            load_investor_tax_profile,
        )

        profile = load_investor_tax_profile()
        return jsonify(
            {
                "schema": get_investor_tax_profile_schema(),
                "profile": profile.to_dict(),
            }
        ), 200
    except Exception:
        logger.exception("Failed to load investor tax profile schema")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)


def _extract_optional_float(payload: dict[str, Any], key: str) -> float | None:
    raw = payload.get(key)
    return _to_float(raw) if raw is not None else None


def _extract_optional_int(payload: dict[str, Any], key: str) -> int | None:
    raw = payload.get(key)
    return _to_int(raw) if raw is not None else None


@viewer_api_bp.route("/api/viewer/tax-simulate", methods=["POST", "OPTIONS"])
def post_viewer_tax_simulate():
    """Run deterministic post-tax/depreciation/scheme simulation with optional UI profile overrides (Issue #2490)."""
    try:
        from package.ml.tax_simulator import (
            load_investor_tax_profile,
            simulate_property_tax,
        )

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error_response(JSON_PAYLOAD_REQUIRED_MSG, 400)

        prop_data = payload.get("property")
        if not isinstance(prop_data, dict):
            return _error_response("'property' object is required.", 400)

        raw_price = _to_float(prop_data.get("price"))
        asking_price_man = _extract_optional_float(payload, "asking_price_man")
        if (raw_price is None or raw_price <= 0.0) and (asking_price_man is None or asking_price_man <= 0.0):
            return _error_response("A positive property price or asking_price_man is required.", 400)

        profile_override = payload.get("profile_override")
        if profile_override is not None and not isinstance(profile_override, dict):
            return _error_response("'profile_override' must be an object.", 400)

        active_profile = load_investor_tax_profile(override=profile_override)
        sim_result = simulate_property_tax(
            prop_data,
            asking_price_man=asking_price_man,
            annual_rent_man=_extract_optional_float(payload, "annual_rent_man"),
            profile=active_profile,
            building_ratio_override=_extract_optional_float(payload, "building_ratio_override"),
            depreciation_years_override=_extract_optional_int(payload, "depreciation_years_override"),
        )
        return jsonify(
            {
                "simulation": sim_result.to_dict(),
                "profile": active_profile.to_dict(),
            }
        ), 200
    except Exception:
        logger.exception("Failed to run tax simulation")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)


def _build_filter_config_response(cfg: Any, meta: dict[str, Any]) -> dict[str, Any]:
    from package.ml.recommendation_filter_config import (
        get_default_recommendation_filter_config,
        get_recommendation_filter_schema,
    )

    return {
        **meta,
        "config": cfg.to_dict(),
        "defaults": get_default_recommendation_filter_config().to_dict(),
        "schema": get_recommendation_filter_schema(),
    }


def _parse_expected_version(payload: dict[str, Any]) -> int | None:
    raw_ver = payload.get("expected_version")
    if raw_ver is None:
        return None
    if isinstance(raw_ver, bool) or not isinstance(raw_ver, int) or raw_ver < 0:
        raise ValueError("'expected_version' must be a non-negative integer.")
    return raw_ver


def _handle_recommendation_filters_write(config_key: str) -> tuple[Any, int]:
    from package.ml.recommendation_filter_config import (
        ConfigVersionConflictError,
        reset_recommendation_filter_config,
        save_recommendation_filter_config,
    )

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error_response(JSON_PAYLOAD_REQUIRED_MSG, 400)

    actor = (
        request.headers.get("X-Viewer-User-Email")
        or request.headers.get("X-Viewer-User-Id")
        or "api"
    ).strip()[:255]
    note = str(payload.get("note") or "").strip()

    try:
        expected_version = _parse_expected_version(payload)
        if payload.get("reset") is True:
            cfg, meta = reset_recommendation_filter_config(
                config_key=config_key,
                expected_version=expected_version,
                updated_by=actor,
                note=note or "Reset to defaults via API",
            )
            return jsonify(_build_filter_config_response(cfg, meta)), 200

        raw_cfg = payload.get("config")
        if not isinstance(raw_cfg, dict):
            return _error_response("'config' object is required unless 'reset' is true.", 400)

        cfg, meta = save_recommendation_filter_config(
            raw_cfg,
            config_key=config_key,
            partial=(request.method == "PATCH"),
            expected_version=expected_version,
            updated_by=actor,
            note=note,
        )
        return jsonify(_build_filter_config_response(cfg, meta)), 200
    except ConfigVersionConflictError as exc:
        logger.warning(
            "Recommendation filter config version conflict (expected=%s, actual=%s)",
            exc.expected,
            exc.actual,
        )
        return jsonify(
            {
                "success": False,
                "message": "Configuration version conflict; reload the latest settings and retry.",
                "expected_version": int(exc.expected),
                "actual_version": int(exc.actual),
            }
        ), 409
    except ValueError as exc:
        logger.warning("Invalid recommendation filter config payload: %s", exc)
        return _error_response("Invalid recommendation filter configuration payload.", 400)


@viewer_api_bp.route(
    "/api/viewer/recommendation-filters",
    methods=["GET", "PUT", "PATCH", "OPTIONS"],
)
def manage_viewer_recommendation_filters():
    """Get or update persisted recommendation pickup filter settings for the Viewer UI (Issue #2495)."""
    from package.ml.recommendation_filter_config import (
        DEFAULT_CONFIG_KEY,
        load_recommendation_filter_config_with_meta,
    )

    close_old_connections()
    try:
        config_key = (request.args.get("config_key") or DEFAULT_CONFIG_KEY).strip() or DEFAULT_CONFIG_KEY
        if request.method == "GET":
            cfg, meta = load_recommendation_filter_config_with_meta(config_key=config_key)
            return jsonify(_build_filter_config_response(cfg, meta)), 200
        return _handle_recommendation_filters_write(config_key)
    except Exception:
        logger.exception("Failed to handle recommendation filter config request")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


_SCHEDULE_MONTHLY_TTL30 = "月次（TTL 30日）"
_CAT_LOCATION = "立地・人口"

_REFERENCE_MASTER_SPECS: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "rent_market_potential",
        "周辺賃料相場マスタ",
        "賃料・収益",
        "rent_market_potential",
        "自社DB集計: 日次 / 外部メッシュ: 週次",
        "市区町村・構造・広さ別の想定賃料単価を参照し、DCF理論価格の年間収入と期待利回りを算出します。",
    ),
    (
        "cap_rate_benchmark_potential",
        "期待利回りベンチマーク",
        "賃料・収益",
        "cap_rate_benchmark_potential",
        "日次同期",
        "エリア別の基準キャップレート（還元利回り）を供給し、DCFの割引率・出口還元率の基準にします。",
    ),
    (
        "land_price_potential",
        "市区町村 地価公示・基準地価",
        "地価・積算",
        "land_price_potential",
        "月次（公表期 14日TTL）",
        "国交省 L01/L02 の市区町村平均地価・前年比上昇率を参照し、積算価格やエリア成長性を評価します。",
    ),
    (
        "land_price_point_potential",
        "全国標準地 地価ポイント（座標）",
        "地価・積算",
        "land_price_point_potential",
        "月次（約4.7万標準地）",
        "物件座標から最寄りの標準地を検索し、町丁目レベルのミクロ地価単価を精密に算出します。",
    ),
    (
        "hazard_map_potential",
        "洪水・土砂災害ハザードマップ",
        "ハザード・規制",
        "hazard_map_potential",
        _SCHEDULE_MONTHLY_TTL30,
        "国土数値情報 A31/A33 の浸水深・土砂警戒レベルを参照し、担保価値の割引やリスク警告へ反映します。",
    ),
    (
        "urban_planning_zone_potential",
        "用途地域・建ぺい/容積率規制",
        "ハザード・規制",
        "urban_planning_zone_potential",
        _SCHEDULE_MONTHLY_TTL30,
        "用途地域ごとの上限建ぺい率・容積率を参照し、建て替えボリュームや容積余力を査定します。",
    ),
    (
        "station_potential",
        "駅別 1日乗降客数（S12）",
        _CAT_LOCATION,
        "station_potential",
        _SCHEDULE_MONTHLY_TTL30,
        "最寄り駅の乗降客数から賃貸需要の強さ・出口の流動性を数値化します。",
    ),
    (
        "municipal_potential",
        "自治体 人口・世帯・所得（e-Stat）",
        _CAT_LOCATION,
        "municipal_potential",
        _SCHEDULE_MONTHLY_TTL30,
        "人口増減率・平均課税所得・人口密度を参照し、長期的な賃貸需要を予測します。",
    ),
    (
        "future_population_potential",
        "将来推計人口（社人研 2035年）",
        _CAT_LOCATION,
        "municipal_future_potential",
        "四半期（TTL 90日）",
        "10年後の人口維持率を織り込み、出口売却時の空室・価格下落リスクを評価します。",
    ),
    (
        "macro_economic_index",
        "マクロ経済・金利指標",
        "マクロ・建物",
        "macro_economic_index",
        "日次チェック・月次更新",
        "REPI不動産価格指数・10年国債利回り・建設物価指数を参照し、相場局面の変化を反映します。",
    ),
    (
        "building_master",
        "マンション建物マスタ",
        "マクロ・建物",
        "building_master",
        "日次更新",
        "同一マンションの過去売出・階数・総戸数情報を集約し、区分マンションの査定精度を高めます。",
    ),
)

_REFERENCE_MASTER_COUNT_SQL: dict[str, str] = {
    "rent_market_potential": "SELECT COUNT(*) FROM `rent_market_potential`",
    "cap_rate_benchmark_potential": "SELECT COUNT(*) FROM `cap_rate_benchmark_potential`",
    "land_price_potential": "SELECT COUNT(*) FROM `land_price_potential`",
    "land_price_point_potential": "SELECT COUNT(*) FROM `land_price_point_potential`",
    "hazard_map_potential": "SELECT COUNT(*) FROM `hazard_map_potential`",
    "urban_planning_zone_potential": "SELECT COUNT(*) FROM `urban_planning_zone_potential`",
    "station_potential": "SELECT COUNT(*) FROM `station_potential`",
    "municipal_potential": "SELECT COUNT(*) FROM `municipal_potential`",
    "municipal_future_potential": "SELECT COUNT(*) FROM `municipal_future_potential`",
    "macro_economic_index": "SELECT COUNT(*) FROM `macro_economic_index`",
    "building_master": "SELECT COUNT(*) FROM `building_master`",
}

_REFERENCE_MASTER_MAX_UPDATED_SQL: dict[str, str] = {
    "rent_market_potential": "SELECT MAX(updated_at) FROM `rent_market_potential`",
    "cap_rate_benchmark_potential": "SELECT MAX(updated_at) FROM `cap_rate_benchmark_potential`",
    "land_price_point_potential": "SELECT MAX(updated_at) FROM `land_price_point_potential`",
    "building_master": "SELECT MAX(updated_at) FROM `building_master`",
}

_REFERENCE_MASTER_AUDIT_KEYS: dict[str, tuple[str, ...]] = {
    "rent_market_potential": ("rent_cap_rates", "rent_market_potential"),
    "cap_rate_benchmark_potential": ("rent_cap_rates", "cap_rate_benchmark_potential"),
    "land_price_potential": ("land_prices", "land_price_potential"),
    "land_price_point_potential": ("land_prices", "land_price_point_potential"),
    "hazard_map_potential": ("hazard_map", "hazard_map_potential"),
    "urban_planning_zone_potential": ("urban_zones", "urban_planning_zone_potential"),
    "station_potential": ("stations", "station_potential"),
    "municipal_potential": ("estat", "municipal_potential"),
    "future_population_potential": ("future_pop", "future_population_potential", "municipal_future_potential"),
    "macro_economic_index": ("macro", "macro_economic_index"),
    "building_master": ("building_master",),
}


def _query_table_count_safe(table_name: str) -> int | None:
    """Safely query row count for a whitelisted reference master table using static SQL literals."""
    from django.db import connection

    sql = _REFERENCE_MASTER_COUNT_SQL.get(table_name)
    if sql is None:
        return None
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql)
            row = cursor.fetchone()
            return int(row[0]) if row and row[0] is not None else 0
    except Exception:  # noqa: BLE001
        return None


def _query_table_max_updated_at_safe(table_name: str) -> str | None:
    """Safely query MAX(updated_at) for whitelisted reference master tables that track updated_at."""
    from django.db import connection

    sql = _REFERENCE_MASTER_MAX_UPDATED_SQL.get(table_name)
    if sql is None:
        return None
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql)
            row = cursor.fetchone()
            val = row[0] if row else None
            if val is None:
                return None
            return val.isoformat() if hasattr(val, "isoformat") else str(val)
    except Exception:  # noqa: BLE001
        return None


def _resolve_master_last_synced_at(key: str, table: str, audit_map: dict[str, str]) -> str | None:
    """Resolve last synced timestamp from ExternalDataSyncAudit dataset_key map, falling back to table MAX(updated_at)."""
    for candidate_key in _REFERENCE_MASTER_AUDIT_KEYS.get(key, (key,)):
        synced_at = audit_map.get(candidate_key)
        if synced_at:
            return synced_at
    return _query_table_max_updated_at_safe(table)


def _collect_reference_masters_summary() -> list[dict[str, Any]]:
    """Collect held record counts and sync metadata for external reference masters (Issue #2587, #2595)."""
    audit_map: dict[str, str] = {}
    try:
        from package.models.external_data_sync_audit import ExternalDataSyncAudit

        for rec in ExternalDataSyncAudit.objects.all().values("dataset_key", "last_synced_at"):
            dt = rec.get("last_synced_at")
            if rec.get("dataset_key") and dt is not None:
                audit_map[str(rec["dataset_key"])] = dt.isoformat()
    except Exception:  # noqa: BLE001
        audit_map = {}

    results: list[dict[str, Any]] = []
    for key, label, category, table, schedule, usage in _REFERENCE_MASTER_SPECS:
        results.append(
            {
                "key": key,
                "label": label,
                "category": category,
                "table": table,
                "record_count": _query_table_count_safe(table),
                "last_synced_at": _resolve_master_last_synced_at(key, table, audit_map),
                "schedule": schedule,
                "usage": usage,
            }
        )
    return results


def _build_valuation_model_config_payload() -> dict:
    """Build canonical DCF & ML valuation model assumptions + held reference masters payload (Issue #2581, #2587)."""
    from package.ml import constants as ml_constants

    return {
        "dcf": {
            "holding_years": int(ml_constants.DCF_HOLDING_YEARS),
            "discount_illiquidity_spread_pct": float(ml_constants.DCF_DISCOUNT_ILLIQUIDITY_SPREAD_PCT),
            "selling_cost_ratio": float(ml_constants.DCF_SELLING_COST_RATIO),
            "rentable_ratio_dev": float(ml_constants.DCF_RENTABLE_RATIO_DEV),
            "struct_rent_factor": {
                k: float(v)
                for k, v in ml_constants.DCF_STRUCT_RENT_FACTOR.items()
                if k != "default"
            },
            "struct_cap_spread_pct": {
                k: float(v)
                for k, v in ml_constants.DCF_STRUCT_CAP_SPREAD.items()
                if k != "default"
            },
            "struct_age_decay": {
                k: [float(v[0]), float(v[1])]
                for k, v in ml_constants.DCF_STRUCT_AGE_DECAY.items()
                if k != "default"
            },
            "demolition_unit_cost_man": {
                k: float(v)
                for k, v in ml_constants.DCF_DEMOLITION_UNIT_COST_MAN.items()
                if k != "default"
            },
            "min_demolition_cost_man": float(ml_constants.DCF_MIN_DEMOLITION_COST_MAN),
            "physical_floor_haircut": float(ml_constants.DCF_PHYSICAL_FLOOR_HAIRCUT),
            "policy": [
                "ターゲットリーク完全遮断: 売出価格・掲載表面利回りは DCF 理論価格の入力から除外",
                "100% 決定論的算定: 周辺賃料マスタ・地価・ハザード・構造係数のみで算出（LLM 不使用）",
            ],
        },
        "ml": {
            "algos": ["LightGBM", "XGBoost", "CatBoost", "RandomForest"],
            "stages": ["first (特徴量一次予測)", "second (スタッキング補正)"],
            "cv_strategy": "GroupKFold（同一マンション/近接グループリーク防止）",
            "decision_quantile": "P10（下限予測値によるリスク調整後お宝判定）",
            "portal_count": len(ml_constants.COMPANIES),
            "ensemble_weights": {
                ptype: {algo: float(w) for algo, w in weights.items()}
                for ptype, weights in ml_constants.DEFAULT_ENSEMBLE_WEIGHTS.items()
            },
        },
        "reference_masters": _collect_reference_masters_summary(),
    }


@viewer_api_bp.route(
    "/api/viewer/valuation-model-config",
    methods=["GET", "OPTIONS"],
)
def get_viewer_valuation_model_config():
    """Return live DCF and ML valuation model assumptions + held reference masters for Viewer UI (/settings/valuation)."""
    close_old_connections()
    try:
        return jsonify(_build_valuation_model_config_payload()), 200
    except Exception:
        logger.exception("Failed to build valuation model config payload")
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


def _build_reference_master_meta_map() -> dict[str, dict[str, Any]]:
    audit_map: dict[str, str] = {}
    try:
        from package.models.external_data_sync_audit import ExternalDataSyncAudit

        for rec in ExternalDataSyncAudit.objects.all().values("dataset_key", "last_synced_at"):
            dt = rec.get("last_synced_at")
            if rec.get("dataset_key") and dt is not None:
                audit_map[str(rec["dataset_key"])] = dt.isoformat()
    except Exception:  # noqa: BLE001
        audit_map = {}

    return {
        key: {
            "key": key,
            "label": label,
            "category": category,
            "table": table,
            "schedule": schedule,
            "usage": usage,
            "last_synced_at": _resolve_master_last_synced_at(key, table, audit_map),
        }
        for key, label, category, table, schedule, usage in _REFERENCE_MASTER_SPECS
    }


@viewer_api_bp.route(
    "/api/viewer/reference-masters/<string:master_key>",
    methods=["GET", "OPTIONS"],
)
def get_viewer_reference_master_detail(master_key: str):
    """Return paginated and searchable records for a whitelisted external reference master (Issue #2603)."""
    close_old_connections()
    try:
        from routes.reference_master_viewer import (
            build_reference_master_detail_payload,
            parse_detail_pagination,
        )

        limit, offset = parse_detail_pagination(
            request.args.get("limit"),
            request.args.get("offset"),
        )
        q = str(request.args.get("q") or "")
        payload = build_reference_master_detail_payload(
            master_key,
            _build_reference_master_meta_map(),
            q=q,
            limit=limit,
            offset=offset,
        )
        if payload is None:
            return _error_response("Unknown reference master key.", 404)
        return jsonify(payload), 200
    except Exception:
        logger.exception("Failed to query reference master detail for %s", master_key)
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


def _load_active_dcf_breakdown_payload(evaluation_id: int) -> dict[str, Any] | None:
    """Phase 3: viewer_active_property にペア保存済みの DCF 内訳を PK 1 クエリで取得する。"""
    from package.ml.viewer_service import (
        VIEWER_READ_SOURCE_ACTIVE,
        resolve_viewer_read_source,
    )
    from package.models.viewer import ViewerActiveProperty

    if resolve_viewer_read_source() != VIEWER_READ_SOURCE_ACTIVE:
        return None
    active_row = (
        ViewerActiveProperty.objects.filter(evaluation_id=evaluation_id)
        .only(
            "evaluation_id",
            "company",
            "property_type",
            "property_name",
            "dcf_price_man",
            "dcf_breakdown_json",
        )
        .first()
    )
    if active_row is None or not isinstance(active_row.dcf_breakdown_json, dict):
        return None
    return {
        "success": True,
        "evaluation_id": int(active_row.evaluation_id),
        "company": str(active_row.company or ""),
        "property_type": str(active_row.property_type or ""),
        "property_name": str(active_row.property_name or ""),
        "stored_dcf_theoretical_price_man": _to_int(active_row.dcf_price_man),
        "breakdown": active_row.dcf_breakdown_json,
    }


@viewer_api_bp.route(
    "/api/viewer/properties/<int:evaluation_id>/dcf-breakdown",
    methods=["GET", "OPTIONS"],
)
def get_viewer_property_dcf_breakdown(evaluation_id: int):
    """Return deterministic 10-year DCF calculation breakdown for a single evaluated property (Issue #2599, #2685)."""
    close_old_connections()
    try:
        active_payload = _load_active_dcf_breakdown_payload(evaluation_id)
        if active_payload is not None:
            return jsonify(active_payload), 200

        from package.ml.dcf_valuation import evaluate_dcf_with_breakdown
        from package.ml.viewer_active_sync import _preload_dcf_reference_caches

        ev = PropertyEvaluation.objects.filter(id=evaluation_id).first()
        if ev is None:
            return _error_response("Property evaluation not found.", 404)

        props_by_eval_id = _batch_fetch_properties([ev])
        prop = props_by_eval_id.get(ev.id)
        if prop is None:
            return _error_response("Source property record not found.", 404)

        _preload_dcf_reference_caches()
        interior_score = _to_float(getattr(ev, "interior_score", None))
        layout_score = _to_float(getattr(ev, "layout_score", None))
        _, breakdown = evaluate_dcf_with_breakdown(
            prop,
            ev.property_type,
            interior_score=interior_score if interior_score is not None else 3.0,
            layout_score=layout_score if layout_score is not None else 3.0,
        )
        return (
            jsonify(
                {
                    "success": True,
                    "evaluation_id": int(ev.id),
                    "company": str(ev.company or ""),
                    "property_type": str(ev.property_type or ""),
                    "property_name": str(getattr(prop, "propertyName", "") or ""),
                    "stored_dcf_theoretical_price_man": _to_int(ev.dcf_theoretical_price),
                    "breakdown": breakdown.to_dict(),
                }
            ),
            200,
        )
    except Exception:
        logger.exception("Failed to compute DCF breakdown for evaluation_id=%s", evaluation_id)
        return _error_response(INTERNAL_SERVER_ERROR_MSG, 500)
    finally:
        close_old_connections()


