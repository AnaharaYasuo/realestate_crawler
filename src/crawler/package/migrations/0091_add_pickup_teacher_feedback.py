from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [  # noqa: RUF012
        ("package", "0090_propertyevaluation_visual_extended_attributes"),
    ]

    operations = [  # noqa: RUF012
        migrations.CreateModel(
            name="PickupTeacherFeedback",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("exported_date", models.CharField(blank=True, db_index=True, default="", max_length=16, verbose_name="出力日")),
                ("evaluation_id", models.IntegerField(db_index=True, unique=True, verbose_name="物件評価ID")),
                ("pickup_source", models.CharField(blank=True, default="", max_length=16, verbose_name="ピックアップ元")),
                ("primary_track", models.CharField(blank=True, db_index=True, default="", max_length=32, verbose_name="主トラック")),
                ("property_type", models.CharField(blank=True, db_index=True, default="", max_length=50, verbose_name="物件種別")),
                ("property_name", models.CharField(blank=True, default="", max_length=255, verbose_name="物件名")),
                ("address", models.CharField(blank=True, default="", max_length=255, verbose_name="所在地")),
                ("asking_price_man", models.FloatField(blank=True, null=True, verbose_name="売出価格(万円)")),
                ("ml_predicted_price_man", models.FloatField(blank=True, null=True, verbose_name="ML予測価格(万円)")),
                ("p10_discount_pct", models.FloatField(blank=True, null=True, verbose_name="P10割安率(%)")),
                ("property_url", models.CharField(blank=True, db_index=True, default="", max_length=500, verbose_name="物件URL")),
                ("teacher_verdict", models.CharField(db_index=True, max_length=16, verbose_name="教師判定")),
                ("teacher_score", models.IntegerField(blank=True, null=True, verbose_name="教師スコア(0-100)")),
                ("teacher_fair_price_man", models.FloatField(blank=True, null=True, verbose_name="教師妥当価格(万円)")),
                ("failure_layer", models.CharField(blank=True, db_index=True, default="", max_length=32, verbose_name="原因レイヤー")),
                ("reason_tags", models.JSONField(blank=True, default=list, verbose_name="理由タグ")),
                ("teacher_summary", models.TextField(blank=True, default="", verbose_name="教師総評")),
                ("suggested_rule", models.TextField(blank=True, default="", verbose_name="改善ルール案")),
                ("sync_status", models.CharField(blank=True, db_index=True, default="IMPORTED", max_length=16, verbose_name="同期状態")),
                ("sheet_row_number", models.IntegerField(blank=True, null=True, verbose_name="シート行番号")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="作成日時")),
                ("updated_at", models.DateTimeField(auto_now=True, db_index=True, verbose_name="更新日時")),
            ],
            options={
                "verbose_name": "ピックアップ教師フィードバック",
                "verbose_name_plural": "ピックアップ教師フィードバック",
                "db_table": "pickup_teacher_feedback",
            },
        ),
    ]
