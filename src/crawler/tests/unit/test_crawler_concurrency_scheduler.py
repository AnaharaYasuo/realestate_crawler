# -*- coding: utf-8 -*-
"""クローラー並行度スケジューラーの単体テスト (TDD)

要件:
- 取扱物件数に応じた階層的同時プロセス数制御:
  - homes: 5本 (超大規模ポータル HTTP)
  - athome: 2本 (超大規模ポータル Playwright / メモリ保護)
  - 大手5社 (mitsui, sumifu, tokyu, nomura, misawa): 2本
  - 中小・電鉄・ハウスメーカー (sekisui, daiwa, etc.): 1本 (同一会社内完全直列)
- 会社間は全社一斉に並行スタート可能
"""
from package.utils.crawler_scheduler import (
    get_company_concurrency_limit,
    select_next_job,
    sort_jobs_by_priority,
)


def test_company_concurrency_limits_mapping():
    """会社別の同時プロセス数上限マッピングを検証"""
    # 超大規模ポータル
    assert get_company_concurrency_limit("homes") == 5
    assert get_company_concurrency_limit("athome") == 3

    # 大手5社 (Issue #608 仕様: 全種別一斉並行スタートのため5本に緩和)
    for major in ["mitsui", "sumifu", "tokyu", "nomura", "misawa"]:
        assert get_company_concurrency_limit(major) == 5, f"{major} should have concurrency limit 5"

    # 中小・電鉄・ハウスメーカー系列 (デフォルト 1本)
    for small in ["sekisui", "daiwa", "afr", "totate", "odakyu", "sumirin", "heim", "rearie", "keio", "seibu", "keikyu", "sotetsu", "keisei", "daikyo", "smtrc", "sumai1", "mizuho"]:
        assert get_company_concurrency_limit(small) == 1, f"{small} should have concurrency limit 1"

    # 大文字小文字の区別なし
    assert get_company_concurrency_limit("HOMES") == 5
    assert get_company_concurrency_limit("Mitsui") == 5
    assert get_company_concurrency_limit("Sekisui") == 1


def test_select_next_job_respects_limits():
    """スケジューラーが各社の上限枠に従ってジョブを選択することを検証"""
    job_queue = [
        ("mitsui", "mansion"),
        ("mitsui", "kodate"),
        ("mitsui", "tochi"),
        ("sekisui", "mansion"),
        ("sekisui", "kodate"),
        ("homes", "mansion"),
        ("homes", "kodate"),
    ]

    # ケース 1: 最初は何のプロセスも動いていない -> 先頭の mitsui-mansion が選ばれる
    active_counts = {}
    idx, job = select_next_job(job_queue, active_counts)
    assert idx == 0
    assert job == ("mitsui", "mansion")

    # ケース 2: mitsui が 1 プロセス実行中 -> mitsui は上限5なので、次の mitsui-kodate も選ばれる
    active_counts = {"mitsui": 1}
    idx, job = select_next_job(job_queue, active_counts)
    assert idx == 0
    assert job == ("mitsui", "mansion")

    # ケース 3: mitsui が 5 プロセス実行中 (上限到達) -> mitsui のジョブはスキップされ、sekisui-mansion が選ばれる
    active_counts = {"mitsui": 5}
    idx, job = select_next_job(job_queue, active_counts)
    assert idx == 3
    assert job == ("sekisui", "mansion")

    # ケース 4: sekisui が 1 プロセス実行中 (上限1到達) -> sekisui もスキップされ、homes-mansion が選ばれる
    active_counts = {"mitsui": 5, "sekisui": 1}
    idx, job = select_next_job(job_queue, active_counts)
    assert idx == 5
    assert job == ("homes", "mansion")

    # ケース 5: homes が 4 プロセス実行中 (上限5未満) -> homes-mansion が選ばれる
    active_counts = {"mitsui": 5, "sekisui": 1, "homes": 4}
    idx, job = select_next_job(job_queue, active_counts)
    assert idx == 5
    assert job == ("homes", "mansion")

    # ケース 6: 全ての会社が上限到達 -> None が返る (待機)
    active_counts = {"mitsui": 5, "sekisui": 1, "homes": 5}
    res = select_next_job(job_queue, active_counts)
    assert res is None


