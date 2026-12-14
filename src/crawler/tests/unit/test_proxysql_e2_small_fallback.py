"""Unit tests for ProxySQL VM ZONE_RESOURCE_POOL_EXHAUSTED -> e2-small fallback."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from package.api import kenbiya
from package.utils import gcp_resources
from scripts.ops import run_ttl_expired_recrawl as recrawl_mod


class TestGcpResourcesE2SmallFallback:
    """Tests for gcp_resources._execute_instance_action / _set_instance_machine_type."""

    def test_compute_v1_exhausted_switches_to_e2_small_and_retries_once_success(self):
        client = MagicMock()
        client.start.side_effect = [
            RuntimeError("400 ZONE_RESOURCE_POOL_EXHAUSTED: e2-micro exhausted"),
            MagicMock(name="op-retry-ok"),
        ]
        client.set_machine_type.return_value = MagicMock(name="op-set-mt")

        compute_mod = MagicMock()
        compute_mod.InstancesClient.return_value = client
        compute_mod.InstancesSetMachineTypeRequest = lambda machine_type: {
            "machine_type": machine_type
        }

        ok = gcp_resources._execute_instance_action(
            "start",
            "sumifu",
            "asia-northeast1-a",
            "proxysql-instance-prod",
            compute_mod,
            lambda: None,
        )

        assert ok is True
        assert client.start.call_count == 2
        client.set_machine_type.assert_called_once_with(
            project="sumifu",
            zone="asia-northeast1-a",
            instance="proxysql-instance-prod",
            instances_set_machine_type_request_resource={
                "machine_type": "zones/asia-northeast1-a/machineTypes/e2-small"
            },
        )

    def test_compute_v1_exhausted_on_e2_small_does_not_retry_further(self):
        client = MagicMock()
        client.start.side_effect = [
            RuntimeError("ZONE_RESOURCE_POOL_EXHAUSTED"),
            RuntimeError("ZONE_RESOURCE_POOL_EXHAUSTED on e2-small"),
        ]
        client.set_machine_type.return_value = MagicMock(name="op-set-mt")

        compute_mod = MagicMock()
        compute_mod.InstancesClient.return_value = client
        compute_mod.InstancesSetMachineTypeRequest = lambda machine_type: {
            "machine_type": machine_type
        }

        ok = gcp_resources._execute_instance_action(
            "start",
            "sumifu",
            "asia-northeast1-a",
            "proxysql-instance-prod",
            compute_mod,
            lambda: None,
        )

        assert ok is False
        assert client.start.call_count == 2
        assert client.set_machine_type.call_count == 1

    def test_compute_v1_other_error_does_not_switch_machine_type(self):
        client = MagicMock()
        client.start.side_effect = RuntimeError("PERMISSION_DENIED")

        compute_mod = MagicMock()
        compute_mod.InstancesClient.return_value = client

        ok = gcp_resources._execute_instance_action(
            "start",
            "sumifu",
            "asia-northeast1-a",
            "proxysql-instance-prod",
            compute_mod,
            lambda: None,
        )

        assert ok is False
        assert client.start.call_count == 1
        client.set_machine_type.assert_not_called()

    def test_rest_exhausted_switches_to_e2_small_and_retries_once_success(self):
        resp_exhausted = MagicMock(status_code=503, text="ZONE_RESOURCE_POOL_EXHAUSTED")
        resp_set_mt = MagicMock(status_code=200, text="{}")
        resp_retry_ok = MagicMock(status_code=200, text="{}")

        with patch(
            "package.utils.gcp_resources.requests.post",
            side_effect=[resp_exhausted, resp_set_mt, resp_retry_ok],
        ) as mock_post:
            ok = gcp_resources._execute_instance_action(
                "start",
                "sumifu",
                "asia-northeast1-a",
                "proxysql-instance-prod",
                None,
                lambda: "dummy-token",
            )

        assert ok is True
        assert mock_post.call_count == 3
        set_mt_call = mock_post.call_args_list[1]
        assert set_mt_call.args[0].endswith(
            "/zones/asia-northeast1-a/instances/proxysql-instance-prod/setMachineType"
        )
        assert set_mt_call.kwargs["json"] == {
            "machineType": "zones/asia-northeast1-a/machineTypes/e2-small"
        }

    def test_rest_exhausted_on_e2_small_stops_after_one_retry(self):
        resp_exhausted = MagicMock(status_code=503, text="ZONE_RESOURCE_POOL_EXHAUSTED")
        resp_set_mt = MagicMock(status_code=200, text="{}")

        with patch(
            "package.utils.gcp_resources.requests.post",
            side_effect=[resp_exhausted, resp_set_mt, resp_exhausted],
        ) as mock_post:
            ok = gcp_resources._execute_instance_action(
                "start",
                "sumifu",
                "asia-northeast1-a",
                "proxysql-instance-prod",
                None,
                lambda: "dummy-token",
            )

        assert ok is False
        assert mock_post.call_count == 3


class TestKenbiyaStartProxysqlFallback:
    """Tests for kenbiya._start_proxysql_vm_if_needed."""

    def test_exhausted_switches_to_e2_small_and_retries_once(self):
        results = [
            SimpleNamespace(returncode=0, stdout="TERMINATED\n", stderr=""),
            SimpleNamespace(returncode=1, stdout="", stderr="ERROR: ZONE_RESOURCE_POOL_EXHAUSTED"),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
        ]
        with (
            patch("package.api.kenbiya.subprocess.run", side_effect=results) as mock_run,
            patch("package.api.kenbiya.time.sleep") as mock_sleep,
        ):
            kenbiya._start_proxysql_vm_if_needed(
                "gcloud", "proxysql-instance-prod", "asia-northeast1-a"
            )

        assert mock_run.call_count == 4
        assert mock_run.call_args_list[2].args[0] == [
            "gcloud",
            "compute",
            "instances",
            "set-machine-type",
            "proxysql-instance-prod",
            "--zone=asia-northeast1-a",
            "--machine-type=e2-small",
        ]
        mock_sleep.assert_called_once_with(15)

    def test_exhausted_on_e2_small_does_not_retry_again(self):
        results = [
            SimpleNamespace(returncode=0, stdout="TERMINATED\n", stderr=""),
            SimpleNamespace(returncode=1, stdout="", stderr="ZONE_RESOURCE_POOL_EXHAUSTED"),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=1, stdout="", stderr="ZONE_RESOURCE_POOL_EXHAUSTED"),
        ]
        with (
            patch("package.api.kenbiya.subprocess.run", side_effect=results) as mock_run,
            patch("package.api.kenbiya.time.sleep") as mock_sleep,
        ):
            kenbiya._start_proxysql_vm_if_needed(
                "gcloud", "proxysql-instance-prod", "asia-northeast1-a"
            )

        assert mock_run.call_count == 4
        mock_sleep.assert_not_called()


class TestLocalProdInfraEnsureProxysqlFallback:
    """Tests for LocalProdInfraContext._ensure_proxysql_running."""

    def test_exhausted_switches_to_e2_small_and_retries_once_success(self):
        ctx = recrawl_mod.LocalProdInfraContext(
            instance_name="proxysql-instance-prod",
            zone="asia-northeast1-a",
            project_id="sumifu",
            gcloud_bin="gcloud",
        )
        cmd_results = [
            SimpleNamespace(returncode=1, stdout="", stderr="ZONE_RESOURCE_POOL_EXHAUSTED"),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
        ]
        with (
            patch.object(ctx, "_get_proxysql_status", side_effect=["TERMINATED", "RUNNING"]),
            patch.object(recrawl_mod, "_run_headless_cmd", side_effect=cmd_results) as mock_cmd,
            patch.object(recrawl_mod.time, "sleep"),
        ):
            ctx._ensure_proxysql_running()

        assert ctx.started_proxysql is True
        assert mock_cmd.call_count == 3
        assert mock_cmd.call_args_list[1].args[0] == [
            "gcloud",
            "compute",
            "instances",
            "set-machine-type",
            "proxysql-instance-prod",
            "--zone=asia-northeast1-a",
            "--project=sumifu",
            "--machine-type=e2-small",
            "--quiet",
        ]

    def test_exhausted_on_e2_small_raises_without_further_retry(self):
        ctx = recrawl_mod.LocalProdInfraContext(
            instance_name="proxysql-instance-prod",
            zone="asia-northeast1-a",
            project_id="sumifu",
            gcloud_bin="gcloud",
        )
        cmd_results = [
            SimpleNamespace(returncode=1, stdout="", stderr="ZONE_RESOURCE_POOL_EXHAUSTED"),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
            SimpleNamespace(returncode=1, stdout="", stderr="ZONE_RESOURCE_POOL_EXHAUSTED"),
        ]
        with (
            patch.object(ctx, "_get_proxysql_status", return_value="TERMINATED"),
            patch.object(recrawl_mod, "_run_headless_cmd", side_effect=cmd_results) as mock_cmd,
        ):
            with pytest.raises(RuntimeError, match="ZONE_RESOURCE_POOL_EXHAUSTED"):
                ctx._ensure_proxysql_running()

        assert ctx.started_proxysql is False
        assert mock_cmd.call_count == 3
