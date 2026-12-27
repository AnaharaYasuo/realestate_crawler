"""Automated Architectural Fitness Functions (Layer 3 Governance Harness - Issue #1151 & #1160).

Continuously enforces the project-wide quality and architecture gates:
  - Gate 1: Documentation SSOT & Antigravity Customization Integrity (0 duplicate .md filenames in docs/)
  - Gate 2: Core Model & Parser Reference Compliance (InvestmentBaseModel, blank=True schema invariant, single-save detail lifecycle)
  - Gate 3: Unified SiteRegistry 10-Point Wiring Completeness (all companies & crawl jobs wired)
  - Gate 4: Property-Type 0% Misclassification & ML Valuation Invariants (4-layer defense, GroupKFold, P10 interval)
  - Gate 5: Strict AST Import & Layer Boundaries
"""
from collections import Counter
import inspect
from pathlib import Path
from unittest.mock import MagicMock, patch

from bs4 import BeautifulSoup
from django.apps import apps
import numpy as np

import setup_env  # noqa: F401
from package.api.api import ApiAsyncProcBase, ParseDetailPageAsyncBase
from package.ml.inference.ensemble import (
    compute_prediction_interval_p10,
    compute_risk_adjusted_bargain_score,
)
from package.ml.training.pipeline import DEFAULT_MAX_TRAINING_ITEMS
from package.models.base import InvestmentBaseModel, PropertyBaseModel
from package.parser import sumifuParser
from package.parser.investmentParser import InvestmentParser
from package.site_registry import verify_all_registered_sites
from package.utils.property_type_detector import PropertyTypeDetector


REPO_ROOT = Path(__file__).resolve().parents[4]

OPTIONAL_SPEC_TEXT_FIELDS = frozenset({
    "syuzenTsumitateStr",
    "kanrihiStr",
    "tochikenri",
    "kenpeiStr",
    "yousekiStr",
    "kenpeiYousekiStr",
    "setsudou",
    "setsumenStr",
    "douroHabaStr",
    "balconyMensekiStr",
    "kaisuStr",
    "kasitampokikan",
    "hikiwatashi",
    "genkyo",
    "biko",
    "chushajo",
    "youtoChiiki",
    "chimoku",
    "chisei",
    "toshiKeikaku",
})


class _DummyInvestmentParser(InvestmentParser):
    def createEntity(self):
        return None


class _DummyDetailApi(ParseDetailPageAsyncBase):
    def _generateParser(self):
        return MagicMock()

    def _getLocalPararellLimit(self):
        return 1

    def _getCloudPararellLimit(self):
        return 1

    def _getTimeOutSecond(self):
        return 10

    def _getApiKey(self):
        return ""


