"""Unit tests for Issue #2025: ingesting all #dev-agent problem reports into auto-heal targets."""

from __future__ import annotations

from scripts.debug_tools.auto_heal_parsers import parse_slack_message_to_targets
from scripts.ops.sync_auto_heal_issues import group_instruction_targets


DAILY_DIAGNOSTICS_SAMPLE = """\
:線グラフ: 【日次価格推定精度診断】 (2026-12-06)
• サンプル数: 5,000 件
• 主KPI (MdAPE): 19.16% (目標 12.0%以下)
• Hit Rate: ±10%以内=26.72% / ±20%以内=51.66%

乖離ワースト物件 (上位改善対象):
• [過大] +2279.0% (100.0万 ➔ 2379.0万) 要因: unclassified_over
  https://www.kenbiya.com/pp5/s/kanagawa/sagamihara-shi/1/re_4884390hdx/
• [過大] +695.3% (150.0万 ➔ 1193.0万) 要因: unclassified_over
  https://www.kenbiya.com/pp8/t/aichi/ama-shi/re_4872939t1r/
• [過大] +675.6% (750.0万 ➔ 5817.0万) 要因: leasehold
  https://www.kenbiya.com/pp8/t/aichi/nagoya-shi/14/re_4816315ekk/

:ロボット: AI 診断インサイト ＆ 改善アクション:
3. 即日改修アクション(パーサー): テキスト中の「借地権」フラグを抽出する正規表現を改修します。
"""


def test_parse_daily_price_prediction_diagnostics_creates_ml_targets() -> None:
    targets = parse_slack_message_to_targets(
        DAILY_DIAGNOSTICS_SAMPLE,
        channel_name="dev-agent",
        ts="1765000000.000100",
    )
    assert len(targets) == 3
    assert all(t["company"] == "ml_diagnostics" for t in targets)
    assert all(t["property_type"] == "price_prediction" for t in targets)
    urls = [t["url"] for t in targets]
    assert "https://www.kenbiya.com/pp5/s/kanagawa/sagamihara-shi/1/re_4884390hdx/" in urls
    assert "https://www.kenbiya.com/pp8/t/aichi/nagoya-shi/14/re_4816315ekk/" in urls
    assert any("19.16%" in t["reason"] for t in targets)

    groups = group_instruction_targets({"targets": targets, "failed_pipeline_steps": []})
    assert "ml_diagnostics:price_prediction" in groups
    assert len(groups["ml_diagnostics:price_prediction"]["sample_urls"]) == 3


def test_parse_dev_agent_generic_problem_report_captured() -> None:
    msg = (
        "⚠️ パイプライン実行でタイムアウト警告が発生しました\n"
        "対象ジョブ: realestate-ml-pipeline-prod\n"
        "詳細: Step 3/5 のバルク評価が 1800秒を超過して異常終了しました。\n"
        "参考: <https://console.cloud.google.com/run/jobs>"
    )
    targets = parse_slack_message_to_targets(msg, channel_name="dev-agent", ts="1765000001.000100")
    assert len(targets) == 1
    assert targets[0]["company"] == "dev_agent"
    assert targets[0]["property_type"] == "general_issue"
    assert "タイムアウト" in targets[0]["reason"]
    assert targets[0]["url"] == "https://console.cloud.google.com/run/jobs"


def test_parse_dev_agent_ignores_self_agent_and_auto_heal_req_and_normal_done() -> None:
    self_msg = "🤖 Antigravity Agent 実行完了: すべてのエラーを修復しました。"
    assert parse_slack_message_to_targets(self_msg, channel_name="dev-agent") == []

    req_msg = "🚨 **[AUTO_HEAL_REQ] クローラー自己修復リクエスト**\nエラーが検知されました。\n/auto-heal"
    assert parse_slack_message_to_targets(req_msg, channel_name="dev-agent") == []

    normal_msg = "✅ 本日の定常クローリングおよびレポート配信がすべて正常に完了しました。"
    assert parse_slack_message_to_targets(normal_msg, channel_name="dev-agent") == []
