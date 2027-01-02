"""Issue #2917: Stage 2 有効 P10 下限予測価格 SSOT 同期・差分自動修復ユニットテスト"""

from __future__ import annotations

import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from package.ml.evaluation import stage2_inference
from package.ml.evaluation_ssot import populate_evaluation_ssot_fields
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


def test_compute_effective_p10_price_man_variants():
    from package.ml.viewer_field_helpers import (
        compute_effective_p10_price_man,
        resolve_effective_p10_price_man,
    )

    # Stage 1 only
    assert compute_effective_p10_price_man(6843, None, 0.15, 8066) == 6843.0
    assert compute_effective_p10_price_man(None, None, None, None) is None
    assert compute_effective_p10_price_man(6843, 0, 0.15, 8066) == 6843.0

    # Stage 2 live reproduction cases
    assert compute_effective_p10_price_man(6843, 2881, 0.1854, 8066) == 2347.0
    assert compute_effective_p10_price_man(8469, 3634, 0.3181, 9977) == 2478.0
    assert compute_effective_p10_price_man(3751, 8013, 0.1815, 6465) == 6559.0

    # Stage 2 without uncertainty_ratio + with Stage 1 pred & P10
    assert compute_effective_p10_price_man(7600, 8200, None, 8200) == 7600.0
    assert compute_effective_p10_price_man(6400, 5000, None, 8000) == 4000.0

    # Stage 2 without uncertainty_ratio or first_stage_pred (never exceeds pred2)
    assert compute_effective_p10_price_man(6843, 2881, None, None) == 2881.0

    # Out-of-range / negative uncertainty_ratio falls back safely
    assert compute_effective_p10_price_man(6400, 5000, -0.1, 8000) == 4000.0
    assert compute_effective_p10_price_man(6400, 5000, 1.2, 8000) == 4000.0

    # resolve_effective_p10_price_man wrapper
    ev = SimpleNamespace(
        first_stage_p10_price=Decimal(6843),
        second_stage_predicted_price=Decimal(2881),
        prediction_uncertainty_ratio=0.1854,
        first_stage_predicted_price=Decimal(8066),
    )
    assert resolve_effective_p10_price_man(ev) == 2347.0


def test_populate_evaluation_ssot_preserves_stage2_p10_discount():
    ev = PropertyEvaluation(
        company="sumifu",
        property_type="kodate",
        property_id=618315,
        property_url="https://example.com/2917/618315",
        first_stage_predicted_price=Decimal(8066),
        first_stage_p10_price=Decimal(6843),
        second_stage_predicted_price=Decimal(2881),
        prediction_uncertainty_ratio=0.1854,
    )
    prop = SimpleNamespace(
        id=618315,
        pageUrl=ev.property_url,
        propertyName="Stage2 P10 検証戸建",
        price=27990000,
        address="東京都世田谷区1-1",
    )
    populate_evaluation_ssot_fields(ev, prop)
    assert ev.p10_discount_pct == pytest.approx(-19.26, abs=0.01)


