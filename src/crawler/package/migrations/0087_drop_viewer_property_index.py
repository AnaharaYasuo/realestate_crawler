# Generated for Issue #2783 (Phase 4 Step 2):
# 廃止済み旧テーブル viewer_property_index を冪等に削除 (DROP TABLE IF EXISTS) し、
# Django マイグレーション状態から ViewerPropertyIndex モデルを除去する。

from __future__ import annotations

from django.db import migrations

_LEGACY_TABLE = "viewer_property_index"


def drop_viewer_property_index_forwards(apps, schema_editor) -> None:
    """旧 viewer_property_index テーブルが存在する場合のみ冪等に DROP TABLE する。"""
    quoted = schema_editor.quote_name(_LEGACY_TABLE)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"DROP TABLE IF EXISTS {quoted}")


class Migration(migrations.Migration):

    atomic = False

    dependencies = [  # noqa: RUF012
        ("package", "0086_add_viewer_active_is_site_pickup"),
    ]

    operations = [  # noqa: RUF012
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(
                    name="ViewerPropertyIndex",
                ),
            ],
            database_operations=[],
        ),
        migrations.RunPython(
            drop_viewer_property_index_forwards,
            reverse_code=migrations.RunPython.noop,
            atomic=False,
        ),
    ]
