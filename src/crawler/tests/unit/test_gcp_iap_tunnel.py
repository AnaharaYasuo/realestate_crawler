"""Unit tests for pure-Python GCE REST API + IAP WebSocket v4 tunnel backend (#2220)."""

from __future__ import annotations

import struct
from unittest.mock import MagicMock, patch

import pytest

from package.utils.gcp_iap_tunnel import (
    TAG_ACK,
    TAG_CONNECT_SUCCESS_SID,
    TAG_DATA,
    GceRestClient,
    ZoneResourcePoolExhaustedError,
    decode_iap_frame,
    encode_ack_frame,
    encode_data_frame,
)
from scripts.ops import run_ttl_expired_recrawl as ttl_recrawl


class TestIapFrameCodec:
    def test_encode_and_decode_data_frame(self):
        payload = b"mysql-handshake-payload-8.0.11"
        frame = encode_data_frame(payload)
        tag, decoded = decode_iap_frame(frame)
        assert tag == TAG_DATA
        assert decoded == payload

    def test_encode_and_decode_ack_frame(self):
        frame = encode_ack_frame(123456789)
        tag, acked = decode_iap_frame(frame)
        assert tag == TAG_ACK
        assert acked == 123456789

    def test_decode_connect_success_sid_frame(self):
        sid = b"test-session-id-xyz"
        raw = struct.pack("!HI", TAG_CONNECT_SUCCESS_SID, len(sid)) + sid
        tag, decoded = decode_iap_frame(raw)
        assert tag == TAG_CONNECT_SUCCESS_SID
        assert decoded == sid

    def test_decode_rejects_short_frame(self):
        with pytest.raises(ValueError, match="too short"):
            decode_iap_frame(b"\x00")


class TestGceRestClient:
    def _make_creds(self) -> MagicMock:
        creds = MagicMock()
        creds.valid = True
        creds.token = "fake-bearer-token"
        return creds

    def test_get_instance_status_returns_uppercase(self):
        session = MagicMock()
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"status": "running"}
        session.get.return_value = resp

        client = GceRestClient(credentials=self._make_creds(), session=session)
        assert client.get_instance_status("sumifu", "asia-northeast1-a", "proxysql-instance-prod") == "RUNNING"

    def test_start_instance_raises_zone_exhausted_from_operation_error(self):
        session = MagicMock()
        start_resp = MagicMock(status_code=200)
        start_resp.json.return_value = {"name": "op-123"}
        session.post.return_value = start_resp

        op_resp = MagicMock(status_code=200)
        op_resp.json.return_value = {
            "status": "DONE",
            "error": {"errors": [{"code": "ZONE_RESOURCE_POOL_EXHAUSTED"}]},
        }
        session.get.return_value = op_resp

        client = GceRestClient(credentials=self._make_creds(), session=session)
        with pytest.raises(ZoneResourcePoolExhaustedError):
            client.start_instance("sumifu", "asia-northeast1-a", "proxysql-instance-prod")

    def test_get_instance_status_and_machine_type_returns_basename(self):
        session = MagicMock()
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "status": "terminated",
            "machineType": "https://www.googleapis.com/compute/v1/projects/sumifu/zones/asia-northeast1-a/machineTypes/e2-micro",
        }
        session.get.return_value = resp

        client = GceRestClient(credentials=self._make_creds(), session=session)
        assert client.get_instance_status_and_machine_type(
            "sumifu", "asia-northeast1-a", "proxysql-instance-prod"
        ) == ("TERMINATED", "e2-micro")

    def test_set_machine_type_sends_zone_qualified_machine_type(self):
        session = MagicMock()
        post_resp = MagicMock(status_code=200)
        post_resp.json.return_value = {"name": "op-456"}
        session.post.return_value = post_resp

        op_resp = MagicMock(status_code=200)
        op_resp.json.return_value = {"status": "DONE"}
        session.get.return_value = op_resp

        client = GceRestClient(credentials=self._make_creds(), session=session)
        client.set_machine_type("sumifu", "asia-northeast1-a", "proxysql-instance-prod", "e2-small")
        _, kwargs = session.post.call_args
        assert kwargs["json"] == {"machineType": "zones/asia-northeast1-a/machineTypes/e2-small"}


