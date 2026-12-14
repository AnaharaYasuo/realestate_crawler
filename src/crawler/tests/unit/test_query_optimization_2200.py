"""Issue #2200: MySQL query optimization static & behavioral unit tests (TDD)."""

from __future__ import annotations

import ast
import os
import re

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../.."))
URL_MATCHER_PY = os.path.join(REPO_ROOT, "src", "crawler", "package", "utils", "url_matcher.py")
VIEWER_API_PY = os.path.join(REPO_ROOT, "src", "crawler", "routes", "viewer_api_routes.py")
API_PY = os.path.join(REPO_ROOT, "src", "crawler", "package", "api", "api.py")
DATA_VALIDATOR_PY = os.path.join(REPO_ROOT, "src", "crawler", "package", "utils", "data_validator.py")
REPORT_GEN_PY = os.path.join(REPO_ROOT, "src", "crawler", "package", "ml", "report_generator.py")
INVEST_EVAL_PY = os.path.join(REPO_ROOT, "src", "crawler", "package", "ml", "investment_evaluator.py")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def test_url_matcher_does_not_use_startswith_like_binary():
    """UrlMatcher must not use __startswith (compiles to LIKE BINARY on MySQL utf8mb4_unicode_ci)."""
    src = _read(URL_MATCHER_PY)
    assert "__startswith" not in src, "Replace __startswith with __istartswith to avoid LIKE BINARY full scans"
    assert "__istartswith" in src, "UrlMatcher.build_db_filter must use __istartswith for index-friendly LIKE"
    assert "build_exact_candidates" in src, "UrlMatcher must provide an exact-match fast path"


def test_url_matcher_prevents_double_query_on_queryset():
    """UrlMatcher._match_in_candidates must skip .first() fallback on real Django QuerySet instances."""
    src = _read(URL_MATCHER_PY)
    assert "QuerySet" in src, "_match_in_candidates must guard .first() fallback against Django QuerySet double execution"


def test_viewer_api_uses_exact_match_defer_and_deferred_join():
    """viewer_api_routes._query_evaluations must avoid __iexact, defer unused TEXT columns, and fetch IDs first."""
    src = _read(VIEWER_API_PY)
    assert "company__iexact" not in src
    assert "property_type__iexact" not in src
    assert ".defer(" in src, "viewer_api_routes must defer unused long TextField columns"
    assert 'values_list("id", flat=True)' in src, "viewer_api_routes must use two-step ID fetch (Deferred Join)"


def test_property_evaluation_saves_specify_update_fields():
    """Hot-path PropertyEvaluation.save() calls must specify update_fields to avoid 89-column writes."""
    for path, func_name in [
        (API_PY, "_sync_persist_delisted"),
        (API_PY, "_sync_persist_parser_failure"),
        (DATA_VALIDATOR_PY, "tag_property_integrity"),
        (REPORT_GEN_PY, "_persist_report"),
    ]:
        tree = ast.parse(_read(path))
        found_func = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == func_name:
                found_func = node
                break
        assert found_func is not None, f"{func_name} not found in {path}"
        save_calls = [
            n
            for n in ast.walk(found_func)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "save"
        ]
        assert save_calls, f"Expected save() call in {func_name}"
        for call in save_calls:
            kw_names = {kw.arg for kw in call.keywords}
            assert "update_fields" in kw_names, (
                f"{func_name} in {os.path.basename(path)} calls .save() without update_fields="
            )


def test_investment_evaluator_avoids_like_binary_contains():
    """get_average_land_price must use __icontains instead of __contains (LIKE BINARY)."""
    src = _read(INVEST_EVAL_PY)
    assert not re.search(r"prefecture__contains\b", src)
    assert not re.search(r"city__contains\b", src)
    assert "prefecture__icontains=" in src
    assert "city__icontains=" in src
