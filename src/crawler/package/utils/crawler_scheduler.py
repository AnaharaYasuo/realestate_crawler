"""クローラー会社別並行度スケジューリング制御モジュール

取扱物件数およびブラウザリソース負荷に応じた階層的並行度制御:
- 超大規模ポータル (HTTP: Homes): 5本 (大量物件を高速消化)
- 超大規模ポータル (Browser: Athome): 2本 (Playwright のメモリ枯渇・OOM防止)
- 大手仲介5社 (三井, 住友, 東急, 野村, ミサワ): 2本 (居住用+投資用のバランス消化)
- 中小・電鉄・ハウスメーカー (積水, 大和, 旭化成, 小田急等 17社): 1本 (同一会社内完全直列)
"""

# 会社別の最大同時実行プロセス数
COMPANY_CONCURRENCY_LIMITS: dict[str, int] = {
    # 超大規模ポータル (HTTP)
    "homes": 5,
    # 超大規模ポータル (Playwright)
    "athome": 3,
    # 大手仲介5社 (全種別同時並行実行を可能にするため5本に緩和)
    "mitsui": 5,
    "sumifu": 5,
    "tokyu": 5,
    "nomura": 5,
    "misawa": 5,
}

# 中小・電鉄・ハウスメーカー等のデフォルト並行数 (同一会社内直列)
DEFAULT_COMPANY_CONCURRENCY: int = 1


def get_company_concurrency_limit(company: str) -> int:
    """指定された会社の同時プロセス数上限を取得"""
    return COMPANY_CONCURRENCY_LIMITS.get(company.lower(), DEFAULT_COMPANY_CONCURRENCY)


def select_next_job(
    job_queue: list[tuple[str, str]],
    active_company_counts: dict[str, int],
    max_playwright_parallel: int | None = None,
    current_playwright_count: int = 0,
    playwright_companies: list[str] | None = None,
) -> tuple[int, tuple[str, str]] | None:
    """
    キューの中から、会社別並行度上限およびPlaywright上限に空きのある次のジョブを選択して
    (キュー内のインデックス, (company, ptype)) を返す。
    実行可能なジョブが存在しない場合は None を返す。
    """
    if playwright_companies is None:
        playwright_companies = ["athome"]

    pw_set = {c.lower() for c in playwright_companies}

    for i, (company, ptype) in enumerate(job_queue):
        c_lower = company.lower()
        is_pw = c_lower in pw_set

        # Playwright 全体上限チェック
        if (
            is_pw
            and max_playwright_parallel is not None
            and current_playwright_count >= max_playwright_parallel
        ):
            continue

        # 会社別上限チェック
        c_limit = get_company_concurrency_limit(c_lower)
        current_active = active_company_counts.get(c_lower, 0)

        if current_active < c_limit:
            return i, (company, ptype)

    return None


# 優先度判定用の会社グループ (Issue #985, #1384)
# 最優先: 超大規模ポータル (athome, homes) - ロングテール解消のため序盤から並行スロットで先行消化
PORTAL_COMPANIES: set[str] = {
    "athome",
    "homes",
}

# 次点: 主要仲介大手 (mitsui, sumifu, tokyu, nomura, misawa) および 信託系 (smtrc, sumai1, mizuho), 大京 (daikyo)
MAJOR_BROKER_COMPANIES: set[str] = {
    "mitsui",
    "sumifu",
    "tokyu",
    "nomura",
    "misawa",
    "smtrc",
    "sumai1",
    "mizuho",
    "daikyo",
    "century21",
    "fukuya",
    "mec",
}

# 本番DB実測・推定総物件数に基づく会社別ボリュームスコア (Issue #2744: Slowest/Largest-Site-First)
# 同一ティア・同一種別内でのタイブレーカーとして使用し、総量の多い会社から先行起動してロングテールを抑止する。
COMPANY_ESTIMATED_VOLUME: dict[str, int] = {
    # ポータルサイト
    "homes": 85_518,
    "athome": 28_626,
    # 主要仲介・全国大規模サイト (century21 はマンション単体1.4万件超＋戸建・土地を含め最大級)
    "century21": 60_000,
    "mitsui": 57_908,
    "sumifu": 50_592,
    "tokyu": 44_696,
    "nomura": 27_766,
    "fukuya": 15_000,
    "mizuho": 12_047,
    "daikyo": 10_190,
    "mec": 6_975,
    "sumai1": 5_688,
    "smtrc": 4_912,
    "misawa": 558,
    # その他・中堅・電鉄・ハウスメーカー系列
    "kenbiya": 101_074,
    "totate": 7_151,
    "sumirin": 6_464,
    "ietan": 4_877,
    "reguide": 4_820,
    "odakyu": 4_774,
    "daiwa": 4_089,
    "haseko": 3_863,
    "toho": 1_540,
    "polus": 1_325,
    "afr": 851,
    "ohkuraya": 686,
    "adcast": 632,
    "rearie": 615,
    "keisei": 486,
    "keio": 451,
    "sotetsu": 443,
    "sekisui": 203,
    "keikyu": 187,
    "heim": 66,
    "seibu": 6,
}


def get_company_volume_score(company: str) -> int:
    """指定された会社の推定総物件数スコアを取得（未登録会社は 0）"""
    return COMPANY_ESTIMATED_VOLUME.get(company.lower(), 0)


def calculate_job_priority(
    company: str, property_type: str, host_company: str | None = None
) -> tuple[int, int, int]:
    """
    ユーザー指定の優先度タプルを算出 (値が大きいほど優先):
    軸0 (自タスク主担当大手): host_company と一致する会社 -> 1, その他 -> 0 (最優先で全種別起動)
    軸1 (規模別先行優先): 超大規模ポータル (athome, homes) -> 2, 主要仲介大手 -> 1, その他 -> 0 (Issue #1384)
    軸2 (マンション優先): マンション (mansion) -> 1, その他種別 -> 0
    """
    c_lower = company.lower()
    p_lower = property_type.lower()

    is_host = 1 if host_company and c_lower == host_company.lower() else 0
    if c_lower in PORTAL_COMPANIES:
        tier_score = 2
    elif c_lower in MAJOR_BROKER_COMPANIES:
        tier_score = 1
    else:
        tier_score = 0
    is_mansion = 1 if p_lower == "mansion" else 0

    return (is_host, tier_score, is_mansion)


def _job_sort_key(job: tuple[str, str], host_company: str | None = None):
    """ソート用キー: calculate_job_priority ➔ 大規模種別 (mansion ➔ kodate ➔ tochi) ➔ 会社別総量降順"""
    comp, ptype = job
    pri = calculate_job_priority(comp, ptype, host_company=host_company)
    type_order = {"mansion": 3, "kodate": 2, "tochi": 1}.get(ptype.lower(), 0)
    volume_score = get_company_volume_score(comp)
    return (pri, type_order, volume_score)
def sort_jobs_by_priority(
    jobs: list[tuple[str, str]], host_company: str | None = None
) -> list[tuple[str, str]]:
    """
    各端末で「自タスク主担当大手 ➔ 主要仲介 ➔ マンション優先」で順次処理できるようソート (Issue #985)
    1. 自タスク主担当大手の全種別（マンション優先で開始直後に全種別並列実行）
    2. 空いたスロットに投入される他社ジョブ（大手仲介優先 ➔ マンション優先）
    """
    return sorted(
        jobs, key=lambda j: _job_sort_key(j, host_company=host_company), reverse=True
    )
