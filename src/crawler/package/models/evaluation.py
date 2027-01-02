import math

from django.db import models

_VERBOSE_PROPERTY_URL = "物件URL"


class MunicipalPotential(models.Model):
    """
    自治体（市区町村）ごとのポテンシャル統計マスタ
    """
    prefecture = models.CharField(max_length=100, verbose_name="都道府県")
    city = models.CharField(max_length=100, verbose_name="市区町村")
    population_growth_rate = models.DecimalField(max_digits=5, decimal_places=2, verbose_name="人口増減率（％）")
    average_income = models.IntegerField(verbose_name="1人あたり平均所得（千円）")
    total_population = models.IntegerField(null=True, blank=True, verbose_name="総人口（人）")
    income_growth_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="所得変動率（％）")
    population_density = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True, verbose_name="人口密度（人/㎢）")

    class Meta:
        db_table = 'municipal_potential'
        unique_together = ('prefecture', 'city')
        verbose_name = "自治体ポテンシャルマスタ"
        verbose_name_plural = "自治体ポテンシャルマスタ"

    def __str__(self):
        pop_str = f", 人口: {self.total_population}人" if self.total_population else ""
        dens_str = f", 密度: {self.population_density}人/㎢" if self.population_density else ""
        return f"{self.prefecture}{self.city} (所得: {self.average_income}千円, 人口増減: {self.population_growth_rate}%{pop_str}{dens_str})"


class StationPotential(models.Model):
    """
    駅ごとのポテンシャル統計マスタ
    """
    station_name = models.CharField(max_length=100, db_index=True, verbose_name="駅名")
    railway_line = models.CharField(max_length=100, verbose_name="路線名")
    passenger_volume = models.IntegerField(verbose_name="1日平均乗乗降客数")

    class Meta:
        db_table = 'station_potential'
        unique_together = ('station_name', 'railway_line')
        verbose_name = "駅ポテンシャルマスタ"
        verbose_name_plural = "駅ポテンシャルマスタ"

    def __str__(self):
        return f"{self.railway_line} {self.station_name}駅 (乗降客数: {self.passenger_volume}人/日)"


class MacroEconomicIndex(models.Model):
    """
    マクロ経済・時系列統計マスタ
    物件掲載年月（YYYY-MM）に連動して相場環境指標を供給する
    """
    year_month = models.CharField(max_length=7, unique=True, db_index=True, verbose_name="対象年月 (YYYY-MM)")
    repi_mansion = models.FloatField(null=True, blank=True, verbose_name="国交省 不動産価格指数(マンション)")
    repi_kodate = models.FloatField(null=True, blank=True, verbose_name="国交省 不動産価格指数(戸建)")
    repi_tochi = models.FloatField(null=True, blank=True, verbose_name="国交省 不動産価格指数(住宅地)")
    jgb_10y_yield = models.FloatField(null=True, blank=True, verbose_name="新発10年物国債利回り (%)")
    mortgage_fixed_rate = models.FloatField(null=True, blank=True, verbose_name="フラット35等固定金利基準 (%)")
    nikkei_225 = models.FloatField(null=True, blank=True, verbose_name="日経平均株価月末終値 (円)")
    tse_reit_index = models.FloatField(null=True, blank=True, verbose_name="東証REIT指数月末終値 (pt)")
    construction_cost_index = models.FloatField(null=True, blank=True, verbose_name="建設物価指数(RC/住宅)")
    cpi_core = models.FloatField(null=True, blank=True, verbose_name="消費者物価指数コア(2020年=100)")

    class Meta:
        db_table = 'macro_economic_index'
        verbose_name = "マクロ経済指標マスタ"
        verbose_name_plural = "マクロ経済指標マスタ"

    def __str__(self):
        return f"MacroEconomicIndex({self.year_month}: マンション指数={self.repi_mansion}, 10年国債={self.jgb_10y_yield}%, 日経={self.nikkei_225})"



