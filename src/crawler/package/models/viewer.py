"""
EstateScope Viewer Phase 1 永続化・高速検索リードモデル群 (Issue #2504)

- ViewerPropertyIndex: PropertyEvaluation と 1:1 の非正規化検索インデックス
- ViewerSearchProfile: ユーザー別事前条件3点セット＋税務プロファイル設定
- ViewerPropertyTriage: ユーザー別仕分け状態（検討中・値下げ待ち・見送り・目標指値）
- ViewerPropertyNote: ユーザー別の仲介回答・現地確認・銀行相談メモ
"""

from __future__ import annotations

from django.db import models

from package.models.evaluation import PropertyEvaluation


class ViewerPropertyIndex(models.Model):
    """高速フィルタ・件数シミュレーション・カーソルページネーション用の非正規化リードモデル。"""

    evaluation = models.OneToOneField(
        PropertyEvaluation,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="viewer_index",
        verbose_name="紐付く評価レコード",
    )
    company = models.CharField(max_length=50, db_index=True, verbose_name="不動産会社コード")
    property_type = models.CharField(
        max_length=50,
        db_index=True,
        verbose_name="正規化物件種別 (invest_apartment/invest_kodate/mansion/kodate/tochi)",
    )
    property_id = models.IntegerField(null=True, blank=True, verbose_name="元テーブルレコードID")
    property_name = models.CharField(max_length=255, blank=True, default="", verbose_name="物件名")
    page_url = models.CharField(max_length=500, db_index=True, verbose_name="物件URL")

    price_man = models.IntegerField(default=0, db_index=True, verbose_name="売出価格（万円）")
    prefecture = models.CharField(max_length=32, blank=True, default="", db_index=True, verbose_name="都道府県")
    city = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="市区町村")
    address = models.CharField(max_length=255, blank=True, default="", verbose_name="所在地")
    station_name = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="最寄り駅名")
    railway_line = models.CharField(max_length=100, blank=True, default="", verbose_name="最寄り路線名")
    walk_min = models.IntegerField(null=True, blank=True, db_index=True, verbose_name="駅徒歩分数")
    station_passenger_volume = models.IntegerField(null=True, blank=True, verbose_name="最寄り駅乗降客数")

    structure = models.CharField(max_length=16, blank=True, default="", db_index=True, verbose_name="構造カテゴリ (RC/SRC/S/W/other)")
    age_years = models.IntegerField(null=True, blank=True, db_index=True, verbose_name="築年数")
    units = models.IntegerField(null=True, blank=True, db_index=True, verbose_name="総戸数")
    land_area_m2 = models.FloatField(null=True, blank=True, verbose_name="土地面積 (㎡)")
    building_area_m2 = models.FloatField(null=True, blank=True, verbose_name="建物/専有面積 (㎡)")
    gross_yield_pct = models.FloatField(null=True, blank=True, verbose_name="掲載表面利回り (%)")
    annual_rent_man = models.FloatField(null=True, blank=True, verbose_name="年間想定賃料 (万円)")
    current_status = models.CharField(max_length=64, blank=True, default="", verbose_name="現況")

    predicted_price_man = models.FloatField(null=True, blank=True, verbose_name="理論予測価格 (万円)")
    p10_price_man = models.FloatField(null=True, blank=True, verbose_name="下限予測P10価格 (万円)")
    p10_discount_pct = models.FloatField(null=True, blank=True, db_index=True, verbose_name="P10下限比割安率 (%)")
    dcf_price_man = models.FloatField(null=True, blank=True, verbose_name="DCF理論価格 (万円)")
    expected_net_yield_pct = models.FloatField(null=True, blank=True, db_index=True, verbose_name="期待実質利回り (%)")
    sekisan_price_man = models.FloatField(null=True, blank=True, verbose_name="推定積算価格 (万円)")
    sekisan_ratio_pct = models.FloatField(null=True, blank=True, db_index=True, verbose_name="積算比率 (%)")
    land_sekisan_ratio_pct = models.FloatField(null=True, blank=True, verbose_name="土地積算比率 (%)")
    annual_cf_man = models.FloatField(null=True, blank=True, db_index=True, verbose_name="年間CF (万円)")
    dscr = models.FloatField(null=True, blank=True, db_index=True, verbose_name="DSCR")
    total_investment_score = models.FloatField(null=True, blank=True, db_index=True, verbose_name="総合投資スコア")
    investment_rating = models.CharField(max_length=10, blank=True, default="", verbose_name="AI投資レーティング")

    days_on_market = models.IntegerField(null=True, blank=True, verbose_name="掲載日数")
    price_drop_count = models.IntegerField(default=0, db_index=True, verbose_name="値下げ回数")
    latest_price_drop_man = models.IntegerField(null=True, blank=True, verbose_name="直近値下げ額 (万円・負値)")
    is_published = models.BooleanField(default=True, verbose_name="公開中フラグ")
    delisted_at = models.DateTimeField(null=True, blank=True, verbose_name="掲載終了検知日時")

    is_slack_notified = models.BooleanField(default=False, verbose_name="Slack日次配信済みフラグ")
    slack_notified_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="Slack日次配信日時")
    recommendation_reason = models.CharField(max_length=255, blank=True, default="", verbose_name="日次ピックアップ理由")
    pickup_tracks = models.JSONField(default=list, blank=True, null=True, verbose_name="該当ピックアップトラック一覧")
    primary_pickup_track = models.CharField(
        max_length=32, blank=True, default="", db_index=True, verbose_name="主ピックアップトラック"
    )

    is_anomaly = models.BooleanField(default=False, verbose_name="異常値隔離フラグ")
    anomaly_reason = models.CharField(max_length=255, blank=True, default="", verbose_name="異常値隔離理由")

    has_major_risk = models.BooleanField(default=False, db_index=True, verbose_name="重大法的/物理リスク有無")
    is_unbuildable = models.BooleanField(default=False, verbose_name="再建築不可フラグ")
    is_urbanization_control_area = models.BooleanField(default=False, verbose_name="市街化調整区域フラグ")
    is_leasehold = models.BooleanField(default=False, verbose_name="借地権フラグ")
    retaining_wall_risk = models.CharField(max_length=30, blank=True, default="none", verbose_name="擁壁リスク種別")
    road_width_est_m = models.FloatField(null=True, blank=True, verbose_name="推定前面道路幅員 (m)")
    is_psychological_defect = models.BooleanField(default=False, verbose_name="心理的瑕疵フラグ")
    is_as_is_condition = models.BooleanField(default=False, verbose_name="契約不適合免責フラグ")
    is_sublease = models.BooleanField(default=False, verbose_name="サブリース中フラグ")
    renovation_budget_tier = models.CharField(max_length=30, blank=True, default="tier_medium", verbose_name="想定リフォーム規模")

    synced_at = models.DateTimeField(auto_now=True, verbose_name="最終同期日時")

    class Meta:
        db_table = "viewer_property_index"
        verbose_name = "ビューワー検索インデックス"
        verbose_name_plural = "ビューワー検索インデックス"
        indexes = [  # noqa: RUF012
            models.Index(
                fields=["is_published", "is_anomaly", "property_type", "total_investment_score"],
                name="vpi_pub_anom_type_score_idx",
            ),
            models.Index(
                fields=["is_published", "is_anomaly", "prefecture", "price_man"],
                name="vpi_pub_anom_pref_price_idx",
            ),
            models.Index(
                fields=["is_published", "is_anomaly", "p10_discount_pct"],
                name="vpi_pub_anom_p10disc_idx",
            ),
            models.Index(
                fields=["is_published", "is_anomaly", "is_slack_notified", "slack_notified_at"],
                name="vpi_daily_picks_idx",
            ),
            models.Index(
                fields=[
                    "is_published",
                    "is_anomaly",
                    "is_slack_notified",
                    "primary_pickup_track",
                    "slack_notified_at",
                ],
                name="vpi_daily_track_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"ViewerIndex(eval={self.evaluation_id}, {self.prefecture}{self.city}, {self.price_man}万, anom={self.is_anomaly})"


class ViewerActiveProperty(models.Model):
    """
    フロントエンド（EstateScope）専用・1 ヶ月限定ホットテーブル (Issue #2685 Phase 2)。

    - 対象条件: is_published=1 AND duplicate_of_id IS NULL AND
      (first_seen_at >= NOW() - 30d OR latest_price_changed_at >= NOW() - 30d)
    - インデックスは PRIMARY + 複合 2 本の計 3 本のみ（単一カラム db_index=True 厳禁）。
    - AI 多面鑑定レポートおよび dcf_price_man / dcf_breakdown_json ペアを内包し、
      フロント API から property_evaluation および 105 サイト別テーブルへの直接参照を完全遮断する。
    """

    evaluation = models.OneToOneField(
        PropertyEvaluation,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="active_viewer_property",
        verbose_name="紐付く評価レコード",
    )
    company = models.CharField(max_length=50, verbose_name="不動産会社コード")
    property_type = models.CharField(
        max_length=50,
        verbose_name="正規化物件種別 (invest_apartment/invest_kodate/mansion/kodate/tochi)",
    )
    property_id = models.IntegerField(null=True, blank=True, verbose_name="元テーブルレコードID")
    property_name = models.CharField(max_length=255, blank=True, default="", verbose_name="物件名")
    page_url = models.CharField(max_length=500, verbose_name="物件URL")

    price_man = models.IntegerField(default=0, verbose_name="売出価格（万円）")
    prefecture = models.CharField(max_length=32, blank=True, default="", verbose_name="都道府県")
    city = models.CharField(max_length=64, blank=True, default="", verbose_name="市区町村")
    address = models.CharField(max_length=255, blank=True, default="", verbose_name="所在地")
    station_name = models.CharField(max_length=64, blank=True, default="", verbose_name="最寄り駅名")
    railway_line = models.CharField(max_length=100, blank=True, default="", verbose_name="最寄り路線名")
    walk_min = models.IntegerField(null=True, blank=True, verbose_name="駅徒歩分数")
    station_passenger_volume = models.IntegerField(null=True, blank=True, verbose_name="最寄り駅乗降客数")

    structure = models.CharField(max_length=16, blank=True, default="", verbose_name="構造カテゴリ (RC/SRC/S/W/other)")
    age_years = models.IntegerField(null=True, blank=True, verbose_name="築年数")
    units = models.IntegerField(null=True, blank=True, verbose_name="総戸数")
    land_area_m2 = models.FloatField(null=True, blank=True, verbose_name="土地面積 (㎡)")
    building_area_m2 = models.FloatField(null=True, blank=True, verbose_name="建物/専有面積 (㎡)")
    gross_yield_pct = models.FloatField(null=True, blank=True, verbose_name="掲載表面利回り (%)")
    annual_rent_man = models.FloatField(null=True, blank=True, verbose_name="年間想定賃料 (万円)")
    current_status = models.CharField(max_length=64, blank=True, default="", verbose_name="現況")

    predicted_price_man = models.FloatField(null=True, blank=True, verbose_name="理論予測価格 (万円)")
    p10_price_man = models.FloatField(null=True, blank=True, verbose_name="下限予測P10価格 (万円)")
    p10_discount_pct = models.FloatField(null=True, blank=True, verbose_name="P10下限比割安率 (%)")
    dcf_price_man = models.FloatField(null=True, blank=True, verbose_name="DCF理論価格 (万円)")
    dcf_breakdown_json = models.JSONField(
        null=True, blank=True, verbose_name="DCF 10年計算内訳 JSON（dcf_price_man とペア保存）"
    )
    expected_net_yield_pct = models.FloatField(null=True, blank=True, verbose_name="期待実質利回り (%)")
    sekisan_price_man = models.FloatField(null=True, blank=True, verbose_name="推定積算価格 (万円)")
    sekisan_ratio_pct = models.FloatField(null=True, blank=True, verbose_name="積算比率 (%)")
    land_sekisan_ratio_pct = models.FloatField(null=True, blank=True, verbose_name="土地積算比率 (%)")
    annual_cf_man = models.FloatField(null=True, blank=True, verbose_name="年間CF (万円)")
    dscr = models.FloatField(null=True, blank=True, verbose_name="DSCR")
    total_investment_score = models.FloatField(null=True, blank=True, verbose_name="総合投資スコア")
    investment_rating = models.CharField(max_length=10, blank=True, default="", verbose_name="AI投資レーティング")

    first_seen_at = models.DateTimeField(null=True, blank=True, verbose_name="初回取得日時")
    latest_price_changed_at = models.DateTimeField(null=True, blank=True, verbose_name="最新価格変更日時")
    days_on_market = models.IntegerField(null=True, blank=True, verbose_name="掲載日数")
    price_drop_count = models.IntegerField(default=0, verbose_name="値下げ回数")
    latest_price_drop_man = models.IntegerField(null=True, blank=True, verbose_name="直近値下げ額 (万円・負値)")
    is_published = models.BooleanField(default=True, verbose_name="公開中フラグ")
    delisted_at = models.DateTimeField(null=True, blank=True, verbose_name="掲載終了検知日時")

    is_slack_notified = models.BooleanField(default=False, verbose_name="Slack日次配信済みフラグ")
    slack_notified_at = models.DateTimeField(null=True, blank=True, verbose_name="Slack日次配信日時")
    recommendation_reason = models.CharField(max_length=255, blank=True, default="", verbose_name="日次ピックアップ理由")
    pickup_tracks = models.JSONField(default=list, blank=True, null=True, verbose_name="該当ピックアップトラック一覧")
    primary_pickup_track = models.CharField(max_length=32, blank=True, default="", verbose_name="主ピックアップトラック")
    is_site_pickup = models.BooleanField(default=False, verbose_name="サイト用ピックアップ対象フラグ")

    ai_evaluation_summary = models.TextField(blank=True, default="", verbose_name="AI総合評価サマリー")
    area_evaluation = models.TextField(blank=True, default="", verbose_name="エリア評価")
    station_evaluation = models.TextField(blank=True, default="", verbose_name="駅・立地評価")
    hazard_evaluation = models.TextField(blank=True, default="", verbose_name="ハザード評価")
    property_spec_evaluation = models.TextField(blank=True, default="", verbose_name="物件スペック評価")
    mansion_market_evaluation = models.TextField(blank=True, default="", verbose_name="マンション相場評価")
    highest_and_best_use = models.TextField(blank=True, default="", verbose_name="最有効使用提案")
    ai_positive_points = models.TextField(blank=True, default="", verbose_name="AIポジティブ評価ポイント")
    ai_negative_points = models.TextField(blank=True, default="", verbose_name="AIネガティブ評価ポイント")
    danchou_comment = models.TextField(blank=True, default="", verbose_name="団長総評コメント")

    is_anomaly = models.BooleanField(default=False, verbose_name="異常値隔離フラグ")
    anomaly_reason = models.CharField(max_length=255, blank=True, default="", verbose_name="異常値隔離理由")

    has_major_risk = models.BooleanField(default=False, verbose_name="重大法的/物理リスク有無")
    is_unbuildable = models.BooleanField(default=False, verbose_name="再建築不可フラグ")
    is_urbanization_control_area = models.BooleanField(default=False, verbose_name="市街化調整区域フラグ")
    is_leasehold = models.BooleanField(default=False, verbose_name="借地権フラグ")
    retaining_wall_risk = models.CharField(max_length=30, blank=True, default="none", verbose_name="擁壁リスク種別")
    road_width_est_m = models.FloatField(null=True, blank=True, verbose_name="推定前面道路幅員 (m)")
    is_psychological_defect = models.BooleanField(default=False, verbose_name="心理的瑕疵フラグ")
    is_as_is_condition = models.BooleanField(default=False, verbose_name="契約不適合免責フラグ")
    is_sublease = models.BooleanField(default=False, verbose_name="サブリース中フラグ")
    renovation_budget_tier = models.CharField(max_length=30, blank=True, default="tier_medium", verbose_name="想定リフォーム規模")

    synced_at = models.DateTimeField(auto_now=True, verbose_name="最終同期日時")

    class Meta:
        db_table = "viewer_active_property"
        verbose_name = "ビューワー1ヶ月アクティブ物件"
        verbose_name_plural = "ビューワー1ヶ月アクティブ物件"
        indexes = [  # noqa: RUF012
            models.Index(
                fields=[
                    "is_anomaly",
                    "is_site_pickup",
                    "is_slack_notified",
                    "slack_notified_at",
                    "total_investment_score",
                ],
                name="vap_daily_picks_idx",
            ),
            models.Index(
                fields=["is_anomaly", "total_investment_score"],
                name="vap_score_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"ViewerActive(eval={self.evaluation_id}, {self.prefecture}{self.city}, {self.price_man}万, anom={self.is_anomaly})"


VERBOSE_USER_EMAIL = "ユーザーメールアドレス"
VERBOSE_USER_ID = "ユーザー識別ID (firebase_uid)"
VERBOSE_VIEWER_USER = "ビューワーユーザー"


class ViewerUser(models.Model):
    """EstateScope 認証済みユーザー正本（Firebase UID 主キー・メール任意）。"""

    ROLE_CHOICES = (
        ("member", "一般会員"),
        ("owner", "オーナー"),
    )
    STATUS_CHOICES = (
        ("active", "有効"),
        ("deleted", "退会済み"),
    )

    id = models.CharField(max_length=128, primary_key=True, verbose_name=VERBOSE_USER_ID)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="member", verbose_name="ロール")
    email = models.CharField(max_length=254, blank=True, default="", db_index=True, verbose_name=VERBOSE_USER_EMAIL)
    display_name = models.CharField(max_length=120, blank=True, default="", verbose_name="表示名")
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="active",
        db_index=True,
        verbose_name="アカウント状態",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新日時")
    deleted_at = models.DateTimeField(null=True, blank=True, verbose_name="退会日時")

    class Meta:
        db_table = "viewer_user"
        verbose_name = VERBOSE_VIEWER_USER
        verbose_name_plural = VERBOSE_VIEWER_USER

    def __str__(self) -> str:
        return f"ViewerUser({self.id}, role={self.role}, status={self.status})"


class ViewerUserIdentity(models.Model):
    """外部ログインプロバイダ（Google / LINE / Apple）と ViewerUser の紐付けテーブル。"""

    PROVIDER_CHOICES = (
        ("google", "Google"),
        ("line", "LINE"),
        ("apple", "Apple"),
    )

    user = models.ForeignKey(
        ViewerUser,
        on_delete=models.CASCADE,
        related_name="identities",
        verbose_name=VERBOSE_VIEWER_USER,
    )
    provider = models.CharField(max_length=32, choices=PROVIDER_CHOICES, verbose_name="認証プロバイダ")
    provider_sub = models.CharField(max_length=255, verbose_name="プロバイダ固有不変ID")
    provider_email = models.CharField(max_length=254, blank=True, default="", verbose_name="プロバイダメール")
    linked_at = models.DateTimeField(auto_now_add=True, verbose_name="連携日時")

    class Meta:
        db_table = "viewer_user_identity"
        verbose_name = "外部認証プロバイダ連携"
        verbose_name_plural = "外部認証プロバイダ連携"
        unique_together = ("provider", "provider_sub")

    def __str__(self) -> str:
        return f"ViewerUserIdentity({self.provider}:{self.provider_sub} -> {self.user_id})"


class ViewerSearchProfile(models.Model):
    """ユーザー別の事前条件3点セット（物件制約・融資/税務前提・合格ライン）永続化モデル。"""

    user_id = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name=VERBOSE_USER_ID)
    user_email = models.CharField(
        max_length=254, blank=True, default="", db_index=True, verbose_name=VERBOSE_USER_EMAIL
    )
    name = models.CharField(max_length=100, verbose_name="プロファイル名")
    is_default = models.BooleanField(default=False, verbose_name="デフォルトプロファイルフラグ")
    constraints_json = models.JSONField(default=dict, blank=True, verbose_name="物件制約条件JSON")
    financing_json = models.JSONField(default=dict, blank=True, verbose_name="融資・税務前提JSON")
    criteria_json = models.JSONField(default=dict, blank=True, verbose_name="合格ラインJSON")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新日時")

    class Meta:
        db_table = "viewer_search_profile"
        verbose_name = "投資家事前条件プロファイル"
        verbose_name_plural = "投資家事前条件プロファイル"
        indexes = [  # noqa: RUF012
            models.Index(fields=["user_email", "is_default"], name="vsp_user_default_idx"),
            models.Index(fields=["user_id", "is_default"], name="vsp_uid_default_idx"),
        ]

    def __str__(self) -> str:
        return f"ViewerSearchProfile({self.user_id or self.user_email}: {self.name})"


class ViewerPropertyTriage(models.Model):
    """ユーザー別の物件仕分け状態（未確認/検討中/値下げ待ち/見送り＋理由＋目標指値）。"""

    STATUS_CHOICES = (
        ("unreviewed", "未確認"),
        ("shortlisted", "検討中"),
        ("watching", "値下げ待ち"),
        ("passed", "見送り"),
    )
    BRIEF_STATUS_CHOICES = (
        ("not_started", "未生成"),
        ("queued", "生成待ち"),
        ("ready", "生成完了"),
        ("failed", "生成失敗"),
    )

    user_id = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name=VERBOSE_USER_ID)
    user_email = models.CharField(
        max_length=254, blank=True, default="", db_index=True, verbose_name=VERBOSE_USER_EMAIL
    )
    evaluation = models.ForeignKey(
        PropertyEvaluation,
        on_delete=models.CASCADE,
        related_name="viewer_triages",
        verbose_name="対象評価レコード",
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="unreviewed",
        db_index=True,
        verbose_name="仕分けステータス",
    )
    pass_reason = models.CharField(max_length=50, blank=True, default="", verbose_name="見送り理由コード")
    pass_reason_memo = models.TextField(blank=True, default="", verbose_name="見送り理由補足")
    target_bid_price_man = models.IntegerField(null=True, blank=True, verbose_name="目標指値価格 (万円)")
    reappear_price_man = models.IntegerField(null=True, blank=True, verbose_name="見送り再浮上価格 (万円)")
    brief_status = models.CharField(
        max_length=20,
        choices=BRIEF_STATUS_CHOICES,
        default="not_started",
        verbose_name="AI審査ブリーフ生成状態",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新日時")

    class Meta:
        db_table = "viewer_property_triage"
        verbose_name = "物件仕分け状態"
        verbose_name_plural = "物件仕分け状態"
        unique_together = ("user_id", "evaluation")
        indexes = [  # noqa: RUF012
            models.Index(fields=["user_email", "status", "updated_at"], name="vpt_user_status_upd_idx"),
            models.Index(fields=["user_id", "status", "updated_at"], name="vpt_uid_status_upd_idx"),
        ]

    def __str__(self) -> str:
        return f"ViewerTriage({self.user_id or self.user_email}, eval={self.evaluation_id}, {self.status})"


class ViewerPropertyNote(models.Model):
    """ユーザー別の仲介回答・現地確認・銀行相談メモログ。"""

    CATEGORY_CHOICES = (
        ("broker_reply", "仲介回答"),
        ("site_visit", "現地確認"),
        ("bank_consult", "銀行相談"),
        ("general", "一般メモ"),
    )

    user_id = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name=VERBOSE_USER_ID)
    user_email = models.CharField(
        max_length=254, blank=True, default="", db_index=True, verbose_name=VERBOSE_USER_EMAIL
    )
    evaluation = models.ForeignKey(
        PropertyEvaluation,
        on_delete=models.CASCADE,
        related_name="viewer_notes",
        verbose_name="対象評価レコード",
    )
    category = models.CharField(
        max_length=20,
        choices=CATEGORY_CHOICES,
        default="general",
        verbose_name="メモ種別",
    )
    body = models.TextField(verbose_name="メモ本文")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")

    class Meta:
        db_table = "viewer_property_note"
        verbose_name = "物件メモ"
        verbose_name_plural = "物件メモ"
        indexes = [  # noqa: RUF012
            models.Index(fields=["user_email", "evaluation", "created_at"], name="vpn_user_eval_dt_idx"),
            models.Index(fields=["user_id", "evaluation", "created_at"], name="vpn_uid_eval_dt_idx"),
        ]

    def __str__(self) -> str:
        return f"ViewerNote({self.user_id or self.user_email}, eval={self.evaluation_id}, {self.category})"
