from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("package", "0089_add_property_image_source"),
    ]

    operations = [
        migrations.AddField(
            model_name="propertyevaluation",
            name="visual_extended_attributes",
            field=models.JSONField(
                blank=True,
                default=dict,
                null=True,
                verbose_name="拡張視覚リスク属性(JSON)",
            ),
        ),
    ]
