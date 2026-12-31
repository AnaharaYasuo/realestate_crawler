# Generated manually for Issue #2711: Firebase Auth ViewerUser & user_id migration

from django.db import migrations, models
import django.db.models.deletion


def backfill_user_id_from_email(apps, schema_editor):
    for model_name in ("ViewerSearchProfile", "ViewerPropertyTriage", "ViewerPropertyNote"):
        model_cls = apps.get_model("package", model_name)
        for row in model_cls.objects.filter(user_id="").exclude(user_email=""):
            row.user_id = row.user_email
            row.save(update_fields=["user_id"])


def noop_reverse(apps, schema_editor):
    return None


class Migration(migrations.Migration):

    dependencies = [
        ("package", "0084_add_tier1_cloud_brokers"),
    ]

    operations = [
        migrations.CreateModel(
            name="ViewerUser",
            fields=[
                (
                    "id",
                    models.CharField(
                        max_length=128,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ユーザー識別ID (firebase_uid)",
                    ),
                ),
                (
                    "role",
                    models.CharField(
                        choices=[("member", "一般会員"), ("owner", "オーナー")],
                        default="member",
                        max_length=20,
                        verbose_name="ロール",
                    ),
                ),
                (
                    "email",
                    models.CharField(
                        blank=True,
                        db_index=True,
                        default="",
                        max_length=254,
                        verbose_name="ユーザーメールアドレス",
                    ),
                ),
                (
                    "display_name",
                    models.CharField(
                        blank=True, default="", max_length=120, verbose_name="表示名"
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[("active", "有効"), ("deleted", "退会済み")],
                        db_index=True,
                        default="active",
                        max_length=20,
                        verbose_name="アカウント状態",
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="作成日時"),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="更新日時"),
                ),
                (
                    "deleted_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="退会日時"),
                ),
            ],
            options={
                "verbose_name": "ビューワーユーザー",
                "verbose_name_plural": "ビューワーユーザー",
                "db_table": "viewer_user",
            },
        ),
        migrations.CreateModel(
            name="ViewerUserIdentity",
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
                    "provider",
                    models.CharField(
                        choices=[("google", "Google"), ("line", "LINE"), ("apple", "Apple")],
                        max_length=32,
                        verbose_name="認証プロバイダ",
                    ),
                ),
                (
                    "provider_sub",
                    models.CharField(max_length=255, verbose_name="プロバイダ固有不変ID"),
                ),
                (
                    "provider_email",
                    models.CharField(
                        blank=True, default="", max_length=254, verbose_name="プロバイダメール"
                    ),
                ),
                (
                    "linked_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="連携日時"),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="identities",
                        to="package.vieweruser",
                        verbose_name="ビューワーユーザー",
                    ),
                ),
            ],
            options={
                "verbose_name": "外部認証プロバイダ連携",
                "verbose_name_plural": "外部認証プロバイダ連携",
                "db_table": "viewer_user_identity",
                "unique_together": {("provider", "provider_sub")},
            },
        ),
        migrations.AddField(
            model_name="viewersearchprofile",
            name="user_id",
            field=models.CharField(
                blank=True,
                db_index=True,
                default="",
                max_length=128,
                verbose_name="ユーザー識別ID (firebase_uid)",
            ),
        ),
        migrations.AlterField(
            model_name="viewersearchprofile",
            name="user_email",
            field=models.CharField(
                blank=True,
                db_index=True,
                default="",
                max_length=254,
                verbose_name="ユーザーメールアドレス",
            ),
        ),
        migrations.AddIndex(
            model_name="viewersearchprofile",
            index=models.Index(fields=["user_id", "is_default"], name="vsp_uid_default_idx"),
        ),
        migrations.AddField(
            model_name="viewerpropertytriage",
            name="user_id",
            field=models.CharField(
                blank=True,
                db_index=True,
                default="",
                max_length=128,
                verbose_name="ユーザー識別ID (firebase_uid)",
            ),
        ),
        migrations.AlterField(
            model_name="viewerpropertytriage",
            name="user_email",
            field=models.CharField(
                blank=True,
                db_index=True,
                default="",
                max_length=254,
                verbose_name="ユーザーメールアドレス",
            ),
        ),
        migrations.AddField(
            model_name="viewerpropertynote",
            name="user_id",
            field=models.CharField(
                blank=True,
                db_index=True,
                default="",
                max_length=128,
                verbose_name="ユーザー識別ID (firebase_uid)",
            ),
        ),
        migrations.AlterField(
            model_name="viewerpropertynote",
            name="user_email",
            field=models.CharField(
                blank=True,
                db_index=True,
                default="",
                max_length=254,
                verbose_name="ユーザーメールアドレス",
            ),
        ),
        migrations.AddIndex(
            model_name="viewerpropertynote",
            index=models.Index(
                fields=["user_id", "evaluation", "created_at"], name="vpn_uid_eval_dt_idx"
            ),
        ),
        migrations.RunPython(backfill_user_id_from_email, noop_reverse),
        migrations.AlterUniqueTogether(
            name="viewerpropertytriage",
            unique_together={("user_id", "evaluation")},
        ),
        migrations.AddIndex(
            model_name="viewerpropertytriage",
            index=models.Index(
                fields=["user_id", "status", "updated_at"], name="vpt_uid_status_upd_idx"
            ),
        ),
    ]
