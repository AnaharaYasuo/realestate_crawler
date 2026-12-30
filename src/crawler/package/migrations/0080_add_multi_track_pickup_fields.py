from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("package", "0079_add_daily_recommendation_viewer_fields"),
    ]

    operations = [
        migrations.AddField(
            model_name="propertyevaluation",
            name="pickup_tracks",
            field=models.JSONField(blank=True, default=list, verbose_name="該当ピックアップトラック一覧"),
        ),
        migrations.AddField(
            model_name="propertyevaluation",
            name="primary_pickup_track",
            field=models.CharField(
                blank=True, db_index=True, default="", max_length=32, verbose_name="主ピックアップトラック"
            ),
        ),
        migrations.AddField(
            model_name="viewerpropertyindex",
            name="pickup_tracks",
            field=models.JSONField(blank=True, default=list, verbose_name="該当ピックアップトラック一覧"),
        ),
        migrations.AddField(
            model_name="viewerpropertyindex",
            name="primary_pickup_track",
            field=models.CharField(
                blank=True, db_index=True, default="", max_length=32, verbose_name="主ピックアップトラック"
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
    ]
