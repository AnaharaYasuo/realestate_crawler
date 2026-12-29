"""
Resource limiter and dynamic concurrency calculation based on available machine/container memory (Issue #895).
"""
import logging
import os

from package.utils.crawl_jobs import is_cloud_environment

logger = logging.getLogger(__name__)


def _read_int_from_file(file_path: str) -> int | None:
    """Read single integer from file if exists, else None."""
    if not os.path.exists(file_path):
        return None
    try:
        with open(file_path, encoding="utf-8") as f:
            val = f.read().strip()
        if val and val != "max" and val.isdigit():
            return int(val)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Failed reading {file_path}: {e}")
    return None


def _read_cgroup_limit_mb() -> int | None:
    """Read remaining available memory in MB under cgroup limits (limit - current usage)."""
    limit_usage_pairs = (
        ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes"),
    )
    for limit_file, usage_file in limit_usage_pairs:
        limit_bytes = _read_int_from_file(limit_file)
        if limit_bytes is not None and 0 < limit_bytes < (1024**4):
            usage_bytes = _read_int_from_file(usage_file)
            if usage_bytes is not None:
                avail_bytes = max(0, limit_bytes - usage_bytes)
                return int(avail_bytes / (1024 * 1024))
    return None


def _read_proc_meminfo_mb() -> int | None:
    """Read available or total memory in MB from /proc/meminfo."""
    if not os.path.exists("/proc/meminfo"):
        return None
    try:
        mem_info = {}
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = parts[1].strip().split()[0]
                    if val.isdigit():
                        mem_info[key] = int(val)
        if "MemAvailable" in mem_info:
            return int(mem_info["MemAvailable"] / 1024)
        if "MemTotal" in mem_info:
            return int(mem_info["MemTotal"] / 1024)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Failed reading /proc/meminfo: {e}")
    return None


def _read_sysconf_mb() -> int | None:
    """Read total physical memory in MB from os.sysconf."""
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            return int((pages * page_size) / (1024 * 1024))
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Failed reading os.sysconf: {e}")
    return None