class TestArchitectureHarness:
    def test_gate1_documentation_ssot_and_antigravity_harness_files(self):
        """Gate 1: Zero duplicate markdown filenames in docs/ and required Antigravity harness files exist."""
        docs_dir = REPO_ROOT / "docs"
        md_files = [p.name for p in docs_dir.rglob("*.md")]
        counts = Counter(md_files)
        duplicates = {name: cnt for name, cnt in counts.items() if cnt > 1}
        assert duplicates == {}, f"Duplicate markdown filenames found in docs/: {duplicates}"

        required_files = [
            REPO_ROOT / ".agents" / "AGENTS.md",
            REPO_ROOT / ".agents" / "hooks.json",
            REPO_ROOT / ".agents" / "scripts" / "hook_guard.py",
            REPO_ROOT / ".agents" / "skills" / "onboard-new-site" / "SKILL.md",
            REPO_ROOT / "docs" / "AGENTS.md",
            REPO_ROOT / "src" / "crawler" / "package" / "models" / "AGENTS.md",
            REPO_ROOT / "src" / "crawler" / "package" / "parser" / "AGENTS.md",
            REPO_ROOT / "src" / "crawler" / "package" / "ml" / "AGENTS.md",
        ]
        for req in required_files:
            assert req.exists(), f"Required governance harness file missing: {req}"

        hook_guard_src = (REPO_ROOT / ".agents" / "scripts" / "hook_guard.py").read_text(encoding="utf-8")
        assert "_check_issue_pr_and_push_guard" in hook_guard_src
        issue_gate_src = (REPO_ROOT / ".github" / "workflows" / "issue-gate.yml").read_text(encoding="utf-8")
        assert "pulls.listFiles" in issue_gate_src
        assert "ci_governance_gate.py" in issue_gate_src
        assert (REPO_ROOT / "src" / "crawler" / "package" / "utils" / "ci_governance_gate.py").exists()

        # Verify Issue #2527: Long-running job verification policy invariants
        env_policy_src = (REPO_ROOT / ".agents" / "policies" / "environment_control_policy.md").read_text(encoding="utf-8")
        assert "長時間実行ジョブの強制終了誤認防止" in env_policy_src
        assert "全ジョブ消化または停止リミット到達の一次証跡確認の義務" in env_policy_src
        agents_src = (REPO_ROOT / ".agents" / "AGENTS.md").read_text(encoding="utf-8")
        assert "長時間実行ジョブの強制終了誤認防止" in agents_src

        # Verify Issue #2530: Permanent mandatory 30-minute periodic reporting across all jobs
        assert "全ジョブ 30分間隔定期進捗報告義務原則" in env_policy_src
        assert "PeriodicProgressReporter" in env_policy_src
        assert "全ジョブ 30分間隔定期進捗報告の恒久義務付け" in agents_src
        from package.utils.periodic_progress_reporter import DEFAULT_REPORT_INTERVAL_SECONDS

        assert DEFAULT_REPORT_INTERVAL_SECONDS == 1800

        mandatory_job_scripts = [
            REPO_ROOT / "src" / "crawler" / "scripts" / "ops" / "run_all_crawlers.py",
            REPO_ROOT / "src" / "crawler" / "scripts" / "ops" / "run_ttl_expired_recrawl.py",
            REPO_ROOT / "src" / "crawler" / "scripts" / "ops" / "run_pipeline.py",
            REPO_ROOT / "src" / "crawler" / "scripts" / "ops" / "run_ml_pipeline.py",
            REPO_ROOT / "src" / "crawler" / "scripts" / "ops" / "run_bulk_ml_evaluation.py",
            REPO_ROOT / "src" / "crawler" / "scripts" / "sync_all_potentials.py",
        ]
        for script_path in mandatory_job_scripts:
            script_src = script_path.read_text(encoding="utf-8")
            assert "PeriodicProgressReporter" in script_src, (
                f"Job script {script_path.name} must integrate PeriodicProgressReporter (Issue #2530)"
            )


    def test_gate2_model_and_parser_reference_compliance(self):
        """Gate 2: InvestmentBaseModel is abstract, decimal 億円 parses without 10x inflation, no sys reload."""
        assert InvestmentBaseModel._meta.abstract is True
        p = _DummyInvestmentParser()
        assert p._parse_price("1.5億円") == 150_000_000

        sumifu_src = inspect.getsource(sumifuParser)
        assert "importlib.reload(sys)" not in sumifu_src
        assert "Chrome/74." not in ApiAsyncProcBase.USER_AGENT

    def test_gate2_concrete_models_blank_true_and_detail_single_save(self):
        """Gate 2 (Issue #1160): All concrete property models allow blank=True on nullable/optional fields, and ParseDetailPageAsyncBase does not double-save in _afterRunProc."""
        schema_violations: list[str] = []
        strict_legacy_models = {"MitsuiInvestmentKodate"}
        strict_legacy_fields = {("TokyuTochi", "chimoku")}
        for model in apps.get_models():
            if not issubclass(model, PropertyBaseModel) or model._meta.abstract or model.__name__ in strict_legacy_models:
                continue
            for field in model._meta.local_fields:
                if getattr(field, "primary_key", False) or (model.__name__, field.name) in strict_legacy_fields:
                    continue
                if getattr(field, "null", False) and not getattr(field, "blank", False):
                    schema_violations.append(f"{model.__name__}.{field.name} has null=True without blank=True")
                elif field.name in OPTIONAL_SPEC_TEXT_FIELDS and not getattr(field, "blank", False):
                    schema_violations.append(f"{model.__name__}.{field.name} is an optional spec field without blank=True")

        assert schema_violations == [], "Model schema blank=True violations:\n" + "\n".join(schema_violations)

        detail_api = _DummyDetailApi()
        mock_item = MagicMock()
        detail_api._save_item_with_retry = MagicMock()
        with patch("package.api.api.close_old_connections"):
            detail_api._afterRunProc([mock_item])
        detail_api._save_item_with_retry.assert_not_called()

    def test_gate3_unified_site_registry_completeness(self):
        """Gate 3: All registered sites and crawl jobs pass 10-point wiring verification and dynamic model resolution."""
        from package.site_registry import SiteRegistry

        report = verify_all_registered_sites()
        assert report["missing"] == [], f"SiteRegistry wiring errors: {report['missing']}"
        assert report["total_sites"] >= 30
        assert report["total_jobs"] >= 104

        unresolved = [
            (comp, ptype)
            for comp, ptype in SiteRegistry.get_all_jobs()
            if SiteRegistry.resolve_model_class(comp, ptype) is None
        ]
        assert unresolved == [], f"SiteRegistry.resolve_model_class failed for jobs: {unresolved}"

    def test_gate4_property_type_defense_and_ml_invariants(self):
        """Gate 4: 4-Layer PropertyTypeDetector defense and ML P10 / training cap invariants hold."""
        soup = BeautifulSoup(
            "<html><body><nav>マンション 戸建て 土地</nav><main><h1>売地 120㎡</h1></main></body></html>",
            "html.parser",
        )
        clean_text = PropertyTypeDetector.extract_clean_body_text(soup)
        assert "マンション" not in clean_text

        ok, actual_type, reason = PropertyTypeDetector.validate_physical_invariants(
            {"price": 50000000, "tochiMenseki": None, "senyuMenseki": 65.0, "kaisuStr": "5階"},
            "tochi",
        )
        assert ok is False and actual_type == "mansion" and bool(reason)

        # 2GiB RAM コンテナ環境下での OOM 防止のため安全上限は 10,000〜50,000 件の範囲 (Issue #1513)
        assert 10000 <= DEFAULT_MAX_TRAINING_ITEMS <= 50000
        pts, p10s = compute_prediction_interval_p10(
            {"lgb": np.array([np.log1p(100.0)]), "xgb": np.array([np.log1p(110.0)])},
            {"lgb": 0.5, "xgb": 0.5},
            1.0,
            np.array([60.0]),
        )
        assert p10s[0] < pts[0]
        score = compute_risk_adjusted_bargain_score(4500.0, float(pts[0]), float(p10s[0]))
        assert 0.0 < score <= 1.0

    def test_gate5_architectural_import_and_layer_boundaries(self):
        """Gate 5: Strict AST import dependency rules preventing layer inversion and cycles."""
        import ast

        package_root = REPO_ROOT / "src" / "crawler" / "package"
        models_dir = package_root / "models"
        ml_dir = package_root / "ml"

        violations: list[str] = []

        forbidden_in_models = {"package.parser", "package.api", "package.ml"}
        for py_path in models_dir.rglob("*.py"):
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if any(alias.name == f or alias.name.startswith(f + ".") for f in forbidden_in_models):
                            violations.append(f"{py_path.name} imports forbidden module: {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module and any(node.module == f or node.module.startswith(f + ".") for f in forbidden_in_models):
                    violations.append(f"{py_path.name} imports from forbidden module: {node.module}")

        forbidden_in_ml = {"package.parser", "package.api"}
        for py_path in ml_dir.rglob("*.py"):
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if any(alias.name == f or alias.name.startswith(f + ".") for f in forbidden_in_ml):
                            violations.append(f"{py_path.name} imports forbidden module: {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module and any(node.module == f or node.module.startswith(f + ".") for f in forbidden_in_ml):
                    violations.append(f"{py_path.name} imports from forbidden module: {node.module}")

        assert violations == [], "Architectural layer import boundary violations found:\n" + "\n".join(violations)

    def test_gate6_no_gcp_cli_subprocess_in_runtime_code(self):
        """Gate 6: Forbid direct gcloud/gsutil/bq CLI invocations in src/crawler runtime code (Issue #2322)."""
        import ast

        crawler_root = REPO_ROOT / "src" / "crawler"
        forbidden_exact = frozenset({"gcloud", "gcloud.cmd", "gsutil", "gsutil.cmd", "bq", "bq.cmd", "start-iap-tunnel"})
        forbidden_prefixes = ("gcloud ", "gcloud.cmd ", "gsutil ", "gsutil.cmd ", "bq ", "bq.cmd ")
        violations: list[str] = []

        for py_path in crawler_root.rglob("*.py"):
            if "tests" in py_path.parts or "__pycache__" in py_path.parts:
                continue
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.List, ast.Tuple)):
                    for elt in node.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            val = elt.value.strip().lower()
                            if val in forbidden_exact or val.startswith(forbidden_prefixes):
                                rel = py_path.relative_to(REPO_ROOT)
                                violations.append(f"{rel}:{node.lineno} contains forbidden GCP CLI token {elt.value!r}")
                elif isinstance(node, ast.Call):
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            val = arg.value.strip().lower()
                            if val in forbidden_exact or val.startswith(forbidden_prefixes):
                                rel = py_path.relative_to(REPO_ROOT)
                                violations.append(f"{rel}:{node.lineno} passes forbidden GCP CLI token {arg.value!r}")

        assert violations == [], "Direct GCP CLI invocations are forbidden in runtime Python code:\n" + "\n".join(
            violations
        )

    def test_gate7_all_public_api_routes_documented_in_openapi(self):
        """Gate 7: Every public Flask route in evaluation_routes.py & viewer_api_routes.py must be documented in docs/api/openapi.yaml (Issue #2493)."""
        import ast
        import yaml

        from scripts.generate_swagger_spec import get_openapi_spec_dict

        openapi_path = REPO_ROOT / "docs" / "api" / "openapi.yaml"
        assert openapi_path.is_file(), f"Missing OpenAPI spec: {openapi_path}"
        openapi_data = yaml.safe_load(openapi_path.read_text(encoding="utf-8"))
        assert isinstance(openapi_data, dict)
        documented_paths: dict = openapi_data.get("paths") or {}

        # 1. Verify docs/api/openapi.yaml is in exact sync with generate_swagger_spec.py
        expected_spec = yaml.safe_load(
            yaml.dump(get_openapi_spec_dict(), allow_unicode=True, sort_keys=False, width=120)
        )
        assert openapi_data == expected_spec, (
            "docs/api/openapi.yaml is out of sync with src/crawler/scripts/generate_swagger_spec.py. "
            "Run `python3 src/crawler/scripts/generate_swagger_spec.py`."
        )

        # 2. Extract all @*_bp.route('/api/...') paths and HTTP methods (excluding OPTIONS)
        route_files = (
            REPO_ROOT / "src" / "crawler" / "routes" / "evaluation_routes.py",
            REPO_ROOT / "src" / "crawler" / "routes" / "viewer_api_routes.py",
        )
        missing: list[str] = []
        for route_file in route_files:
            for path, method in _extract_api_route_methods(route_file, ast):
                ops = documented_paths.get(path) or {}
                if method not in ops:
                    missing.append(f"{method.upper()} {path} ({route_file.name})")

        assert missing == [], (
            "Undocumented public API routes found (Swagger First principle violated):\n"
            + "\n".join(missing)
        )


