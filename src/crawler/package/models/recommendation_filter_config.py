from django.db import models


class RecommendationFilterConfig(models.Model):
    """
    割安物件ピックアップ・フィルタ条件の永続化設定モデル (Issue #2495).

    一次スクリーニング・DB事前除外・Stage 1/2 配信枠・AI定性評価プロンプトおよび
    二次防御ガードで使用する全フィルタ条件を Cloud SQL に永続化し、
    コード修正・再デプロイ不要で即時変更および将来の Next.js Viewer UI 連携を可能にする。
    """

    config_key = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        default="default",
        verbose_name="設定プロファイルキー",
    )
    config_json = models.JSONField(
        default=dict,
        verbose_name="フィルタ設定JSON",
    )
    version = models.IntegerField(
        default=1,
        verbose_name="設定バージョン",
    )
    updated_by = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="最終更新者",
    )
    note = models.TextField(
        blank=True,
        default="",
        verbose_name="変更メモ",
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="作成日時",
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="更新日時",
    )

    class Meta:
        db_table = "recommendation_filter_config"
        verbose_name = "割安物件フィルタ設定"
        verbose_name_plural = "割安物件フィルタ設定"

    def __str__(self) -> str:
        return f"RecommendationFilterConfig({self.config_key} v{self.version})"