class PropertyEvaluation(models.Model):
    """
    物件共通評価モデル
    各社の物件テーブルに 1:1 またはポリモーフィックに紐づく評価・機械学習予測メタデータ
    """
    company = models.CharField(max_length=50, db_index=True, verbose_name="不動産会社コード")
    property_type = models.CharField(max_length=50, db_index=True, verbose_name="物件種別")
    property_id = models.IntegerField(db_index=True, verbose_name="元テーブルレコードID")
    property_url = models.CharField(max_length=500, unique=True, db_index=True, verbose_name=_VERBOSE_PROPERTY_URL)

    # 一次スクリーニング（画像なし機械学習予測 ＆ P10下限予測・不確実性指標）
    first_stage_predicted_price = models.DecimalField(
        max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="一次予測理論価格"
    )
    first_stage_p10_price = models.DecimalField(
        max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="一次予測下限P10価格"
    )
    prediction_uncertainty_ratio = models.FloatField(
        null=True, blank=True, verbose_name="予測不確実性比率"
    )
    is_first_stage_passed = models.BooleanField(default=False, verbose_name="一次スクリーニング合格フラグ")

    # 二次スクリーニング（画像解析を含む精密機械学習予測）
    second_stage_predicted_price = models.DecimalField(
        max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="二次予測理論価格"
    )
    interior_score = models.FloatField(null=True, blank=True, verbose_name="内装クオリティスコア (1.0-5.0)")
    layout_score = models.FloatField(null=True, blank=True, verbose_name="間取り評価スコア (1.0-5.0)")
    investment_score = models.FloatField(null=True, blank=True, verbose_name="投資価値スコア (0-100)")

    # 借地権・地代負債評価項目
    monthly_land_rent = models.IntegerField(null=True, blank=True, verbose_name="月額地代 (数値・円)")
    land_rent_liability = models.DecimalField(
        max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="地代負債現在価値 (万円)"
    )

    # 融資・収支シミュレーション評価項目
    estimated_sekisan_price = models.DecimalField(
        max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="推定積算価格"
    )
    net_operating_income = models.DecimalField(
        max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="ネット営業純利益 (NOI)"
    )
    debt_service = models.DecimalField(
        max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="年間元利金返済額 (ADS)"
    )
    cash_flow = models.DecimalField(
        max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="年間手残りキャッシュフロー"
    )
    dscr = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True, verbose_name="債務サービスカバー率 (DSCR)"
    )
    coc_return = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True, verbose_name="自己資金配当率 (CoC)"
    )
    sekisan_ratio = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True, verbose_name="積算価格比率"
    )
    cashflow_score = models.FloatField(null=True, blank=True, verbose_name="キャッシュフロースコア (0-100)")
    finance_score = models.FloatField(null=True, blank=True, verbose_name="融資適合性スコア (0-100)")
    total_investment_score = models.FloatField(null=True, blank=True, verbose_name="総合投資スコア (0-100)")

    # 期待表面/実質利回り ＆ 10年保有DCF理論価格評価項目 (Issue #1349, AI不使用)
    expected_gross_yield = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="期待表面利回り (%)"
    )
    expected_net_yield = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="期待実質利回り / NCF Cap Rate (%)"
    )
    estimated_annual_rent = models.BigIntegerField(
        null=True, blank=True, verbose_name="推定適正年間賃料 (円/年)"
    )
    dcf_theoretical_price = models.BigIntegerField(
        null=True, blank=True, verbose_name="10年DCF逆算理論価格 (万円)"
    )

    # 土地形状・外観メンテナンス画像解析項目
    plot_shape_type = models.CharField(
        max_length=30,
        default='unknown',
        choices=[
            ('regular', '整形地'),
            ('irregular', '不整形地'),
            ('flagpole', '旗竿地'),
            ('unknown', '判定不能')
        ],
        verbose_name="土地の形状"
    )
    plot_shape_description = models.TextField(default="", blank=True, verbose_name="土地の形状に関する説明・コメント")
    maintenance_score = models.FloatField(null=True, blank=True, verbose_name="外観メンテナンス状態スコア (1.0-5.0)")
    maintenance_comment = models.TextField(default="", blank=True, verbose_name="外観メンテナンス評価コメント")

    # 土地形状・公的評価指標 (Gemini Vision + plot_shape_analyzer)
    shadow_area_ratio = models.FloatField(null=True, blank=True, verbose_name="かげ地割合 (0.0-1.0)")
    frontage_length_est = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="推定間口長 (m)")
    road_width_est = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name="推定前面道路幅員 (m)")
    passage_width = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name="旗竿地通路幅 (m)")
    shape_score_100 = models.FloatField(null=True, blank=True, verbose_name="総合画地幾何スコア (0-100点)")
    nta_irregular_discount = models.FloatField(null=True, blank=True, verbose_name="国税庁不整形地補正率")

    # プロ買い付け目線コスト・リスク予測項目 (Gemini Vision)
    retaining_wall_risk = models.CharField(
        max_length=30,
        default='none',
        choices=[
            ('none', '擁壁なし/平坦'),
            ('rc_legal', '適法RC擁壁'),
            ('stone_masonry', '間知石/玉石積み'),
            ('two_tier_illegal', '二段擁壁/危険擁壁')
        ],
        verbose_name="擁壁リスク種別"
    )
    ground_elevation_diff_m = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name="道路宅地高低差 (m)")
    demolition_difficulty = models.CharField(
        max_length=20,
        default='medium',
        choices=[
            ('low', '容易 (重機進入容易)'),
            ('medium', '通常'),
            ('high', '困難 (狭小手壊し要)')
        ],
        verbose_name="解体・重機進入難易度"
    )
    utility_pole_risk = models.CharField(
        max_length=20,
        default='none',
        choices=[
            ('none', 'なし'),
            ('pole', '敷地内電柱あり'),
            ('guy_wire', '黄色支線あり')
        ],
        verbose_name="敷地内電柱・支線リスク"
    )
    foundation_crack_risk = models.BooleanField(null=True, blank=True, verbose_name="基礎構造クラック有無")
    water_leak_risk = models.BooleanField(null=True, blank=True, verbose_name="軒天・漏水サイン有無")
    stair_steepness = models.CharField(
        max_length=20,
        default='unknown',
        choices=[
            ('normal', '通常勾配'),
            ('steep', '急勾配 (昭和階段)'),
            ('unknown', '不明')
        ],
        verbose_name="階段勾配"
    )
    indoor_washing_machine_space = models.CharField(
        max_length=20,
        default='unknown',
        choices=[
            ('indoor', '室内'),
            ('outdoor', '外置き (バルコニー等)'),
            ('unknown', '不明')
        ],
        verbose_name="洗濯機置場"
    )
    exposed_pipes_risk = models.BooleanField(null=True, blank=True, verbose_name="露出老朽化配管サイン有無")
    renovation_budget_tier = models.CharField(
        max_length=30,
        default='tier_medium',
        choices=[
            ('tier_none', '不要 (0円/美室)'),
            ('tier_light', '軽微 (〜100万円/表層)'),
            ('tier_medium', '標準 (〜300万円/水回り一部)'),
            ('tier_heavy', '大規模 (〜600万円/水回り全交換)'),
            ('tier_full', 'フルリノベ (1000万円超/スケルトン)')
        ],
        verbose_name="想定リフォーム費用規模"
    )
    visual_extended_attributes = models.JSONField(
        default=dict,
        blank=True,
        null=True,
        verbose_name="拡張視覚リスク属性(JSON)",
    )

    # テキストスクレイピング由来プロ目線リスクフラグ
    is_psychological_defect = models.BooleanField(default=False, verbose_name="心理的瑕疵フラグ")
    is_as_is_condition = models.BooleanField(default=False, verbose_name="契約不適合免責フラグ")
    is_boundary_unspecified = models.BooleanField(default=False, verbose_name="境界非明示フラグ")
    is_unbuildable = models.BooleanField(default=False, verbose_name="再建築不可フラグ")
    is_urbanization_control_area = models.BooleanField(default=False, verbose_name="市街化調整区域フラグ")
    has_private_road_burden = models.BooleanField(default=False, verbose_name="私道負担・持分なしフラグ")
    is_sublease = models.BooleanField(default=False, verbose_name="サブリース中フラグ")
    bath_type = models.CharField(max_length=20, default='unknown', verbose_name="浴室種別")
    gas_type = models.CharField(max_length=20, default='unknown', verbose_name="ガス種別")
    sewage_type = models.CharField(max_length=20, default='unknown', verbose_name="下水種別")
    has_elevator = models.BooleanField(null=True, blank=True, verbose_name="エレベーター有無")
    is_stair_only_3f_plus = models.BooleanField(null=True, blank=True, verbose_name="3階以上階段物件フラグ")
    is_old_earthquake_standard = models.BooleanField(null=True, blank=True, verbose_name="旧耐震基準判定")

    # 解析ステータス・制御
    analysis_status = models.CharField(
        max_length=30,
        default='pending',
        choices=[
            ('pending', '解析待ち'),
            ('processing', '解析中'),
            ('completed', '解析完了'),
            ('skipped_by_budget', '予算上限スキップ'),
            ('failed', '解析失敗')
        ],
        verbose_name="画像解析ステータス"
    )
    analyzed_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="解析実行日時")
    is_slack_notified = models.BooleanField(default=False, db_index=True, verbose_name="Slack通知済みフラグ")
    slack_notified_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="Slack日次配信日時")
    recommendation_reason = models.CharField(max_length=255, blank=True, default="", verbose_name="日次ピックアップ理由")
    pickup_tracks = models.JSONField(default=list, blank=True, null=True, verbose_name="該当ピックアップトラック一覧")
    primary_pickup_track = models.CharField(
        max_length=32, blank=True, default="", db_index=True, verbose_name="主ピックアップトラック"
    )
    duplicate_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='duplicates', verbose_name="名寄せ先親評価レコード")

    # 公開ステータス管理 (Issue #665)
    is_published = models.BooleanField(default=True, db_index=True, verbose_name="公開中フラグ")
    delisted_at = models.DateTimeField(null=True, blank=True, verbose_name="掲載終了検知日時")

    # Auto-Heal・パーサー改修 ＆ 再クローリング連携フラグ (Issue #665, #1410)
    HEAL_STATUS_CHOICES = (
        ("healthy", "正常"),
        ("detected", "異常検知・修復待ち"),
        ("heal_requested", "Auto-Heal指示発報済み"),
        ("ready_for_recrawl", "パーサー修正デプロイ済み・再取得待ち"),
        ("recrawled_pending_ml", "再取得完了・ML再推論待ち"),
        ("source_data_invalid", "元サイト掲載情報不備（パーサー正常）"),
    )
    needs_parser_fix = models.BooleanField(default=False, db_index=True, verbose_name="パーサー改修必要フラグ")
    needs_recrawl = models.BooleanField(default=False, db_index=True, verbose_name="再クローリング対象フラグ")
    data_quality_issue = models.TextField(blank=True, default="", verbose_name="データ不正・欠損理由")
    heal_status = models.CharField(
        max_length=30,
        default="healthy",
        choices=HEAL_STATUS_CHOICES,
        db_index=True,
        verbose_name="自律治癒ステータス",
    )
    failed_git_sha = models.CharField(
        max_length=40,
        blank=True,
        default="",
        db_index=True,
        verbose_name="異常検知時Git SHA",
    )
    recrawl_attempts = models.IntegerField(
        default=0,
        verbose_name="再クローリング試行回数",
    )
    last_recrawled_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="最終再クローリング日時",
    )
    last_detail_fetched_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="詳細ページ最終取得日時",
    )

    # プロフェッショナル鑑定 ＆ 狼旅団団長RAG定性評価 (Issue #1175, #1197)
    ai_evaluation_summary = models.TextField(blank=True, default="", verbose_name="AI総合査定サマリー")
    area_evaluation = models.TextField(blank=True, default="", verbose_name="地域・需給評価")
    station_evaluation = models.TextField(blank=True, default="", verbose_name="駅力・交通アクセス評価")
    hazard_evaluation = models.TextField(blank=True, default="", verbose_name="防災・地盤・ハザード評価")
    property_spec_evaluation = models.TextField(blank=True, default="", verbose_name="物件スペック・価格歪み分析")
    mansion_market_evaluation = models.TextField(blank=True, default="", verbose_name="マンションレビュー過去取引事例・相場分析")
    highest_and_best_use = models.TextField(blank=True, default="", verbose_name="最有効使用・容積余力分析")
    danchou_comment = models.TextField(blank=True, default="", verbose_name="元祖狼旅団団長実戦講評")
    ai_positive_points = models.TextField(blank=True, default="", verbose_name="高評価ポイント")
    ai_negative_points = models.TextField(blank=True, default="", verbose_name="留意・リスクポイント")
    far_slack_ratio = models.FloatField(null=True, blank=True, verbose_name="未消化容積率（%）")
    investment_rating = models.CharField(max_length=10, blank=True, default="", verbose_name="総合投資レーティング")

    # 永続SSOT統合属性 ＆ 1ヶ月ホット層判定タイムスタンプ (Issue #2671 Phase 1, 新規インデックス追加ゼロ)
    first_seen_at = models.DateTimeField(null=True, blank=True, verbose_name="初回取得日時")
    latest_price_changed_at = models.DateTimeField(null=True, blank=True, verbose_name="最新価格変更日時")
    property_name = models.CharField(max_length=255, blank=True, default="", verbose_name="物件名")
    price_man = models.IntegerField(null=True, blank=True, verbose_name="売出価格（万円）")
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
    p10_discount_pct = models.FloatField(null=True, blank=True, verbose_name="P10下限比割安率 (%)")
    land_sekisan_ratio_pct = models.FloatField(null=True, blank=True, verbose_name="土地積算比率 (%)")
    days_on_market = models.IntegerField(null=True, blank=True, verbose_name="掲載日数")
    price_drop_count = models.IntegerField(default=0, verbose_name="値下げ回数")
    latest_price_drop_man = models.IntegerField(null=True, blank=True, verbose_name="直近値下げ額 (万円・負値)")
    is_leasehold = models.BooleanField(default=False, verbose_name="借地権フラグ")
    is_anomaly = models.BooleanField(default=False, verbose_name="異常値隔離フラグ")
    anomaly_reason = models.CharField(max_length=255, blank=True, default="", verbose_name="異常値隔離理由")
    has_major_risk = models.BooleanField(default=False, verbose_name="重大法的/物理リスク有無")

    class Meta:
        db_table = 'property_evaluation'
        verbose_name = "物件評価データ"
        verbose_name_plural = "物件評価データ"

    @staticmethod
    def _coerce_non_null_str(value, default: str) -> str:
        return default if value is None else str(value)

    @staticmethod
    def _clamp_decimal_float(value, lo: float, hi: float):
        if value is None or isinstance(value, bool):
            return None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(num):
            return None
        return round(max(lo, min(hi, num)), 2)

    def update_from_gemini(self, analysis_res: dict) -> None:
        """Gemini画像解析結果辞書から土地幾何指標およびプロ目線リスクを安全に反映する。"""
        self.plot_shape_type = self._coerce_non_null_str(
            analysis_res.get('plot_shape_type'), 'unknown'
        )[:30]
        self.plot_shape_description = self._coerce_non_null_str(
            analysis_res.get('plot_shape_description'), ''
        )
        self.maintenance_score = analysis_res.get('maintenance_score')
        self.maintenance_comment = self._coerce_non_null_str(
            analysis_res.get('maintenance_comment'), ''
        )
        self.shadow_area_ratio = analysis_res.get('shadow_area_ratio')
        self.frontage_length_est = self._clamp_decimal_float(
            analysis_res.get('frontage_length_est'), 0.0, 999.99
        )
        self.road_width_est = self._clamp_decimal_float(
            analysis_res.get('road_width_est'), 0.0, 99.99
        )
        self.passage_width = self._clamp_decimal_float(
            analysis_res.get('passage_width'), 0.0, 99.99
        )
        self.shape_score_100 = analysis_res.get('shape_score_100')
        self.nta_irregular_discount = analysis_res.get('nta_irregular_discount')
        self.retaining_wall_risk = self._coerce_non_null_str(
            analysis_res.get('retaining_wall_risk'), 'none'
        )[:30]
        self.ground_elevation_diff_m = self._clamp_decimal_float(
            analysis_res.get('ground_elevation_diff_m'), -99.99, 99.99
        )
        self.demolition_difficulty = self._coerce_non_null_str(
            analysis_res.get('demolition_difficulty'), 'medium'
        )[:20]
        self.utility_pole_risk = self._coerce_non_null_str(
            analysis_res.get('utility_pole_risk'), 'none'
        )[:20]
        self.foundation_crack_risk = analysis_res.get('foundation_crack_risk')
        self.water_leak_risk = analysis_res.get('water_leak_risk')
        self.stair_steepness = self._coerce_non_null_str(
            analysis_res.get('stair_steepness'), 'unknown'
        )[:20]
        self.indoor_washing_machine_space = self._coerce_non_null_str(
            analysis_res.get('indoor_washing_machine_space'), 'unknown'
        )[:20]
        self.exposed_pipes_risk = analysis_res.get('exposed_pipes_risk')
        self.renovation_budget_tier = (
            self._coerce_non_null_str(analysis_res.get('renovation_budget_tier'), 'unknown')
            or 'unknown'
        )[:30]
        ext_attrs = analysis_res.get('visual_extended_attributes')
        if isinstance(ext_attrs, dict):
            existing = (
                dict(self.visual_extended_attributes)
                if isinstance(self.visual_extended_attributes, dict)
                else {}
            )
            existing.update(ext_attrs)
            self.visual_extended_attributes = existing

    def apply_image_analysis(self, analysis_res: dict) -> None:
        """統合画像解析結果（interior/layout スコア＋14基本項目＋14拡張属性）を反映する。"""
        if not isinstance(analysis_res, dict):
            return
        interior = analysis_res.get("interior_score")
        if interior is not None:
            self.interior_score = interior
        layout = analysis_res.get("layout_score")
        if layout is not None:
            self.layout_score = layout
        self.update_from_gemini(analysis_res)

    def __str__(self):
        return f"[{self.company}/{self.property_type}] URL: {self.property_url} (一次合格: {self.is_first_stage_passed}, ステータス: {self.analysis_status})"


