import json
from unittest.mock import patch

from package.utils import job_metrics, mizuho_bypass
from routes import evaluation_routes


def test_export_job_metrics_guards_is_empty_result_when_total_positive(tmp_path, monkeypatch):
    monkeypatch.setattr(
        job_metrics,
        "get_metrics_file_path",
        lambda company, property_type, run_date=None: tmp_path / f"{company}_{property_type}.json",
    )
    job_metrics.reset_metrics()
    job_metrics.mark_empty_result()

    path_non_empty = job_metrics.export_job_metrics(
        "mitsui", "mansion", detail_cnt=3, skipped_cnt=0, is_empty_result=True
    )
    data_non_empty = json.loads(path_non_empty.read_text(encoding="utf-8"))
    assert data_non_empty["total_cnt"] == 3
    assert data_non_empty["is_empty_result"] is False

    path_empty = job_metrics.export_job_metrics(
        "mitsui", "kodate", detail_cnt=0, skipped_cnt=0, is_empty_result=True
    )
    data_empty = json.loads(path_empty.read_text(encoding="utf-8"))
    assert data_empty["total_cnt"] == 0
    assert data_empty["is_empty_result"] is True


def test_mizuho_bypass_lazy_async_playwright_delegates():
    sentinel = object()
    with patch("playwright.async_api.async_playwright", return_value=sentinel) as mock_pw:
        assert mizuho_bypass.async_playwright() is sentinel
        mock_pw.assert_called_once_with()


def test_evaluation_routes_lazy_ml_wrappers_delegate():
    with (
        patch("package.ml.dcf_valuation.evaluate_dcf_and_yields", return_value="dcf") as m_dcf,
        patch("package.ml.predict._serialize_property", return_value="ser") as m_ser,
        patch("package.ml.predict.predict_both_stages", return_value="both") as m_both,
        patch("package.ml.predict.predict_first_stage_local", return_value="s1") as m_s1,
        patch("package.ml.predict.predict_second_stage_local", return_value="s2") as m_s2,
    ):
        assert evaluation_routes.evaluate_dcf_and_yields("a") == "dcf"
        assert evaluation_routes._serialize_property("b") == "ser"
        assert evaluation_routes.predict_both_stages("c") == "both"
        assert evaluation_routes.predict_first_stage_local("d") == "s1"
        assert evaluation_routes.predict_second_stage_local("e") == "s2"
        m_dcf.assert_called_once_with("a")
        m_ser.assert_called_once_with("b")
        m_both.assert_called_once_with("c")
        m_s1.assert_called_once_with("d")
        m_s2.assert_called_once_with("e")
