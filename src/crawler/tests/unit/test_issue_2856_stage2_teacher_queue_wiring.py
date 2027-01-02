"""
Issue #2856: 教師シート出力 Cloud Run ジョブ本番配線・ProxySQL オンデマンド起動保証・
Stage 2 GCS 候補キュー日次自動生成および実ジョブ接続の TDD 単体テスト。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from package.utils.cloud_proxysql_ready import ensure_cloud_proxysql_ready
from scripts.ops import export_pickups_to_sheet, run_ml_pipeline, run_stage2_image_batch

REPO_ROOT = Path(__file__).resolve().parents[4]


def test_ensure_cloud_proxysql_ready_noop_locally(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("IS_CLOUD", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("CLOUD_RUN_JOB", raising=False)

    with (
        patch("package.utils.cloud_proxysql_ready.start_proxysql_instance") as mock_start,
        patch("package.utils.cloud_proxysql_ready.wait_for_proxysql_health") as mock_wait,
    ):
        assert ensure_cloud_proxysql_ready() is True
        mock_start.assert_not_called()
        mock_wait.assert_not_called()


def test_ensure_cloud_proxysql_ready_starts_and_waits_in_cloud(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("IS_CLOUD", "true")

    with (
        patch("package.utils.cloud_proxysql_ready.start_proxysql_instance", return_value=True) as mock_start,
        patch("package.utils.cloud_proxysql_ready.wait_for_proxysql_health", return_value=True) as mock_wait,
    ):
        assert ensure_cloud_proxysql_ready(timeout_sec=120) is True
        mock_start.assert_called_once()
        mock_wait.assert_called_once_with(timeout_sec=120)


def test_ensure_cloud_proxysql_ready_raises_when_startup_fails(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("IS_CLOUD", "true")

    with (
        patch("package.utils.cloud_proxysql_ready.start_proxysql_instance", return_value=False),
        pytest.raises(RuntimeError, match="ProxySQL"),
    ):
        ensure_cloud_proxysql_ready()


def test_run_stage2_fetch_step_uses_gcs_queue_and_falls_back_to_split():
    ev_a = SimpleNamespace(id=101, company="mitsui")
    args = run_stage2_image_batch.parse_args(["--mode", "fetch", "--site-scope", "cloud", "--dry-run"])
    assert args.use_queue is True

    artifact_storage = MagicMock()
    image_storage = MagicMock()

    with (
        patch(
            "scripts.ops.run_stage2_image_batch.resolve_target_evaluations_with_queue",
            return_value=[ev_a],
        ) as mock_resolve,
        patch(
            "scripts.ops.run_stage2_image_batch.fetch_and_store_images_for_evaluation",
            return_value=3,
        ) as mock_fetch,
    ):
        saved = run_stage2_image_batch.run_fetch_step(
            args,
            artifact_storage=artifact_storage,
            image_storage=image_storage,
        )
        assert saved == 3
        mock_resolve.assert_called_once_with(
            site_scope="cloud",
            stage1_limit=args.fetch_limit,
            normal_sample_limit=args.normal_sample_limit,
            use_queue=True,
            storage=artifact_storage,
            queue_gcs_key=args.queue_gcs_key,
        )
        mock_fetch.assert_called_once()


def test_run_stage2_main_ensures_proxysql_ready_before_steps():
    with (
        patch("scripts.ops.run_stage2_image_batch.ensure_cloud_proxysql_ready") as mock_ready,
        patch("scripts.ops.run_stage2_image_batch.get_storage_manager", return_value=MagicMock()),
        patch("scripts.ops.run_stage2_image_batch.get_image_storage_manager", return_value=MagicMock()),
        patch("scripts.ops.run_stage2_image_batch.run_collect_step", return_value=0),
    ):
        rc = run_stage2_image_batch.main(["--mode", "collect"])
        assert rc == 0
        mock_ready.assert_called_once_with(dry_run=False)


def test_export_pickups_main_ensures_proxysql_ready_and_parses_limits():
    args = export_pickups_to_sheet.parse_args(["--slack-limit", "40", "--site-limit", "160", "--dry-run"])
    assert args.slack_limit == 40
    assert args.site_limit == 160

    with (
        patch("scripts.ops.export_pickups_to_sheet.ensure_cloud_proxysql_ready") as mock_ready,
        patch("scripts.ops.export_pickups_to_sheet._fetch_pickup_candidates", return_value=[]),
        patch("scripts.ops.export_pickups_to_sheet._fetch_near_miss_candidates", return_value=[]),
        patch("scripts.ops.export_pickups_to_sheet._fetch_random_sample_candidates", return_value=[]),
    ):
        rc = export_pickups_to_sheet.main(["--dry-run"])
        assert rc == 0
        mock_ready.assert_called_once_with(dry_run=True)


def test_ml_pipeline_builds_stage2_queue_command():
    cmd = run_ml_pipeline._build_stage2_queue_cmd("/app/scripts/ops")
    assert cmd[-1] == "--build-queue"
    assert cmd[1].endswith("fetch_stage2_property_images.py")


def test_infra_configs_wire_teacher_sheet_job_and_proxysql_env():
    main_tf = (REPO_ROOT / "terraform" / "main.tf").read_text(encoding="utf-8")
    assert '"sheets.googleapis.com"' in main_tf

    iam_tf = (REPO_ROOT / "terraform" / "iam.tf").read_text(encoding="utf-8")
    assert 'resource "google_cloud_run_v2_job_iam_member" "teacher_sheet_export_run_invoker"' in iam_tf

    scheduler_tf = (REPO_ROOT / "terraform" / "scheduler.tf").read_text(encoding="utf-8")
    assert "google_cloud_run_v2_job_iam_member.teacher_sheet_export_run_invoker" in scheduler_tf

    job_tf = (REPO_ROOT / "terraform" / "cloud_run_job.tf").read_text(encoding="utf-8")
    teacher_section = job_tf.split('resource "google_cloud_run_v2_job" "teacher_sheet_export_job"')[1]
    assert '"--limit"' not in teacher_section
    assert '"--slack-limit"' in teacher_section
    assert '"--site-limit"' in teacher_section
    assert "TEACHER_FEEDBACK_SHEET_ID" in teacher_section
    assert "PROXYSQL_INSTANCE_NAME" in teacher_section
    assert "PROXYSQL_ZONE" in teacher_section

    stage2_section = job_tf.split('resource "google_cloud_run_v2_job" "stage2_image_batch_job"')[1].split(
        'resource "google_cloud_run_v2_job" "teacher_sheet_export_job"'
    )[0]
    assert "PROXYSQL_INSTANCE_NAME" in stage2_section
    assert "PROXYSQL_ZONE" in stage2_section

    deploy_yml = (REPO_ROOT / ".github" / "workflows" / "deploy-production.yml").read_text(encoding="utf-8")
    assert "realestate-teacher-sheet-export-prod" in deploy_yml
    assert "export_pickups_to_sheet.py" in deploy_yml
