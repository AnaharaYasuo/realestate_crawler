"""Unit tests for unified ProxySQL VM ZONE_RESOURCE_POOL_EXHAUSTED machine-type fallback (Issue #2257)."""

from types import SimpleNamespace

from package.utils import gcp_resources


def test_retry_start_with_fallback_machine_types_gcloud_steps_through_candidates() -> None:
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(cmd)
        if "set-machine-type" in cmd:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        # Fail e2-small with ZONE_RESOURCE_POOL_EXHAUSTED, succeed on g1-small
        if any("--machine-type=e2-small" in c for c in calls) and not any(
            "--machine-type=g1-small" in c for c in calls
        ):
            return SimpleNamespace(returncode=1, stdout="", stderr="ZONE_RESOURCE_POOL_EXHAUSTED")
        return SimpleNamespace(returncode=0, stdout="started", stderr="")

    ok, chosen = gcp_resources.retry_start_with_fallback_machine_types_gcloud(
        "gcloud",
        "proxysql-instance-prod",
        "asia-northeast1-a",
        project_id="sumifu",
        current_machine_type="e2-micro",
        run_cmd=fake_runner,
    )

    assert ok is True
    assert chosen == "g1-small"
    assert any("--machine-type=e2-small" in c for c in calls)
    assert any("--machine-type=g1-small" in c for c in calls)
    assert not any("--machine-type=e2-micro" in c for c in calls)


def test_retry_start_with_fallback_machine_types_gcloud_stops_on_non_exhausted_error() -> None:
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(cmd)
        if "set-machine-type" in cmd:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="PERMISSION_DENIED")

    ok, err = gcp_resources.retry_start_with_fallback_machine_types_gcloud(
        "gcloud",
        "proxysql-instance-prod",
        "asia-northeast1-a",
        current_machine_type="e2-micro",
        run_cmd=fake_runner,
    )

    assert ok is False
    assert "PERMISSION_DENIED" in err
    assert len(calls) == 2  # set-machine-type + start for first candidate only
