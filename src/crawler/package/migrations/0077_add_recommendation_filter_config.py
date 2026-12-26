# Generated for Issue #2495: Add RecommendationFilterConfig table for dynamic pickup filters
from typing import ClassVar

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("package", "0076_smtrcinvestment_kaisu_alter_externaldatasyncaudit_id_and_more"),
    ]

    operations: ClassVar[list] = [
        migrations.CreateModel(
            name="RecommendationFilterConfig",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "config_key",
                    models.CharField(
                        db_index=True,
                        default="default",
                        max_length=64,
                        unique=True,
                        verbose_name="設定プロファイルキー",
                    ),
                ),
                ("config_json", models.JSONField(default=dict, verbose_name="フィルタ設定JSON")),
                ("version", models.IntegerField(default=1, verbose_name="設定バージョン")),
                ("updated_by", models.CharField(blank=True, default="", max_length=255, verbose_name="最終更新者")),
                ("note", models.TextField(blank=True, default="", verbose_name="変更メモ")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="作成日時")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新日時")),
            ],
            options={
                "db_table": "recommendation_filter_config",
                "verbose_name": "割安物件フィルタ設定",
                "verbose_name_plural": "割安物件フィルタ設定",
            },
        ),
    ]
