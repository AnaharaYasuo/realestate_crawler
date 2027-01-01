from __future__ import annotations

import logging
from types import SimpleNamespace

from package.parser.kenbiyaParser import KenbiyaParserBase


def test_select_impersonate_for_ua_matches_chrome_major() -> None:
    assert (
        KenbiyaParserBase._select_impersonate_for_ua(
            "Mozilla/5.0 Chrome/131.0.0.0 Safari/537.36"
        )
        == "chrome131"
    )
    assert (
        KenbiyaParserBase._select_impersonate_for_ua(
            "Mozilla/5.0 Chrome/140.0.0.0 Safari/537.36"
        )
        == "chrome136"
    )
    assert (
        KenbiyaParserBase._select_impersonate_for_ua(
            "Mozilla/5.0 Chrome/150.0.0.0 Safari/537.36"
        )
        == "chrome146"
    )
    assert (
        KenbiyaParserBase._select_impersonate_for_ua(
            "Mozilla/5.0 Chrome/120.0.0.0 Safari/537.36"
        )
        == "chrome124"
    )
    assert KenbiyaParserBase._select_impersonate_for_ua(None) == "chrome146"


def test_log_503_diagnostics_emits_headers_and_body_head(caplog) -> None:
    resp = SimpleNamespace(
        headers={
            "Server": "nginx",
            "Retry-After": "30",
            "Content-Type": "text/html",
            "X-Ignored": "secret",
        },
        content=b"<html><body>Service\nUnavailable</body></html>",
    )
    with caplog.at_level(logging.WARNING):
        KenbiyaParserBase._log_503_diagnostics(
            "https://www.kenbiya.com/",
            "chrome131",
            {"User-Agent": "Chrome/131.0.0.0"},
            resp,
        )
    assert any("[Kenbiya503Diag]" in rec.message for rec in caplog.records)
    msg = next(rec.message for rec in caplog.records if "[Kenbiya503Diag]" in rec.message)
    assert "impersonate=chrome131" in msg
    assert "'retry-after': '30'" in msg
    assert "Service Unavailable" in msg
    assert "X-Ignored" not in msg
