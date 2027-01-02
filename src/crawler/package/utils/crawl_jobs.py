"""Shared crawl job definitions (Single Source of Truth for production + tests)."""
import os

PORTAL_COMPANIES = {"athome", "homes"}
UNCRAWLED_COMPANIES = {"kenbiya", "ietan", "haseko", "adcast", "toho"}
# Local Phase 3 WAF/Playwright sites that fail on Cloud Run IPs and run locally in parallel
LOCAL_PHASE3_WAF_SITES = ("homes", "smtrc", "keikyu", "reguide")
# Single Source of Truth for companies that require local IP / PPPoE / residential Playwright for image fetching (Issue #2812)
LOCAL_IMAGE_FETCH_COMPANIES: frozenset[str] = frozenset(
    PORTAL_COMPANIES | set(LOCAL_PHASE3_WAF_SITES) | UNCRAWLED_COMPANIES
)


# Companies whose detail HTML requires Playwright/residential crawl caching (avoid direct HTTP fetching in Stage 2 batch) (Issue #2868)
CACHE_ONLY_IMAGE_FETCH_COMPANIES: frozenset[str] = frozenset({"athome", "homes", "smtrc"})


def is_local_image_fetch_company(company: str | None) -> bool:
    """ローカル端末での画像取得が必要な会社/ポータルかを判定する (Issue #2812)。"""
    return str(company or "").strip().lower() in LOCAL_IMAGE_FETCH_COMPANIES


def is_cache_only_image_fetch_company(company: str | None) -> bool:
    """通常クロール時の PropertyImageSource キャッシュを優先し、直 HTTP HTML 取得を行わない会社かを判定する (Issue #2868)。"""
    return str(company or "").strip().lower() in CACHE_ONLY_IMAGE_FETCH_COMPANIES


def is_cloud_environment() -> bool:
    """Cloud Run / Cloud Workflows 等のクラウド実行環境であるかを判定 (Issue #985)"""
    return (
        os.getenv("IS_CLOUD", "").lower() in ("true", "1")
        or os.getenv("CRAWL_SKIP_PORTALS", "").lower() in ("true", "1")
    )

