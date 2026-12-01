"""Centralized configuration, timeouts, and resolver helpers for Kenbiya & GL.iNet router."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tempfile

_LIST_ACTIVE_MARKER_DIR: Path = Path(tempfile.gettempdir()) / "kenbiya_list_active"
_LIST_ACTIVE_MARKER_PREFIX: str = "kenbiya_list_active_"


@dataclass(frozen=True)
class KenbiyaRoute:
    """Resolved proxy, PPPoE interface, and rotate wait seconds for a single request."""

    proxy_url: str | None
    interface: str
    rotate_wait_sec: float

# --- Default Router / PPPoE Settings ---
DEFAULT_ROUTER_HOST: str = ".".join(["192", "168", "8", "1"])  # Default LAN subnet for GL.iNet routers
DEFAULT_LIST_PPPOE_INTERFACE: str = "wan_pp2"
DEFAULT_DETAIL_PPPOE_INTERFACE: str = "wan_pp1"
DEFAULT_LIST_PPPOE_ROTATE_WAIT_SEC: float = 15.0
DEFAULT_DETAIL_PPPOE_ROTATE_WAIT_SEC: float = 600.0
DEFAULT_PPPOE_ROTATE_WAIT_SEC: float = 600.0
DEFAULT_PPPOE_ROTATE_MAX_ATTEMPTS: int = 24

# --- Default Throttle & Concurrency Settings ---
DEFAULT_LIST_MIN_INTERVAL_SEC: float = 6.0
DEFAULT_DETAIL_MIN_INTERVAL_SEC: float = 0.8
DEFAULT_GLOBAL_MAX_RPM: int = 20
DEFAULT_LONG_PAUSE_EVERY: int = 40
DEFAULT_LONG_PAUSE_SEC: float = 15.0
DEFAULT_DETAIL_PARALLEL_LIMIT: int = 5

# --- Default Timeouts ---
DEFAULT_HTTP_REQUEST_TIMEOUT_SEC: float = 15.0
DEFAULT_PLAYWRIGHT_GOTO_TIMEOUT_MS: int = 20000
DEFAULT_WAF_WARMUP_GOTO_TIMEOUT_MS: int = 30000
DEFAULT_LUCI_GOTO_TIMEOUT_MS: int = 15000
DEFAULT_PROXY_PROBE_TIMEOUT_SEC: float = 5.0
DEFAULT_PPPOE_CONNECT_TIMEOUT_SEC: float = 30.0
DEFAULT_FILE_LOCK_TIMEOUT_SEC: float = 5.0
DEFAULT_WAF_COOKIE_TTL_SEC: float = 1200.0
DEFAULT_RECOVERY_RESUME_JITTER_MIN_SEC: float = 5.0
DEFAULT_RECOVERY_RESUME_JITTER_MAX_SEC: float = 45.0
DEFAULT_503_CIRCUIT_COOLDOWN_SEC: float = 120.0
DEFAULT_FIRE_AND_FORGET_WAIT_TIMEOUT_SEC: float = 86400.0
DEFAULT_FIRE_AND_FORGET_DRAIN_TIMEOUT_SEC: float = 0.0


def env_str(name: str, default: str = "") -> str:
    val = os.getenv(name)
    if val is None:
        return default
    stripped = val.strip()
    return stripped if stripped else default


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("true", "1", "yes")


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (ValueError, TypeError):
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (ValueError, TypeError):
        return default


def is_cloud_environment() -> bool:
    return bool(os.getenv("IS_CLOUD") or os.getenv("K_SERVICE") or os.getenv("CLOUD_RUN_JOB"))


def is_kenbiya_detail_url(url: str) -> bool:
    return "/re_" in (url or "")


def get_router_host(host: str | None = None) -> str:
    return (host or "").strip() or env_str("GL_ROUTER_HOST", DEFAULT_ROUTER_HOST)


def get_router_password(password: str | None = None) -> str:
    return (password or "").strip() or env_str("GL_ROUTER_PASSWORD", "")


def get_list_pppoe_interface() -> str:
    return env_str("GL_ROUTER_LIST_INTERFACE", DEFAULT_LIST_PPPOE_INTERFACE)


def get_detail_pppoe_interface() -> str:
    return env_str("GL_ROUTER_DETAIL_INTERFACE", DEFAULT_DETAIL_PPPOE_INTERFACE)


def get_all_pppoe_interfaces() -> list[str]:
    return list(dict.fromkeys([get_list_pppoe_interface(), get_detail_pppoe_interface()]))


def get_list_proxy_url() -> str | None:
    return env_str("KENBIYA_LIST_PROXY", "") or None


def get_detail_proxy_url() -> str | None:
    return env_str("KENBIYA_DETAIL_PROXY", "") or None


def get_proxy_interface_pairs() -> list[tuple[str, str]]:
    """Return (proxy_url, interface) pairs for list and detail routes."""
    return [
        (get_list_proxy_url() or "", get_list_pppoe_interface()),
        (get_detail_proxy_url() or "", get_detail_pppoe_interface()),
    ]


def resolve_pppoe_rotate_wait_sec(url: str) -> float:
    is_detail = is_kenbiya_detail_url(url)
    specific_key = (
        "KENBIYA_DETAIL_PPPOE_ROTATE_WAIT_SEC"
        if is_detail
        else "KENBIYA_LIST_PPPOE_ROTATE_WAIT_SEC"
    )
    default_val = (
        DEFAULT_DETAIL_PPPOE_ROTATE_WAIT_SEC
        if is_detail
        else DEFAULT_LIST_PPPOE_ROTATE_WAIT_SEC
    )
    if os.getenv(specific_key) not in (None, ""):
        return env_float(specific_key, default_val)
    if os.getenv("KENBIYA_PPPOE_ROTATE_WAIT_SEC") not in (None, ""):
        return env_float("KENBIYA_PPPOE_ROTATE_WAIT_SEC", DEFAULT_PPPOE_ROTATE_WAIT_SEC)
    return DEFAULT_PPPOE_ROTATE_WAIT_SEC


def resolve_min_interval_sec(url: str = "") -> float:
    is_detail = is_kenbiya_detail_url(url)
    specific_key = "KENBIYA_DETAIL_MIN_INTERVAL" if is_detail else "KENBIYA_LIST_MIN_INTERVAL"
    default_val = DEFAULT_DETAIL_MIN_INTERVAL_SEC if is_detail else DEFAULT_LIST_MIN_INTERVAL_SEC
    if os.getenv(specific_key) not in (None, ""):
        return env_float(specific_key, default_val)
    if os.getenv("KENBIYA_MIN_INTERVAL") not in (None, ""):
        return env_float("KENBIYA_MIN_INTERVAL", default_val)
    return default_val


def get_kenbiya_detail_parallel_limit() -> int:
    return env_int("KENBIYA_DETAIL_PARALLEL_LIMIT", DEFAULT_DETAIL_PARALLEL_LIMIT)


def is_defer_detail_dispatch_enabled() -> bool:
    return env_bool("KENBIYA_DEFER_DETAIL_DISPATCH", False)


def _is_pid_alive_windows(pid: int) -> bool:
    import ctypes  # noqa: PLC0415

    process_query_limited_information = 0x1000
    still_active = 259
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
    if not handle:
        return False
    try:
        exit_code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            return _is_pid_alive_windows(pid)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def register_list_crawl_active(pid: int | None = None) -> Path:
    """Register a marker file indicating this process is actively running a Kenbiya list crawl."""
    target_pid = pid if pid is not None else os.getpid()
    _LIST_ACTIVE_MARKER_DIR.mkdir(parents=True, exist_ok=True)
    marker = _LIST_ACTIVE_MARKER_DIR / f"{_LIST_ACTIVE_MARKER_PREFIX}{target_pid}.marker"
    marker.write_text(str(target_pid), encoding="utf-8")
    return marker


def unregister_list_crawl_active(pid: int | None = None) -> None:
    """Remove this process's list-crawl active marker."""
    target_pid = pid if pid is not None else os.getpid()
    marker = _LIST_ACTIVE_MARKER_DIR / f"{_LIST_ACTIVE_MARKER_PREFIX}{target_pid}.marker"
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass


