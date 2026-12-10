from datetime import datetime, timedelta, timezone

from scripts.ops.run_daily_prediction_diagnostics import build_prediction_anomalies_payload
from scripts.ops.sync_auto_heal_issues import enrich_instruction_with_delivery_health


def test_build_prediction_anomalies_payload_filters_and_sorts():
    data = [
        {
            "url": "https://example.com/normal",
            "company": "totate",
            "property_type": "mansion",
            "actual_price_man": 4480.0,
            "predicted_price_man": 5500.0,
            "causes": [],
        },
        {
            "url": "https://sumikae.ttfuhan.co.jp/mansion/DMHF97599/",
            "company": "totate",
            "property_type": "mansion",
            "actual_price_man": 4480.0,
            "predicted_price_man": 16926.0,
            "causes": ["unclassified_over"],
        },
        {
            "url": "https://example.com/under",
            "company": "mitsui",
            "property_type": "kodate",
            "actual_price_man": 5000.0,
            "predicted_price_man": 1500.0,
            "causes": ["unclassified_under"],
        },
    ]
    payload = build_prediction_anomalies_payload(data, date_jst="2026-12-10")
    assert payload["date_jst"] == "2026-12-10"
    assert payload["total_anomalies"] == 2
    assert payload["anomalies"][0]["url"].endswith("DMHF97599/")
    assert payload["anomalies"][0]["ratio"] == 3.78
    assert payload["anomalies"][1]["url"].endswith("/under")
    assert payload["anomalies"][1]["ratio"] == 0.3


def test_enrich_instruction_injects_prediction_anomaly_for_today():
    jst = timezone(timedelta(hours=9))
    now_jst = datetime(2026, 12, 10, 9, 0, tzinfo=jst)
    pred_anom = {
        "date_jst": "2026-12-10",
        "total_anomalies": 1,
        "anomalies": [
            {
                "url": "https://sumikae.ttfuhan.co.jp/mansion/DMHF97599/",
                "company": "totate",
                "property_type": "mansion",
                "ratio": 3.78,
            }
        ],
    }
    res = enrich_instruction_with_delivery_health(
        {"generated_at": "2026-12-10 09:00:00", "targets": []},
        rec_heartbeat={"completed_date_jst": "2026-12-10", "status": "ok"},
        ml_status={"date_jst": "2026-12-10", "status": "ok"},
        prediction_anomalies=pred_anom,
        now_jst=now_jst,
    )
    steps = res.get("failed_pipeline_steps") or []
    assert any("ml-prediction-anomaly" in s and "DMHF97599" in s for s in steps)


def test_enrich_instruction_ignores_stale_or_empty_prediction_anomalies():
    jst = timezone(timedelta(hours=9))
    now_jst = datetime(2026, 12, 10, 9, 0, tzinfo=jst)
    base = {"generated_at": "2026-12-10 09:00:00", "targets": []}
    res = enrich_instruction_with_delivery_health(
        base,
        rec_heartbeat={"completed_date_jst": "2026-12-10", "status": "ok"},
        ml_status={"date_jst": "2026-12-10", "status": "ok"},
        prediction_anomalies={"date_jst": "2026-12-09", "total_anomalies": 3, "anomalies": [{"url": "x"}]},
        now_jst=now_jst,
    )
    assert not res.get("failed_pipeline_steps")
