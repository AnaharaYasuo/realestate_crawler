"""Regression tests for auto-heal batch (#1465, #2039, #2057)."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from package.parser.baseParser import SkipPropertyException
from package.parser.ietanParser import IetanMansionParser
from scripts.ops.sync_auto_heal_issues import (
    _is_telemetry_older_than_closed_at,
    _parse_detected_at_epoch,
    group_instruction_targets,
    sync_instruction_to_issues,
)


class _FakeGh:
    def __init__(self, all_issues: list[dict]):
        self._all_issues = all_issues
        self.reopened: list[int] = []
        self.created: list[str] = []

    def ensure_labels(self) -> None:
        pass

    def list_open_auto_heal_issues(self) -> list[dict]:
        return [i for i in self._all_issues if i.get("state") == "OPEN"]

    def list_all_auto_heal_issues(self, limit: int = 300) -> list[dict]:
        return list(self._all_issues)

    def list_open_prs(self) -> list[dict]:
        return []

    def create_issue(self, title: str, body: str, labels: list[str]) -> int:
        self.created.append(title)
        return 9999

    def comment_issue(self, issue_number: int, body: str) -> None:
        pass

    def update_issue_body(self, issue_number: int, body: str) -> None:
        pass

    def add_labels(self, issue_number: int, labels: list[str]) -> None:
        pass

    def close_issue(self, issue_number: int, comment: str) -> None:
        pass

    def reopen_issue(self, issue_number: int, comment: str) -> None:
        self.reopened.append(issue_number)


class TestIetanMansionRejectNonPropertyUrl1465:
    def test_rejects_kodate_and_land_urls_permanently_before_fetch(self):
        parser = IetanMansionParser()
        for url in (
            "https://www.ietan.jp/kodate/detail/AAA16936",
            "https://www.ietan.jp/land/detail/FD9C8007",
        ):
            with pytest.raises(SkipPropertyException) as exc_info:
                parser._reject_non_property_url(url)
            assert exc_info.value.permanent is True

    def test_parse_property_detail_page_skips_kodate_before_http_and_switch(self):
        parser = IetanMansionParser()
        parser._getContent = AsyncMock(side_effect=AssertionError("should not fetch HTTP"))
        with pytest.raises(SkipPropertyException) as exc_info:
            asyncio.run(
                parser.parsePropertyDetailPage(None, "https://www.ietan.jp/kodate/detail/AAA16936")
            )
        assert exc_info.value.permanent is True


class TestStaleTelemetryReopenGuard2039_2057:
    def test_parse_detected_at_epoch_formats(self):
        assert _parse_detected_at_epoch("1796939233.935179") == pytest.approx(1796939233.935179)
        assert _parse_detected_at_epoch("2026-12-13 20:11:43") is not None
        assert _parse_detected_at_epoch("2026-12-13T00:14:13Z") is not None
        assert _parse_detected_at_epoch("") is None

    def test_stale_slack_telemetry_does_not_reopen_closed_issue(self):
        # Closed on 2026-12-13T00:14:13Z, telemetry from 2026-12-10T21:47:13Z (1796939233.935179)
        closed_issue = {
            "number": 2039,
            "title": "[Auto-Heal] dev_agent/general_issue",
            "body": "<!-- auto-heal-key:dev_agent:general_issue -->",
            "state": "CLOSED",
            "labels": ["auto-heal"],
            "comments": [],
            "closedAt": "2026-12-13T00:14:13Z",
        }
        instruction = {
            "generated_at": "2026-12-13 21:26:18",
            "targets": [
                {
                    "company": "dev_agent",
                    "property_type": "general_issue",
                    "reason": "[smtrc/mansion] 築年数異常 (2030年: 未来年)",
                    "url": "https://smtrc.jp/detail/CompareDetails?propertyCode=Bhd260279&pageId=D010",
                    "detected_at": "1796939233.935179",
                    "frequency": 1,
                }
            ],
        }
        groups = group_instruction_targets(instruction)
        assert _is_telemetry_older_than_closed_at(groups["dev_agent:general_issue"], closed_issue) is True

        gh = _FakeGh([closed_issue])
        summary = sync_instruction_to_issues(instruction, gh, dry_run=False)
        assert gh.reopened == []
        assert summary["updated"] == []

    def test_newer_telemetry_reopens_closed_issue(self):
        closed_issue = {
            "number": 2057,
            "title": "[Auto-Heal] ml_diagnostics/price_prediction",
            "body": "<!-- auto-heal-key:ml_diagnostics:price_prediction -->",
            "state": "CLOSED",
            "labels": ["auto-heal"],
            "comments": [],
            "closedAt": "2026-12-13T00:14:13Z",
        }
        instruction = {
            "generated_at": "2026-12-14 01:00:00",
            "targets": [
                {
                    "company": "ml_diagnostics",
                    "property_type": "price_prediction",
                    "reason": "日次価格推定精度診断 (MdAPE目標未達)",
                    "url": "https://www.kenbiya.com/pp2/s/saitama/etc/re_48883315ur/",
                    "detected_at": "2026-12-14 00:30:00",
                    "frequency": 4,
                }
            ],
        }
        gh = _FakeGh([closed_issue])
        summary = sync_instruction_to_issues(instruction, gh, dry_run=False)
        assert gh.reopened == [2057]
        assert summary["updated"] == [2057]