IMAGE_AI_LABEL_CHOICES = [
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
]


class PropertyImage(models.Model):
    """
    クレンジング済み物件画像モデル
    PropertyEvaluationに対して 1:N で紐づく
    """
    evaluation = models.ForeignKey(
        PropertyEvaluation,
        on_delete=models.CASCADE,
        related_name='images',
        verbose_name="物件評価"
    )
    image_url = models.CharField(max_length=1000, verbose_name="画像URL")
    local_path = models.CharField(max_length=500, default="", blank=True, verbose_name="ローカル保存パス")
    category = models.CharField(
        max_length=50,
        choices=[
            ('layout', '間取り図'),
            ('plot_plan', '区画図・敷地配置図'),
            ('exterior', '外観'),
            ('interior', '内装')
        ],
        verbose_name="画像カテゴリ"
    )
    ai_label = models.CharField(
        max_length=50,
        choices=IMAGE_AI_LABEL_CHOICES,
        blank=True,
        default="",
        db_index=True,
        verbose_name="AI詳細画像ラベル",
    )
    ai_label_confidence = models.FloatField(
        null=True,
        blank=True,
        verbose_name="AIラベル信頼度",
    )
    ai_labeled_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="AIラベリング日時",
    )
    ai_label_model = models.CharField(
        max_length=64,
        blank=True,
        default="",
        verbose_name="AIラベリングモデル",
    )
    is_cleaned = models.BooleanField(default=True, verbose_name="クレンジングフラグ")

    class Meta:
        db_table = 'property_image'
        verbose_name = "クレンジング画像"
        verbose_name_plural = "クレンジング画像"

    def __str__(self):
        return f"{self.category} - {self.image_url}"