CRAWL_JOBS = [
    # 主要5社 (居住用)
    ("mitsui", "mansion"),
    ("mitsui", "kodate"),
    ("mitsui", "tochi"),
    ("sumifu", "mansion"),
    ("sumifu", "kodate"),
    ("sumifu", "tochi"),
    ("tokyu", "mansion"),
    ("tokyu", "kodate"),
    ("tokyu", "tochi"),
    ("nomura", "mansion"),
    ("nomura", "kodate"),
    ("nomura", "tochi"),
    ("misawa", "mansion"),
    ("misawa", "kodate"),
    ("misawa", "tochi"),
    # 信託・銀行系列3社 (居住用)
    ("smtrc", "mansion"),
    ("smtrc", "kodate"),
    ("smtrc", "tochi"),
    ("sumai1", "mansion"),
    ("sumai1", "kodate"),
    ("sumai1", "tochi"),
    ("mizuho", "mansion"),
    ("mizuho", "kodate"),
    ("mizuho", "tochi"),
    # 電鉄・ハウスメーカー・その他系列 (居住用)
    ("sekisui", "mansion"),
    ("sekisui", "kodate"),
    ("sekisui", "tochi"),
    ("afr", "mansion"),
    ("afr", "kodate"),
    ("afr", "tochi"),
    ("daiwa", "mansion"),
    ("daiwa", "kodate"),
    ("daiwa", "tochi"),
    ("totate", "mansion"),
    ("totate", "kodate"),
    ("totate", "tochi"),
    ("odakyu", "mansion"),
    ("odakyu", "kodate"),
    ("odakyu", "tochi"),
    ("sumirin", "mansion"),
    ("sumirin", "kodate"),
    ("sumirin", "tochi"),
    ("heim", "mansion"),
    ("heim", "kodate"),
    ("heim", "tochi"),
    ("rearie", "mansion"),
    ("rearie", "kodate"),
    ("rearie", "tochi"),
    ("keio", "mansion"),
    ("keio", "kodate"),
    ("keio", "tochi"),
    ("seibu", "mansion"),
    ("seibu", "kodate"),
    ("seibu", "tochi"),
    ("keikyu", "mansion"),
    ("keikyu", "kodate"),
    ("keikyu", "tochi"),
    ("sotetsu", "mansion"),
    ("sotetsu", "kodate"),
    ("sotetsu", "tochi"),
    ("keisei", "mansion"),
    ("keisei", "kodate"),
    ("keisei", "tochi"),
    ("daikyo", "mansion"),
    ("daikyo", "kodate"),
    ("daikyo", "tochi"),
    # ポータルサイト (居住用)
    ("athome", "mansion"),
    ("athome", "kodate"),
    ("athome", "tochi"),
    ("homes", "mansion"),
    ("homes", "kodate"),
    ("homes", "tochi"),
    # 投資用・事業用物件
    ("mitsui", "invest_kodate"),
    ("mitsui", "invest_apartment"),
    ("sumifu", "invest_kodate"),
    ("sumifu", "invest_apartment"),
    ("tokyu", "invest_kodate"),
    ("tokyu", "invest_apartment"),
    ("nomura", "invest_kodate"),
    ("nomura", "invest_apartment"),
    ("misawa", "invest_kodate"),
    ("misawa", "invest_apartment"),
    ("athome", "invest_apartment"),
    ("homes", "invest_apartment"),
    ("smtrc", "investment"),
    ("sumai1", "investment"),
    ("mizuho", "investment"),
    ("odakyu", "investment"),
    ("sumirin", "investment"),
    ("reguide", "investment"),
    # 健美家 (投資・居住・土地)
    ("kenbiya", "mansion"),
    ("kenbiya", "kodate"),
    ("kenbiya", "tochi"),
    ("kenbiya", "invest_apartment"),
    ("kenbiya", "invest_building"),
    # 中堅仲介 (居住用)
    ("ietan", "mansion"),
    ("ietan", "kodate"),
    ("ietan", "tochi"),
    ("haseko", "mansion"),
    ("adcast", "kodate"),
    ("adcast", "tochi"),
    ("toho", "mansion"),
    ("toho", "kodate"),
    ("toho", "tochi"),
    # Cloud即実装可能 Tier 1 (Issue #2675, #2677, #2678, #2680, #2682)
    ("ohkuraya", "mansion"),
    ("mec", "mansion"),
    ("mec", "kodate"),
    ("mec", "tochi"),
    ("mec", "investment"),
    ("polus", "mansion"),
    ("polus", "kodate"),
    ("polus", "tochi"),
    ("century21", "mansion"),
    ("century21", "kodate"),
    ("century21", "tochi"),
    ("fukuya", "mansion"),
    ("fukuya", "kodate"),
    ("fukuya", "tochi"),
]


