# -*- coding: utf-8 -*-
"""Unit tests for Issue #2184 Cloud Run IAM authentication on realestate-api."""

from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def test_estimation_api_removes_all_users_public_access():
    """terraform/cloud_run_api_service.tf must not grant roles/run.invoker to allUsers."""
    tf_path = _repo_root() / "terraform" / "cloud_run_api_service.tf"
    content = tf_path.read_text(encoding="utf-8")

    assert 'member   = "allUsers"' not in content
    assert '"allUsers"' not in content
    assert 'resource "google_cloud_run_v2_service_iam_member" "estimation_api_invoker"' in content
    assert 'member   = "serviceAccount:${google_service_account.crawler_runner.email}"' in content
    assert 'resource "google_cloud_run_v2_service_iam_member" "estimation_api_additional_invokers"' in content
    assert "for_each = toset(var.estimation_api_invoker_members)" in content


def test_variables_tf_defines_estimation_api_invoker_members():
    """terraform/variables.tf must define estimation_api_invoker_members."""
    var_path = _repo_root() / "terraform" / "variables.tf"
    content = var_path.read_text(encoding="utf-8")

    assert 'variable "estimation_api_invoker_members"' in content
    assert "type        = list(string)" in content