def _normalize_flask_path_to_openapi(path: str) -> str:
    import re

    return re.sub(r"<(?:[^:>]+:)?([^>]+)>", r"{\1}", path)


def _extract_route_methods_from_decorator(deco, ast_mod) -> list[tuple[str, str]]:
    if not isinstance(deco, ast_mod.Call):
        return []
    func = deco.func
    if not (isinstance(func, ast_mod.Attribute) and func.attr == "route"):
        return []
    if not deco.args or not isinstance(deco.args[0], ast_mod.Constant) or not isinstance(deco.args[0].value, str):
        return []
    raw_path = deco.args[0].value
    if not raw_path.startswith("/api/"):
        return []

    methods = ["get"]
    for kw in deco.keywords:
        if kw.arg == "methods" and isinstance(kw.value, (ast_mod.List, ast_mod.Tuple)):
            parsed = [
                elt.value.lower()
                for elt in kw.value.elts
                if isinstance(elt, ast_mod.Constant) and isinstance(elt.value, str)
            ]
            if parsed:
                methods = parsed
    norm_path = _normalize_flask_path_to_openapi(raw_path)
    return [(norm_path, m) for m in methods if m != "options"]


def _extract_api_route_methods(route_file: Path, ast_mod) -> list[tuple[str, str]]:
    tree = ast_mod.parse(route_file.read_text(encoding="utf-8"), filename=str(route_file))
    found: list[tuple[str, str]] = []
    for node in ast_mod.walk(tree):
        if isinstance(node, (ast_mod.FunctionDef, ast_mod.AsyncFunctionDef)):
            for deco in node.decorator_list:
                found.extend(_extract_route_methods_from_decorator(deco, ast_mod))
    return found