class TestLocalProdInfraPurePython:
    def test_default_uses_pure_python_backend_without_cli_subprocess(self):
        fake_rest = MagicMock()
        fake_rest.get_instance_status.side_effect = ["TERMINATED", "RUNNING"]

        fake_tunnel = MagicMock()
        fake_tunnel.is_alive.return_value = True

        with (
            patch.object(ttl_recrawl, "_run_headless_cmd") as cmd_mock,
            patch.object(ttl_recrawl, "GceRestClient", return_value=fake_rest),
            patch.object(ttl_recrawl, "PurePythonIapTunnelServer", return_value=fake_tunnel),
            patch.object(ttl_recrawl, "_is_tcp_port_open", return_value=False),
            patch.object(ttl_recrawl, "verify_db_select_one", return_value=True),
            patch.object(ttl_recrawl, "_run_safe_proxysql_stop_check") as stop_mock,
            patch("time.sleep"),
        ):
            with ttl_recrawl.LocalProdInfraContext(
                project_id="sumifu",
                zone="asia-northeast1-a",
                instance_name="proxysql-instance-prod",
                local_host="127.0.0.1",
                local_port=6033,
                stop_if_idle_on_exit=True,
                enable_tunnel_watchdog=False,
            ) as ctx:
                assert ctx.infra_backend == "python"
                assert ctx.started_proxysql is True
                assert ctx.started_tunnel is True

        cmd_mock.assert_not_called()
        fake_rest.start_instance.assert_called_once_with("sumifu", "asia-northeast1-a", "proxysql-instance-prod", timeout_sec=120.0)
        fake_tunnel.start.assert_called_once()
        fake_tunnel.stop.assert_called_once()
        stop_mock.assert_called_once()

    def test_python_backend_retries_with_e2_small_on_zone_exhausted(self):
        fake_rest = MagicMock()
        fake_rest.get_instance_status.side_effect = ["TERMINATED", "RUNNING"]
        fake_rest.start_instance.side_effect = [ZoneResourcePoolExhaustedError("exhausted"), None]

        fake_tunnel = MagicMock()
        fake_tunnel.is_alive.return_value = True

        with (
            patch.object(ttl_recrawl, "GceRestClient", return_value=fake_rest),
            patch.object(ttl_recrawl, "PurePythonIapTunnelServer", return_value=fake_tunnel),
            patch.object(ttl_recrawl, "_is_tcp_port_open", return_value=False),
            patch.object(ttl_recrawl, "verify_db_select_one", return_value=True),
            patch("time.sleep"),
        ):
            with ttl_recrawl.LocalProdInfraContext(
                project_id="sumifu",
                zone="asia-northeast1-a",
                instance_name="proxysql-instance-prod",
                local_host="127.0.0.1",
                local_port=6033,
                stop_if_idle_on_exit=False,
                enable_tunnel_watchdog=False,
                infra_backend="python",
            ):
                pass

        fake_rest.set_machine_type.assert_called_once_with(
            "sumifu",
            "asia-northeast1-a",
            "proxysql-instance-prod",
            machine_type="e2-small",
            timeout_sec=60.0,
        )
        assert fake_rest.start_instance.call_count == 2

    def test_watchdog_respawns_stopped_python_tunnel(self):
        first_tunnel = MagicMock()
        first_tunnel.is_alive.return_value = False
        second_tunnel = MagicMock()
        second_tunnel.is_alive.return_value = True

        ctx = ttl_recrawl.LocalProdInfraContext(
            local_host="127.0.0.1",
            local_port=6033,
            stop_if_idle_on_exit=False,
            enable_tunnel_watchdog=False,
            infra_backend="python",
        )
        ctx.started_tunnel = True
        ctx._py_tunnel = first_tunnel

        with (
            patch.object(ttl_recrawl, "_is_tcp_port_open", return_value=False),
            patch.object(ttl_recrawl, "PurePythonIapTunnelServer", return_value=second_tunnel),
        ):
            respawned = ctx.ensure_tunnel_alive()

        assert respawned is True
        first_tunnel.stop.assert_called_once()
        second_tunnel.start.assert_called_once()
        assert ctx._py_tunnel is second_tunnel
