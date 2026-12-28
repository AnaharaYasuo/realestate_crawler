from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("package", "0078_add_viewer_phase1_models"),
    ]

    operations = [
        migrations.AlterField(
            model_name="propertyevaluation",
            name="is_slack_notified",
            field=models.BooleanField(db_index=True, default=False, verbose_name="Slack通知済みフラグ"),
        ),
        migrations.AddField(
            model_name="propertyevaluation",
            name="slack_notified_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True, verbose_name="Slack日次配信日時"),
        ),
        migrations.AddField(
            model_name="propertyevaluation",
            name="recommendation_reason",
            field=models.CharField(blank=True, default="", max_length=255, verbose_name="日次ピックアップ理由"),
        ),
        migrations.AddField(
            model_name="viewerpropertyindex",
            name="is_slack_notified",
            field=models.BooleanField(db_index=True, default=False, verbose_name="Slack日次配信済みフラグ"),
        ),
        migrations.AddField(
            model_name="viewerpropertyindex",
            name="slack_notified_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True, verbose_name="Slack日次配信日時"),
        ),
        migrations.AddField(
            model_name="viewerpropertyindex",
            name="recommendation_reason",
            field=models.CharField(blank=True, default="", max_length=255, verbose_name="日次ピックアップ理由"),
        ),
        migrations.AddIndex(
            model_name="viewerpropertyindex",
            index=models.Index(
                fields=["is_published", "is_anomaly", "is_slack_notified", "slack_notified_at"],
                name="vpi_daily_picks_idx",
            ),
        ),
    ]
