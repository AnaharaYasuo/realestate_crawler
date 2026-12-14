"""Issue #2195: Cloud SQL Query Insights, slow_query_log, and logging.viewer IAM tests."""

import os
import re

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../.."))
DATABASE_TF = os.path.join(REPO_ROOT, "terraform", "database.tf")
IAM_TF = os.path.join(REPO_ROOT, "terraform", "iam.tf")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _extract_database_flags(content: str) -> dict[str, str]:
    flags: dict[str, str] = {}
    for match in re.finditer(
        r'database_flags\s*\{[^}]*name\s*=\s*"([^"]+)"[^}]*value\s*=\s*"([^"]+)"[^}]*\}',
        content,
        re.DOTALL,
    ):
        flags[match.group(1)] = match.group(2)
    return flags


def test_cloudsql_slow_query_log_flags_enabled():
    """Cloud SQL must enable slow_query_log with FILE output and 1s threshold (never TABLE)."""
    flags = _extract_database_flags(_read(DATABASE_TF))
    assert flags.get("slow_query_log") == "on"
    assert flags.get("log_output") == "FILE"
    assert flags.get("long_query_time") == "1"


def test_cloudsql_query_insights_enabled():
    """Cloud SQL must enable Query Insights with memory-safe query_string_length for db-f1-micro."""
    content = _read(DATABASE_TF)
    block_match = re.search(r"insights_config\s*\{([^}]*)\}", content, re.DOTALL)
    assert block_match is not None, "insights_config block must be defined in terraform/database.tf"
    block = block_match.group(1)
    assert re.search(r"query_insights_enabled\s*=\s*true", block)
    assert re.search(r"record_client_address\s*=\s*true", block)
    length_match = re.search(r"query_string_length\s*=\s*(\d+)", block)
    assert length_match is not None, "query_string_length must be explicitly configured"
    assert 256 <= int(length_match.group(1)) <= 1024, (
        "query_string_length should stay <= 1024 to protect db-f1-micro 614MB RAM"
    )


def test_crawler_runner_has_logging_viewer():
    """crawler_runner SA must have roles/logging.viewer to inspect mysql-slow.log and Cloud Run logs."""
    content = _read(IAM_TF)
    assert re.search(
        r'role\s*=\s*"roles/logging\.viewer"[^}]*google_service_account\.crawler_runner\.email',
        content,
    )
