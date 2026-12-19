"""Unit tests for ProxySQL VM ZONE_RESOURCE_POOL_EXHAUSTED -> e2-small fallback."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from package.api import kenbiya
from package.utils import gcp_resources
from package.utils.gcp_iap_tunnel import ZoneResourcePoolExhaustedError
from scripts.ops import run_ttl_expired_recrawl


class TestGcpResourcesZoneExhaustedFallback:
    """Tests for gcp_resources._execute_instance_action & _set_instance_machine_type."""

    def test_compute_v1_zone_exhausted_switches_to_e2_small_and_retries_once(self) -> None:
        mock_client = MagicMock()
        mock_op_ok = MagicMock(name="start-op-ok")
        mock_set_op = MagicMock(name="set-mt-op")
        mock_client.start.side_effect = [
            RuntimeError("503 ZONE_RESOURCE_POOL_EXHAUSTED: The zone does not have enough resources"),
            mock_op_ok,
        ]
        mock_client.set_machine_type.return_value = mock_set_op

        mock_compute = MagicMock()
        mock_compute.InstancesClient.return_value = mock_client
        mock_compute.InstancesSetMachineTypeRequest = None

        ok = gcp_resources._execute_instance_action(
            action="start",
            project="sumifu",
            zone="asia-northeast1-a",
            instance_name="proxysql-instance-prod",
            compute_module=mock_compute,
            token_fn=lambda: "tok",
        )

        assert ok is True
        assert mock_client.start.call_count == 2
        assert mock_client.set_machine_type.call_count == 1
        call_kwargs = mock_client.set_machine_type.call_args.kwargs
        assert call_kwargs["instances_set_machine_type_request_resource"] == {
            "machine_type": "zones/asia-northeast1-a/machineTypes/e2-small"
        }

    def test_compute_v1_zone_exhausted_twice_does_not_retry_further(self) -> None:
        mock_client = MagicMock()
        mock_client.start.side_effect = RuntimeError("ZONE_RESOURCE_POOL_EXHAUSTED")
        mock_client.set_machine_type.return_value = MagicMock()

        mock_compute = MagicMock()
        mock_compute.InstancesClient.return_value = mock_client
        mock_compute.InstancesSetMachineTypeRequest = None

        fallback_count = len([mt for mt in gcp_resources.PROXYSQL_VM_FALLBACK_MACHINE_TYPES if mt != "e2-micro"])
        with patch.object(gcp_resources.requests, "post") as mock_rest_post:
            ok = gcp_resources._execute_instance_action(
                action="start",
                project="sumifu",
                zone="asia-northeast1-a",
                instance_name="proxysql-instance-prod",
                compute_module=mock_compute,
                token_fn=lambda: "tok",
            )

        assert ok is False
        assert mock_client.start.call_count == 1 + fallback_count
        assert mock_client.set_machine_type.call_count == fallback_count
        mock_rest_post.assert_not_called()

    def test_rest_zone_exhausted_switches_to_e2_small_and_retries_once(self) -> None:
        resp_exhausted = MagicMock(status_code=503, text="ZONE_RESOURCE_POOL_EXHAUSTED")
        resp_set_ok = MagicMock(status_code=200, text="{}")
        resp_start_ok = MagicMock(status_code=200, text="{}")

        with patch.object(
            gcp_resources.requests,
            "post",
            side_effect=[resp_exhausted, resp_set_ok, resp_start_ok],
        ) as mock_post:
            ok = gcp_resources._execute_instance_action(
                action="start",
                project="sumifu",
                zone="asia-northeast1-a",
                instance_name="proxysql-instance-prod",
                compute_module=None,
                token_fn=lambda: "tok",
            )

        assert ok is True
        assert mock_post.call_count == 3
        set_call = mock_post.call_args_list[1]
        assert set_call.args[0].endswith("/setMachineType")
        assert set_call.kwargs["json"] == {
            "machineType": "zones/asia-northeast1-a/machineTypes/e2-small"
        }

    def test_rest_zone_exhausted_twice_stops_without_extra_retry(self) -> None:
        resp_exhausted = MagicMock(status_code=503, text="ZONE_RESOURCE_POOL_EXHAUSTED")
        resp_set_ok = MagicMock(status_code=200, text="{}")

        def fake_post(url: str, **_kwargs: object) -> MagicMock:
            if url.endswith("/setMachineType"):
                return resp_set_ok
            return resp_exhausted

        fallback_count = len([mt for mt in gcp_resources.PROXYSQL_VM_FALLBACK_MACHINE_TYPES if mt != "e2-micro"])
        with patch.object(gcp_resources.requests, "post", side_effect=fake_post) as mock_post:
            ok = gcp_resources._execute_instance_action(
                action="start",
                project="sumifu",
                zone="asia-northeast1-a",
                instance_name="proxysql-instance-prod",
                compute_module=None,
                token_fn=lambda: "tok",
            )

        assert ok is False
        assert mock_post.call_count == 1 + fallback_count * 2


class TestKenbiyaStartProxysqlVmFallback:
    """Tests for kenbiya._start_proxysql_vm_if_needed (pure-Python GCE REST API)."""

    def test_zone_exhausted_switches_to_e2_small_and_retries_once(self) -> None:
        mock_client = MagicMock()
        mock_client.get_instance_status_and_machine_type.return_value = ("TERMINATED", "e2-micro")
        mock_client.start_instance.side_effect = [
            ZoneResourcePoolExhaustedError("ZONE_RESOURCE_POOL_EXHAUSTED"),
            None,
        ]

        with patch.object(kenbiya.time, "sleep") as mock_sleep:
            kenbiya._start_proxysql_vm_if_needed(
                "proxysql-instance-prod",
                "asia-northeast1-a",
                project_id="sumifu",
                client=mock_client,
            )

        mock_client.set_machine_type.assert_called_once_with(
            "sumifu",
            "asia-northeast1-a",
            "proxysql-instance-prod",
            machine_type="e2-small",
            timeout_sec=60.0,
        )
        assert mock_client.start_instance.call_count == 2
        mock_sleep.assert_called_once_with(15)

    def test_zone_exhausted_twice_aborts_without_extra_retry(self) -> None:
        mock_client = MagicMock()
        mock_client.get_instance_status_and_machine_type.return_value = ("TERMINATED", "e2-micro")
        mock_client.start_instance.side_effect = ZoneResourcePoolExhaustedError("ZONE_RESOURCE_POOL_EXHAUSTED")

        fallback_count = len([mt for mt in gcp_resources.PROXYSQL_VM_FALLBACK_MACHINE_TYPES if mt != "e2-micro"])
        with patch.object(kenbiya.time, "sleep") as mock_sleep:
            kenbiya._start_proxysql_vm_if_needed(
                "proxysql-instance-prod",
                "asia-northeast1-a",
                project_id="sumifu",
                client=mock_client,
            )

        assert mock_client.set_machine_type.call_count == fallback_count
        assert mock_client.start_instance.call_count == 1 + fallback_count
        mock_sleep.assert_not_called()


class TestLocalProdInfraEnsureProxysqlFallback:
    """Tests for LocalProdInfraContext._ensure_proxysql_running (pure-Python GCE REST API)."""

    def test_zone_exhausted_switches_to_e2_small_and_retries_once(self) -> None:
        ctx = run_ttl_expired_recrawl.LocalProdInfraContext(
            project_id="sumifu",
            zone="asia-northeast1-a",
            instance_name="proxysql-instance-prod",
        )
        mock_client = MagicMock()
        mock_client.get_instance_status.side_effect = ["TERMINATED", "RUNNING"]
        mock_client.start_instance.side_effect = [
            ZoneResourcePoolExhaustedError("ZONE_RESOURCE_POOL_EXHAUSTED"),
            None,
        ]

        with (
            patch.object(run_ttl_expired_recrawl, "GceRestClient", return_value=mock_client),
            patch.object(run_ttl_expired_recrawl.time, "sleep"),
        ):
            ctx._ensure_proxysql_running()

        assert ctx.started_proxysql is True
        mock_client.set_machine_type.assert_called_once_with(
            "sumifu",
            "asia-northeast1-a",
            "proxysql-instance-prod",
            machine_type="e2-small",
            timeout_sec=60.0,
        )
        assert mock_client.start_instance.call_count == 2

    def test_zone_exhausted_twice_raises_without_extra_retry(self) -> None:
        ctx = run_ttl_expired_recrawl.LocalProdInfraContext(
            project_id="sumifu",
            zone="asia-northeast1-a",
            instance_name="proxysql-instance-prod",
        )
        mock_client = MagicMock()
        mock_client.get_instance_status.return_value = "TERMINATED"
        mock_client.start_instance.side_effect = ZoneResourcePoolExhaustedError("ZONE_RESOURCE_POOL_EXHAUSTED")

        fallback_count = len(run_ttl_expired_recrawl._PROXYSQL_FALLBACK_MACHINE_TYPES)
        with (
            patch.object(run_ttl_expired_recrawl, "GceRestClient", return_value=mock_client),
            pytest.raises(ZoneResourcePoolExhaustedError),
        ):
            ctx._ensure_proxysql_running()

        assert ctx.started_proxysql is False
        assert mock_client.set_machine_type.call_count == fallback_count
        assert mock_client.start_instance.call_count == 1 + fallback_count
