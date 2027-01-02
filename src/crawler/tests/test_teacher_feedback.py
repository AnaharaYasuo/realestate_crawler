"""
Google Sheets 経由 ブラウザ Gemini 教師フィードバックループ (Issue #2765) のユニットテスト。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from package.ml.teacher_feedback import (
    REVIEW_QUEUE_HEADERS,
    TEACHER_INPUT_HEADERS,
    build_review_queue_row,
    build_spec_and_notes_digest,
    parse_teacher_feedback_rows,
    read_rows_from_delimited_file,
    render_feedback_markdown_report,
    select_pickup_rows_for_export,
    summarize_teacher_feedback,
    write_rows_to_delimited_file,
)


def _make_active_row(**overrides):
    defaults = {
        "evaluation_id": 1001,
        "company": "suumo",
        "property_type": "mansion",
        "property_name": "サンプルマンション 302",
        "prefecture": "東京都",
        "city": "目黒区",
        "address": "東京都目黒区自由が丘1-1-1",
        "station_name": "自由が丘",
        "railway_line": "東急東横線",
        "walk_min": 7,
        "station_passenger_volume": 120000,
        "structure": "RC",
        "age_years": 25,
        "units": 48,
        "land_area_m2": None,
        "building_area_m2": 62.5,
        "gross_yield_pct": None,
        "price_man": 4980,
        "predicted_price_man": 6400.0,
        "p10_discount_pct": 18.5,
        "sekisan_price_man": 3100.0,
        "expected_net_yield_pct": 4.2,
        "dscr": 1.15,
        "total_investment_score": 78.0,
        "investment_rating": "AA",
        "page_url": "https://example.com/mansion/1001",
        "is_slack_notified": True,
        "is_site_pickup": True,
        "primary_pickup_track": "asset_bargain",
        "pickup_tracks": ["asset_bargain"],
        "is_unbuildable": False,
        "is_urbanization_control_area": False,
        "is_leasehold": False,
        "retaining_wall_risk": "none",
        "road_width_est_m": None,
        "is_psychological_defect": False,
        "is_sublease": False,
        "recommendation_reason": "P10割安率18.5%",
        "ai_negative_points": "管理費修繕積立金の水準確認が必要",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_review_queue_headers_contract():
    assert len(REVIEW_QUEUE_HEADERS) == 25
    assert REVIEW_QUEUE_HEADERS[0] == "exported_date"
    assert REVIEW_QUEUE_HEADERS[1] == "evaluation_id"
    assert REVIEW_QUEUE_HEADERS[16] == "spec_and_notes_digest"
    assert REVIEW_QUEUE_HEADERS[17:] == list(TEACHER_INPUT_HEADERS)


def test_build_spec_and_notes_digest_includes_key_specs_and_risks():
    row = _make_active_row(
        is_leasehold=True,
        road_width_est_m=2.8,
        ai_negative_points="借地権のため融資期間に注意\n修繕積立金が高め",
    )
    digest = build_spec_and_notes_digest(row)
    assert "RC" in digest
    assert "築25年" in digest
    assert "建物62.5m2" in digest
    assert "借地権" in digest
    assert "前面道路2.8m" in digest
    assert "\n" not in digest
    assert "\t" not in digest
    assert len(digest) <= 500


def test_build_review_queue_row_formats_slack_and_site_both():
    row = _make_active_row(is_slack_notified=True, is_site_pickup=True)
    values = build_review_queue_row(row, exported_date="2026-12-31")
    assert len(values) == len(REVIEW_QUEUE_HEADERS)
    assert values[0] == "2026-12-31"
    assert values[1] == 1001
    assert values[2] == "both"
    assert values[3] == "asset_bargain"
    assert values[8] == 4980
    assert values[9] == 6400
    assert values[10] == 18.5
    assert values[15] == "https://example.com/mansion/1001"
    # 教師入力列 (R〜X) は空、Y (sync_status) は PENDING
    assert values[17:24] == ["", "", "", "", "", "", ""]
    assert values[24] == "PENDING"


def test_select_pickup_rows_for_export_dedupes_and_balances_sources():
    rows = [
        _make_active_row(evaluation_id=1, is_slack_notified=True, is_site_pickup=False, p10_discount_pct=20.0),
        _make_active_row(evaluation_id=2, is_slack_notified=True, is_site_pickup=True, p10_discount_pct=25.0),
        _make_active_row(evaluation_id=3, is_slack_notified=False, is_site_pickup=True, primary_pickup_track="asset_bargain", p10_discount_pct=30.0),
        _make_active_row(evaluation_id=4, is_slack_notified=False, is_site_pickup=True, primary_pickup_track="high_cf", expected_net_yield_pct=11.0, p10_discount_pct=5.0),
        _make_active_row(evaluation_id=5, is_slack_notified=False, is_site_pickup=True, primary_pickup_track="sekisan_over", p10_discount_pct=8.0),
    ]
    selected = select_pickup_rows_for_export(
        rows,
        existing_eval_ids={1},
        slack_limit=5,
        site_limit=2,
    )
    selected_ids = [r.evaluation_id for r in selected]
    # evaluation_id=1 は既存のため除外
    assert 1 not in selected_ids
    # Slack通知済み(2)が優先され、site上位2件がトラック分散で選ばれる
    assert selected_ids[0] == 2
    assert len(selected_ids) == 3


def test_parse_teacher_feedback_rows_validates_and_normalizes():
    raw_rows = [
        REVIEW_QUEUE_HEADERS,
        # 正常な REJECT 行
        [
            "2026-12-31", "1001", "site", "asset_bargain", "mansion", "物件A", "東京都", "駅徒歩12分",
            "4500", "6200", "27.4", "2800", "4.5", "1.1", "AA", "https://example.com/1001", "RC 築45年",
            "reject", "25", "3400", "filter", "old_earthquake, high_fixed_cost", "旧耐震かつ管理費過大",
            "区分は月額固定費4万円超を除外", "PENDING",
        ],
        # 正常な BUY 行
        [
            "2026-12-31", "1002", "slack", "high_cf", "invest_apartment", "物件B", "神奈川県", "駅徒歩6分",
            "5200", "6500", "20.0", "5500", "9.2", "1.45", "AAA", "https://example.com/1002", "木造 築15年",
            "BUY", "88", "6000", "NONE", "good_bargain,high_cf_quality", "積算もCFも優秀", "", "PENDING",
        ],
        # 未評価行（スキップされるべき）
        [
            "2026-12-31", "1003", "site", "asset_bargain", "kodate", "物件C", "埼玉県", "駅徒歩10分",
            "2500", "3200", "21.8", "2000", "", "", "A", "https://example.com/1003", "木造 築20年",
            "", "", "", "", "", "", "", "PENDING",
        ],
        # 既に取り込み済み行（skip_imported=True のときスキップされるべき）
        [
            "2026-12-30", "1004", "slack", "asset_bargain", "mansion", "物件D", "東京都", "駅徒歩5分",
            "5000", "6000", "16.7", "3000", "4.0", "1.0", "AA", "https://example.com/1004", "RC 築18年",
            "WATCH", "70", "4800", "NONE", "strong_location", "指値で検討可", "", "IMPORTED",
        ],
    ]

    parsed, warnings = parse_teacher_feedback_rows(raw_rows, skip_imported=True)
    assert len(warnings) == 0
    assert len(parsed) == 2
    assert parsed[0].evaluation_id == 1001
    assert parsed[0].teacher_verdict == "REJECT"
    assert parsed[0].teacher_score == 25
    assert parsed[0].teacher_fair_price_man == 3400.0
    assert parsed[0].failure_layer == "FILTER"
    assert parsed[0].reason_tags == ["old_earthquake", "high_fixed_cost"]
    assert parsed[0].sheet_row_number == 2

    assert parsed[1].evaluation_id == 1002
    assert parsed[1].teacher_verdict == "BUY"
    assert parsed[1].sheet_row_number == 3


def test_summarize_teacher_feedback_and_markdown_report():
    raw_rows = [
        REVIEW_QUEUE_HEADERS,
        [
            "2026-12-31", "1001", "site", "asset_bargain", "mansion", "物件A", "東京都", "駅徒歩12分",
            "4500", "6200", "27.4", "2800", "4.5", "1.1", "AA", "https://example.com/1001", "RC 築45年",
            "REJECT", "25", "3400", "FILTER", "old_earthquake,high_fixed_cost", "旧耐震かつ管理費過大",
            "区分は月額固定費4万円超を除外", "PENDING",
        ],
        [
            "2026-12-31", "1002", "site", "asset_bargain", "mansion", "物件E", "東京都", "駅徒歩16分",
            "3800", "5600", "32.1", "2200", "5.0", "1.1", "AA", "https://example.com/1002", "RC 築42年",
            "REJECT", "20", "3000", "ML_OVERESTIMATE", "ml_too_high,old_earthquake", "ML予測が相場より1.5倍高い",
            "築40年超マンションの予測上限補正", "PENDING",
        ],
        [
            "2026-12-31", "1003", "slack", "high_cf", "invest_apartment", "物件B", "神奈川県", "駅徒歩6分",
            "5200", "6500", "20.0", "5500", "9.2", "1.45", "AAA", "https://example.com/1003", "木造 築15年",
            "BUY", "88", "6000", "NONE", "good_bargain", "積算もCFも優秀", "", "PENDING",
        ],
    ]
    parsed, _ = parse_teacher_feedback_rows(raw_rows, skip_imported=False)
    summary = summarize_teacher_feedback(parsed)

    assert summary["total_reviewed"] == 3
    assert summary["verdict_counts"]["BUY"] == 1
    assert summary["verdict_counts"]["REJECT"] == 2
    assert summary["pass_rate_pct"] == pytest.approx(33.3, abs=0.1)
    assert summary["failure_layer_counts"]["FILTER"] == 1
    assert summary["failure_layer_counts"]["ML_OVERESTIMATE"] == 1
    assert summary["top_reason_tags"][0] == ("old_earthquake", 2)
    assert summary["by_source"]["slack"]["pass_rate_pct"] == 100.0
    assert summary["by_source"]["site"]["pass_rate_pct"] == 0.0
    assert len(summary["action_proposals"]) >= 2

    md = render_feedback_markdown_report(summary)
    assert "教師合格率" in md
    assert "old_earthquake" in md
    assert "FILTER" in md
    assert "ML_OVERESTIMATE" in md


def test_delimited_file_roundtrip_tsv(tmp_path):
    path = tmp_path / "review_queue.tsv"
    rows = [REVIEW_QUEUE_HEADERS, build_review_queue_row(_make_active_row(), exported_date="2026-12-31")]
    write_rows_to_delimited_file(path, rows)
    loaded = read_rows_from_delimited_file(path)
    assert len(loaded) == 2
    assert loaded[0] == REVIEW_QUEUE_HEADERS
    assert loaded[1][1] == "1001"


def test_select_pickup_rows_backfills_stage1_up_to_total_limit():
    rows = [
        _make_active_row(evaluation_id=10, is_slack_notified=True, is_site_pickup=False, primary_pickup_track="", p10_discount_pct=20.0),
        _make_active_row(evaluation_id=20, is_slack_notified=False, is_site_pickup=True, primary_pickup_track="asset_bargain", p10_discount_pct=25.0),
        _make_active_row(evaluation_id=31, is_slack_notified=False, is_site_pickup=False, primary_pickup_track="", p10_discount_pct=15.0),
        _make_active_row(evaluation_id=32, is_slack_notified=False, is_site_pickup=False, primary_pickup_track="", p10_discount_pct=30.0),
        _make_active_row(evaluation_id=33, is_slack_notified=False, is_site_pickup=False, primary_pickup_track="", p10_discount_pct=10.0),
        _make_active_row(evaluation_id=34, is_slack_notified=False, is_site_pickup=False, primary_pickup_track="", p10_discount_pct=22.0),
        _make_active_row(evaluation_id=35, is_slack_notified=False, is_site_pickup=False, primary_pickup_track="", p10_discount_pct=5.0),
    ]
    selected = select_pickup_rows_for_export(
        rows,
        existing_eval_ids=set(),
        slack_limit=2,
        site_limit=3,
    )
    selected_ids = [r.evaluation_id for r in selected]
    # 合計上限 5 = slack(1) + site(1) + stage1上位(3)（slack_limit 残り枠も Stage 1 で補充）
    assert selected_ids == [10, 20, 32, 34, 31]

    stage1_row = build_review_queue_row(selected[2], exported_date="2027-01-02")
    assert stage1_row[2] == "stage1"


def test_select_pickup_rows_preserves_stage2_completed_priority():
    rows = [
        _make_active_row(
            evaluation_id=1,
            is_slack_notified=True,
            is_site_pickup=False,
            primary_pickup_track="",
            p10_discount_pct=40.0,
            _stage2_completed=False,
        ),
        _make_active_row(
            evaluation_id=2,
            is_slack_notified=True,
            is_site_pickup=False,
            primary_pickup_track="",
            p10_discount_pct=12.0,
            _stage2_completed=True,
        ),
        _make_active_row(
            evaluation_id=3,
            is_slack_notified=False,
            is_site_pickup=False,
            primary_pickup_track="",
            p10_discount_pct=35.0,
            _stage2_completed=False,
        ),
        _make_active_row(
            evaluation_id=4,
            is_slack_notified=False,
            is_site_pickup=False,
            primary_pickup_track="",
            p10_discount_pct=8.0,
            analysis_status="completed",
        ),
    ]
    selected = select_pickup_rows_for_export(
        rows,
        slack_limit=2,
        site_limit=2,
    )
    assert [r.evaluation_id for r in selected] == [2, 1, 4, 3]


def test_fetch_pickup_candidates_excludes_existing_ids_in_both_queries(monkeypatch):
    from scripts.ops import export_pickups_to_sheet

    row_done = _make_active_row(
        evaluation_id=101,
        is_slack_notified=False,
        is_site_pickup=False,
        p10_discount_pct=10.0,
        expected_net_yield_pct=5.5,
    )
    row_todo = _make_active_row(
        evaluation_id=102,
        is_slack_notified=False,
        is_site_pickup=False,
        p10_discount_pct=30.0,
        expected_net_yield_pct=5.5,
    )
    row_existing = _make_active_row(evaluation_id=999, is_slack_notified=True, is_site_pickup=True, p10_discount_pct=50.0)
    excluded_calls = []

    class _FakeQS:
        def __init__(self, items):
            self._items = list(items)

        def filter(self, *args, **kwargs):
            return self

        def exclude(self, **kwargs):
            excluded_calls.append(set(kwargs.get("evaluation_id__in") or ()))
            drop = set(kwargs.get("evaluation_id__in") or ())
            return _FakeQS([x for x in self._items if x.evaluation_id not in drop])

        def order_by(self, *args):
            return self

        def values_list(self, *args, **kwargs):
            return [101, 102, 999]

        def __getitem__(self, key):
            return self._items[key]

    fake_eval_qs = _FakeQS([])
    fake_vap_qs = _FakeQS([row_done, row_todo, row_existing])

    monkeypatch.setattr(export_pickups_to_sheet.PropertyEvaluation, "objects", fake_eval_qs)
    monkeypatch.setattr(export_pickups_to_sheet.ViewerActiveProperty, "objects", fake_vap_qs)
    monkeypatch.setattr(export_pickups_to_sheet, "_fetch_completed_eval_ids_for", lambda ids: {101})

    res = export_pickups_to_sheet._fetch_pickup_candidates(limit_scan=10, existing_eval_ids={999})
    assert {999} in excluded_calls
    assert all(999 in s for s in excluded_calls)
    assert all(r.evaluation_id != 999 for r in res)
    assert res[0].evaluation_id == 101
    assert res[0]._stage2_completed is True
