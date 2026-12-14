"""Issue #2193: Unit tests for New Relic APM direct log forwarding (Logs in Context),
deduplicated Cloud Logging sink filter, API slow-request/exception diagnostics,
and full Cloud Run / batch script instrumentation.
"""
import ast
import os
import time
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask
from package.utils.api_logger import setup_api_logging
from package.utils.newrelic_helper import init_new_relic

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../.."))
TERRAFORM_DIR = os.path.join(REPO_ROOT, "terraform")


def _extract_tf_resource(content: str, resource_type: str, resource_name: str) -> str:
    header = f'resource "{resource_type}" "{resource_name}"'
    start = content.find(header)
    assert start >= 0, f"{header} not found"
    brace = content.find("{", start)
    assert brace >= 0, f"opening brace for {header} not found"
    depth = 0
    for idx in range(brace, len(content)):
        ch = content[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return content[brace : idx + 1]
    raise AssertionError(f"closing brace for {header} not found")


def _mock_newrelic_modules():
    mock_agent = MagicMock()
    mock_module = MagicMock()
    mock_module.agent = mock_agent
    return mock_agent, {"newrelic": mock_module, "newrelic.agent": mock_agent}


def test_init_new_relic_enables_apm_direct_log_forwarding_by_default():
    """init_new_relic() must enable APM Logs in Context forwarding env vars by default."""
    mock_agent, modules = _mock_newrelic_modules()
    observed = {}

    def _capture_env(*args, **kwargs):
        for key in (
            "NEW_RELIC_APPLICATION_LOGGING_ENABLED",
            "NEW_RELIC_APPLICATION_LOGGING_FORWARDING_ENABLED",
            "NEW_RELIC_APPLICATION_LOGGING_FORWARDING_CONTEXT_DATA_ENABLED",
            "NEW_RELIC_APPLICATION_LOGGING_METRICS_ENABLED",
        ):
            observed[key] = os.environ.get(key)

    mock_agent.initialize.side_effect = _capture_env

    with (
        patch.dict(os.environ, {"NEW_RELIC_LICENSE_KEY": "test_license_key"}, clear=True),
        patch.dict("sys.modules", modules),
    ):
        assert init_new_relic() is True

    assert observed["NEW_RELIC_APPLICATION_LOGGING_ENABLED"] == "true"
    assert observed["NEW_RELIC_APPLICATION_LOGGING_FORWARDING_ENABLED"] == "true"
    assert observed["NEW_RELIC_APPLICATION_LOGGING_FORWARDING_CONTEXT_DATA_ENABLED"] == "true"
    assert observed["NEW_RELIC_APPLICATION_LOGGING_METRICS_ENABLED"] == "true"


def test_init_new_relic_respects_explicit_forwarding_override():
    """Explicit env var override (e.g. 'false') must not be clobbered by init_new_relic()."""
    mock_agent, modules = _mock_newrelic_modules()
    observed = {}

    def _capture_env(*args, **kwargs):
        observed["forwarding"] = os.environ.get("NEW_RELIC_APPLICATION_LOGGING_FORWARDING_ENABLED")

    mock_agent.initialize.side_effect = _capture_env

    env = {
        "NEW_RELIC_LICENSE_KEY": "test_license_key",
        "NEW_RELIC_APPLICATION_LOGGING_FORWARDING_ENABLED": "false",
    }
    with (
        patch.dict(os.environ, env, clear=True),
        patch.dict("sys.modules", modules),
    ):
        assert init_new_relic() is True

    assert observed["forwarding"] == "false"


def test_api_logger_emits_slow_request_warning_with_db_target():
    """Slow API responses exceeding threshold must emit [API SlowRequest] warning with DB host/port."""
    app = Flask(__name__)
    setup_api_logging(app)

    @app.route("/api/viewer/properties")
    def slow_endpoint():
        time.sleep(0.02)
        return {"ok": True}, 200

    with patch.dict(
        os.environ,
        {
            "API_SLOW_REQUEST_THRESHOLD_MS": "5",
            "DB_HOST": "10.0.0.5",
            "DB_PORT": "3306",
        },
    ), patch("package.utils.api_logger.logging.warning") as mock_warn:
        client = app.test_client()
        resp = client.get("/api/viewer/properties")
        assert resp.status_code == 200

    slow_calls = [str(c) for c in mock_warn.call_args_list if "[API SlowRequest]" in str(c)]
    assert len(slow_calls) == 1
    assert "/api/viewer/properties" in slow_calls[0]
    assert "10.0.0.5:3306" in slow_calls[0]


def test_api_logger_reports_unhandled_exception_with_db_context_and_notice_error():
    """Unhandled exceptions (e.g. DB timeout) must emit [API Exception] error log and notice_error."""
    app = Flask(__name__)
    app.config["TESTING"] = False
    setup_api_logging(app)

    @app.route("/api/evaluation/predict-by-url")
    def failing_endpoint():
        raise TimeoutError("MySQL connection timed out after 30s")

    with patch.dict(
        os.environ,
        {
            "DB_HOST": "10.0.0.5",
            "DB_PORT": "3306",
        },
    ), patch("package.utils.api_logger.logging.error") as mock_err, patch(
        "package.utils.api_logger.notice_error"
    ) as mock_notice:
        client = app.test_client()
        resp = client.get("/api/evaluation/predict-by-url")
        assert resp.status_code == 500

    exc_calls = [str(c) for c in mock_err.call_args_list if "[API Exception]" in str(c)]
    assert len(exc_calls) >= 1
    assert "/api/evaluation/predict-by-url" in exc_calls[0]
    assert "TimeoutError" in exc_calls[0]
    assert "10.0.0.5:3306" in exc_calls[0]

    mock_notice.assert_called_once()
    err_arg, kwargs = mock_notice.call_args[0][0], mock_notice.call_args[1]
    assert isinstance(err_arg, TimeoutError)
    params = kwargs.get("custom_params", {})
    assert params["endpoint"] == "/api/evaluation/predict-by-url"
    assert params["db_host"] == "10.0.0.5"
    assert params["db_port"] == "3306"


@pytest.mark.parametrize(
    ("tf_file", "resource_type", "resource_name"),
    [
        ("cloud_run_api_service.tf", "google_cloud_run_v2_service", "estimation_api_service"),
        ("cloud_run_crawler_service.tf", "google_cloud_run_v2_service", "crawler_worker_service"),
        ("cloud_run_job.tf", "google_cloud_run_v2_job", "crawler_pipeline_job"),
        ("cloud_run_job.tf", "google_cloud_run_v2_job", "ml_pipeline_job"),
        ("cloud_run_job.tf", "google_cloud_run_v2_job", "crawler_dispatcher_job"),
        ("cloud_run_job.tf", "google_cloud_run_v2_job", "recrawl_anomalies_job"),
    ],
)
def test_terraform_cloud_run_resources_have_nr_direct_log_forwarding_env(
    tf_file, resource_type, resource_name
):
    """All major Cloud Run services and jobs must wire NEW_RELIC_LICENSE_KEY and APM log forwarding env vars."""
    tf_path = os.path.join(TERRAFORM_DIR, tf_file)
    with open(tf_path, encoding="utf-8") as f:
        content = f.read()

    block = _extract_tf_resource(content, resource_type, resource_name)
    for env_name in (
        "NEW_RELIC_LICENSE_KEY",
        "NEW_RELIC_APP_NAME",
        "NEW_RELIC_DISTRIBUTED_TRACING_ENABLED",
        "NEW_RELIC_APPLICATION_LOGGING_ENABLED",
        "NEW_RELIC_APPLICATION_LOGGING_FORWARDING_ENABLED",
        "NEW_RELIC_APPLICATION_LOGGING_FORWARDING_CONTEXT_DATA_ENABLED",
        "NEW_RELIC_APPLICATION_LOGGING_METRICS_ENABLED",
    ):
        assert env_name in block, f"{env_name} missing in {tf_file}:{resource_name}"


def test_terraform_log_sink_excludes_cloud_run_stdout_but_keeps_infra_and_platform_logs():
    """new_relic_log_sink must avoid double-ingesting Cloud Run stdout while keeping Cloud SQL, GCE, and platform logs."""
    tf_path = os.path.join(TERRAFORM_DIR, "new_relic_gcp_integration.tf")
    with open(tf_path, encoding="utf-8") as f:
        content = f.read()

    sink_block = _extract_tf_resource(content, "google_logging_project_sink", "new_relic_log_sink")
    assert 'resource.type = "cloudsql_database"' in sink_block
    assert 'resource.type = "gce_instance"' in sink_block
    assert 'resource.type = "cloud_run_revision"' in sink_block
    assert 'resource.type = "cloud_run_job"' in sink_block
    assert 'NOT logName:"run.googleapis.com%2Fstdout"' in sink_block


@pytest.mark.parametrize(
    "script_relpath",
    [
        "src/crawler/scripts/ops/run_ml_pipeline.py",
        "src/crawler/scripts/ops/run_dispatcher.py",
    ],
)
def test_batch_ops_scripts_initialize_and_shutdown_new_relic(script_relpath):
    """Batch ops scripts must import and invoke both init_new_relic and shutdown_new_relic."""
    script_path = os.path.join(REPO_ROOT, script_relpath)
    with open(script_path, encoding="utf-8") as f:
        tree = ast.parse(f.read())

    imported_names = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    called_names = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }

    assert "init_new_relic" in imported_names, f"init_new_relic not imported in {script_relpath}"
    assert "shutdown_new_relic" in imported_names, f"shutdown_new_relic not imported in {script_relpath}"
    assert "init_new_relic" in called_names, f"init_new_relic() not called in {script_relpath}"
    assert "shutdown_new_relic" in called_names, f"shutdown_new_relic() not called in {script_relpath}"