def _append_unique_job(
    job: tuple[str, str],
    matched: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    if job in seen:
        return
    matched.append(job)
    seen.add(job)


def _resolve_colon_slash_job(
    tok: str, selected: list[tuple[str, str]]
) -> tuple[str, str]:
    sep = ":" if ":" in tok else "/"
    left, _, right = tok.partition(sep)
    c, p = left.strip().lower(), right.strip().lower()
    for jc, jp in selected:
        if jc.lower() == c and jp.lower() == p:
            return (jc, jp)
    raise ValueError(f"Unknown crawl job in SITES: {tok!r}")


def _match_sites_token(
    tok: str,
    selected: list[tuple[str, str]],
    job_ids: dict[str, tuple[str, str]],
    by_company: dict[str, list[tuple[str, str]]],
    matched: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    key = tok.lower().replace("-", "_")
    if key in job_ids:
        _append_unique_job(job_ids[key], matched, seen)
        return
    if ":" in tok or "/" in tok:
        _append_unique_job(_resolve_colon_slash_job(tok, selected), matched, seen)
        return
    if key in by_company:
        for job in by_company[key]:
            _append_unique_job(job, matched, seen)
        return
    raise ValueError(
        f"Unknown site/job token in SITES: {tok!r}. "
        f"Use company code (e.g. sumifu), job id (sumifu_mansion), "
        f"or company:type (sumifu:mansion)."
    )


def _apply_sites_filter(
    selected: list[tuple[str, str]], sites_raw: str
) -> list[tuple[str, str]]:
    tokens = [t.strip() for t in sites_raw.split(",") if t.strip()]
    if not tokens:
        raise ValueError(f"No valid site tokens found in sites={sites_raw!r}")
    matched: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    job_ids = {f"{c}_{p}": (c, p) for c, p in selected}
    by_company: dict[str, list[tuple[str, str]]] = {}
    for c, p in selected:
        by_company.setdefault(c.lower(), []).append((c, p))
    for tok in tokens:
        _match_sites_token(tok, selected, job_ids, by_company, matched, seen)
    return matched


def _apply_company_type_filter(
    selected: list[tuple[str, str]],
    company_l: str,
    type_l: str,
    company: str | None,
    property_type: str | None,
) -> list[tuple[str, str]]:
    if not company_l and not type_l:
        return selected

    companies = [c.strip().lower() for c in (company or "").split(",") if c.strip()]
    if company_l and not companies:
        raise ValueError(f"No valid company tokens found in company={company!r}")

    types = [t.strip().lower() for t in (property_type or "").split(",") if t.strip()]
    if type_l and not types:
        raise ValueError(f"No valid property_type tokens found in property_type={property_type!r}")

    if companies:
        selected = [(c, p) for c, p in selected if c.lower() in companies]
    if types:
        selected = [(c, p) for c, p in selected if p.lower() in types]
    if not selected:
        raise ValueError(
            f"No CRAWL_JOBS match COMPANY={company!r} TYPE={property_type!r}"
        )
    return selected


def filter_crawl_jobs(
    jobs: list[tuple[str, str]] | None = None,
    *,
    sites: str | None = None,
    company: str | None = None,
    property_type: str | None = None,
    skip_portals: bool | None = None,
    skip_uncrawled: bool = False,
) -> list[tuple[str, str]]:
    """
    Narrow CRAWL_JOBS for targeted live verification.

    ``sites`` is a comma-separated list of tokens:
      - company code: ``sumifu`` (all types for that company)
      - job id: ``sumifu_mansion`` / ``odakyu_investment``
      - company:type: ``sumifu:mansion`` or ``sumifu/mansion``

    ``company`` / ``property_type`` further AND-filter (supports comma-separated values).
    Empty filters return the full job list unchanged.
    """
    selected = list(jobs if jobs is not None else CRAWL_JOBS)
    actual_skip_portals = is_cloud_environment() if skip_portals is None else skip_portals
    if actual_skip_portals:
        selected = [j for j in selected if j[0].lower() not in PORTAL_COMPANIES]
    if skip_uncrawled:
        selected = [j for j in selected if j[0].lower() not in UNCRAWLED_COMPANIES]

    sites_raw = (sites or "").strip()
    company_l = (company or "").strip().lower()
    type_l = (property_type or "").strip().lower()

    if sites_raw:
        selected = _apply_sites_filter(selected, sites_raw)

    return _apply_company_type_filter(
        selected, company_l, type_l, company, property_type
    )


def jobs_from_env(
    jobs: list[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """Apply CRAWL_GUARANTEE_SITES / _COMPANY / _TYPE env filters."""
    import os

    return filter_crawl_jobs(
        jobs,
        sites=os.environ.get("CRAWL_GUARANTEE_SITES"),
        company=os.environ.get("CRAWL_GUARANTEE_COMPANY"),
        property_type=os.environ.get("CRAWL_GUARANTEE_TYPE"),
    )
