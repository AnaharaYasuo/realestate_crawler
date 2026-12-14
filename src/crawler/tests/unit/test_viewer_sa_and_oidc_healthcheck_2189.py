# -*- coding: utf-8 -*-
"""Unit tests for Issue #2189 dedicated viewer invoker SA and OIDC-authenticated healthcheck."""

from pathlib import Path
from unittest.mock import patch

from scripts import setup_new_relic_synthetics as synth


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def test_terraform_defines_viewer_invoker_sa_and_iam_bindings():
    """cloud_run_api_service.tf must define viewer_invoker SA and IAM bindings for viewer & scheduler."""
    tf_path = _repo_root() / "terraform" / "cloud_run_api_service.tf"
    content = tf_path.read_text(encoding="utf-8")

    assert 'resource "google_service_account" "viewer_invoker"' in content
    assert 'account_id   = "viewer-api-invoker-${var.environment}"' in content
    assert 'resource "google_cloud_run_v2_service_iam_member" "estimation_api_viewer_invoker"' in content
    assert 'resource "google_cloud_run_v2_service_iam_member" "estimation_api_scheduler_invoker"' in content


def test_terraform_outputs_viewer_sa_and_api_url():
    """outputs.tf must export estimation_api_service_url and viewer_invoker_service_account_email."""
    outputs_path = _repo_root() / "terraform" / "outputs.tf"
    content = outputs_path.read_text(encoding="utf-8")

    assert 'output "estimation_api_service_url"' in content
    assert 'output "viewer_invoker_service_account_email"' in content


def test_terraform_scheduler_defines_oidc_healthcheck():
    """scheduler.tf must define OIDC-authenticated Cloud Scheduler healthcheck for realestate-api."""
    sched_path = _repo_root() / "terraform" / "scheduler.tf"
    content = sched_path.read_text(encoding="utf-8")

    assert 'resource "google_cloud_scheduler_job" "estimation_api_healthcheck"' in content
    assert 'uri         = "${google_cloud_run_v2_service.estimation_api_service.uri}/health"' in content
    assert "oidc_token {" in content


def test_disable_synthetics_monitor_disables_existing_monitor():
    """disable_synthetics_monitor disables an existing monitor via NerdGraph."""
    with patch.object(
        synth,
        "get_existing_monitors",
        return_value=[{"name": "RealEstate API Health Check", "guid": "GUID-123"}],
    ), patch.object(synth, "disable_monitor", return_value=True) as mock_disable:
        result = synth.disable_synthetics_monitor(api_key="key", account_id=12345)
        assert result == {
            "name": "RealEstate API Health Check",
            "guid": "GUID-123",
            "status": "DISABLED",
        }
        mock_disable.assert_called_once_with("key", "GUID-123")


def test_disable_synthetics_monitor_not_found():
    """disable_synthetics_monitor returns NOT_FOUND when monitor does not exist."""
    with patch.object(synth, "get_existing_monitors", return_value=[]):
        result = synth.disable_synthetics_monitor(api_key="key", account_id=12345)
        assert result == {"name": "RealEstate API Health Check", "status": "NOT_FOUND"}
