import importlib.util
from pathlib import Path


def _load_hook_guard():
    guard_path = Path(__file__).resolve().parents[4] / ".agents" / "scripts" / "hook_guard.py"
    spec = importlib.util.spec_from_file_location("hook_guard", guard_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_hook_guard_denies_direct_proxysql_stop():
    hook_guard = _load_hook_guard()
    verdict = hook_guard._evaluate_run_command(
        '& "gcloud.cmd" compute instances stop proxysql-instance-prod --zone=asia-northeast1-a'
    )
    assert verdict is not None
    assert verdict["decision"] == "deny"
    assert "ProxySQL protection" in verdict["reason"]


def test_hook_guard_denies_rest_api_proxysql_stop():
    hook_guard = _load_hook_guard()
    verdict = hook_guard._evaluate_run_command(
        'curl -X POST "https://compute.googleapis.com/compute/v1/projects/sumifu/zones/asia-northeast1-a/instances/proxysql-instance-prod/stop"'
    )
    assert verdict is not None
    assert verdict["decision"] == "deny"
    assert "ProxySQL protection" in verdict["reason"]


def test_hook_guard_denies_python_direct_proxysql_stop():
    hook_guard = _load_hook_guard()
    verdict = hook_guard._evaluate_run_command(
        'python3 -c "import package.utils.gcp_resources as gr; gr.stop_proxysql_instance()"'
    )
    assert verdict is not None
    assert verdict["decision"] == "deny"
    assert "ProxySQL protection" in verdict["reason"]

    verdict_rest = hook_guard._evaluate_run_command(
        'python3 -c "client.stop_instance(project_id, zone, \'proxysql-instance-prod\')"'
    )
    assert verdict_rest is not None
    assert verdict_rest["decision"] == "deny"
    assert "ProxySQL protection" in verdict_rest["reason"]

    verdict_url = hook_guard._evaluate_run_command(
        'python3 -c "url=f\'{client.BASE_URL}/projects/{pid}/zones/{zone}/instances/{name}/stop\'; resp=client._session.post(url)"'
    )
    assert verdict_url is not None
    assert verdict_url["decision"] == "deny"
    assert "ProxySQL protection" in verdict_url["reason"]


def test_hook_guard_allows_safe_ensure_resources_stopped():
    hook_guard = _load_hook_guard()
    verdict = hook_guard._evaluate_run_command(
        'python3 src/crawler/scripts/ensure_resources_stopped.py --grace-period-sec 0'
    )
    assert verdict is None


def test_hook_guard_denies_general_gcloud_commands():
    hook_guard = _load_hook_guard()
    verdict = hook_guard._evaluate_run_command(
        'gcloud compute instances describe proxysql-instance-prod --zone=asia-northeast1-a'
    )
    assert verdict is not None
    assert verdict["decision"] == "deny"
    assert "Principle 1.1 violation: Direct execution of 'gcloud' CLI is strictly forbidden" in verdict["reason"]
