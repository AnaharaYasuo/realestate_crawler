from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("package", "0088_propertyimage_ai_label_fields"),
    ]

    operations = [
        migrations.CreateModel(
            name="PropertyImageSource",
            fields=[
                (
                    "id",
                    models.AutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "property_url",
                    models.CharField(max_length=500, unique=True, verbose_name="物件URL"),
                ),
                (
                    "company",
                    models.CharField(
                        blank=True,
                        db_index=True,
                        default="",
                        max_length=50,
                        verbose_name="会社コード",
                    ),
                ),
                (
                    "property_type",
                    models.CharField(
                        blank=True,
                        db_index=True,
                        default="",
                        max_length=50,
                        verbose_name="物件種別",
                    ),
                ),
                (
                    "image_urls",
                    models.JSONField(
                        blank=True,
                        default=list,
                        verbose_name="クレンジング済み画像URL一覧",
                    ),
                ),
                (
                    "image_count",
                    models.IntegerField(default=0, verbose_name="画像枚数"),
                ),
                (
                    "updated_at",
                    models.DateTimeField(
                        auto_now=True,
                        db_index=True,
                        verbose_name="更新日時",
                    ),
                ),
            ],
            options={
                "verbose_name": "物件画像URLキャッシュ",
                "verbose_name_plural": "物件画像URLキャッシュ",
                "db_table": "property_image_source",
            },
        ),
    ]