class PropertyImageSource(models.Model):
    """
    全サイト共通・クロール時の画像 URL 配列軽量キャッシュ (Issue #2809)。
    詳細 HTML パース時にダウンロードせず URL 配列のみ保存し、
    後段の画像取得（即時リコメンドレーン / Batch 学習レーン）で HTML 再取得を不要化する。
    """

    property_url = models.CharField(max_length=500, unique=True, verbose_name=_VERBOSE_PROPERTY_URL)
    company = models.CharField(max_length=50, blank=True, default="", db_index=True, verbose_name="会社コード")
    property_type = models.CharField(max_length=50, blank=True, default="", db_index=True, verbose_name="物件種別")
    image_urls = models.JSONField(default=list, blank=True, verbose_name="クレンジング済み画像URL一覧")
    image_count = models.IntegerField(default=0, verbose_name="画像枚数")
    updated_at = models.DateTimeField(auto_now=True, db_index=True, verbose_name="更新日時")

    class Meta:
        db_table = "property_image_source"
        verbose_name = "物件画像URLキャッシュ"
        verbose_name_plural = "物件画像URLキャッシュ"

    def __str__(self):
        return f"{self.company}/{self.property_type} ({self.image_count} imgs) - {self.property_url}"


class LandPricePotential(models.Model):
    """
    市区町村別の平均公示地価マスタ（地価・相場トレンドデータ）
    """
    prefecture = models.CharField(max_length=100, verbose_name="都道府県")
    city = models.CharField(max_length=100, verbose_name="市区町村")
    average_land_price = models.IntegerField(verbose_name="平均公示地価（円/㎡）")
    estimated_rosenka_price = models.IntegerField(null=True, blank=True, verbose_name="推定相続税路線価（円/㎡）")
    estimated_fixed_asset_price = models.IntegerField(null=True, blank=True, verbose_name="推定固定資産税評価価格（円/㎡）")
    land_price_growth_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="地価変動率（％）")
    land_use = models.CharField(
        max_length=50,
        choices=[
            ('residential', '住宅地'),
            ('commercial', '商業地')
        ],
        verbose_name="用途区分"
    )

    class Meta:
        db_table = 'land_price_potential'
        unique_together = ('prefecture', 'city', 'land_use')
        verbose_name = "平均地価マスタ"
        verbose_name_plural = "平均地価マスタ"

    def __str__(self):
        trend = f", 変動率: {self.land_price_growth_rate}%" if self.land_price_growth_rate else ""
        return f"{self.prefecture}{self.city} ({self.get_land_use_display()}: {self.average_land_price}円/㎡{trend})"