def _read_windows_memory_details_mb() -> tuple[int, int] | None:
    """Read (available physical MB, available commit/pagefile MB) on Windows via GlobalMemoryStatusEx."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            avail_phys_mb = int(status.ullAvailPhys / (1024 * 1024))
            avail_commit_mb = int(status.ullAvailPageFile / (1024 * 1024))
            return avail_phys_mb, avail_commit_mb
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Failed reading Windows memory status: {e}")
    return None


def _read_windows_mem_mb() -> int | None:
    """Read available physical memory in MB on Windows via GlobalMemoryStatusEx."""
    details = _read_windows_memory_details_mb()
    if details is None:
        return None
    return details[0]


def detect_available_memory_mb() -> int | None:
    """
    Detect available memory in MB for the current container / host environment.
    Takes the minimum of cgroup remaining memory and host available memory.
    """
    candidates = []
    cgroup_mb = _read_cgroup_limit_mb()
    if cgroup_mb is not None:
        candidates.append(cgroup_mb)

    proc_mb = _read_proc_meminfo_mb()
    if proc_mb is not None:
        candidates.append(proc_mb)

    if not candidates:
        win_mb = _read_windows_mem_mb()
        if win_mb is not None:
            candidates.append(win_mb)

    if not candidates:
        sysconf_mb = _read_sysconf_mb()
        if sysconf_mb is not None:
            candidates.append(sysconf_mb)

    return min(candidates) if candidates else None


def detect_memory_headroom_mb() -> int | None:
    """Detect effective memory headroom in MB to prevent both physical OOM and Windows commit-limit crashes.

    On Windows, returns ``min(avail_phys_mb, avail_commit_mb)`` so impending commit exhaustion
    (``STATUS_COMMITMENT_LIMIT`` / ``0xc00001ad``) throttles Playwright launches before DWM or
    desktop renderers crash. On Linux/containers, returns the minimum of cgroup remaining
    memory and ``MemAvailable``.
    """
    candidates: list[int] = []
    cgroup_mb = _read_cgroup_limit_mb()
    if cgroup_mb is not None:
        candidates.append(cgroup_mb)

    proc_mb = _read_proc_meminfo_mb()
    if proc_mb is not None:
        candidates.append(proc_mb)

    if not candidates:
        win_details = _read_windows_memory_details_mb()
        if win_details is not None:
            candidates.append(min(win_details[0], win_details[1]))
        else:
            win_mb = _read_windows_mem_mb()
            if win_mb is not None:
                candidates.append(win_mb)

    if not candidates:
        sysconf_mb = _read_sysconf_mb()
        if sysconf_mb is not None:
            candidates.append(sysconf_mb)

    return min(candidates) if candidates else None


DEFAULT_PLAYWRIGHT_MIN_RESERVE_MB = 1024.0
DEFAULT_PLAYWRIGHT_MB_PER_BROWSER = 512.0
DEFAULT_PLAYWRIGHT_HARD_FLOOR_MB = 512.0
_PLAYWRIGHT_BROWSER_PROC_TOKENS = (
    "chrome-headless-shell",
    "headless_shell",
    "ms-playwright",
)


def _is_playwright_browser_proc_info(name: str, cmdline_joined: str) -> bool:
    name_l = name.lower()
    cmd_l = cmdline_joined.lower()
    if "chrome-headless-shell" in name_l or "headless_shell" in name_l:
        return True
    return bool(
        ("chrome" in name_l or "chromium" in name_l)
        and any(
            tok in cmd_l
            for tok in ("ms-playwright", "--remote-debugging-pipe", "playwright_chromiumdev_profile")
        )
    )


def count_running_playwright_browsers() -> int:
    """Count top-level Playwright browser processes currently running on this host.

    Counts only browser root processes (excluding GPU/renderer/utility child processes
    whose parent is also a Playwright browser process). Returns 0 if psutil is unavailable.
    """
    try:
        import psutil
    except ImportError:
        return 0

    matched_pids: set[int] = set()
    parent_by_pid: dict[int, int] = {}
    try:
        for proc in psutil.process_iter(["pid", "ppid", "name", "cmdline"]):
            try:
                info = proc.info
                pid = int(info.get("pid") or 0)
                if pid <= 0:
                    continue
                name = str(info.get("name") or "")
                cmdline = info.get("cmdline") or []
                cmd_joined = " ".join(str(x) for x in cmdline) if isinstance(cmdline, (list, tuple)) else str(cmdline)
                if _is_playwright_browser_proc_info(name, cmd_joined):
                    matched_pids.add(pid)
                    parent_by_pid[pid] = int(info.get("ppid") or 0)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
    except Exception as exc:  # noqa: BLE001
        logger.debug("count_running_playwright_browsers failed: %s", exc)
        return 0

    return sum(1 for pid in matched_pids if parent_by_pid.get(pid, 0) not in matched_pids)


def _env_positive_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw.strip())
        return val if val > 0 else default
    except ValueError:
        return default


def compute_dynamic_playwright_slots(
    requested_max: int,
    *,
    avail_mb: float | None = None,
    reserve_mb: float | None = None,
    mb_per_browser: float | None = None,
    global_max_slots: int | None = None,
    active_external_browsers: int | None = None,
) -> int:
    """Compute how many Playwright browser instances may safely run concurrently right now.

    Formula:
      - If effective memory headroom < ``reserve_mb`` (default 1024MB): return ``0`` (pause).
      - Otherwise: ``mem_slots = max(1, int((headroom - reserve_mb) // mb_per_browser))``
        bounded by ``requested_max`` and optional ``PLAYWRIGHT_MAX_GLOBAL_SLOTS`` minus any
        already-running external Playwright browsers.
    """
    requested = max(1, int(requested_max))
    effective_reserve = (
        float(reserve_mb)
        if reserve_mb is not None
        else _env_positive_float("PLAYWRIGHT_MIN_RESERVE_MB", DEFAULT_PLAYWRIGHT_MIN_RESERVE_MB)
    )
    effective_per_browser = (
        float(mb_per_browser)
        if mb_per_browser is not None
        else _env_positive_float("PLAYWRIGHT_MB_PER_BROWSER", DEFAULT_PLAYWRIGHT_MB_PER_BROWSER)
    )
    effective_global_max = global_max_slots
    if effective_global_max is None:
        raw_global = os.getenv("PLAYWRIGHT_MAX_GLOBAL_SLOTS")
        if raw_global and raw_global.strip().isdigit() and int(raw_global.strip()) > 0:
            effective_global_max = int(raw_global.strip())

    headroom = detect_memory_headroom_mb() if avail_mb is None else avail_mb
    if headroom is None:
        allowed = requested
    elif headroom < effective_reserve:
        return 0
    else:
        headroom_above_reserve = max(0.0, float(headroom) - effective_reserve)
        mem_slots = max(1, int(headroom_above_reserve // max(64.0, effective_per_browser)))
        allowed = min(requested, mem_slots)

    if effective_global_max is not None and effective_global_max > 0:
        external = max(0, int(active_external_browsers or 0))
        remaining_global = max(0, int(effective_global_max) - external)
        allowed = min(allowed, remaining_global)

    return max(0, allowed)


LOW_MEMORY_WORKER_CAP_THRESHOLD_MB = 8192
LOW_MEMORY_DETAIL_CONCURRENCY_DEFAULT = "2"
DEFAULT_GLOBAL_DETAIL_CONCURRENCY_LIMIT = 12
DEFAULT_ATHOME_DETAIL_CONCURRENCY = 1


def compute_dynamic_global_detail_limit(
    avail_mb: int | None = None,
    cpu_count: int | None = None,
    max_cap: int | None = None,
) -> int:
    """Compute cross-company global detail concurrency limit from host CPU and live free RAM."""
    effective_mb = detect_available_memory_mb() if avail_mb is None else avail_mb
    cpus = max(1, (os.cpu_count() or 4) if cpu_count is None else cpu_count)

    if effective_mb is None:
        mem_budget = DEFAULT_GLOBAL_DETAIL_CONCURRENCY_LIMIT
    elif effective_mb < 1024:
        mem_budget = 4
    elif effective_mb < 2048:
        mem_budget = 6
    elif effective_mb < 3072:
        mem_budget = 10
    elif effective_mb < 4096:
        mem_budget = 12
    elif effective_mb < 6144:
        mem_budget = 16
    else:
        mem_budget = 20

    cpu_cap = max(4, cpus * 2)
    dynamic_limit = min(mem_budget, cpu_cap)
    if max_cap is not None and max_cap > 0:
        return max(1, min(dynamic_limit, max_cap))
    return max(1, dynamic_limit)


def compute_allocated_detail_concurrency(
    per_company_cap: int,
    global_limit: int | None,
    active_jobs: int = 1,
    is_playwright: bool = False,
    playwright_cap: int = DEFAULT_ATHOME_DETAIL_CONCURRENCY,
) -> int:
    """Compute per-process detail concurrency bounded by per-company cap and global budget."""
    effective_cap = max(1, per_company_cap)
    if is_playwright:
        effective_cap = min(effective_cap, max(1, playwright_cap))
    if global_limit is None or global_limit <= 0:
        return effective_cap
    jobs = max(1, active_jobs)
    return max(1, min(effective_cap, global_limit // jobs))


def _parse_positive_int(raw: str | None) -> int | None:
    """Parse a strictly positive integer string, or return None."""
    if not raw:
        return None
    stripped = raw.strip()
    if stripped.isdigit() and int(stripped) > 0:
        return int(stripped)
    return None


def _resolve_global_detail_limit(
    env: dict[str, str],
    effective_mb: int | None,
) -> int | None:
    """Resolve dynamic or capped global detail concurrency limit from env."""
    raw_global = (
        env.get("LOCAL_GLOBAL_DETAIL_CONCURRENCY_LIMIT")
        or os.getenv("LOCAL_GLOBAL_DETAIL_CONCURRENCY_LIMIT")
        or ""
    ).strip().lower()
    if raw_global == "auto":
        return compute_dynamic_global_detail_limit(avail_mb=effective_mb)
    cap = _parse_positive_int(raw_global)
    if cap is not None:
        return compute_dynamic_global_detail_limit(avail_mb=effective_mb, max_cap=cap)
    return None


def apply_memory_safe_worker_env(
    env: dict[str, str],
    avail_mb: int | None = None,
    active_jobs: int = 1,
    is_playwright: bool = False,
) -> dict[str, str]:
    """Apply per-company and dynamic global-budget detail/worker concurrency caps to child_env."""
    effective_mb = detect_available_memory_mb() if avail_mb is None else avail_mb
    if effective_mb is not None and effective_mb <= LOW_MEMORY_WORKER_CAP_THRESHOLD_MB:
        env.setdefault("LOCAL_DETAIL_CONCURRENCY", LOW_MEMORY_DETAIL_CONCURRENCY_DEFAULT)
        env.setdefault("LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY", LOW_MEMORY_DETAIL_CONCURRENCY_DEFAULT)

    global_limit = _resolve_global_detail_limit(env, effective_mb)
    if global_limit is None and not is_playwright:
        return env

    if global_limit is not None:
        env["EFFECTIVE_GLOBAL_DETAIL_CONCURRENCY_LIMIT"] = str(global_limit)

    pw_cap = (
        _parse_positive_int(env.get("ATHOME_DETAIL_CONCURRENCY") or os.getenv("ATHOME_DETAIL_CONCURRENCY"))
        or DEFAULT_ATHOME_DETAIL_CONCURRENCY
    )
    for key in ("LOCAL_DETAIL_CONCURRENCY", "LOCAL_CRAWLER_LOCAL_WORKER_CONCURRENCY"):
        per_cap = _parse_positive_int(env.get(key))
        if per_cap is not None:
            allocated = compute_allocated_detail_concurrency(
                per_company_cap=per_cap,
                global_limit=global_limit,
                active_jobs=active_jobs,
                is_playwright=is_playwright,
                playwright_cap=pw_cap,
            )
            env[key] = str(allocated)
    return env


def _resolve_concurrency_env() -> tuple[int | None, int | None]:
    """Resolve parallel and playwright parallel from environment variables."""
    if is_cloud_environment():
        raw_p = os.getenv("CLOUD_CRAWLER_PARALLEL") or os.getenv("CRAWLER_PARALLEL")
        raw_pw = os.getenv("CLOUD_CRAWLER_PLAYWRIGHT_PARALLEL") or os.getenv("CRAWLER_PLAYWRIGHT_PARALLEL")
    else:
        raw_p = os.getenv("LOCAL_CRAWLER_PARALLEL") or os.getenv("CRAWLER_PARALLEL")
        raw_pw = os.getenv("LOCAL_CRAWLER_PLAYWRIGHT_PARALLEL") or os.getenv("CRAWLER_PLAYWRIGHT_PARALLEL")

    p = int(raw_p) if (raw_p and raw_p.strip().lower() != "auto" and raw_p.isdigit() and int(raw_p) > 0) else None
    pw = int(raw_pw) if (raw_pw and raw_pw.strip().lower() != "auto" and raw_pw.isdigit() and int(raw_pw) >= 0) else None
    return p, pw


def _is_auto_company_parallel() -> bool:
    """Return True when LOCAL_CRAWLER_PARALLEL/CRAWLER_PARALLEL is explicitly set to 'auto'."""
    if is_cloud_environment():
        raw_p = os.getenv("CLOUD_CRAWLER_PARALLEL") or os.getenv("CRAWLER_PARALLEL") or ""
    else:
        raw_p = os.getenv("LOCAL_CRAWLER_PARALLEL") or os.getenv("CRAWLER_PARALLEL") or ""
    return raw_p.strip().lower() == "auto"


def _determine_auto_company_tier(avail_mb: int, default_p: int, default_pw: int) -> tuple[int, int, str]:
    """Detail-first dynamic company tiers when LOCAL_CRAWLER_PARALLEL=auto."""
    cpu_cap = max(3, os.cpu_count() or 4)
    if avail_mb < 512:
        return 0, 0, "CriticalMemory (<512MB)"
    if avail_mb < 1024:
        return min(2, cpu_cap), 1, "SevereMemory (<1GB)"
    if avail_mb <= 2048:
        return min(4, cpu_cap), 1, "TightMemory (<=2GB)"
    if avail_mb <= 8192:
        return min(6, cpu_cap), 1, "StandardMemory (2-8GB)"
    return min(max(default_p, 8), cpu_cap), min(default_pw, 2), "HighMemory (>8GB)"


def _determine_memory_tier_defaults(
    avail_mb: int | None,
    default_p: int,
    default_pw: int,
) -> tuple[int, int, str]:
    """Determine safe default concurrency and tier name based on available memory."""
    if avail_mb is None:
        return default_p, default_pw, "Undetermined"
    if _is_auto_company_parallel():
        return _determine_auto_company_tier(avail_mb, default_p, default_pw)
    if avail_mb < 512:
        return 0, 0, "CriticalMemory (<512MB)"
    if avail_mb <= 4096:
        return 3, 1, "LowMemory (<=4GB)"
    if avail_mb <= 8192:
        return 5, 2, "MediumMemory (<=8GB)"
    return default_p, default_pw, "HighMemory (>8GB)"


def get_resource_aware_concurrency(
    default_parallel: int = 7,
    default_playwright_parallel: int = 3,
) -> tuple[int, int, str]:
    """
    Calculate safe concurrency levels based on available memory and environment variables.
    Returns:
        (parallel, playwright_parallel, reason_str)
    """
    env_p, env_pw = _resolve_concurrency_env()
    avail_mb = detect_available_memory_mb()
    safe_p, safe_pw, tier = _determine_memory_tier_defaults(
        avail_mb, default_parallel, default_playwright_parallel
    )

    p = env_p if env_p is not None else safe_p
    pw = env_pw if env_pw is not None else safe_pw

    if env_p is not None or env_pw is not None:
        reason = f"Detected available memory: {avail_mb}MB ({tier}), but overridden by environment variables (parallel={p}, playwright_parallel={pw})"
    else:
        reason = f"Detected available memory: {avail_mb}MB ({tier}). Applied safe concurrency (parallel={p}, playwright_parallel={pw})"

    return p, pw, reason
