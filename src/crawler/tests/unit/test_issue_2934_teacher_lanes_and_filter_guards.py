"""Issue #2934 tests: 3-lane teacher sheet separation + walk-distance & extreme overpriced guards."""

from __future__ import annotations

from types import SimpleNamespace

from package.ml.pickup_quality_guard import (
    detect_extreme_overpriced_pickup,
    detect_pickup_quality_exclusion,
    resolve_station_straight_distance_m,
)
from package.ml.teacher_feedback import (
    TeacherFeedbackRecord,
    _resolve_pickup_source,
    classify_teacher_lane,
    render_feedback_markdown_report,
    summarize_teacher_feedback,
)


def test_resolve_pickup_source_and_classify_teacher_lane():
    both_row = SimpleNamespace(is_slack_notified=True, is_site_pickup=True, primary_pickup_track="asset_bargain")
    site_row = SimpleNamespace(is_slack_notified=False, is_site_pickup=True, primary_pickup_track="high_cf")
    near_miss_row = SimpleNamespace(
        is_slack_notified=False,
        is_site_pickup=False,
        primary_pickup_track="",
        _teacher_lane="stage1_near_miss",
    )
    random_row = SimpleNamespace(
        is_slack_notified=False,
        is_site_pickup=False,
        primary_pickup_track="",
        _teacher_lane="random_sample",
    )

    assert _resolve_pickup_source(both_row) == "both"
    assert _resolve_pickup_source(site_row) == "site"
    assert _resolve_pickup_source(near_miss_row) == "stage1_near_miss"
    assert _resolve_pickup_source(random_row) == "random_sample"

    assert classify_teacher_lane("both") == "pickup_audit"
    assert classify_teacher_lane("slack") == "pickup_audit"
    assert classify_teacher_lane("site") == "pickup_audit"
    assert classify_teacher_lane("stage1_near_miss") == "stage1_near_miss"
    assert classify_teacher_lane("random_sample") == "random_sample"
    assert classify_teacher_lane("stage1") == "stage1_legacy"


def test_summarize_teacher_feedback_separates_by_lane():
    records = [
        TeacherFeedbackRecord(
            exported_date="2027-01-02",
            evaluation_id=1,
            pickup_source="both",
            primary_track="asset_bargain",
            property_type="invest_apartment",
            property_name="テスト投資アパート1",
            address="東京都渋谷区テスト1-1",
            asking_price_man=3000,
            ml_predicted_price_man=4500,
            p10_discount_pct=25.0,
            property_url="https://example.com/1",
            teacher_verdict="WATCH",
            teacher_score=70,
            teacher_fair_price_man=4200,
            failure_layer="NONE",
            reason_tags=[],
            teacher_summary="good",
            suggested_rule="",
            sync_status="PENDING",
        ),
        TeacherFeedbackRecord(
            exported_date="2027-01-02",
            evaluation_id=2,
            pickup_source="stage1_near_miss",
            primary_track="",
            property_type="kodate",
            property_name="テスト戸建2",
            address="東京都世田谷区テスト2-2",
            asking_price_man=3500,
            ml_predicted_price_man=3600,
            p10_discount_pct=2.5,
            property_url="https://example.com/2",
            teacher_verdict="PASS",
            teacher_score=45,
            teacher_fair_price_man=3400,
            failure_layer="FILTER",
            reason_tags=["low_net_yield"],
            teacher_summary="marginal",
            suggested_rule="",
            sync_status="PENDING",
        ),
    ]
    summary = summarize_teacher_feedback(records)
    assert summary["by_lane"]["pickup_audit"]["count"] == 1
    assert summary["by_lane"]["pickup_audit"]["pass_rate_pct"] == 100.0
    assert summary["by_lane"]["stage1_near_miss"]["count"] == 1
    assert summary["by_lane"]["stage1_near_miss"]["pass_rate_pct"] == 0.0

    md = render_feedback_markdown_report(summary)
    assert "pickup_audit" in md
    assert "stage1_near_miss" in md


def test_haversine_walk_distance_mismatch_blocks_bus_misparse():
    # 市川駅付近 (35.7292, 139.9078) から中国分1丁目付近 (35.7525, 139.9108) は直線 ~2.6km
    bus_misparse = SimpleNamespace(
        property_type="tochi",
        property_name="中国分土地",
        address="千葉県市川市中国分1丁目",
        walk_min=5,
        latitude=35.7525,
        longitude=139.9108,
        station_lat=35.7292,
        station_lng=139.9078,
        price_man=1780,
        predicted_price_man=2527,
    )
    dist = resolve_station_straight_distance_m(bus_misparse)
    assert dist is not None and dist > 2000.0
    reason = detect_pickup_quality_exclusion(bus_misparse)
    assert reason is not None and "walk_distance_mismatch" in reason


def test_extreme_overpriced_pickup_blocks_bad_deals_and_keeps_watch_and_high_cf():
    overpriced_tochi = SimpleNamespace(
        property_type="tochi",
        property_name="テスト過大土地",
        address="東京都練馬区テスト1-1",
        land_area_m2=100.0,
        primary_pickup_track="sekisan_over",
        price_man=1250,
        predicted_price_man=590,
        p10_discount_pct=-334.0,
    )
    assert detect_extreme_overpriced_pickup(overpriced_tochi) is not None
    assert "extreme_overpriced_pickup" in (detect_pickup_quality_exclusion(overpriced_tochi) or "")

    overpriced_mansion = SimpleNamespace(
        property_type="mansion",
        primary_pickup_track="asset_bargain",
        price_man=9280,
        predicted_price_man=8235,
        p10_discount_pct=-45.7,
    )
    assert detect_extreme_overpriced_pickup(overpriced_mansion) is None

    overpriced_kodate = SimpleNamespace(
        property_type="kodate",
        primary_pickup_track="asset_bargain",
        price_man=3460,
        predicted_price_man=2718,
        p10_discount_pct=-98.0,
    )
    assert detect_extreme_overpriced_pickup(overpriced_kodate) is not None

    high_cf_ok = SimpleNamespace(
        property_type="invest_apartment",
        primary_pickup_track="high_cf",
        price_man=2150,
        predicted_price_man=1900,
        p10_discount_pct=-98.9,
        expected_net_yield_pct=10.37,
    )
    assert detect_extreme_overpriced_pickup(high_cf_ok) is None

    watch_ok = SimpleNamespace(
        property_type="invest_apartment",
        primary_pickup_track="asset_bargain",
        price_man=3493,
        predicted_price_man=5305,
        p10_discount_pct=20.4,
        expected_net_yield_pct=8.1,
    )
    assert detect_extreme_overpriced_pickup(watch_ok) is None