_VERBOSE_UPDATED_AT = "最終同期日時"


class LandPricePointPotential(models.Model):
    """
    国土交通省 地価公示（L01）・都道府県地価調査（L02）の個別地点座標・ミクロ地価マスタ (Issue #1360)
    """
    point_code = models.CharField(max_length=100, unique=True, db_index=True, verbose_name="地点識別コード")
    survey_type = models.CharField(max_length=10, default="L01", db_index=True, verbose_name="調査区分 (L01/L02)")
    prefecture = models.CharField(max_length=100, db_index=True, verbose_name="都道府県")
    city = models.CharField(max_length=100, db_index=True, verbose_name="市区町村")
    chome_key = models.CharField(max_length=150, blank=True, default="", db_index=True, verbose_name="正規化町丁目キー")
    latitude = models.FloatField(verbose_name="緯度")
    longitude = models.FloatField(verbose_name="経度")
    land_price = models.IntegerField(verbose_name="地点地価（円/㎡）")
    growth_rate = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name="対前年変動率（％）")
    land_use = models.CharField(
        max_length=50,
        choices=[("residential", "住宅地"), ("commercial", "商業地")],
        default="residential",
        db_index=True,
        verbose_name="用途区分",
    )
    zone_name = models.CharField(max_length=100, blank=True, default="", verbose_name="用途地域")
    road_width = models.FloatField(null=True, blank=True, verbose_name="前面道路幅員（m）")
    station_name = models.CharField(max_length=100, blank=True, default="", db_index=True, verbose_name="最寄駅名")
    station_distance_m = models.IntegerField(null=True, blank=True, verbose_name="最寄駅距離（m）")
    has_gas = models.BooleanField(default=True, verbose_name="ガス供給有無")
    has_water = models.BooleanField(default=True, verbose_name="上水道有無")
    has_sewer = models.BooleanField(default=True, verbose_name="下水道有無")
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_VERBOSE_UPDATED_AT)

    class Meta:
        db_table = "land_price_point_potential"
        verbose_name = "地点別公示・基準地価マスタ"
        verbose_name_plural = "地点別公示・基準地価マスタ"

    def __str__(self):
        return f"{self.point_code} {self.chome_key or (self.prefecture + self.city)}: {self.land_price}円/㎡"


