from __future__ import annotations

from package.utils.crawl_jobs import LOCAL_PHASE3_WAF_SITES, filter_crawl_jobs


def test_local_phase3_waf_sites_ssot_resolves_all_four_companies():
    assert set(LOCAL_PHASE3_WAF_SITES) == {"homes", "smtrc", "keikyu", "reguide"}
    jobs = filter_crawl_jobs(sites=",".join(LOCAL_PHASE3_WAF_SITES), skip_portals=False)
    companies = {c for c, _ in jobs}
    assert companies == {"homes", "smtrc", "keikyu", "reguide"}
    # homes must include all 4 property types (mansion, kodate, tochi, invest_apartment)
    homes_types = {p for c, p in jobs if c == "homes"}
    assert {"mansion", "kodate", "tochi", "invest_apartment"}.issubset(homes_types)
    # smtrc and keikyu must include their residential types
    assert {"mansion", "kodate", "tochi"}.issubset({p for c, p in jobs if c == "smtrc"})
    assert {"mansion", "kodate", "tochi"}.issubset({p for c, p in jobs if c == "keikyu"})
