"""Unit tests for Issue #2232: run_all_crawlers.py pure-Python GCE/IAP & SA credentials integration."""

from __future__ import annotations

import base64
import json
import os
import stat
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from package.utils.gcp_iap_tunnel import ensure_gcp_credentials_env
from scripts.ops import run_all_crawlers as runner


class TestEnsureGcpCredentialsEnv:
    @pytest.fixture(autouse=True)
    def _isolate_gcp_env(self):
        orig_gac = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        orig_sa = os.environ.get("GCP_SA_KEY_JSON")
        try:
            yield
        finally:
            if orig_gac is None:
                os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
            else:
                os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = orig_gac
            if orig_sa is None:
                os.environ.pop("GCP_SA_KEY_JSON", None)
            else:
                os.environ["GCP_SA_KEY_JSON"] = orig_sa

    def test_preserves_existing_valid_credentials_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        existing = tmp_path / "existing_sa.json"
        existing.write_text('{"type": "service_account"}', encoding="utf-8")
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(existing))
        monkeypatch.setenv("GCP_SA_KEY_JSON", '{"type": "service_account", "project_id": "ignored"}')

        resolved = ensure_gcp_credentials_env()
        assert resolved == str(existing)
        assert os.environ["GOOGLE_APPLICATION_CREDENTIALS"] == str(existing)

    def test_exports_raw_json_from_env_and_sets_env_var(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
        payload = {"type": "service_account", "project_id": "sumifu", "client_email": "bot@sumifu.iam.gserviceaccount.com"}
        monkeypatch.setenv("GCP_SA_KEY_JSON", json.dumps(payload))
        target = tmp_path / "exported_sa.json"

        resolved = ensure_gcp_credentials_env(target_path=str(target))
        assert resolved == str(target)
        assert os.environ["GOOGLE_APPLICATION_CREDENTIALS"] == str(target)
        assert json.loads(target.read_text(encoding="utf-8")) == payload
        if os.name != "nt":
            mode = stat.S_IMODE(target.stat().st_mode)
            assert mode == 0o600

    def test_exports_base64_json_from_env(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
        payload = {"type": "service_account", "project_id": "sumifu"}
        b64 = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
        monkeypatch.setenv("GCP_SA_KEY_JSON", b64)
        target = tmp_path / "exported_b64_sa.json"

        resolved = ensure_gcp_credentials_env(target_path=str(target))
        assert resolved == str(target)
        assert json.loads(target.read_text(encoding="utf-8")) == payload

    def test_returns_none_when_no_credentials_configured(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
        monkeypatch.delenv("GCP_SA_KEY_JSON", raising=False)

        assert ensure_gcp_credentials_env() is None
        assert "GOOGLE_APPLICATION_CREDENTIALS" not in os.environ


class TestRunAllCrawlersInfraCliAndRecovery:
    def test_parse_args_infra_flags_defaults_and_overrides(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("sys.argv", ["run_all_crawlers.py"])
        args_default = runner.parse_args()
        assert args_default.ensure_local_prod_infra is False
        assert args_default.infra_backend == "python"
        assert args_default.no_stop_proxysql_on_exit is False

        monkeypatch.setattr(
            "sys.argv",
            [
                "run_all_crawlers.py",
                "--ensure-local-prod-infra",
                "--infra-backend=python",
                "--no-stop-proxysql-on-exit",
            ],
        )
        args_custom = runner.parse_args()
        assert args_custom.ensure_local_prod_infra is True
        assert args_custom.infra_backend == "python"
        assert args_custom.no_stop_proxysql_on_exit is True

    def test_db_liveness_monitor_prefers_infra_context_ensure_tunnel_alive(self):
        attempts = {"count": 0}

        def fake_connector(addr, timeout=3.0):
            attempts["count"] += 1
            if attempts["count"] <= 1:
                raise ConnectionRefusedError("refused")
            cm = MagicMock()
            cm.__enter__.return_value = None
            cm.__exit__.return_value = None
            return cm

        infra_ctx = MagicMock()
        infra_ctx.ensure_tunnel_alive.return_value = True

        monitor = runner.DbLivenessMonitor(
            host="127.0.0.1",
            port=6033,
            interval_sec=15.0,
            max_failures=1,
            connector=fake_connector,
            clock=lambda: 0.0,
            infra_context=infra_ctx,
        )

        with patch("package.api.kenbiya._ensure_proxysql_tunnel_ready") as mock_kenbiya:
            assert monitor.is_lost() is False
            assert monitor.consecutive_failures == 0
            infra_ctx.ensure_tunnel_alive.assert_called_once()
            mock_kenbiya.assert_not_called()

    def test_main_enters_and_exits_local_prod_infra_context(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            "sys.argv",
            [
                "run_all_crawlers.py",
                "--ensure-local-prod-infra",
                "--infra-backend=python",
                "--no-stop-proxysql-on-exit",
            ],
        )
        fake_ctx = MagicMock()
        fake_ctx.__enter__.return_value = fake_ctx
        fake_ctx.__exit__.return_value = None

        with (
            patch.object(runner, "get_resource_aware_concurrency", return_value=(4, 2, "ok")),
            patch.object(runner, "clean_zombies"),
            patch.object(runner, "bound_db_connect_timeout"),
            patch.object(runner, "ensure_gcp_credentials_env"),
            patch.object(runner, "get_task_config", return_value=(None, 1)),
            patch.object(runner, "CRAWL_JOBS", []),
            patch.object(runner, "create_local_prod_infra_context", return_value=fake_ctx) as factory_mock,
        ):
            runner.main()

        factory_mock.assert_called_once_with(
            infra_backend="python",
            stop_if_idle_on_exit=False,
        )
        fake_ctx.__enter__.assert_called_once()
        fake_ctx.__exit__.assert_called_once()