class HazardMapPotential(models.Model):
    """
    市区町村ごとのハザードマップ（浸水・土砂災害・津波・レッドゾーン・液状化リスク）統計マスタ
    """
    prefecture = models.CharField(max_length=100, verbose_name="都道府県")
    city = models.CharField(max_length=100, verbose_name="市区町村")
    flood_risk_level = models.IntegerField(default=0, verbose_name="浸水リスクレベル (0:低 - 4:極めて高)")
    landslide_risk_level = models.IntegerField(default=0, verbose_name="土砂災害リスクレベル (0:無 - 2:高)")
    tsunami_risk_level = models.IntegerField(default=0, verbose_name="津波浸水リスクレベル (0:無 - 3:高)")
    red_zone_landslide_flag = models.IntegerField(
        default=0, verbose_name="土砂災害特別警戒区域(レッドゾーン)リスク (0/1)"
    )
    liquefaction_risk_level = models.IntegerField(default=0, verbose_name="液状化リスクレベル (0:低 - 3:高)")

    class Meta:
        db_table = 'hazard_map_potential'
        unique_together = ('prefecture', 'city')
        verbose_name = "ハザードマップ統計マスタ"
        verbose_name_plural = "ハザードマップ統計マスタ"

    def __str__(self):
        return (
            f"{self.prefecture}{self.city} (浸水: {self.flood_risk_level}, "
            f"土砂: {self.landslide_risk_level}, 津波: {self.tsunami_risk_level}, "
            f"液状化: {self.liquefaction_risk_level})"
        )


class UrbanPlanningZonePotential(models.Model):
    """
    用途地域ごとの容積率・建ぺい率の上限規制マスタ
    """
    zone_name = models.CharField(max_length=100, unique=True, verbose_name="用途地域名")
    max_kenpei = models.IntegerField(verbose_name="上限建ぺい率（％）")
    max_youseki = models.IntegerField(verbose_name="上限容積率（％）")

    class Meta:
        db_table = 'urban_planning_zone_potential'
        verbose_name = "用途地域規制マスタ"
        verbose_name_plural = "用途地域規制マスタ"

    def __str__(self):
        return f"{self.zone_name} (建ぺい: {self.max_kenpei}%, 容積: {self.max_youseki}%)"


class PropertyPriceHistory(models.Model):
    """
    物件価格改定履歴モデル
    価格の値下げ・値上げ推移を時系列で保存する
    """
    property_url = models.CharField(max_length=500, db_index=True, verbose_name=_VERBOSE_PROPERTY_URL)
    company = models.CharField(max_length=50, blank=True, default="", db_index=True, verbose_name="不動産会社コード")
    property_type = models.CharField(max_length=50, blank=True, default="", db_index=True, verbose_name="物件種別")
    old_price = models.BigIntegerField(verbose_name="改定前価格（数値）")
    new_price = models.BigIntegerField(verbose_name="改定後価格（数値）")
    price_diff = models.BigIntegerField(blank=True, null=True, verbose_name="価格差分（新-旧）")
    recorded_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="記録日時")

    class Meta:
        db_table = 'property_price_history'
        verbose_name = "物件価格改定履歴"
        verbose_name_plural = "物件価格改定履歴"
        ordering = ['-recorded_at']  # noqa: RUF012

    def __str__(self):
        diff_str = f"{self.price_diff:+d}" if self.price_diff is not None else "0"
        return f"{self.property_url}: {self.old_price} -> {self.new_price} ({diff_str})"



class MunicipalFuturePotential(models.Model):
    """
    社人研 日本の地域別将来推計人口・世帯数マスタ (2020-2050年 全1741自治体全量)
    """
    prefecture = models.CharField(max_length=100, db_index=True, verbose_name="都道府県")
    city = models.CharField(max_length=100, db_index=True, verbose_name="市区町村")
    target_year = models.IntegerField(db_index=True, verbose_name="推計対象年 (2025, 2030, 2035, 2040, 2045, 2050)")
    projected_population = models.IntegerField(verbose_name="推計総人口 (人)")
    pop_change_rate_from_2020 = models.DecimalField(max_digits=6, decimal_places=2, verbose_name="2020年比増減率 (%)")
    working_age_ratio = models.DecimalField(max_digits=5, decimal_places=2, verbose_name="生産年齢人口比率 15-64歳 (%)")
    elderly_ratio = models.DecimalField(max_digits=5, decimal_places=2, verbose_name="老年人口比率 65歳以上 (%)")
    projected_households = models.IntegerField(null=True, blank=True, verbose_name="推計一般世帯数")
    single_household_ratio = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="単身世帯比率 (%)")

    class Meta:
        db_table = 'municipal_future_potential'
        unique_together = ('prefecture', 'city', 'target_year')
        verbose_name = "自治体将来推計人口マスタ"
        verbose_name_plural = "自治体将来推計人口マスタ"

    def __str__(self):
        return f"{self.prefecture}{self.city} [{self.target_year}年推計] 人口: {self.projected_population}人 ({self.pop_change_rate_from_2020:+}% 2020比)"


