# Generated for Issue #2671 (Phase 1: PropertyEvaluation SSOT 拡張)
# 新規インデックス追加ゼロ・MySQL 8.4 ALGORITHM=INSTANT 互換の完全冪等マイグレーション
from django.db import migrations, models

_EVAL_TABLE = "property_evaluation"

# (col_name, mysql_sql, sqlite_sql)
_SSOT_COLUMN_SPECS: tuple[tuple[str, str, str], ...] = (
    ("first_seen_at", "DATETIME(6) NULL", "DATETIME NULL"),
    ("latest_price_changed_at", "DATETIME(6) NULL", "DATETIME NULL"),
    ("property_name", "VARCHAR(255) NOT NULL DEFAULT ''", "VARCHAR(255) NOT NULL DEFAULT ''"),
    ("price_man", "INTEGER NULL", "INTEGER NULL"),
    ("prefecture", "VARCHAR(32) NOT NULL DEFAULT ''", "VARCHAR(32) NOT NULL DEFAULT ''"),
    ("city", "VARCHAR(64) NOT NULL DEFAULT ''", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ("address", "VARCHAR(255) NOT NULL DEFAULT ''", "VARCHAR(255) NOT NULL DEFAULT ''"),
    ("station_name", "VARCHAR(64) NOT NULL DEFAULT ''", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ("railway_line", "VARCHAR(100) NOT NULL DEFAULT ''", "VARCHAR(100) NOT NULL DEFAULT ''"),
    ("walk_min", "INTEGER NULL", "INTEGER NULL"),
    ("station_passenger_volume", "INTEGER NULL", "INTEGER NULL"),
    ("structure", "VARCHAR(16) NOT NULL DEFAULT ''", "VARCHAR(16) NOT NULL DEFAULT ''"),
    ("age_years", "INTEGER NULL", "INTEGER NULL"),
    ("units", "INTEGER NULL", "INTEGER NULL"),
    ("land_area_m2", "DOUBLE NULL", "REAL NULL"),
    ("building_area_m2", "DOUBLE NULL", "REAL NULL"),
    ("gross_yield_pct", "DOUBLE NULL", "REAL NULL"),
    ("annual_rent_man", "DOUBLE NULL", "REAL NULL"),
    ("current_status", "VARCHAR(64) NOT NULL DEFAULT ''", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ("p10_discount_pct", "DOUBLE NULL", "REAL NULL"),
    ("land_sekisan_ratio_pct", "DOUBLE NULL", "REAL NULL"),
    ("days_on_market", "INTEGER NULL", "INTEGER NULL"),
    ("price_drop_count", "INTEGER NOT NULL DEFAULT 0", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_price_drop_man", "INTEGER NULL", "INTEGER NULL"),
    ("is_leasehold", "TINYINT(1) NOT NULL DEFAULT 0", "BOOL NOT NULL DEFAULT 0"),
    ("is_anomaly", "TINYINT(1) NOT NULL DEFAULT 0", "BOOL NOT NULL DEFAULT 0"),
    ("anomaly_reason", "VARCHAR(255) NOT NULL DEFAULT ''", "VARCHAR(255) NOT NULL DEFAULT ''"),
    ("has_major_risk", "TINYINT(1) NOT NULL DEFAULT 0", "BOOL NOT NULL DEFAULT 0"),
)


def _existing_columns(schema_editor, cursor, table_name: str) -> set[str] | None:
    tables = {t.name for t in schema_editor.connection.introspection.get_table_list(cursor)}
    if table_name not in tables:
        return None
    return {
        col.name
        for col in schema_editor.connection.introspection.get_table_description(cursor, table_name)
    }


def apply_issue_2671_schema_forwards(apps, schema_editor) -> None:
    is_mysql = schema_editor.connection.vendor == "mysql"
    qn = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        existing = _existing_columns(schema_editor, cursor, _EVAL_TABLE)
        if existing is None:
            return
        missing = [spec for spec in _SSOT_COLUMN_SPECS if spec[0] not in existing]
        if not missing:
            return
        if is_mysql:
            add_clauses = ", ".join(f"ADD COLUMN {qn(name)} {mysql_sql}" for name, mysql_sql, _ in missing)
            cursor.execute(f"ALTER TABLE {qn(_EVAL_TABLE)} {add_clauses};")
        else:
            for name, _, sqlite_sql in missing:
                cursor.execute(f"ALTER TABLE {qn(_EVAL_TABLE)} ADD COLUMN {qn(name)} {sqlite_sql};")


def apply_issue_2671_schema_reverse(apps, schema_editor) -> None:
    qn = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        existing = _existing_columns(schema_editor, cursor, _EVAL_TABLE)
        if existing is None:
            return
        present = [name for name, _, _ in reversed(_SSOT_COLUMN_SPECS) if name in existing]
        if not present:
            return
        if schema_editor.connection.vendor == "mysql":
            drop_clauses = ", ".join(f"DROP COLUMN {qn(name)}" for name in present)
            cursor.execute(f"ALTER TABLE {qn(_EVAL_TABLE)} {drop_clauses};")
        else:
            for name in present:
                cursor.execute(f"ALTER TABLE {qn(_EVAL_TABLE)} DROP COLUMN {qn(name)};")


class Migration(migrations.Migration):

    dependencies = [  # noqa: RUF012
        ("package", "0081_drop_redundant_viewer_boolean_indexes"),
    ]

    operations = [  # noqa: RUF012
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="first_seen_at",
                    field=models.DateTimeField(blank=True, null=True, verbose_name="初回取得日時"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="latest_price_changed_at",
                    field=models.DateTimeField(blank=True, null=True, verbose_name="最新価格変更日時"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="property_name",
                    field=models.CharField(blank=True, default="", max_length=255, verbose_name="物件名"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="price_man",
                    field=models.IntegerField(blank=True, null=True, verbose_name="売出価格（万円）"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="prefecture",
                    field=models.CharField(blank=True, default="", max_length=32, verbose_name="都道府県"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="city",
                    field=models.CharField(blank=True, default="", max_length=64, verbose_name="市区町村"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="address",
                    field=models.CharField(blank=True, default="", max_length=255, verbose_name="所在地"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="station_name",
                    field=models.CharField(blank=True, default="", max_length=64, verbose_name="最寄り駅名"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="railway_line",
                    field=models.CharField(blank=True, default="", max_length=100, verbose_name="最寄り路線名"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="walk_min",
                    field=models.IntegerField(blank=True, null=True, verbose_name="駅徒歩分数"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="station_passenger_volume",
                    field=models.IntegerField(blank=True, null=True, verbose_name="最寄り駅乗降客数"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="structure",
                    field=models.CharField(
                        blank=True, default="", max_length=16, verbose_name="構造カテゴリ (RC/SRC/S/W/other)"
                    ),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="age_years",
                    field=models.IntegerField(blank=True, null=True, verbose_name="築年数"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="units",
                    field=models.IntegerField(blank=True, null=True, verbose_name="総戸数"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="land_area_m2",
                    field=models.FloatField(blank=True, null=True, verbose_name="土地面積 (㎡)"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="building_area_m2",
                    field=models.FloatField(blank=True, null=True, verbose_name="建物/専有面積 (㎡)"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="gross_yield_pct",
                    field=models.FloatField(blank=True, null=True, verbose_name="掲載表面利回り (%)"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="annual_rent_man",
                    field=models.FloatField(blank=True, null=True, verbose_name="年間想定賃料 (万円)"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="current_status",
                    field=models.CharField(blank=True, default="", max_length=64, verbose_name="現況"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="p10_discount_pct",
                    field=models.FloatField(blank=True, null=True, verbose_name="P10下限比割安率 (%)"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="land_sekisan_ratio_pct",
                    field=models.FloatField(blank=True, null=True, verbose_name="土地積算比率 (%)"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="days_on_market",
                    field=models.IntegerField(blank=True, null=True, verbose_name="掲載日数"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="price_drop_count",
                    field=models.IntegerField(default=0, verbose_name="値下げ回数"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="latest_price_drop_man",
                    field=models.IntegerField(blank=True, null=True, verbose_name="直近値下げ額 (万円・負値)"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="is_leasehold",
                    field=models.BooleanField(default=False, verbose_name="借地権フラグ"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="is_anomaly",
                    field=models.BooleanField(default=False, verbose_name="異常値隔離フラグ"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="anomaly_reason",
                    field=models.CharField(blank=True, default="", max_length=255, verbose_name="異常値隔離理由"),
                ),
                migrations.AddField(
                    model_name="propertyevaluation",
                    name="has_major_risk",
                    field=models.BooleanField(default=False, verbose_name="重大法的/物理リスク有無"),
                ),
            ],
            database_operations=[
                migrations.RunPython(
                    apply_issue_2671_schema_forwards,
                    reverse_code=apply_issue_2671_schema_reverse,
                ),
            ],
        ),
    ]
