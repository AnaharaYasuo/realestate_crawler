# Generated for Issue #2653, hardened for Issue #2656
# 冪等性を備えたマルチトラック日次ピックアップ カラム＆インデックス追加マイグレーション
# MySQL 8.0 で ALGORITHM=INSTANT を活かすため pickup_tracks は JSON NULL で追加する
from django.db import migrations, models

_EVAL_TABLE = "property_evaluation"
_VIEWER_TABLE = "viewer_property_index"
_COL_PICKUP_TRACKS = "pickup_tracks"
_COL_PRIMARY_TRACK = "primary_pickup_track"


def _existing_columns(schema_editor, cursor, table_name: str) -> set[str] | None:
    existing_tables = {t.name for t in schema_editor.connection.introspection.get_table_list(cursor)}
    if table_name not in existing_tables:
        return None
    return {
        col.name
        for col in schema_editor.connection.introspection.get_table_description(cursor, table_name)
    }


def _ensure_column(
    schema_editor,
    cursor,
    table_name: str,
    existing_cols: set[str],
    col_name: str,
    col_sql: str,
) -> None:
    if col_name in existing_cols:
        return
    qn = schema_editor.quote_name
    cursor.execute(f"ALTER TABLE {qn(table_name)} ADD COLUMN {qn(col_name)} {col_sql};")
    existing_cols.add(col_name)


def _ensure_index(
    schema_editor,
    cursor,
    table_name: str,
    columns: list[str],
    idx_name: str,
) -> None:
    qn = schema_editor.quote_name
    constraints = schema_editor.connection.introspection.get_constraints(cursor, table_name)
    if idx_name in constraints:
        return
    has_same_cols = any(
        info.get("index") and info.get("columns") == columns
        for info in constraints.values()
    )
    if has_same_cols:
        return
    cols_sql = ", ".join(qn(c) for c in columns)
    cursor.execute(f"CREATE INDEX {qn(idx_name)} ON {qn(table_name)} ({cols_sql});")


def _drop_indexes_for_column(schema_editor, cursor, table_name: str, col_name: str) -> None:
    qn = schema_editor.quote_name
    constraints = schema_editor.connection.introspection.get_constraints(cursor, table_name)
    for idx_name, info in constraints.items():
        if not info.get("index") or info.get("primary_key"):
            continue
        if col_name not in (info.get("columns") or []):
            continue
        if schema_editor.connection.vendor == "mysql":
            cursor.execute(f"DROP INDEX {qn(idx_name)} ON {qn(table_name)};")
        else:
            cursor.execute(f"DROP INDEX IF EXISTS {qn(idx_name)};")


def _apply_table_columns(schema_editor, cursor, table_name: str, json_col_sql: str) -> bool:
    cols = _existing_columns(schema_editor, cursor, table_name)
    if cols is None:
        return False
    _ensure_column(schema_editor, cursor, table_name, cols, _COL_PICKUP_TRACKS, json_col_sql)
    _ensure_column(
        schema_editor,
        cursor,
        table_name,
        cols,
        _COL_PRIMARY_TRACK,
        "VARCHAR(32) NOT NULL DEFAULT ''",
    )
    return True


def apply_issue_2653_schema_forwards(apps, schema_editor) -> None:
    vendor = schema_editor.connection.vendor
    json_col_sql = "JSON NULL" if vendor == "mysql" else "TEXT NULL"
    with schema_editor.connection.cursor() as cursor:
        if _apply_table_columns(schema_editor, cursor, _EVAL_TABLE, json_col_sql):
            _ensure_index(
                schema_editor,
                cursor,
                _EVAL_TABLE,
                [_COL_PRIMARY_TRACK],
                "idx_prop_eval_primary_pickup_track",
            )

        if _apply_table_columns(schema_editor, cursor, _VIEWER_TABLE, json_col_sql):
            _ensure_index(
                schema_editor,
                cursor,
                _VIEWER_TABLE,
                [_COL_PRIMARY_TRACK],
                "idx_vpi_primary_pickup_track",
            )
            _ensure_index(
                schema_editor,
                cursor,
                _VIEWER_TABLE,
                [
                    "is_published",
                    "is_anomaly",
                    "is_slack_notified",
                    _COL_PRIMARY_TRACK,
                    "slack_notified_at",
                ],
                "vpi_daily_track_idx",
            )


def _reverse_table_columns(schema_editor, cursor, table_name: str) -> None:
    qn = schema_editor.quote_name
    cols = _existing_columns(schema_editor, cursor, table_name)
    if cols is None:
        return
    _drop_indexes_for_column(schema_editor, cursor, table_name, _COL_PRIMARY_TRACK)
    for col_name in (_COL_PRIMARY_TRACK, _COL_PICKUP_TRACKS):
        if col_name in cols:
            cursor.execute(f"ALTER TABLE {qn(table_name)} DROP COLUMN {qn(col_name)};")


def apply_issue_2653_schema_reverse(apps, schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        _reverse_table_columns(schema_editor, cursor, _VIEWER_TABLE)
        _reverse_table_columns(schema_editor, cursor, _EVAL_TABLE)


class Migration(migrations.Migration):

    dependencies = [  # noqa: RUF012
        ("package", "0079_add_daily_recommendation_viewer_fields"),
    ]

    operations = [  # noqa: RUF012
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="pickup_tracks",
                    field=models.JSONField(
                        blank=True, default=list, null=True, verbose_name="該当ピックアップトラック一覧"
                    ),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="primary_pickup_track",
                    field=models.CharField(
                        blank=True,
                        db_index=True,
                        default="",
                        max_length=32,
                        verbose_name="主ピックアップトラック",
                    ),
                ),
                migrations.AddField(
                    model_name="viewerpropertyindex",
                    name="pickup_tracks",
                    field=models.JSONField(
                        blank=True, default=list, null=True, verbose_name="該当ピックアップトラック一覧"
                    ),
                ),
                migrations.AddField(
                    model_name="viewerpropertyindex",
                    name="primary_pickup_track",
                    field=models.CharField(
                        blank=True,
                        db_index=True,
                        default="",
                        max_length=32,
                        verbose_name="主ピックアップトラック",
                    ),
                ),
                migrations.AddIndex(
                    model_name="viewerpropertyindex",
                    index=models.Index(
                        fields=[
                            "is_published",
                            "is_anomaly",
                            "is_slack_notified",
                            "primary_pickup_track",
                            "slack_notified_at",
                        ],
                        name="vpi_daily_track_idx",
                    ),
                ),
            ],
            database_operations=[
                migrations.RunPython(
                    apply_issue_2653_schema_forwards,
                    reverse_code=apply_issue_2653_schema_reverse,
                ),
            ],
        ),
    ]
