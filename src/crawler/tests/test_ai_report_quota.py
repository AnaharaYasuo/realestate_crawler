"""
AI定性鑑定クォータ (ai_report_quota) 分離・アパート多め拡張およびバックフィルモード (Issue #2781) のテスト。
"""

from __future__ import annotations

from types import SimpleNamespace

from package.ml.recommendation_filter_config import (
    get_default_recommendation_filter_config,
    get_recommendation_filter_schema,
    validate_and_build_filter_config,
)
from scripts.ops.send_recommendations import (
    _parse_quota_override,
    _select_additional_ai_report_candidates,
)


def test_default_ai_report_quotas_apartment_heavy():
    cfg = get_default_recommendation_filter_config()
    quotas = cfg.ai_report_quotas()
    assert quotas["invest_apartment"] == 35
    assert quotas["invest_kodate"] == 10
    assert quotas["mansion"] == 15
    assert quotas["kodate"] == 10
    assert quotas["tochi"] == 10
    assert sum(quotas.values()) == 80
    # Slack 通知枠 (stage2_quota) は従来通りコンパクトに分離されている
    assert cfg.stage2_quotas()["invest_apartment"] == 5
    assert cfg.stage2_quotas()["mansion"] == 1


def test_ai_report_quota_validation_and_schema():
    schema = get_recommendation_filter_schema()
    cat_field_keys = [f["key"] for f in schema["category_fields"]]
    assert "ai_report_quota" in cat_field_keys

    cfg = validate_and_build_filter_config(
        {"categories": {"invest_apartment": {"ai_report_quota": 120}}}
    )
    assert cfg.ai_report_quotas()["invest_apartment"] == 120


def test_parse_quota_override():
    parsed = _parse_quota_override("invest_apartment=150, mansion=60, bad_token, tochi=-1")
    assert parsed == {"invest_apartment": 150, "mansion": 60}


def _make_entry(eid: int, ptype: str, priority: float, *, rated: bool = False):
    eval_rec = SimpleNamespace(
        id=eid,
        property_type=ptype,
        property_url=f"https://example.com/{ptype}/{eid}",
        investment_rating="AA" if rated else "",
        ai_evaluation_summary="済" if rated else "",
    )
    prop = SimpleNamespace(pageUrl=eval_rec.property_url, bukkenName="テスト物件")
    return (priority, eval_rec, prop, "reason", {"matched_tracks": ["asset_bargain"]})


def test_select_additional_ai_report_candidates_respects_remaining_quota_and_skips_rated():
    e1 = _make_entry(1, "invest_apartment", 90.0)
    e2 = _make_entry(2, "invest_apartment", 85.0)
    e3 = _make_entry(3, "invest_apartment", 80.0, rated=True)
    e4 = _make_entry(4, "invest_apartment", 75.0)
    e5 = _make_entry(5, "mansion", 70.0)
    e6 = _make_entry(6, "mansion", 65.0)

    # e1 は既に Slack 選抜済み。invest_apartment 枠=3 なら残り2件 (e2, e4; e3は既鑑定でスキップ)
    additional = _select_additional_ai_report_candidates(
        [e1, e2, e3, e4, e5, e6],
        already_selected=[e1],
        ai_report_quotas={"invest_apartment": 3, "mansion": 1},
    )
    ids = [e[1].id for e in additional]
    assert ids == [2, 4, 5]
