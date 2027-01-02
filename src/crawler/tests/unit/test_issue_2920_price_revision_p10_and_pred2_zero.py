"""Issue #2920: 価格改定時の p10_discount_pct・一次合格再計算と second_stage_predicted_price=0 汚染防止テスト"""

from __future__ import annotations

import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from package.ml.evaluation_ssot import touch_evaluations_price_changed
from package.ml.viewer_active_sync import sync_viewer_active_properties
from package.models.evaluation import PropertyEvaluation
from package.models.viewer import ViewerActiveProperty


@pytest.fixture(autouse=True)
def _clean_tables():
    ViewerActiveProperty.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    yield
    ViewerActiveProperty.objects.all().delete()
    PropertyEvaluation.objects.all().delete()


def test_touch_evaluations_price_changed_recomputes_p10_discount_and_stage1_pass():
    # Stage 1 row: price drop flips is_first_stage_passed False -> True, hike flips True -> False
    ev1 = PropertyEvaluation.objects.create(
        company="mitsui",
        property_type="mansion",
        property_id=101,
        property_url="https://example.com/2920/101",
        price_man=5200,
        first_stage_predicted_price=Decimal(5500),
        first_stage_p10_price=Decimal(5000),
        p10_discount_pct=-4.0,
        is_first_stage_passed=False,
        is_anomaly=False,
    )
    t1 = datetime.datetime(2027, 1, 2, 10, 0, tzinfo=datetime.UTC)
    assert touch_evaluations_price_changed([(ev1.property_url, 47_000_000, -5_000_000, t1)]) == 1
    ev1.refresh_from_db()
    assert ev1.price_man == 4700
    assert ev1.p10_discount_pct == pytest.approx(6.0, abs=0.01)
    assert ev1.is_first_stage_passed is True

    t2 = datetime.datetime(2027, 1, 2, 11, 0, tzinfo=datetime.UTC)
    assert touch_evaluations_price_changed([(ev1.property_url, 55_000_000, 8_000_000, t2)]) == 1
    ev1.refresh_from_db()
    assert ev1.price_man == 5500
    assert ev1.p10_discount_pct == pytest.approx(-10.0, abs=0.01)
    assert ev1.is_first_stage_passed is False

    # Anomaly row: updates p10_discount_pct while keeping is_first_stage_passed=False
    ev_anom = PropertyEvaluation.objects.create(
        company="mitsui",
        property_type="kodate",
        property_id=102,
        property_url="https://example.com/2920/102",
        price_man=6000,
        first_stage_predicted_price=Decimal(5500),
        first_stage_p10_price=Decimal(5000),
        p10_discount_pct=-20.0,
        is_first_stage_passed=False,
        is_anomaly=True,
    )
    assert touch_evaluations_price_changed([(ev_anom.property_url, 40_000_000, -20_000_000, t2)]) == 1
    ev_anom.refresh_from_db()
    assert ev_anom.p10_discount_pct == pytest.approx(20.0, abs=0.01)
    assert ev_anom.is_first_stage_passed is False

    # Stage 2 row: recomputes p10_discount_pct using effective Stage 2 P10 (2347, not 6843)
    ev_s2 = PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="kodate",
        property_id=103,
        property_url="https://example.com/2920/103",
        price_man=2799,
        first_stage_predicted_price=Decimal(8066),
        first_stage_p10_price=Decimal(6843),
        second_stage_predicted_price=Decimal(2881),
        prediction_uncertainty_ratio=0.1854,
        p10_discount_pct=-19.26,
        is_first_stage_passed=True,
        is_anomaly=False,
    )
    assert touch_evaluations_price_changed([(ev_s2.property_url, 22_000_000, -5_990_000, t2)]) == 1
    ev_s2.refresh_from_db()
    assert ev_s2.p10_discount_pct == pytest.approx((2347 - 2200) / 2347 * 100.0, abs=0.01)