def test_viewer_active_sync_resolves_stage2_p10_and_heals_stale_rows_via_fingerprint():
    now = datetime.datetime(2027, 1, 2, 12, 0, tzinfo=datetime.UTC)
    ev = PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="kodate",
        property_id=618315,
        property_url="https://example.com/vap/2917/618315",
        property_name="Stage2 P10 同期検証物件",
        price_man=2799,
        first_stage_predicted_price=Decimal(8066),
        first_stage_p10_price=Decimal(6843),
        second_stage_predicted_price=Decimal(2881),
        prediction_uncertainty_ratio=0.1854,
        p10_discount_pct=-19.26,
        is_published=True,
        first_seen_at=now - datetime.timedelta(days=1),
        analyzed_at=now - datetime.timedelta(hours=1),
    )
    # Pre-insert stale ViewerActiveProperty with matching synced_at (timestamp check alone won't trigger)
    ViewerActiveProperty.objects.create(
        evaluation=ev,
        company="sumifu",
        property_type="kodate",
        property_id=618315,
        page_url=ev.property_url,
        property_name=ev.property_name,
        price_man=2799,
        predicted_price_man=2881.0,
        p10_price_man=6843.0,
        p10_discount_pct=-19.26,
        is_published=True,
        first_seen_at=ev.first_seen_at,
        synced_at=now,
    )

    stats1 = sync_viewer_active_properties(now_utc=now, refresh_site_pickups=False)
    assert stats1["upserted"] == 1
    assert stats1["skipped_unchanged"] == 0
    active = ViewerActiveProperty.objects.get(evaluation=ev)
    assert active.predicted_price_man == 2881.0
    assert active.p10_price_man == 2347.0
    assert active.p10_discount_pct == pytest.approx(-19.26, abs=0.01)

    # 2nd sync must skip cleanly (no false-dirty loop)
    stats2 = sync_viewer_active_properties(now_utc=now, refresh_site_pickups=False)
    assert stats2["upserted"] == 0
    assert stats2["skipped_unchanged"] == 1

    # Stage 2 valuation update without touching analyzed_at must still trigger re-sync
    ev.second_stage_predicted_price = Decimal(3200)
    ev.prediction_uncertainty_ratio = 0.20
    ev.p10_discount_pct = -9.34
    ev.save(
        update_fields=[
            "second_stage_predicted_price",
            "prediction_uncertainty_ratio",
            "p10_discount_pct",
        ]
    )
    stats3 = sync_viewer_active_properties(now_utc=now, refresh_site_pickups=False)
    assert stats3["upserted"] == 1
    active.refresh_from_db()
    assert active.predicted_price_man == 3200.0
    assert active.p10_price_man == 2560.0
    assert active.p10_discount_pct == pytest.approx(-9.34, abs=0.01)


def test_send_recommendations_uses_effective_stage2_p10():
    from scripts.ops.send_recommendations import (
        _build_recommendation_msg,
        _compute_p10_priority_bonus,
    )

    eval_rec = SimpleNamespace(
        property_type="kodate",
        property_url="https://example.com/2917/618315",
        asking_price=2799,
        first_stage_predicted_price=8066,
        first_stage_p10_price=6843,
        second_stage_predicted_price=2881,
        prediction_uncertainty_ratio=0.1854,
        estimated_sekisan_price=None,
        expected_gross_yield=None,
        expected_net_yield=None,
        estimated_annual_rent=None,
        dcf_theoretical_price=None,
        cash_flow=None,
        dscr=None,
    )
    prop = SimpleNamespace(
        propertyName="Stage2 P10 推奨テスト戸建",
        price=27990000,
        address="東京都世田谷区1-1",
        station1="三軒茶屋",
        railwayWalkMinute1=8,
        tochiMenseki=80.0,
        tatemonoMenseki=90.0,
        madori="3LDK",
        chikunengetsuStr="2015年3月",
        kenpei=60,
        youseki=200,
    )

    bonus, p10_disc = _compute_p10_priority_bonus(eval_rec, 2799, 2881.0)
    assert bonus < 0.0
    assert p10_disc == pytest.approx((2347 - 2799) / 2347 * 100.0, abs=0.1)

    msg = _build_recommendation_msg(
        eval_rec,
        prop,
        reason="テスト",
        p_name=prop.propertyName,
        report_data={"investment_rating": "B"},
    )
    assert "2,347万円" in msg
    assert "6,843万円" not in msg


def test_stage2_inference_clamps_p10_above_pred2():
    ev = SimpleNamespace(
        id=99,
        price_man=2800,
        prediction_uncertainty_ratio=0.25,
        p10_discount_pct=-20.0,
        second_stage_predicted_price=None,
        save=MagicMock(),
    )
    prop = {"propertyType": "kodate", "price": 28000000}
    updated = stage2_inference.run_second_stage_prediction_for_evaluations(
        [(ev, prop)],
        predictor_fn=lambda *_a, **_k: ([3000], [3200]),
        save=True,
    )
    assert updated == 1
    assert ev.second_stage_predicted_price == Decimal(3000)
    assert ev.prediction_uncertainty_ratio == 0.0
    assert ev.p10_discount_pct == pytest.approx(((3000 - 2800) / 3000) * 100.0, abs=0.01)