def test_sort_jobs_by_priority_portal_first():
    """大規模ポータル (athome, homes) が最優先でソートされ、ロングテールが解消されることを検証 (Issue #1384)"""
    jobs = [
        ("sekisui", "mansion"),
        ("mitsui", "kodate"),
        ("athome", "mansion"),
        ("homes", "mansion"),
        ("nomura", "mansion"),
        ("athome", "kodate"),
        ("sumifu", "tochi"),
    ]

    sorted_jobs = sort_jobs_by_priority(jobs)

    # 1. 大規模ポータル (athome, homes) が先頭グループに来ること
    # athome-mansion, homes-mansion, athome-kodate の順に優先される
    assert sorted_jobs[0] in [("athome", "mansion"), ("homes", "mansion")]
    assert sorted_jobs[1] in [("athome", "mansion"), ("homes", "mansion")]
    assert sorted_jobs[2] == ("athome", "kodate")

    # 2. 次に主要仲介 (nomura-mansion, mitsui-kodate, sumifu-tochi) が続く
    assert sorted_jobs[3] == ("nomura", "mansion")
    assert sorted_jobs[4] == ("mitsui", "kodate")
    assert sorted_jobs[5] == ("sumifu", "tochi")

    # 3. 最後にその他一般系列 (sekisui-mansion) が続く
    assert sorted_jobs[6] == ("sekisui", "mansion")


def test_sort_jobs_by_priority_with_host_company():
    """host_company が指定された場合、自タスク担当会社が最優先されることを検証"""
    jobs = [
        ("athome", "mansion"),
        ("mitsui", "mansion"),
        ("sumifu", "mansion"),
    ]

    # host_company="mitsui" の場合、mitsui が最優先
    sorted_jobs = sort_jobs_by_priority(jobs, host_company="mitsui")
    assert sorted_jobs[0] == ("mitsui", "mansion")
    assert sorted_jobs[1] == ("athome", "mansion")
    assert sorted_jobs[2] == ("sumifu", "mansion")


def test_sort_jobs_by_priority_volume_descending_within_major_brokers():
    """同一ティア・同一種別内では総量の多い会社順（century21最優先）にソートされること (Issue #2744)"""
    from package.utils.crawler_scheduler import (
        COMPANY_ESTIMATED_VOLUME,
        get_company_volume_score,
    )

    jobs = [
        ("misawa", "mansion"),
        ("mec", "mansion"),
        ("mitsui", "mansion"),
        ("fukuya", "mansion"),
        ("century21", "mansion"),
        ("nomura", "mansion"),
        ("sumifu", "mansion"),
        ("tokyu", "mansion"),
        ("daikyo", "mansion"),
        ("mizuho", "mansion"),
    ]

    sorted_jobs = sort_jobs_by_priority(jobs)
    companies = [c for c, _ in sorted_jobs]

    assert companies[0] == "century21"
    assert companies == [
        "century21",
        "mitsui",
        "sumifu",
        "tokyu",
        "nomura",
        "fukuya",
        "mizuho",
        "daikyo",
        "mec",
        "misawa",
    ]
    assert get_company_volume_score("century21") == COMPANY_ESTIMATED_VOLUME["century21"]
    assert get_company_volume_score("CENTURY21") > get_company_volume_score("mitsui")
    assert get_company_volume_score("unknown_company") == 0


def test_sort_jobs_by_priority_volume_descending_within_general_companies():
    """一般サイトティア内でも総量の多い会社順にソートされること (Issue #2744)"""
    jobs = [
        ("seibu", "mansion"),
        ("sekisui", "mansion"),
        ("polus", "mansion"),
        ("totate", "mansion"),
        ("sumirin", "mansion"),
        ("odakyu", "mansion"),
        ("daiwa", "mansion"),
        ("ietan", "mansion"),
    ]

    sorted_jobs = sort_jobs_by_priority(jobs)
    companies = [c for c, _ in sorted_jobs]

    assert companies == [
        "totate",
        "sumirin",
        "ietan",
        "odakyu",
        "daiwa",
        "polus",
        "sekisui",
        "seibu",
    ]


