"""Unit tests for Issue #2883: Safety-Net TF/bucket, recrawl incompatible isolation, sklearn 1.10.0 unification."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from package.parser.baseParser import IncompatiblePropertyTypeException
from scripts import ensure_resources_stopped
from scripts.maintenance import recrawl_anomalies

REPO_ROOT = Path(__file__).resolve().parents[4]


def test_default_gcs_bucket_is_artifacts_bucket():
    assert ensure_resources_stopped.DEFAULT_GCS_BUCKET == "realestate-artifacts-sumifu-prod"


def test_safety_net_terraform_has_vpc_db_and_artifacts_bucket():
    tf_text = (REPO_ROOT / "terraform" / "cloud_run_job.tf").read_text(encoding="utf-8")
    safety_block = tf_text.split('resource "google_cloud_run_v2_job" "resource_safety_net_job"', 1)[1].split(
        "\nresource ", 1
    )[0]
    assert "vpc_access" in safety_block
    assert 'egress    = "PRIVATE_RANGES_ONLY"' in safety_block
    for env_name in (
        "DB_HOST",
        "DB_NAME",
        "DB_USER",
        "DB_PORT",
        "CONN_MAX_AGE",
        "DB_PASSWORD",
        "STORAGE_BACKEND",
        "STORAGE_BUCKET",
    ):
        assert f'name  = "{env_name}"' in safety_block or f'name = "{env_name}"' in safety_block
    assert "google_storage_bucket.artifacts.name" in safety_block
    assert "google_secret_manager_secret.db_password_secret.secret_id" in safety_block


def test_pyproject_and_requirements_pin_sklearn_1_10_0():
    pyproject = (REPO_ROOT / "src" / "crawler" / "pyproject.toml").read_text(encoding="utf-8")
    requirements = (REPO_ROOT / "src" / "crawler" / "requirements.txt").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.12,<4.0"' in pyproject
    assert '"scikit-learn (>=1.10.0)"' in pyproject
    sklearn_lines = [ln.strip() for ln in requirements.splitlines() if ln.strip().startswith("scikit-learn==")]
    assert sklearn_lines
    assert all(ln.startswith("scikit-learn==1.10.0") for ln in sklearn_lines)
    assert "scikit-learn==1.9.1" not in requirements


def test_recrawl_isolates_incompatible_property_type_as_delisted():
    eval_obj = SimpleNamespace(
        id=123,
        is_published=True,
        delisted_at=None,
        needs_parser_fix=True,
        needs_recrawl=True,
        heal_status="detected",
        last_recrawled_at=None,
        save=MagicMock(),
    )
    mock_qs = MagicMock()
    mock_qs.first.return_value = eval_obj

    with patch.object(recrawl_anomalies.PropertyEvaluation.objects, "filter", return_value=mock_qs):
        outcome = recrawl_anomalies._evaluate_post_recrawl_state(
            "https://www.daikyo-anabuki.co.jp/buy/detail/MHF91965/",
            item=None,
            old_company="daikyo",
            old_property_type="mansion",
            old_property_id=99,
            incompatible_reason="expected 'mansion' but detected 'apartment'",
        )

    assert outcome == "delisted"
    assert eval_obj.is_published is False
    assert eval_obj.delisted_at is not None
    assert eval_obj.needs_parser_fix is False
    assert eval_obj.needs_recrawl is False
    assert eval_obj.heal_status == "source_data_invalid"
    assert eval_obj.last_recrawled_at is not None
    eval_obj.save.assert_called_once()


def test_anomaly_detail_runner_records_incompatible_reason():
    class _FakeParser:
        async def parsePropertyDetailPage(self, session=None, url=None):
            raise IncompatiblePropertyTypeException("expected 'mansion' but detected 'apartment'")

    url = "https://www.hebel-haus.com/stockhebel/purchase/forhome/details.html?bno=BMS09147"
    with patch.object(recrawl_anomalies.UrlRouter, "create_parser", return_value=_FakeParser()):
        runner = recrawl_anomalies.AnomalyDetailRunner(url)
        item = asyncio.run(runner.run())

    assert item is None
    assert runner.incompatible_reason == "expected 'mansion' but detected 'apartment'"
