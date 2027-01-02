"""Unit tests for Issue #2885: master Docker cache warmup and direct-runner unit shards."""

from pathlib import Path
import yaml


REPO_ROOT = Path(__file__).resolve().parents[4]


def test_cache_warmup_workflow_targets_master():
    path = REPO_ROOT / ".github" / "workflows" / "cache-warmup.yml"
    assert path.is_file(), f"Missing {path}"
    wf = yaml.safe_load(path.read_text(encoding="utf-8"))
    on_cfg = wf.get("on") or wf.get(True, {})
    assert "master" in on_cfg["push"]["branches"]
    assert "workflow_dispatch" in on_cfg
    steps = wf["jobs"]["warmup"]["steps"]
    build_step = next(s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    assert build_step["with"]["cache-from"] == "type=gha,scope=app"
    assert build_step["with"]["cache-to"] == "type=gha,mode=max,scope=app"


def test_test_yml_unit_shards_use_direct_runner_and_push_only_cache_to():
    path = REPO_ROOT / ".github" / "workflows" / "test.yml"
    wf = yaml.safe_load(path.read_text(encoding="utf-8"))
    includes = wf["jobs"]["test-matrix"]["strategy"]["matrix"]["include"]
    unit_jobs = [item for item in includes if item.get("category") == "unit"]
    assert len(unit_jobs) == 6
    for item in unit_jobs:
        assert item.get("direct_runner") is True
        assert "docker compose exec" not in item["command"]

    steps = wf["jobs"]["test-matrix"]["steps"]
    build_step = next(s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    assert "github.event_name == 'push'" in build_step["with"]["cache-to"]
    assert "!matrix.direct_runner" in build_step["if"]

    setup_py = next(s for s in steps if str(s.get("uses", "")).startswith("actions/setup-python@"))
    assert setup_py["uses"] == "actions/setup-python@v7"
    assert setup_py["with"]["python-version"] == "3.14"
    assert setup_py["with"]["cache"] == "pip"