def test_viewer_active_sync_recomputes_stale_stage1_p10_discount_and_self_heals():
    now = datetime.datetime(2027, 1, 2, 12, 0, tzinfo=datetime.UTC)
    ev = PropertyEvaluation.objects.create(
        company="mitsui",
        property_type="mansion",
        property_id=75666,
        property_url="https://example.com/2920/75666",
        property_name="Stage1 陳腐化割引率テスト",
        price_man=61800,
        first_stage_predicted_price=Decimal(67239),
        first_stage_p10_price=Decimal(46185),
        second_stage_predicted_price=Decimal(0),
        prediction_uncertainty_ratio=0.3131,
        p10_discount_pct=-40.31,
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=1),
        analyzed_at=now - datetime.timedelta(hours=1),
    )
    ViewerActiveProperty.objects.create(
        evaluation=ev,
        company="mitsui",
        property_type="mansion",
        property_id=75666,
        page_url=ev.property_url,
        property_name=ev.property_name,
        price_man=61800,
        predicted_price_man=67239.0,
        p10_price_man=46185.0,
        p10_discount_pct=-40.31,
        is_published=True,
        first_seen_at=ev.first_seen_at,
        synced_at=now,
    )

    # Row without p10_man falls back to stored_p10_disc
    ev_fallback = PropertyEvaluation.objects.create(
        company="mitsui",
        property_type="mansion",
        property_id=75667,
        property_url="https://example.com/2920/75667",
        property_name="P10欠損フォールバック",
        price_man=5000,
        first_stage_p10_price=None,
        p10_discount_pct=15.0,
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=1),
        analyzed_at=now - datetime.timedelta(hours=1),
    )

    stats1 = sync_viewer_active_properties(now_utc=now, refresh_site_pickups=False)
    assert stats1["upserted"] == 2
    active = ViewerActiveProperty.objects.get(evaluation=ev)
    assert active.p10_discount_pct == pytest.approx(-33.81, abs=0.01)
    active_fb = ViewerActiveProperty.objects.get(evaluation=ev_fallback)
    assert active_fb.p10_discount_pct == pytest.approx(15.0, abs=0.01)

    stats2 = sync_viewer_active_properties(now_utc=now, refresh_site_pickups=False)
    assert stats2["upserted"] == 0
    assert stats2["skipped_unchanged"] == 2


def test_api_inline_stage2_does_not_persist_zero_and_retries_zero_rows():
    from package.api.api import _has_valid_stage2_prediction, _positive_stage2_price_or_none

    assert _positive_stage2_price_or_none(0) is None
    assert _positive_stage2_price_or_none(Decimal(0)) is None
    assert _positive_stage2_price_or_none(-100) is None
    assert _positive_stage2_price_or_none(None) is None
    assert _positive_stage2_price_or_none(3200) == 3200

    assert _has_valid_stage2_prediction(SimpleNamespace(second_stage_predicted_price=Decimal(0))) is False
    assert _has_valid_stage2_prediction(SimpleNamespace(second_stage_predicted_price=0)) is False
    assert _has_valid_stage2_prediction(SimpleNamespace(second_stage_predicted_price=None)) is False
    assert _has_valid_stage2_prediction(SimpleNamespace(second_stage_predicted_price=Decimal(3200))) is True


def test_evaluation_routes_cached_lookup_ignores_zero_second_stage_price():
    from routes.evaluation_routes import _lookup_cached_evaluation

    fake_eval = SimpleNamespace(
        company="mitsui",
        property_type="mansion",
        first_stage_predicted_price=Decimal(67239),
        second_stage_predicted_price=Decimal(0),
        dcf_theoretical_price=None,
        expected_gross_yield=None,
        expected_net_yield=None,
        estimated_annual_rent=None,
    )
    fake_route = SimpleNamespace(company="mitsui", property_type="mansion")
    with (
        patch("routes.evaluation_routes.UrlMatcher.find_match_in_queryset", return_value=fake_eval),
        patch("routes.evaluation_routes.UrlRouter.resolve", return_value=fake_route),
        patch("routes.evaluation_routes._fetch_cached_property_info", return_value={"price": 61800}),
        patch("routes.evaluation_routes._resolve_cached_meta", return_value=("mitsui", "mansion")),
        patch("routes.evaluation_routes._extract_cached_dcf_fields", return_value={}),
    ):
        body, status = _lookup_cached_evaluation(
            "https://example.com/2920/75666", force_refresh=False, property_type_hint="mansion"
        )
    assert status == 200
    assert body["prediction"]["first_stage_predicted_price"] == 67239
    assert body["prediction"]["second_stage_predicted_price"] == 67239
