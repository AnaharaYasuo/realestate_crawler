"""Unit tests for unified ProxySQL VM ZONE_RESOURCE_POOL_EXHAUSTED machine-type fallback (Issue #2257 / #2322)."""

from unittest.mock import MagicMock

from package.utils import gcp_resources
from package.utils.gcp_iap_tunnel import ZoneResourcePoolExhaustedError


def test_retry_start_with_fallback_machine_types_rest_steps_through_candidates() -> None:
    chosen_types: list[str] = []
    client = MagicMock()

    def fake_set(project_id: str, zone: str, instance_name: str, *, machine_type: str, timeout_sec: float = 60.0) -> None:
        chosen_types.append(machine_type)

    def fake_start(project_id: str, zone: str, instance_name: str, *, timeout_sec: float = 120.0) -> None:
        if chosen_types and chosen_types[-1] == "e2-small":
            raise ZoneResourcePoolExhaustedError("ZONE_RESOURCE_POOL_EXHAUSTED")

    client.set_machine_type.side_effect = fake_set
    client.start_instance.side_effect = fake_start

    ok, chosen = gcp_resources.retry_start_with_fallback_machine_types_rest(
        client,
        "sumifu",
        "proxysql-instance-prod",
        "asia-northeast1-a",
        current_machine_type="e2-micro",
    )

    assert ok is True
    assert chosen == "g1-small"
    assert "e2-small" in chosen_types
    assert "g1-small" in chosen_types
    assert "e2-micro" not in chosen_types


def test_retry_start_with_fallback_machine_types_rest_stops_on_non_exhausted_error() -> None:
    client = MagicMock()
    client.start_instance.side_effect = RuntimeError("PERMISSION_DENIED")

    ok, err = gcp_resources.retry_start_with_fallback_machine_types_rest(
        client,
        "sumifu",
        "proxysql-instance-prod",
        "asia-northeast1-a",
        current_machine_type="e2-micro",
    )

    assert ok is False
    assert "PERMISSION_DENIED" in err
    assert client.set_machine_type.call_count == 1
    assert client.start_instance.call_count == 1
