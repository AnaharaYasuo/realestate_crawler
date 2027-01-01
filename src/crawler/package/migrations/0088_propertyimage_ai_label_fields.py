from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("package", "0087_drop_viewer_property_index"),
    ]

    operations = [
        migrations.AddField(
            model_name="propertyimage",
            name="ai_label",
            field=models.CharField(
                blank=True,
                choices=[
                    ("plot_plan", "区画図・敷地配置図・測量図"),
                    ("floor_plan", "間取り図"),
                    ("exterior_building", "建物外観"),
                    ("front_road_and_access", "前面道路・アプローチ・駐車場・高低差"),
                    ("retaining_wall_or_slope", "擁壁・法面・崖・現地地形"),
                    ("common_area", "共用部・エントランス・廊下・ゴミ置場"),
                    ("interior_living", "居室・リビング・ダイニング"),
                    ("interior_water", "浴室・トイレ・キッチン・洗面・洗濯機置場"),
                    ("view_or_balcony", "バルコニー・眺望・日当たり"),
                    ("noise_or_surroundings", "案内地図・周辺施設・ロゴ・不要画像"),
                ],
                db_index=True,
                default="",
                max_length=50,
                verbose_name="AI詳細画像ラベル",
            ),
        ),
        migrations.AddField(
            model_name="propertyimage",
            name="ai_label_confidence",
            field=models.FloatField(
                blank=True,
                null=True,
                verbose_name="AIラベル信頼度",
            ),
        ),
        migrations.AddField(
            model_name="propertyimage",
            name="ai_labeled_at",
            field=models.DateTimeField(
                blank=True,
                null=True,
                verbose_name="AIラベリング日時",
            ),
        ),
        migrations.AddField(
            model_name="propertyimage",
            name="ai_label_model",
            field=models.CharField(
                blank=True,
                default="",
                max_length=64,
                verbose_name="AIラベリングモデル",
            ),
        ),
    ]
