# Generated for Issue #2665
# 1. ViewerPropertyIndex の冗長な単一カラム Boolean インデックス 3 本を削除 (MySQL index_merge 誤爆解消)
# 2. 全種別デフォルト一覧用複合インデックス vpi_pub_anom_score_idx を追加
# 3. 事前計算サマリー 1 行テーブル viewer_summary_snapshot を冪等作成
from django.db import migrations, models

_VIEWER_TABLE = "viewer_property_index"
_SUMMARY_TABLE = "viewer_summary_snapshot"
_REDUNDANT_SINGLE_BOOL_COLS = ("is_published", "is_anomaly", "is_slack_notified")
_SCORE_IDX_NAME = "vpi_pub_anom_score_idx"
_SCORE_IDX_COLS = ["is_published", "is_anomaly", "total_investment_score"]


def _existing_tables(schema_editor, cursor) -> set[str]:
    return {t.name for t in schema_editor.connection.introspection.get_table_list(cursor)}


def _drop_single_column_indexes(schema_editor, cursor, table_name: str, target_cols: tuple[str, ...]) -> None:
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


def _ensure_index(schema_editor, cursor, table_name: str, columns: list[str], idx_name: str) -> None:
    qn = schema_editor.quote_name
    constraints = schema_editor.connection.introspection.get_constraints(cursor, table_name)
    if idx_name in constraints:
        return
    if any(info.get("index") and info.get("columns") == columns for info in constraints.values()):
        return
    cols_sql = ", ".join(qn(c) for c in columns)
    cursor.execute(f"CREATE INDEX {qn(idx_name)} ON {qn(table_name)} ({cols_sql});")


def _drop_index_by_name(schema_editor, cursor, table_name: str, idx_name: str) -> None:
    qn = schema_editor.quote_name
    constraints = schema_editor.connection.introspection.get_constraints(cursor, table_name)
    if idx_name not in constraints:
        return
    if schema_editor.connection.vendor == "mysql":
        cursor.execute(f"DROP INDEX {qn(idx_name)} ON {qn(table_name)};")
    else:
        cursor.execute(f"DROP INDEX IF EXISTS {qn(idx_name)};")


def _resolve_snapshot_model(apps):
    if apps is not None:
        return apps.get_model("package", "ViewerSummarySnapshot")
    from package.models.viewer import ViewerSummarySnapshot

    return ViewerSummarySnapshot


def apply_issue_2665_schema_forwards(apps, schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        tables = _existing_tables(schema_editor, cursor)
        if _VIEWER_TABLE in tables:
            _drop_single_column_indexes(schema_editor, cursor, _VIEWER_TABLE, _REDUNDANT_SINGLE_BOOL_COLS)
            _ensure_index(schema_editor, cursor, _VIEWER_TABLE, _SCORE_IDX_COLS, _SCORE_IDX_NAME)
        need_summary_table = _SUMMARY_TABLE not in tables

    if need_summary_table:
        schema_editor.create_model(_resolve_snapshot_model(apps))


def apply_issue_2665_schema_reverse(apps, schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        tables = _existing_tables(schema_editor, cursor)
        if _VIEWER_TABLE in tables:
            _drop_index_by_name(schema_editor, cursor, _VIEWER_TABLE, _SCORE_IDX_NAME)
            for col in _REDUNDANT_SINGLE_BOOL_COLS:
                _ensure_index(schema_editor, cursor, _VIEWER_TABLE, [col], f"idx_vpi_{col}")
        has_summary_table = _SUMMARY_TABLE in tables

    if has_summary_table:
        schema_editor.delete_model(_resolve_snapshot_model(apps))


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
                migrations.AddIndex(
                    model_name="viewerpropertyindex",
                    index=models.Index(
                        fields=["is_published", "is_anomaly", "total_investment_score"],
                        name="vpi_pub_anom_score_idx",
                    ),
                ),
                migrations.CreateModel(
                    name="ViewerSummarySnapshot",
                    fields=[
                        (
                            "id",
                            models.PositiveSmallIntegerField(
                                default=1, primary_key=True, serialize=False
                            ),
                        ),
                        (
                            "quarantined_count",
                            models.IntegerField(default=0, verbose_name="異常値隔離件数"),
                        ),
                        (
                            "daily_picks_count",
                            models.IntegerField(default=0, verbose_name="日次ピックアップ累計件数"),
                        ),
                        (
                            "today_daily_picks_count",
                            models.IntegerField(default=0, verbose_name="当日JST日次ピックアップ件数"),
                        ),
                        (
                            "latest_notified_at",
                            models.DateTimeField(
                                blank=True, null=True, verbose_name="最新Slack日次配信日時"
                            ),
                        ),
                        (
                            "pickup_track_counts_json",
                            models.JSONField(
                                blank=True, default=dict, verbose_name="トラック別ピックアップ件数JSON"
                            ),
                        ),
                        (
                            "snapshot_jst_date",
                            models.CharField(
                                blank=True,
                                default="",
                                max_length=10,
                                verbose_name="スナップショット作成JST日付 (YYYY-MM-DD)",
                            ),
                        ),
                        (
                            "updated_at",
                            models.DateTimeField(auto_now=True, verbose_name="最終更新日時"),
                        ),
                    ],
                    options={
                        "verbose_name": "ビューワーサマリー事前計算スナップショット",
                        "verbose_name_plural": "ビューワーサマリー事前計算スナップショット",
                        "db_table": "viewer_summary_snapshot",
                    },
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