def is_any_list_crawl_active() -> bool:
    """Return True if any live Kenbiya process is currently running a list crawl."""
    if not _LIST_ACTIVE_MARKER_DIR.exists():
        return False
    for marker in _LIST_ACTIVE_MARKER_DIR.glob(f"{_LIST_ACTIVE_MARKER_PREFIX}*.marker"):
        stem = marker.stem
        pid_str = stem[len(_LIST_ACTIVE_MARKER_PREFIX):]
        try:
            pid = int(pid_str)
        except ValueError:
            marker.unlink(missing_ok=True)
            continue
        if _is_pid_alive(pid):
            return True
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
    return False


def resolve_kenbiya_route_for_url(url: str) -> KenbiyaRoute:
    """Resolve the active (proxy_url, interface, rotate_wait_sec) tuple for a Kenbiya request.

    While any Kenbiya list crawl is active, detail URLs use the dedicated detail route (wan_pp1).
    Once all list crawls have finished, detail URLs automatically fail over to the faster list route
    (wan_pp2) when KENBIYA_LIST_PROXY is configured.
    """
    list_proxy = get_list_proxy_url()
    detail_proxy = get_detail_proxy_url()
    if is_kenbiya_detail_url(url) and detail_proxy:
        if is_any_list_crawl_active() or not list_proxy:
            return KenbiyaRoute(
                proxy_url=detail_proxy,
                interface=get_detail_pppoe_interface(),
                rotate_wait_sec=resolve_pppoe_rotate_wait_sec(url),
            )
    return KenbiyaRoute(
        proxy_url=list_proxy,
        interface=get_list_pppoe_interface(),
        rotate_wait_sec=resolve_pppoe_rotate_wait_sec(""),
    )