class MunicipalYearlyPotential(models.Model):
    """
    自治体ごとの過去時系列推移マスタ (過去10年間 全1741自治体全量)
    """
    prefecture = models.CharField(max_length=100, db_index=True, verbose_name="都道府県")
    city = models.CharField(max_length=100, db_index=True, verbose_name="市区町村")
    year = models.IntegerField(db_index=True, verbose_name="実績年")
    total_population = models.IntegerField(null=True, blank=True, verbose_name="総人口 (人)")
    population_growth_rate = models.DecimalField(max_digits=5, decimal_places=2, verbose_name="人口前年比増減率 (%)")
    average_income = models.IntegerField(verbose_name="納税義務者1人あたり課税対象所得 (千円)")
    income_growth_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="所得前年比変動率 (%)")
    income_3y_cagr = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="過去3年所得CAGR (%)")
    population_density = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True, verbose_name="人口密度 (人/㎢)")

    class Meta:
        db_table = 'municipal_yearly_potential'
        unique_together = ('prefecture', 'city', 'year')
        verbose_name = "自治体年次推移統計マスタ"
        verbose_name_plural = "自治体年次推移統計マスタ"

    def __str__(self):
        return f"{self.prefecture}{self.city} [{self.year}年] 人口: {self.total_population}人, 所得: {self.average_income}千円"


_VERBOSE_STATION_NORM = "駅名 (正規化名)"


class StationYearlyPotential(models.Model):
    """
    駅ごとの過去乗降人員時系列推移マスタ (過去10年間 全鉄道路線・全駅全量)
    """
    station_name = models.CharField(max_length=100, db_index=True, verbose_name=_VERBOSE_STATION_NORM)
    railway_line = models.CharField(max_length=100, blank=True, default="", verbose_name="路線名")
    year = models.IntegerField(db_index=True, verbose_name="実績年")
    passenger_volume = models.IntegerField(verbose_name="1日平均乗降客数 (人/日)")
    volume_yoy_growth = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name="前年比増減率 (%)")
    volume_3y_cagr = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True, verbose_name="過去3年CAGR (%)")

    class Meta:
        db_table = 'station_yearly_potential'
        unique_together = ('station_name', 'railway_line', 'year')
        verbose_name = "駅年次推移統計マスタ"
        verbose_name_plural = "駅年次推移統計マスタ"

    def __str__(self):
        return f"{self.railway_line} {self.station_name}駅 [{self.year}年] 乗降客数: {self.passenger_volume}人/日"


class UrbanInductionZoneMaster(models.Model):
    """
    国土交通省 立地適正化計画（都市機能誘導区域・居住誘導区域GISデータ全量）
    """
    prefecture = models.CharField(max_length=100, db_index=True, verbose_name="都道府県")
    city = models.CharField(max_length=100, db_index=True, verbose_name="市区町村")
    town_name = models.CharField(max_length=100, db_index=True, blank=True, default="", verbose_name="大字・町丁目名")
    is_urban_induction_zone = models.BooleanField(default=False, verbose_name="都市機能誘導区域内フラグ")
    is_residential_induction_zone = models.BooleanField(default=False, verbose_name="居住誘導区域内フラグ")
    plan_status = models.CharField(max_length=50, blank=True, default="作成公表済", verbose_name="計画作成状況")

    class Meta:
        db_table = 'urban_induction_zone_master'
        unique_together = ('prefecture', 'city', 'town_name')
        verbose_name = "立地適正化計画区域マスタ"
        verbose_name_plural = "立地適正化計画区域マスタ"

    def __str__(self):
        return f"{self.prefecture}{self.city}{self.town_name} (都市機能誘導: {self.is_urban_induction_zone}, 居住誘導: {self.is_residential_induction_zone})"


class RentMarketPotential(models.Model):
    """
    全国地域・駅・メッシュ別の構造化家賃相場・㎡単価マスタ (Issue #1354)
    原本テキストは Cloud Storage (rag/raw/rent_mesh/) に保持し、構造化数値を保持する。
    """
    prefecture = models.CharField(max_length=100, db_index=True, verbose_name="都道府県")
    city = models.CharField(max_length=100, db_index=True, blank=True, default="", verbose_name="市区町村")
    station_name = models.CharField(max_length=100, db_index=True, blank=True, default="", verbose_name=_VERBOSE_STATION_NORM)
    town_name = models.CharField(max_length=100, db_index=True, blank=True, default="", verbose_name="町丁目・メッシュ名")
    building_type = models.CharField(max_length=30, db_index=True, default="all", verbose_name="建物種別 (mansion/apartment/kodate/all)")
    layout_type = models.CharField(max_length=30, default="all", verbose_name="間取り区分")
    age_band = models.CharField(max_length=30, default="all", verbose_name="築年帯")
    monthly_rent_yen = models.IntegerField(verbose_name="月額家賃相場 (円)")
    standard_area_sqm = models.DecimalField(max_digits=6, decimal_places=2, verbose_name="換算基準専有面積 (㎡)")
    rent_per_sqm = models.IntegerField(verbose_name="月額賃料単価 (円/㎡)")
    sample_count = models.IntegerField(null=True, blank=True, verbose_name="集計サンプル件数")
    source = models.CharField(max_length=50, db_index=True, verbose_name="データソース識別子")
    gcs_raw_key = models.CharField(max_length=500, blank=True, default="", verbose_name="GCS原本保存パス")
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_VERBOSE_UPDATED_AT)

    class Meta:
        db_table = 'rent_market_potential'
        unique_together = (
            'prefecture', 'city', 'station_name', 'town_name',
            'building_type', 'layout_type', 'age_band', 'source',
        )
        verbose_name = "地域・駅別家賃相場マスタ"
        verbose_name_plural = "地域・駅別家賃相場マスタ"

    def __str__(self):
        loc = f"{self.prefecture}{self.city}{self.town_name}"
        st = f"/{self.station_name}駅" if self.station_name else ""
        return f"{loc}{st} [{self.building_type}/{self.layout_type}] {self.rent_per_sqm}円/㎡ ({self.source})"


