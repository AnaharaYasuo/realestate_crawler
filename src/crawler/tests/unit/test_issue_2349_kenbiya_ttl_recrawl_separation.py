"""Unit tests for Issue #2349: Kenbiya local-only TTL recrawl separation."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from scripts.ops import run_kenbiya_ttl_recrawl as kenbiya_ttl_mod
from scripts.ops import run_ttl_expired_recrawl as recrawl_mod


class TestDefaultLocalOnlyExclusion:
    def test_excludes_kenbiya_and_waf_blocked_by_default_when_company_unspecified(self) -> None:
        effective = recrawl_mod._resolve_effective_exclude_company(
            company=None,
            exclude_company=None,
            include_kenbiya=False,
        )
        assert set(effective.split(",")) == {"kenbiya", "homes", "reguide", "keikyu", "smtrc"}

    def test_merges_default_exclusions_with_explicit_exclude_company(self) -> None:
        effective = recrawl_mod._resolve_effective_exclude_company(
            company=None,
            exclude_company="ietan, sumifu",
            include_kenbiya=False,
        )
        assert set(effective.split(",")) == {"ietan", "sumifu", "kenbiya", "homes", "reguide", "keikyu", "smtrc"}

    def test_keeps_targets_when_company_explicitly_specified(self) -> None:
        assert (
            recrawl_mod._resolve_effective_exclude_company(
                company="kenbiya",
                exclude_company=None,
                include_kenbiya=False,
            )
            is None
        )
        assert (
            recrawl_mod._resolve_effective_exclude_company(
                company="homes",
                exclude_company=None,
                include_kenbiya=False,
            )
            is None
        )
        assert (
            recrawl_mod._resolve_effective_exclude_company(
                company="smtrc",
                exclude_company=None,
                include_kenbiya=False,
            )
            is None
        )
        assert (
            recrawl_mod._resolve_effective_exclude_company(
                company="kenbiya,mitsui",
                exclude_company="sumifu",
                include_kenbiya=False,
            )
            == "sumifu"
        )

    def test_keeps_kenbiya_when_include_kenbiya_flag_is_true(self) -> None:
        effective = recrawl_mod._resolve_effective_exclude_company(
            company=None,
            exclude_company=None,
            include_kenbiya=True,
        )
        assert set(effective.split(",")) == {"homes", "reguide", "keikyu", "smtrc"}

    def test_keeps_waf_blocked_when_include_waf_blocked_flag_is_true(self) -> None:
        assert (
            recrawl_mod._resolve_effective_exclude_company(
                company=None,
                exclude_company=None,
                include_kenbiya=False,
                include_waf_blocked=True,
            )
            == "kenbiya"
        )
        assert (
            recrawl_mod._resolve_effective_exclude_company(
                company=None,
                exclude_company=None,
                include_kenbiya=True,
                include_waf_blocked=True,
            )
            is None
        )

    def test_arg_parser_supports_include_flags(self) -> None:
        parser = recrawl_mod.build_arg_parser()
        default_args = parser.parse_args([])
        assert default_args.include_kenbiya is False
        assert default_args.include_waf_blocked is False

        explicit_args = parser.parse_args(["--include-kenbiya", "--include-waf-blocked"])
        assert explicit_args.include_kenbiya is True
        assert explicit_args.include_waf_blocked is True


class TestRunKenbiyaTtlRecrawl:
    def test_build_recrawl_namespace_defaults_to_kenbiya_single_concurrency(self) -> None:
        args = kenbiya_ttl_mod.build_arg_parser().parse_args([])
        ns = kenbiya_ttl_mod.build_recrawl_namespace(args)

        assert ns.company == "kenbiya"
        assert ns.exclude_company is None
        assert ns.include_kenbiya is True
        assert ns.ttl_days == 14
        assert ns.company_ratio_quota is None
        assert ns.daily_quota is None
        assert ns.concurrency == 1
        assert ns.domain_concurrency == 1
        assert ns.weak_domain_concurrency == 1
        assert ns.playwright_concurrency == 1
        assert ns.db_concurrency == 4
        assert ns.db_batch_size == 50

    def test_main_manages_router_pppoe_lifecycle_on_live_run(self, capsys) -> None:
        summary = {"ttl_days": 14, "target_count": 3, "by_company": {"kenbiya": 3}, "dry_run": False, "stats": {}}
        with (
            patch.object(kenbiya_ttl_mod, "_ensure_router_pppoe_reconnected") as mock_reconnect,
            patch.object(kenbiya_ttl_mod, "_ensure_router_pppoe_disconnected") as mock_disconnect,
            patch.object(recrawl_mod, "_run_job_body", return_value=summary) as mock_run_body,
        ):
            rc = kenbiya_ttl_mod.main(["--ttl-days", "14", "--limit", "3"])

        assert rc == 0
        mock_reconnect.assert_called_once()
        mock_disconnect.assert_called_once()
        called_ns = mock_run_body.call_args[0][0]
        assert called_ns.company == "kenbiya"
        assert called_ns.limit == 3
        printed = json.loads(capsys.readouterr().out.strip())
        assert printed["by_company"] == {"kenbiya": 3}

    def test_main_skips_router_pppoe_on_dry_run_or_no_router_flag(self) -> None:
        summary = {"ttl_days": 14, "target_count": 0, "by_company": {}, "dry_run": True, "stats": {}}
        for argv in (["--dry-run"], ["--no-router-pppoe"]):
            with (
                patch.object(kenbiya_ttl_mod, "_ensure_router_pppoe_reconnected") as mock_reconnect,
                patch.object(kenbiya_ttl_mod, "_ensure_router_pppoe_disconnected") as mock_disconnect,
                patch.object(recrawl_mod, "_run_job_body", return_value=summary),
            ):
                rc = kenbiya_ttl_mod.main(argv)

            assert rc == 0
            mock_reconnect.assert_not_called()
            mock_disconnect.assert_not_called()

    def test_main_disconnects_router_pppoe_even_when_job_raises(self) -> None:
        with (
            patch.object(kenbiya_ttl_mod, "_ensure_router_pppoe_reconnected") as mock_reconnect,
            patch.object(kenbiya_ttl_mod, "_ensure_router_pppoe_disconnected") as mock_disconnect,
            patch.object(recrawl_mod, "_run_job_body", side_effect=RuntimeError("boom")),
        ):
            with pytest.raises(RuntimeError, match="boom"):
                kenbiya_ttl_mod.main([])

        mock_reconnect.assert_called_once()
        mock_disconnect.assert_called_once()

    def test_main_uses_local_prod_infra_context_when_enabled(self) -> None:
        summary = {"ttl_days": 14, "target_count": 0, "by_company": {}, "dry_run": True, "stats": {}}
        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = mock_ctx
        mock_ctx.__exit__.return_value = False
        with (
            patch.object(recrawl_mod, "LocalProdInfraContext", return_value=mock_ctx) as mock_ctx_cls,
            patch.object(recrawl_mod, "_run_job_body", return_value=summary),
        ):
            rc = kenbiya_ttl_mod.main(["--ensure-local-prod-infra", "--stop-proxysql-on-exit", "--dry-run"])

        assert rc == 0
        mock_ctx_cls.assert_called_once_with(
            stop_if_idle_on_exit=True,
            force_stop_proxysql_on_exit=True,
            infra_backend="python",
        )


def test_windows_scheduled_task_scripts_exist_and_separate_kenbiya() -> None:
    ops_dir = Path(__file__).resolve().parents[2] / "scripts" / "ops"
    kenbiya_ps1 = ops_dir / "setup_daily_kenbiya_ttl_recrawl_task.ps1"
    all_ps1 = ops_dir / "setup_daily_ttl_recrawl_task.ps1"

    assert kenbiya_ps1.is_file()
    kenbiya_text = kenbiya_ps1.read_text(encoding="utf-8")
    assert "RealEstateCrawler_DailyKenbiyaTtlRecrawl" in kenbiya_text
    assert "run_kenbiya_ttl_recrawl.py" in kenbiya_text
    assert "--ttl-days 14" in kenbiya_text
    assert "--company-ratio-quota" not in kenbiya_text
    assert "--daily-quota" not in kenbiya_text

    all_text = all_ps1.read_text(encoding="utf-8")
    assert "--exclude-company kenbiya" in all_text
    assert "--ttl-days 14" in all_text
    assert "--company-ratio-quota" not in all_text
    assert "--daily-quota" not in all_text

