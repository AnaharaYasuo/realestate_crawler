# Generated for Issue #2732: ViewerActiveProperty に is_site_pickup フラグを追加し、
# vap_daily_picks_idx を (is_anomaly, is_site_pickup, is_slack_notified, slack_notified_at, total_investment_score)
# へ張り替える完全冪等マイグレーション（既存行バックフィル込み）。

from __future__ import annotations

from django.db import migrations, models

_ACTIVE_TABLE = "viewer_active_property"
_INDEX_NAME = "vap_daily_picks_idx"
_NEW_INDEX_FIELDS = [
    "is_anomaly",
    "is_site_pickup",
    "is_slack_notified",
    "slack_notified_at",
    "total_investment_score",
]
_OLD_INDEX_FIELDS = [
    "is_anomaly",
    "is_slack_notified",
    "slack_notified_at",
]


def _existing_columns(schema_editor, table_name: str) -> set[str]:
    with schema_editor.connection.cursor() as cursor:
        return {
            col.name
            for col in schema_editor.connection.introspection.get_table_description(cursor, table_name)
        }


def _existing_index_columns(schema_editor, table_name: str, index_name: str) -> list[str] | None:
    with schema_editor.connection.cursor() as cursor:
        constraints = schema_editor.connection.introspection.get_constraints(cursor, table_name)
    meta = constraints.get(index_name)
    if not meta or not meta.get("index"):
        return None
    return list(meta.get("columns") or [])


def _resolve_active_model(apps):
    if apps is not None:
        return apps.get_model("package", "ViewerActiveProperty")
    from package.models.viewer import ViewerActiveProperty

    return ViewerActiveProperty


def _ensure_index(schema_editor, model, target_fields: list[str]) -> None:
    current_cols = _existing_index_columns(schema_editor, _ACTIVE_TABLE, _INDEX_NAME)
    if current_cols == target_fields:
        return
    if current_cols is not None:
        old_idx = models.Index(fields=current_cols, name=_INDEX_NAME)
        schema_editor.remove_index(model, old_idx)
    new_idx = models.Index(fields=target_fields, name=_INDEX_NAME)
    schema_editor.add_index(model, new_idx)


def apply_issue_2732_schema_forwards(apps, schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        tables = {t.name for t in schema_editor.connection.introspection.get_table_list(cursor)}
    if _ACTIVE_TABLE not in tables:
        return

    model = _resolve_active_model(apps)
    cols = _existing_columns(schema_editor, _ACTIVE_TABLE)
    if "is_site_pickup" not in cols:
        field = models.BooleanField(default=False, verbose_name="サイト用ピックアップ対象フラグ")
        field.set_attributes_from_name("is_site_pickup")
        schema_editor.add_field(model, field)

    # 既存行バックフィル: is_slack_notified=1 または primary_pickup_track != '' の行を is_site_pickup=1 へ更新
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "UPDATE viewer_active_property "
            "SET is_site_pickup = 1 "
            "WHERE is_site_pickup = 0 AND (is_slack_notified = 1 OR primary_pickup_track <> '')"
        )

    _ensure_index(schema_editor, model, _NEW_INDEX_FIELDS)


def apply_issue_2732_schema_reverse(apps, schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        tables = {t.name for t in schema_editor.connection.introspection.get_table_list(cursor)}
    if _ACTIVE_TABLE not in tables:
        return

    model = _resolve_active_model(apps)
    _ensure_index(schema_editor, model, _OLD_INDEX_FIELDS)

    cols = _existing_columns(schema_editor, _ACTIVE_TABLE)
    if "is_site_pickup" in cols:
        field = models.BooleanField(default=False, verbose_name="サイト用ピックアップ対象フラグ")
        field.set_attributes_from_name("is_site_pickup")
        schema_editor.remove_field(model, field)


class Migration(migrations.Migration):

    atomic = False

    dependencies = [  # noqa: RUF012
        ("package", "0085_add_viewer_firebase_auth_models"),
    ]

    operations = [  # noqa: RUF012
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="vieweractiveproperty",
                    name="is_site_pickup",
                    field=models.BooleanField(default=False, verbose_name="サイト用ピックアップ対象フラグ"),
                ),
                migrations.RemoveIndex(
                    model_name="vieweractiveproperty",
                    name=_INDEX_NAME,
                ),
                migrations.AddIndex(
                    model_name="vieweractiveproperty",
                    index=models.Index(
                        fields=_NEW_INDEX_FIELDS,
                        name=_INDEX_NAME,
                    ),
                ),
            ],
            database_operations=[],
        ),
        migrations.RunPython(
            apply_issue_2732_schema_forwards,
            reverse_code=apply_issue_2732_schema_reverse,
            atomic=False,
        ),
    ]