class CapRateBenchmarkPotential(models.Model):
    """
    地域・駅・アセットクラス別のキャップレート（期待/実勢利回り）・空室率・標準経費率マスタ (Issue #1354)
    原本テキストは Cloud Storage (rag/raw/rent_mesh/) に保持し、構造化数値を保持する。
    """
    prefecture = models.CharField(max_length=100, db_index=True, verbose_name="都道府県")
    city = models.CharField(max_length=100, db_index=True, blank=True, default="", verbose_name="市区町村")
    station_name = models.CharField(max_length=100, db_index=True, blank=True, default="", verbose_name=_VERBOSE_STATION_NORM)
    asset_type = models.CharField(max_length=40, db_index=True, default="all", verbose_name="アセット区分")
    expected_gross_yield = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="期待・実勢表面利回り (%)")
    expected_net_cap_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="期待実質利回り / NCF Cap Rate (%)")
    standard_opex_ratio = models.DecimalField(max_digits=5, decimal_places=2, default=20.00, verbose_name="標準運営経費率 OPEX率 (%)")
    rental_vacancy_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="賃貸用住宅空室率 (%)")
    total_vacancy_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="住宅全般空室率 (%)")
    jgb_spread_bps = models.IntegerField(null=True, blank=True, verbose_name="10年国債利回りスプレッド (bps)")
    demand_supply_score = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="検索需要/掲載供給バランス指数")
    sample_count = models.IntegerField(null=True, blank=True, verbose_name="集計サンプル件数")
    survey_period = models.CharField(max_length=20, blank=True, default="", verbose_name="調査対象時点")
    source = models.CharField(max_length=50, db_index=True, verbose_name="データソース識別子")
    gcs_raw_key = models.CharField(max_length=500, blank=True, default="", verbose_name="GCS原本保存パス")
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_VERBOSE_UPDATED_AT)

    class Meta:
        db_table = 'cap_rate_benchmark_potential'
        unique_together = ('prefecture', 'city', 'station_name', 'asset_type', 'source')
        verbose_name = "地域・アセット別キャップレートマスタ"
        verbose_name_plural = "地域・アセット別キャップレートマスタ"

    def __str__(self):
        loc = f"{self.prefecture}{self.city}"
        st = f"/{self.station_name}駅" if self.station_name else ""
        return f"{loc}{st} [{self.asset_type}] Gross:{self.expected_gross_yield}% Net:{self.expected_net_cap_rate}% ({self.source})"


class PickupTeacherFeedback(models.Model):
    """
    Google Sheets (`review_queue`) から取り込んだブラウザ Gemini 教師フィードバック永続テーブル (Issue #2864)。
    """

    exported_date = models.CharField(max_length=16, blank=True, default="", db_index=True, verbose_name="出力日")
    evaluation_id = models.IntegerField(unique=True, db_index=True, verbose_name="物件評価ID")
    pickup_source = models.CharField(max_length=16, blank=True, default="", verbose_name="ピックアップ元")
    primary_track = models.CharField(max_length=32, blank=True, default="", db_index=True, verbose_name="主トラック")
    property_type = models.CharField(max_length=50, blank=True, default="", db_index=True, verbose_name="物件種別")
    property_name = models.CharField(max_length=255, blank=True, default="", verbose_name="物件名")
    address = models.CharField(max_length=255, blank=True, default="", verbose_name="所在地")
    asking_price_man = models.FloatField(null=True, blank=True, verbose_name="売出価格(万円)")
    ml_predicted_price_man = models.FloatField(null=True, blank=True, verbose_name="ML予測価格(万円)")
    p10_discount_pct = models.FloatField(null=True, blank=True, verbose_name="P10割安率(%)")
    property_url = models.CharField(max_length=500, blank=True, default="", db_index=True, verbose_name="物件URL")
    teacher_verdict = models.CharField(max_length=16, db_index=True, verbose_name="教師判定")
    teacher_score = models.IntegerField(null=True, blank=True, verbose_name="教師スコア(0-100)")
    teacher_fair_price_man = models.FloatField(null=True, blank=True, verbose_name="教師妥当価格(万円)")
    failure_layer = models.CharField(max_length=32, blank=True, default="", db_index=True, verbose_name="原因レイヤー")
    reason_tags = models.JSONField(default=list, blank=True, verbose_name="理由タグ")
    teacher_summary = models.TextField(blank=True, default="", verbose_name="教師総評")
    suggested_rule = models.TextField(blank=True, default="", verbose_name="改善ルール案")
    sync_status = models.CharField(max_length=16, blank=True, default="IMPORTED", db_index=True, verbose_name="同期状態")
    sheet_row_number = models.IntegerField(null=True, blank=True, verbose_name="シート行番号")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")
    updated_at = models.DateTimeField(auto_now=True, db_index=True, verbose_name="更新日時")

    class Meta:
        db_table = "pickup_teacher_feedback"
        verbose_name = "ピックアップ教師フィードバック"
        verbose_name_plural = "ピックアップ教師フィードバック"

    def __str__(self):
        return f"eval={self.evaluation_id} [{self.teacher_verdict}/{self.failure_layer}] {self.property_type}"


