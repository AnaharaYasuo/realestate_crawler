# -*- coding: utf-8 -*-
"""Verify all 5 Tier-1 Cloud brokers are wired into daily Cloud crawls, Antigravity scripts, and TTL recrawl."""
import pytest

from package.ml.constants import COMPANIES as ML_COMPANIES
from package.site_registry import SiteRegistry
from package.utils.crawl_jobs import (
    CRAWL_JOBS,
    LOCAL_PHASE3_WAF_SITES,
    PORTAL_COMPANIES,
    UNCRAWLED_COMPANIES,
    filter_crawl_jobs,
)
from package.utils.crawler_scheduler import MAJOR_BROKER_COMPANIES
from package.utils.task_distribution import distribute_jobs
from scripts.data_import import generate_building_master as gbm
from scripts.ops import run_ttl_expired_recrawl as ttl

TIER1_COMPANIES = ("ohkuraya", "mec", "polus", "century21", "fukuya")
TIER1_EXPECTED_JOBS = {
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
}


def test_tier1_sites_included_in_daily_cloud_scheduled_crawl():
    """All 14 Tier-1 jobs must run in Cloud daily scheduled crawl (skip_portals=True, skip_uncrawled=True)."""
    cloud_jobs = set(filter_crawl_jobs(CRAWL_JOBS, skip_portals=True, skip_uncrawled=True))
    assert TIER1_EXPECTED_JOBS.issubset(cloud_jobs)
    for company in TIER1_COMPANIES:
        assert company not in PORTAL_COMPANIES
        assert company not in UNCRAWLED_COMPANIES
        assert company not in LOCAL_PHASE3_WAF_SITES


@pytest.mark.parametrize("task_count", [3, 4, 8])
def test_tier1_sites_distributed_without_loss_across_cloud_run_tasks(task_count: int):
    """Every Tier-1 job must be assigned to exactly one Cloud Run Job array task."""
    cloud_jobs = filter_crawl_jobs(CRAWL_JOBS, skip_portals=True, skip_uncrawled=True)
    assigned = []
    for idx in range(task_count):
        assigned.extend(distribute_jobs(cloud_jobs, task_index=idx, task_count=task_count))
    assert TIER1_EXPECTED_JOBS.issubset(set(assigned))
    assert len(assigned) == len(cloud_jobs)


def test_large_tier1_sites_prioritized_in_scheduler():
    """Large nationwide Tier-1 sites (century21, fukuya, mec) must be in MAJOR_BROKER_COMPANIES."""
    for company in ("century21", "fukuya", "mec"):
        assert company in MAJOR_BROKER_COMPANIES


def test_tier1_sites_included_in_ttl_recrawl_and_safe_concurrency():
    """All 5 Tier-1 companies must be discovered by SiteRegistry for TTL recrawl and not excluded."""
    all_sites = set(SiteRegistry.get_all_sites().keys())
    for company in TIER1_COMPANIES:
        assert company in all_sites
        assert company not in ttl.DEFAULT_LOCAL_ONLY_COMPANIES
        assert company not in ttl.DEFAULT_WAF_BLOCKED_COMPANIES
        expected_cap = ttl.AdaptiveConcurrencyController.SITE_CONCURRENCY_CAPS.get(company)
        if expected_cap is not None:
            assert ttl.resolve_company_domain_concurrency(company) == expected_cap
        else:
            assert ttl.resolve_company_domain_concurrency(company) <= 2

    model_entries = SiteRegistry.get_all_property_model_entries()
    entry_companies = {entry[1] for entry in model_entries}
    for company in TIER1_COMPANIES:
        assert company in entry_companies


def test_tier1_sites_included_in_ml_and_building_master():
    """All 5 Tier-1 companies must be wired into ML pipeline constants and BuildingMaster aggregation."""
    for company in TIER1_COMPANIES:
        assert company in ML_COMPANIES
    for model_name in (
        "OhkurayaMansion",
        "MecMansion",
        "PolusMansion",
        "Century21Mansion",
        "FukuyaMansion",
    ):
        assert model_name in gbm.TARGET_MODELS
