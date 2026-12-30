# Generated for Issue #2665
# ViewerPropertyIndex の冗長な単一カラム Boolean インデックス 3 本を冪等削除 (MySQL index_merge 誤爆解消)
from django.db import migrations, models

_VIEWER_TABLE = "viewer_property_index"
_REDUNDANT_SINGLE_BOOL_COLS = ("is_published", "is_anomaly", "is_slack_notified")


def _existing_tables(schema_editor, cursor) -> set[str]:
    return {t.name for t in schema_editor.connection.introspection.get_table_list(cursor)}


def _drop_single_column_indexes(
    schema_editor, cursor, table_name: str, target_cols: tuple[str, ...]
) -> None:
    qn = schema_editor.quote_name
    constraints = schema_editor.connection.introspection.get_constraints(cursor, table_name)
    target_set = set(target_cols)
    for idx_name, info in constraints.items():
        if not info.get("index") or info.get("primary_key") or info.get("unique"):
            continue
        cols = info.get("columns") or []
        if len(cols) == 1 and cols[0] in target_set:
            if schema_editor.connection.vendor == "mysql":
                cursor.execute(f"DROP INDEX {qn(idx_name)} ON {qn(table_name)};")
            else:
                cursor.execute(f"DROP INDEX IF EXISTS {qn(idx_name)};")


def _ensure_single_column_index(schema_editor, cursor, table_name: str, col_name: str) -> None:
    qn = schema_editor.quote_name
    constraints = schema_editor.connection.introspection.get_constraints(cursor, table_name)
    if any(info.get("index") and info.get("columns") == [col_name] for info in constraints.values()):
        return
    idx_name = f"idx_vpi_{col_name}"
    cursor.execute(f"CREATE INDEX {qn(idx_name)} ON {qn(table_name)} ({qn(col_name)});")


def apply_issue_2665_schema_forwards(apps, schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        if _VIEWER_TABLE in _existing_tables(schema_editor, cursor):
            _drop_single_column_indexes(
                schema_editor, cursor, _VIEWER_TABLE, _REDUNDANT_SINGLE_BOOL_COLS
            )


def apply_issue_2665_schema_reverse(apps, schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        if _VIEWER_TABLE in _existing_tables(schema_editor, cursor):
            for col in _REDUNDANT_SINGLE_BOOL_COLS:
                _ensure_single_column_index(schema_editor, cursor, _VIEWER_TABLE, col)


class Migration(migrations.Migration):

    dependencies = [  # noqa: RUF012
        ("package", "0080_add_multi_track_pickup_fields"),
    ]

    operations = [  # noqa: RUF012
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
                    model_name="viewerpropertyindex",
                    name="is_published",
                    field=models.BooleanField(default=True, verbose_name="公開中フラグ"),
                ),
                migrations.AlterField(
                    model_name="viewerpropertyindex",
                    name="is_slack_notified",
                    field=models.BooleanField(default=False, verbose_name="Slack日次配信済みフラグ"),
                ),
                migrations.AlterField(
                    model_name="viewerpropertyindex",
                    name="is_anomaly",
                    field=models.BooleanField(default=False, verbose_name="異常値隔離フラグ"),
                ),
            ],
            database_operations=[
                migrations.RunPython(
                    apply_issue_2665_schema_forwards,
                    reverse_code=apply_issue_2665_schema_reverse,
                ),
            ],
        ),
    ]
