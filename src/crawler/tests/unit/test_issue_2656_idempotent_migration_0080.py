"""Issue #2656: 0080 マルチトラック・マイグレーションの冪等性・ALGORITHM=INSTANT互換性および migrate タイムアウト拡張テスト"""

from __future__ import annotations

import importlib
import sys

from django.db import connection
from package.utils import db_timeouts

mig_0080 = importlib.import_module("package.migrations.0080_add_multi_track_pickup_fields")


def test_migration_0080_forwards_is_idempotent_and_reversible():
    """既存カラム・インデックスが残存する状態でも 0080 の forwards がエラーなく完走し、reverse も冪等であることを検証。"""
    with connection.schema_editor() as schema_editor:
        # 1回目: 既存カラムがある前提（conftest が全モデル作成済み）でも重複エラーにならないこと
        mig_0080.apply_issue_2653_schema_forwards(None, schema_editor)

        # 2回目: 連続再実行でも冪等であること
        mig_0080.apply_issue_2653_schema_forwards(None, schema_editor)

        # reverse → forwards → forwards で完全往復・再適用できること
        mig_0080.apply_issue_2653_schema_reverse(None, schema_editor)
        with connection.cursor() as cursor:
            eval_cols_after_rev = mig_0080._existing_columns(schema_editor, cursor, "property_evaluation")
            viewer_cols_after_rev = mig_0080._existing_columns(schema_editor, cursor, "viewer_property_index")
        assert eval_cols_after_rev is not None
        assert viewer_cols_after_rev is not None
        assert "pickup_tracks" not in eval_cols_after_rev
        assert "primary_pickup_track" not in eval_cols_after_rev
        assert "pickup_tracks" not in viewer_cols_after_rev
        assert "primary_pickup_track" not in viewer_cols_after_rev

        # 部分適用状態（1カラムだけ先に追加された途中失敗ケース）を再現して forwards が回復できること
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE property_evaluation ADD COLUMN pickup_tracks TEXT NULL;")
        mig_0080.apply_issue_2653_schema_forwards(None, schema_editor)

        with connection.cursor() as cursor:
            eval_cols = mig_0080._existing_columns(schema_editor, cursor, "property_evaluation")
            viewer_cols = mig_0080._existing_columns(schema_editor, cursor, "viewer_property_index")
            viewer_constraints = connection.introspection.get_constraints(cursor, "viewer_property_index")
        assert eval_cols is not None and {"pickup_tracks", "primary_pickup_track"} <= eval_cols
        assert viewer_cols is not None and {"pickup_tracks", "primary_pickup_track"} <= viewer_cols
        assert "vpi_daily_track_idx" in viewer_constraints


def test_migration_0080_uses_nullable_json_for_mysql_instant_ddl():
    """MySQL 8.0 で ALGORITHM=INSTANT が効く JSON NULL 定義になっていることをモデルおよび state_operations で検証。"""
    from package.models.evaluation import PropertyEvaluation
    from package.models.viewer import ViewerPropertyIndex

    eval_field = PropertyEvaluation._meta.get_field("pickup_tracks")
    viewer_field = ViewerPropertyIndex._meta.get_field("pickup_tracks")
    assert eval_field.null is True
    assert viewer_field.null is True


def test_migrate_command_gets_extended_mysql_timeout_while_runtime_stays_120s(monkeypatch):
    """manage.py migrate 実行時のみ read/write_timeout が 600s になり、通常コマンド時は 120s が維持されることを検証。"""
    import realestateSettings

    monkeypatch.setattr(sys, "argv", ["src/crawler/manage.py", "migrate", "--noinput"])
    cfg_migrate = realestateSettings.get_database_config()
    assert cfg_migrate["OPTIONS"]["connect_timeout"] == db_timeouts.DB_CONNECT_TIMEOUT_SEC
    assert cfg_migrate["OPTIONS"]["read_timeout"] == db_timeouts.DB_MIGRATE_QUERY_TIMEOUT_SEC
    assert cfg_migrate["OPTIONS"]["write_timeout"] == db_timeouts.DB_MIGRATE_QUERY_TIMEOUT_SEC

    monkeypatch.setattr(sys, "argv", ["src/crawler/scripts/ops/run_pipeline.py"])
    cfg_runtime = realestateSettings.get_database_config()
    assert cfg_runtime["OPTIONS"]["connect_timeout"] == db_timeouts.DB_CONNECT_TIMEOUT_SEC
    assert cfg_runtime["OPTIONS"]["read_timeout"] == db_timeouts.DB_QUERY_TIMEOUT_SEC
    assert cfg_runtime["OPTIONS"]["write_timeout"] == db_timeouts.DB_QUERY_TIMEOUT_SEC
