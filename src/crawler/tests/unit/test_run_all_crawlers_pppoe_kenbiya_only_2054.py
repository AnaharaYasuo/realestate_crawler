"""Unit tests for Issue #2054: skip router PPPoE reconnect/disconnect for non-kenbiya runs."""
from unittest.mock import patch


def test_should_manage_router_pppoe():
    from scripts.ops import run_all_crawlers

    assert run_all_crawlers.should_manage_router_pppoe([("kenbiya", "mansion")]) is True
    assert run_all_crawlers.should_manage_router_pppoe([("mitsui", "mansion"), ("kenbiya", "tochi")]) is True
    assert run_all_crawlers.should_manage_router_pppoe([("mitsui", "mansion"), ("sumifu", "kodate")]) is False
    assert run_all_crawlers.should_manage_router_pppoe([]) is False


def test_disconnect_router_pppoe_if_managed_skips_when_non_kenbiya():
    from scripts.ops import run_all_crawlers

    run_all_crawlers._RUN_MANAGES_ROUTER_PPPOE = False
    with patch("package.utils.router_controller.ensure_router_pppoe_disconnected") as mock_disc:
        assert run_all_crawlers.disconnect_router_pppoe_if_managed() is False
        mock_disc.assert_not_called()


def test_disconnect_router_pppoe_if_managed_calls_when_kenbiya():
    from scripts.ops import run_all_crawlers

    run_all_crawlers._RUN_MANAGES_ROUTER_PPPOE = True
    try:
        with patch("package.utils.router_controller.ensure_router_pppoe_disconnected") as mock_disc:
            assert run_all_crawlers.disconnect_router_pppoe_if_managed() is True
            mock_disc.assert_called_once()
    finally:
        run_all_crawlers._RUN_MANAGES_ROUTER_PPPOE = False
