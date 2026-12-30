"""Playwright browser launch helpers, dynamic OOM-safe slot gating, and strict process cleanup."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import gc
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from package.utils.resource_limiter import (
    DEFAULT_PLAYWRIGHT_HARD_FLOOR_MB,
    DEFAULT_PLAYWRIGHT_MB_PER_BROWSER,
    DEFAULT_PLAYWRIGHT_MIN_RESERVE_MB,
    compute_dynamic_playwright_slots,
    count_running_playwright_browsers,
    detect_memory_headroom_mb,
)

logger = logging.getLogger(__name__)

_REV_DIR_RE = re.compile(r"^chromium-(\d+)$")
_SYSTEM_CHROME_CANDIDATES: tuple[str, ...] = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
)
_CHROMIUM_BIN_REL_PATHS: tuple[str, ...] = (
    "chrome-linux64/chrome",
    "chrome-linux/chrome",
    "chrome-win64/chrome.exe",
    "chrome-win/chrome.exe",
    "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
)
_HEADLESS_SHELL_REL_PATHS: tuple[str, ...] = (
    "chrome-headless-shell-linux64/chrome-headless-shell",
    "chrome-headless-shell-linux/headless_shell",
    "chrome-headless-shell-win64/chrome-headless-shell.exe",
    "chrome-headless-shell-win/headless_shell.exe",
)


def _has_matching_headless_shell(default_exe: Path) -> bool:
    """Return True if the sibling chromium_headless_shell-<rev> binary exists."""
    # Typical layout: <root>/chromium-<rev>/chrome-linux64/chrome
    for parent in default_exe.parents:
        m = _REV_DIR_RE.match(parent.name)
        if m:
            rev = m.group(1)
            shell_dir = parent.parent / f"chromium_headless_shell-{rev}"
            if shell_dir.is_dir():
                for rel in _HEADLESS_SHELL_REL_PATHS:
                    if (shell_dir / rel).is_file():
                        return True
            return False
    return True


def _iter_ms_playwright_roots(default_exe: Path | None) -> list[Path]:
    roots: list[Path] = []
    env_path = os.getenv("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env_path and env_path != "0":
        roots.append(Path(env_path))
    if default_exe is not None:
        for parent in default_exe.parents:
            if _REV_DIR_RE.match(parent.name):
                roots.append(parent.parent)
                break
    home_cache = Path.home() / ".cache" / "ms-playwright"
    roots.append(home_cache)
    unique: list[Path] = []
    seen: set[str] = set()
    for r in roots:
        key = str(r)
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


def _find_chromium_binary_in_dir(entry: Path) -> Path | None:
    for rel in _CHROMIUM_BIN_REL_PATHS:
        cand = entry / rel
        if cand.is_file():
            return cand
    return None


def _collect_root_chromium_candidates(root: Path) -> list[tuple[int, Path]]:
    if not root.is_dir():
        return []
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    found: list[tuple[int, Path]] = []
    for entry in entries:
        m = _REV_DIR_RE.match(entry.name)
        if not m or not entry.is_dir():
            continue
        binary = _find_chromium_binary_in_dir(entry)
        if binary is not None:
            found.append((int(m.group(1)), binary))
    return found


def _find_installed_ms_playwright_chromium(roots: list[Path]) -> str | None:
    """Find the newest installed chromium-<rev> executable across ms-playwright roots."""
    candidates: list[tuple[int, Path]] = []
    for root in roots:
        candidates.extend(_collect_root_chromium_candidates(root))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return str(candidates[0][1])


def _extract_default_exe(browser_type: Any) -> Path | None:
    if browser_type is None:
        return None
    raw_exe = getattr(browser_type, "executable_path", None)
    if isinstance(raw_exe, str) and raw_exe.strip():
        return Path(raw_exe.strip())
    return None


def _find_system_chrome() -> str | None:
    for bin_name in _SYSTEM_CHROME_CANDIDATES:
        found = shutil.which(bin_name)
        if found and Path(found).is_file():
            return found
    return None


def resolve_chromium_executable_path(
    browser_type: Any = None,
    headless: bool = True,
) -> str | None:
    """Resolve a working Chromium/Chrome executable path when Playwright's default is missing.

    Returns ``None`` when Playwright's default pinned binaries are present and usable,
    so standard Playwright behavior is preserved untouched.
    """
    env_override = os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", "").strip()
    if env_override and Path(env_override).is_file():
        return env_override

    default_exe = _extract_default_exe(browser_type)
    if default_exe is not None and default_exe.is_file():
        if not headless or _has_matching_headless_shell(default_exe):
            return None
        return str(default_exe)

    ms_chrome = _find_installed_ms_playwright_chromium(_iter_ms_playwright_roots(default_exe))
    if ms_chrome:
        return ms_chrome

    return _find_system_chrome()


def build_chromium_launch_kwargs(
    browser_type: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Return Playwright ``chromium.launch`` kwargs with automatic ``executable_path`` fallback."""
    launch_kwargs: dict[str, Any] = dict(kwargs)
    if launch_kwargs.get("channel"):
        return launch_kwargs
    existing_exe = launch_kwargs.get("executable_path")
    if isinstance(existing_exe, str) and existing_exe.strip() and Path(existing_exe.strip()).is_file():
        return launch_kwargs

    headless = bool(launch_kwargs.get("headless", True))
    resolved = resolve_chromium_executable_path(browser_type=browser_type, headless=headless)
    if resolved:
        launch_kwargs["executable_path"] = resolved
        logger.info("[PlaywrightFallback] Using resolved Chromium executable: %s", resolved)
    return launch_kwargs


_NON_UTF8_META_CHARSET_RE = re.compile(
    r'(<meta\b[^>]*\bcharset\s*=\s*["\']?)(?:euc-jp|euc_jp|shift_jis|shift-jis|sjis|cp932)(["\']?[^>]*>)',
    flags=re.IGNORECASE,
)


def normalize_playwright_html_charset(content_str: str) -> bytes:
    """Rewrite non-UTF-8 <meta charset> declarations before encoding Playwright DOM to UTF-8 bytes.

    Playwright's ``page.content()`` always returns a decoded Python ``str``. Encoding it as UTF-8
    while leaving ``<meta charset="EUC-JP">`` or ``Shift_JIS`` intact causes ``BeautifulSoup(..., "lxml")``
    to mis-decode UTF-8 bytes and silently truncate the document at the first Japanese character.
    """
    normalized = _NON_UTF8_META_CHARSET_RE.sub(r"\1utf-8\2", content_str)
    return normalized.encode("utf-8")


# ---------------------------------------------------------------------------
# OOM-safe dynamic Playwright slot control & strict browser process lifecycle
# ---------------------------------------------------------------------------

LOW_MEMORY_CHROMIUM_ARGS: tuple[str, ...] = (
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-default-apps",
    "--mute-audio",
    "--no-first-run",
    "--renderer-process-limit=1",
)

LOW_MEMORY_CHROME_CHANNEL_ARGS: tuple[str, ...] = (
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-default-apps",
    "--mute-audio",
    "--no-first-run",
    "--renderer-process-limit=1",
)

DEFAULT_PLAYWRIGHT_CLOSE_TIMEOUT_SEC = 8.0
DEFAULT_PLAYWRIGHT_POLL_INTERVAL_SEC = 2.0
DEFAULT_PLAYWRIGHT_PAUSE_MAX_WAIT_SEC = 60.0
DEFAULT_PLAYWRIGHT_RELAX_COOLDOWN_SEC = 45.0
DEFAULT_PLAYWRIGHT_LAUNCH_STAGGER_SEC = 3.0
DEFAULT_PLAYWRIGHT_INFLIGHT_TTL_SEC = 15.0


def _is_pid_running_lightweight(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil

        return bool(psutil.pid_exists(pid))
    except ImportError:
        pass
    if os.name == "nt":
        try:
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return exit_code.value == 259  # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class CrossProcessPlaywrightCoordinator:
    """File-locked cross-process coordinator for launch staggering and in-flight memory accounting.

    When multiple crawler Python processes run concurrently, two processes could otherwise inspect
    the same free-RAM reading simultaneously and launch Chromium in parallel before either browser's
    memory appears in OS counters. This coordinator tracks short-lived in-flight launch reservations
    (with PID liveness & TTL pruning) and the last global launch timestamp.
    """

    def __init__(
        self,
        state_path: str | None = None,
        *,
        inflight_ttl_sec: float = DEFAULT_PLAYWRIGHT_INFLIGHT_TTL_SEC,
        enabled: bool | None = None,
    ) -> None:
        self._state_path = state_path or os.getenv(
            "PLAYWRIGHT_GATE_STATE_FILE",
            os.path.join(tempfile.gettempdir(), "playwright_memory_gate_state.json"),
        )
        self._inflight_ttl_sec = max(1.0, float(inflight_ttl_sec))
        if enabled is not None:
            self._enabled = enabled
        else:
            raw_dis = os.getenv("PLAYWRIGHT_CROSS_PROCESS_COORD_DISABLED", "false").strip().lower()
            in_pytest = bool(os.getenv("PYTEST_CURRENT_TEST")) and not os.getenv("PLAYWRIGHT_GATE_STATE_FILE")
            self._enabled = raw_dis not in ("true", "1", "yes") and not in_pytest

    @property
    def enabled(self) -> bool:
        return self._enabled

    @staticmethod
    def _try_lock_file(fh: Any) -> bool:
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    @staticmethod
    def _unlock_file(fh: Any) -> None:
        with contextlib.suppress(OSError):
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    @contextlib.contextmanager
    def _file_lock(self, timeout_sec: float = 3.0):
        lock_path = f"{self._state_path}.lock"
        os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
        with open(lock_path, "a+b") as fh:
            locked = False
            deadline = time.monotonic() + timeout_sec
            try:
                while not locked:
                    locked = self._try_lock_file(fh)
                    if locked or time.monotonic() >= deadline:
                        break
                    time.sleep(0.02)
                yield
            finally:
                if locked:
                    self._unlock_file(fh)

    def _prune_inflight_entries(self, raw_inflight: Any, now_wall: float) -> dict[str, dict[str, Any]]:
        if not isinstance(raw_inflight, dict):
            return {}
        pruned: dict[str, dict[str, Any]] = {}
        for token, meta in raw_inflight.items():
            if not isinstance(meta, dict):
                continue
            ts = float(meta.get("ts", 0.0))
            pid = int(meta.get("pid", 0))
            if (now_wall - ts) > self._inflight_ttl_sec:
                continue
            if pid > 0 and not _is_pid_running_lightweight(pid):
                continue
            pruned[str(token)] = {"pid": pid, "ts": ts, "mb": float(meta.get("mb", 0.0))}
        return pruned

    def _read_state_unlocked(self, now_wall: float) -> dict[str, Any]:
        default_state: dict[str, Any] = {"last_launch_wall": 0.0, "inflight": {}}
        if not os.path.exists(self._state_path):
            return default_state
        try:
            with open(self._state_path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return default_state
            return {
                "last_launch_wall": float(data.get("last_launch_wall", 0.0)),
                "inflight": self._prune_inflight_entries(data.get("inflight", {}), now_wall),
            }
        except (OSError, ValueError, TypeError):
            return default_state

    def _write_state_unlocked(self, state: dict[str, Any]) -> None:
        try:
            dir_name = os.path.dirname(self._state_path) or "."
            os.makedirs(dir_name, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=dir_name, delete=False, encoding="utf-8") as tf:
                json.dump(state, tf)
                tmp_path = tf.name
            os.replace(tmp_path, self._state_path)
        except OSError as exc:
            logger.debug("Failed writing Playwright gate state: %s", exc)

    def inspect_and_reserve(
        self,
        *,
        stagger_sec: float,
        reserve_mb_for_browser: float,
        raw_avail_mb: float | None,
        min_reserve_mb: float,
    ) -> tuple[bool, float, str | None, float | None]:
        """Atomically check global stagger + in-flight reserved MB across processes and reserve 1 launch.

        Returns ``(granted, wait_sec, token, adjusted_avail_mb)``.
        """
        if not self._enabled:
            return True, 0.0, None, raw_avail_mb

        now_wall = time.time()
        with self._file_lock():
            state = self._read_state_unlocked(now_wall)
            inflight: dict[str, dict[str, Any]] = state["inflight"]
            reserved_mb = sum(float(v.get("mb", 0.0)) for v in inflight.values())
            adjusted_avail = (
                max(0.0, float(raw_avail_mb) - reserved_mb)
                if raw_avail_mb is not None
                else None
            )

            # Enforce global launch stagger across all processes
            last_launch = float(state.get("last_launch_wall", 0.0))
            if stagger_sec > 0 and last_launch > 0:
                elapsed = now_wall - last_launch
                if 0 <= elapsed < stagger_sec:
                    self._write_state_unlocked(state)
                    return False, max(0.05, stagger_sec - elapsed), None, adjusted_avail

            # Reject reservation if adjusted headroom after other in-flight launches falls below reserve
            if adjusted_avail is not None and adjusted_avail < min_reserve_mb:
                self._write_state_unlocked(state)
                return False, 0.0, None, adjusted_avail

            token = uuid.uuid4().hex
            inflight[token] = {
                "pid": os.getpid(),
                "ts": now_wall,
                "mb": max(0.0, float(reserve_mb_for_browser)),
            }
            state["last_launch_wall"] = now_wall
            self._write_state_unlocked(state)
            return True, 0.0, token, adjusted_avail

    def release_reservation(self, token: str | None) -> None:
        """Release an in-flight launch reservation once browser memory is settled or launch finishes."""
        if not self._enabled or not token:
            return
        now_wall = time.time()
        with self._file_lock():
            state = self._read_state_unlocked(now_wall)
            if token in state["inflight"]:
                state["inflight"].pop(token, None)
                self._write_state_unlocked(state)


class PlaywrightMemoryExhaustedError(RuntimeError):
    """Raised when system memory stays below the OOM safety floor and launching a browser would risk crashing the host."""


def merge_chromium_args(*arg_lists: list[str] | tuple[str, ...] | None) -> list[str]:
    """Merge Chromium CLI args while preserving order and removing exact duplicates."""
    merged: list[str] = []
    seen: set[str] = set()
    for args in arg_lists:
        if not args:
            continue
        for item in args:
            if item not in seen:
                seen.add(item)
                merged.append(item)
    return merged


_MANAGED_BROWSER_PIDS_LOCK = threading.Lock()
_MANAGED_BROWSER_PIDS: set[int] = set()
_PLAYWRIGHT_CHILD_NAME_TOKENS = (
    "chrome",
    "chromium",
    "headless_shell",
    "playwright",
)


def _is_playwright_child_process(name: str, cmdline_joined: str) -> bool:
    name_l = name.lower()
    cmd_l = cmdline_joined.lower()
    if any(tok in name_l for tok in _PLAYWRIGHT_CHILD_NAME_TOKENS):
        return True
    return bool("node" in name_l and "playwright" in cmd_l)


def snapshot_child_playwright_pids(parent_pid: int | None = None) -> set[int]:
    """Return PIDs of Playwright browser / driver descendant processes under ``parent_pid``."""
    try:
        import psutil
    except ImportError:
        return set()

    root_pid = parent_pid if parent_pid is not None else os.getpid()
    pids: set[int] = set()
    try:
        parent = psutil.Process(root_pid)
        for child in parent.children(recursive=True):
            try:
                name = child.name() or ""
                cmdline = child.cmdline() or []
                cmd_joined = " ".join(str(x) for x in cmdline)
                if _is_playwright_child_process(name, cmd_joined):
                    pids.add(child.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception as exc:  # noqa: BLE001
        logger.debug("snapshot_child_playwright_pids failed: %s", exc)
    return pids


def _collect_surviving_proc_tree(psutil_mod: Any, pids: set[int]) -> dict[int, Any]:
    targets: dict[int, Any] = {}
    for pid in pids:
        try:
            proc = psutil_mod.Process(pid)
            if not proc.is_running():
                continue
            targets[proc.pid] = proc
            for desc in proc.children(recursive=True):
                if desc.is_running():
                    targets[desc.pid] = desc
        except (psutil_mod.NoSuchProcess, psutil_mod.AccessDenied):
            continue
    return targets


def terminate_playwright_pids(pids: set[int], *, wait_timeout_sec: float = 3.0) -> int:
    """Terminate and force-kill any surviving Playwright browser / driver PIDs (including descendants)."""
    if not pids:
        return 0
    try:
        import psutil
    except ImportError:
        return 0

    targets = _collect_surviving_proc_tree(psutil, pids)
    if not targets:
        return 0

    procs = list(targets.values())
    for proc in procs:
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            proc.terminate()

    _, alive = psutil.wait_procs(procs, timeout=max(0.2, float(wait_timeout_sec)))
    for proc in alive:
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            proc.kill()
    if alive:
        psutil.wait_procs(alive, timeout=1.5)

    logger.warning(
        "[PlaywrightCleanup] Force-reaped %d leftover Playwright browser/driver process(es): %s",
        len(procs),
        sorted(targets.keys()),
    )
    return len(procs)


def _register_managed_pids(pids: set[int]) -> None:
    if not pids:
        return
    with _MANAGED_BROWSER_PIDS_LOCK:
        _MANAGED_BROWSER_PIDS.update(pids)


def _unregister_managed_pids(pids: set[int]) -> None:
    if not pids:
        return
    with _MANAGED_BROWSER_PIDS_LOCK:
        _MANAGED_BROWSER_PIDS.difference_update(pids)


def _cleanup_registered_managed_pids() -> None:
    with _MANAGED_BROWSER_PIDS_LOCK:
        leftover = set(_MANAGED_BROWSER_PIDS)
        _MANAGED_BROWSER_PIDS.clear()
    if leftover:
        terminate_playwright_pids(leftover, wait_timeout_sec=2.0)


atexit.register(_cleanup_registered_managed_pids)


async def _await_with_timeout_shielded(coro: Any, timeout_sec: float, label: str) -> None:
    """Run an async cleanup coroutine under a bounded timeout even during task cancellation."""
    if coro is None:
        return
    try:
        await asyncio.wait_for(asyncio.shield(coro), timeout=max(0.5, float(timeout_sec)))
    except asyncio.CancelledError:
        # Ensure cleanup completes (up to timeout) before propagating cancellation
        with contextlib.suppress(Exception):
            await asyncio.wait_for(coro, timeout=max(0.5, float(timeout_sec)))
        raise
    except Exception as exc:  # noqa: BLE001
        logger.debug("[PlaywrightCleanup] %s warning: %s", label, exc)


def _env_float_positive(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw.strip())
        return val if val > 0 else default
    except ValueError:
        return default


def _resolve_float_option(explicit: float | None, env_name: str, default: float) -> float:
    if explicit is not None:
        return float(explicit)
    return _env_float_positive(env_name, default)


def _resolve_launch_stagger_sec(explicit: float | None) -> float:
    if explicit is not None:
        return max(0.0, float(explicit))
    raw_stag = os.getenv("PLAYWRIGHT_LAUNCH_STAGGER_SEC")
    if raw_stag and raw_stag.strip():
        try:
            return max(0.0, float(raw_stag.strip()))
        except ValueError:
            return DEFAULT_PLAYWRIGHT_LAUNCH_STAGGER_SEC
    return 0.0 if os.getenv("PYTEST_CURRENT_TEST") else DEFAULT_PLAYWRIGHT_LAUNCH_STAGGER_SEC


def _resolve_slow_start(explicit: bool | None) -> bool:
    if explicit is not None:
        return bool(explicit)
    return os.getenv("PLAYWRIGHT_SLOW_START", "true").strip().lower() not in ("false", "0", "no")


def _fmt_mb(avail_mb: float | None) -> str:
    return f"{avail_mb:.0f}" if avail_mb is not None else "unknown"


class DynamicPlaywrightSlotGate:
    """Async gate that dynamically bounds concurrent Playwright browsers from live OS memory headroom.

    - Shrinks immediately when physical RAM or Windows commit charge drops.
    - Relaxes gradually (+1 slot per cooldown) to prevent simultaneous browser launch spikes.
    - Refuses to launch (raises ``PlaywrightMemoryExhaustedError``) if memory remains below
      ``hard_floor_mb`` after ``pause_max_wait_sec`` so the OS/DWM/desktop cannot be OOM-killed.
    """

    def __init__(
        self,
        max_slots: int = 2,
        *,
        reserve_mb: float | None = None,
        mb_per_browser: float | None = None,
        hard_floor_mb: float | None = None,
        poll_interval_sec: float | None = None,
        pause_max_wait_sec: float | None = None,
        relax_cooldown_sec: float | None = None,
        launch_stagger_sec: float | None = None,
        slow_start: bool | None = None,
        global_max_slots: int | None = None,
        memory_reader: Callable[[], float | None] | None = None,
        **hooks: Any,
    ) -> None:
        self.max_slots = max(1, int(max_slots))
        self.reserve_mb = _resolve_float_option(reserve_mb, "PLAYWRIGHT_MIN_RESERVE_MB", DEFAULT_PLAYWRIGHT_MIN_RESERVE_MB)
        self.mb_per_browser = _resolve_float_option(
            mb_per_browser, "PLAYWRIGHT_MB_PER_BROWSER", DEFAULT_PLAYWRIGHT_MB_PER_BROWSER
        )
        self.hard_floor_mb = _resolve_float_option(
            hard_floor_mb, "PLAYWRIGHT_HARD_FLOOR_MB", DEFAULT_PLAYWRIGHT_HARD_FLOOR_MB
        )
        self.poll_interval_sec = _resolve_float_option(
            poll_interval_sec, "PLAYWRIGHT_MEM_POLL_INTERVAL_SEC", DEFAULT_PLAYWRIGHT_POLL_INTERVAL_SEC
        )
        self.pause_max_wait_sec = _resolve_float_option(
            pause_max_wait_sec, "PLAYWRIGHT_MEM_PAUSE_MAX_WAIT_SEC", DEFAULT_PLAYWRIGHT_PAUSE_MAX_WAIT_SEC
        )
        self.relax_cooldown_sec = _resolve_float_option(
            relax_cooldown_sec, "PLAYWRIGHT_MEM_RELAX_COOLDOWN_SEC", DEFAULT_PLAYWRIGHT_RELAX_COOLDOWN_SEC
        )
        self.launch_stagger_sec = _resolve_launch_stagger_sec(launch_stagger_sec)
        self.slow_start = _resolve_slow_start(slow_start)
        self.global_max_slots = global_max_slots
        self._memory_reader = memory_reader or detect_memory_headroom_mb
        self._external_browser_counter = hooks.get("external_browser_counter") or count_running_playwright_browsers
        self._coordinator = hooks.get("coordinator") or CrossProcessPlaywrightCoordinator()
        self._clock = hooks.get("clock") or time.monotonic
        self._label = str(hooks.get("label") or "PlaywrightMemoryGate")

        self._cond = asyncio.Condition()
        self._active = 0
        self._current_limit: int | None = None
        self._last_relax_ts: float = 0.0
        self._last_launch_ts: float = -1e9
        self._active_tokens: list[str | None] = []

    @property
    def active_slots(self) -> int:
        return self._active

    @property
    def current_limit(self) -> int | None:
        return self._current_limit

    def update_max_slots(self, new_max: int) -> None:
        self.max_slots = max(1, int(new_max))

    def _compute_target_slots(self, avail_mb: float | None) -> int:
        external_total = 0
        if self.global_max_slots is not None and self.global_max_slots > 0:
            try:
                external_total = max(0, int(self._external_browser_counter()) - self._active)
            except Exception:  # noqa: BLE001
                external_total = 0
        return compute_dynamic_playwright_slots(
            requested_max=self.max_slots,
            avail_mb=avail_mb,
            reserve_mb=self.reserve_mb,
            mb_per_browser=self.mb_per_browser,
            global_max_slots=self.global_max_slots,
            active_external_browsers=external_total,
        )

    def _initialize_limit(self, target: int, avail_mb: float | None, ts: float) -> int:
        self._current_limit = min(target, 1) if self.slow_start else target
        self._last_relax_ts = ts
        if self.slow_start and target > 1:
            logger.info(
                "[%s] Slow-start enabled: starting at %d slot (target=%d, cap=%d, headroom=%sMB); "
                "will ramp up +1 every %.0fs if memory remains healthy.",
                self._label,
                self._current_limit,
                target,
                self.max_slots,
                _fmt_mb(avail_mb),
                self.relax_cooldown_sec,
            )
        return self._current_limit

    def evaluate_limit(self, avail_mb: float | None, now: float | None = None) -> int:
        """Compute current permitted slot count with slow-start (1 -> 2 -> ...), instant shrink, and gradual +1 relaxation."""
        ts = self._clock() if now is None else now
        target = self._compute_target_slots(avail_mb)
        if self._current_limit is None:
            return self._initialize_limit(target, avail_mb, ts)

        if target < self._current_limit:
            prev = self._current_limit
            self._current_limit = target
            self._last_relax_ts = ts
            logger.warning(
                "[%s] Playwright slots throttled: %d -> %d (cap=%d, headroom=%sMB)",
                self._label,
                prev,
                self._current_limit,
                self.max_slots,
                _fmt_mb(avail_mb),
            )
        elif target > self._current_limit and (ts - self._last_relax_ts) >= self.relax_cooldown_sec:
            prev = self._current_limit
            self._current_limit = min(target, self._current_limit + 1)
            self._last_relax_ts = ts
            logger.info(
                "[%s] Playwright slots relaxed (+1): %d -> %d (target=%d, cap=%d, headroom=%sMB)",
                self._label,
                prev,
                self._current_limit,
                target,
                self.max_slots,
                _fmt_mb(avail_mb),
            )
        return self._current_limit

    async def _wait_for_recheck(self, timeout_sec: float | None = None) -> None:
        wait_t = self.poll_interval_sec if timeout_sec is None else max(0.01, min(self.poll_interval_sec, timeout_sec))
        try:
            await asyncio.wait_for(self._cond.wait(), timeout=wait_t)
        except TimeoutError:
            pass

    def _check_inprocess_stagger_wait(self, now: float) -> float:
        if self.launch_stagger_sec <= 0:
            return 0.0
        since_last = now - self._last_launch_ts
        if 0 <= since_last < self.launch_stagger_sec:
            return self.launch_stagger_sec - since_last
        return 0.0

    def _can_bypass_memory_pause(
        self,
        wait_started: float,
        now: float,
        avail_mb: float | None,
    ) -> bool:
        if (now - wait_started) < self.pause_max_wait_sec:
            return False
        if avail_mb is not None and avail_mb < self.hard_floor_mb:
            raise PlaywrightMemoryExhaustedError(
                f"[{self._label}] Aborting Playwright launch to prevent OOM: "
                f"headroom={avail_mb:.0f}MB < hard_floor={self.hard_floor_mb:.0f}MB "
                f"after waiting {self.pause_max_wait_sec:.1f}s"
            )
        if self._active != 0:
            return False
        logger.warning(
            "[%s] Memory pause exceeded %.1fs (headroom=%sMB >= hard_floor=%.0fMB); "
            "allowing 1 guarded slot.",
            self._label,
            self.pause_max_wait_sec,
            _fmt_mb(avail_mb),
            self.hard_floor_mb,
        )
        return True

    def _grant_slot(self, now: float, token: str | None) -> Self:
        self._active += 1
        self._last_launch_ts = now
        self._active_tokens.append(token)
        return self

    def _try_reserve_slot(
        self, now: float, avail_mb: float | None
    ) -> tuple[bool, float, str | None, float | None]:
        stagger_wait = self._check_inprocess_stagger_wait(now)
        if stagger_wait > 0:
            return False, stagger_wait, None, avail_mb
        return self._coordinator.inspect_and_reserve(
            stagger_sec=self.launch_stagger_sec,
            reserve_mb_for_browser=self.mb_per_browser,
            raw_avail_mb=avail_mb,
            min_reserve_mb=self.reserve_mb,
        )

    def _evaluate_slot_attempt(
        self,
        now: float,
        avail_mb: float | None,
        wait_started: float | None,
        gc_ran: bool,
    ) -> tuple[bool, float | None, float | None, bool]:
        """Evaluate a single acquisition pass under ``self._cond``.

        Returns ``(acquired, custom_wait_sec, next_wait_started, next_gc_ran)``.
        """
        limit = self.evaluate_limit(avail_mb, now=now)
        if limit > 0 and self._active < limit:
            granted, wait_sec, token, adj_avail = self._try_reserve_slot(now, avail_mb)
            if granted:
                self._grant_slot(now, token)
                return True, None, wait_started, gc_ran
            if wait_sec > 0:
                return False, wait_sec, wait_started, gc_ran
            limit = self.evaluate_limit(adj_avail, now=now)

        if limit != 0:
            return False, None, None, gc_ran

        if not gc_ran:
            gc.collect()
            gc_ran = True
        if wait_started is None:
            return False, None, now, gc_ran
        if self._can_bypass_memory_pause(wait_started, now, avail_mb):
            self._grant_slot(now, None)
            return True, None, wait_started, gc_ran
        return False, None, wait_started, gc_ran

    async def __aenter__(self) -> Self:
        wait_started: float | None = None
        gc_ran = False
        async with self._cond:
            while True:
                now = self._clock()
                avail_mb = self._memory_reader()
                acquired, custom_wait, wait_started, gc_ran = self._evaluate_slot_attempt(
                    now, avail_mb, wait_started, gc_ran
                )
                if acquired:
                    return self
                await self._wait_for_recheck(custom_wait)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        token: str | None = None
        async with self._cond:
            self._active = max(0, self._active - 1)
            if self._active_tokens:
                token = self._active_tokens.pop()
            self._cond.notify(1)
        if token is not None:
            self._coordinator.release_reservation(token)
        return False


_SHARED_SLOT_GATES: dict[int, DynamicPlaywrightSlotGate] = {}


def get_shared_playwright_slot_gate(max_slots: int | None = None) -> DynamicPlaywrightSlotGate:
    """Return the per-event-loop shared ``DynamicPlaywrightSlotGate``."""
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    raw_default = os.getenv("PLAYWRIGHT_MAX_CONCURRENT_BROWSERS", "").strip()
    default_slots = int(raw_default) if (raw_default.isdigit() and int(raw_default) > 0) else 2
    effective_max = max(1, int(max_slots)) if max_slots is not None else default_slots

    gate = _SHARED_SLOT_GATES.get(loop_id)
    if gate is None:
        gate = DynamicPlaywrightSlotGate(max_slots=effective_max)
        _SHARED_SLOT_GATES[loop_id] = gate
    elif max_slots is not None:
        gate.update_max_slots(effective_max)
    return gate


@contextlib.asynccontextmanager
async def managed_playwright_browser(
    *,
    launch_fn: Callable[[Any], Any] | None = None,
    launch_kwargs: dict[str, Any] | None = None,
    gate: DynamicPlaywrightSlotGate | None = None,
    max_slots: int | None = None,
    close_timeout_sec: float = DEFAULT_PLAYWRIGHT_CLOSE_TIMEOUT_SEC,
) -> AsyncIterator[Any]:
    """Launch a Playwright Chromium browser under dynamic OOM slot gating with strict PID-tree cleanup.

    Guarantees:
      1. Dynamic memory slot acquisition before launching (prevents OOM / Windows commit-limit crashes).
      2. Bounded-timeout ``browser.close()`` and Playwright driver shutdown even on ``CancelledError``.
      3. Forced termination of any newly spawned child browser/driver PIDs left alive after shutdown.
    """
    from playwright.async_api import async_playwright

    effective_gate = gate if gate is not None else get_shared_playwright_slot_gate(max_slots=max_slots)
    async with effective_gate:
        pids_before = snapshot_child_playwright_pids()
        spawned_pids: set[int] = set()
        browser = None
        pw_cm = async_playwright()
        pw = await pw_cm.__aenter__()
        try:
            if launch_fn is not None:
                browser = await launch_fn(pw)
            else:
                base_kwargs = dict(launch_kwargs or {})
                merged_args = merge_chromium_args(LOW_MEMORY_CHROMIUM_ARGS, base_kwargs.get("args"))
                base_kwargs["args"] = merged_args
                browser = await pw.chromium.launch(**build_chromium_launch_kwargs(pw.chromium, **base_kwargs))
            spawned_pids = snapshot_child_playwright_pids() - pids_before
            _register_managed_pids(spawned_pids)
            yield browser
        finally:
            spawned_pids |= snapshot_child_playwright_pids() - pids_before
            _register_managed_pids(spawned_pids)
            if browser is not None:
                with contextlib.suppress(Exception):
                    await _await_with_timeout_shielded(
                        browser.close(), close_timeout_sec, "browser.close"
                    )
            with contextlib.suppress(Exception):
                await _await_with_timeout_shielded(
                    pw_cm.__aexit__(None, None, None), close_timeout_sec, "async_playwright.__aexit__"
                )
            still_alive = snapshot_child_playwright_pids() & spawned_pids
            if still_alive:
                terminate_playwright_pids(still_alive)
            _unregister_managed_pids(spawned_pids)



class SharedPlaywrightBrowserPool:
    """Process-wide warm Playwright browser pool pinned to a single background event loop.

    Local fire-and-forget workers run each detail URL in a fresh ``asyncio.run()``
    event loop. Pinning the shared Playwright driver and Chromium browser to one
    dedicated background event loop prevents spawning a new ``node.exe`` + Chromium
    per request while preserving warm-browser reuse speed and clean ``atexit``
    shutdown.
    """

    def __init__(
        self,
        *,
        name: str = "shared-playwright-loop",
        launch_args: list[str] | tuple[str, ...] | None = None,
        headless: bool = True,
        proxy: dict[str, str] | None = None,
        close_timeout_sec: float = DEFAULT_PLAYWRIGHT_CLOSE_TIMEOUT_SEC,
    ) -> None:
        self._name = name
        self._launch_args = list(launch_args) if launch_args is not None else list(LOW_MEMORY_CHROMIUM_ARGS)
        self._headless = headless
        self._proxy = dict(proxy) if proxy else None
        self._close_timeout_sec = close_timeout_sec
        self._thread_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._atexit_registered = False
        self._async_lock: asyncio.Lock | None = None
        self._pw: Any = None
        self._browser: Any = None

    def ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._thread_lock:
            if (
                self._loop is not None
                and not self._loop.is_closed()
                and self._thread is not None
                and self._thread.is_alive()
            ):
                return self._loop

            ready = threading.Event()
            created_loop: list[asyncio.AbstractEventLoop] = []

            def _loop_runner() -> None:
                new_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(new_loop)
                created_loop.append(new_loop)
                ready.set()
                try:
                    new_loop.run_forever()
                finally:
                    with contextlib.suppress(Exception):
                        new_loop.close()

            thread = threading.Thread(target=_loop_runner, name=self._name, daemon=True)
            thread.start()
            ready.wait(timeout=10.0)
            if not created_loop:
                raise RuntimeError(f"Failed to start shared Playwright event loop ({self._name})")
            self._loop = created_loop[0]
            self._thread = thread
            self._async_lock = None
            if not self._atexit_registered:
                atexit.register(self.shutdown)
                self._atexit_registered = True
            return self._loop

    async def get_browser(self) -> Any:
        """Return a connected shared Chromium browser (must be called on ``ensure_loop()``)."""
        from playwright.async_api import async_playwright

        if self._async_lock is None:
            self._async_lock = asyncio.Lock()

        async with self._async_lock:
            if self._browser is not None:
                is_conn = getattr(self._browser, "is_connected", None)
                if callable(is_conn) and is_conn():
                    return self._browser
                await self._close_browser_and_driver()

            pw = await async_playwright().start()
            launch_kwargs = build_chromium_launch_kwargs(
                pw.chromium,
                headless=self._headless,
                args=self._launch_args,
            )
            if self._proxy:
                launch_kwargs["proxy"] = dict(self._proxy)
            browser = await pw.chromium.launch(**launch_kwargs)
            self._pw = pw
            self._browser = browser
            return browser

    async def _close_browser_and_driver(self) -> None:
        browser = self._browser
        pw = self._pw
        self._browser = None
        self._pw = None
        if browser is not None:
            with contextlib.suppress(Exception):
                await _await_with_timeout_shielded(
                    browser.close(), self._close_timeout_sec, f"{self._name}.browser.close"
                )
        if pw is not None:
            with contextlib.suppress(Exception):
                await _await_with_timeout_shielded(
                    pw.stop(), self._close_timeout_sec, f"{self._name}.pw.stop"
                )

    async def run(self, coro_factory: Callable[[], Any]) -> Any:
        """Execute ``coro_factory()`` on the shared background event loop."""
        shared_loop = self.ensure_loop()
        if asyncio.get_running_loop() is shared_loop:
            return await coro_factory()
        cf_future = asyncio.run_coroutine_threadsafe(coro_factory(), shared_loop)
        try:
            return await asyncio.wrap_future(cf_future)
        except asyncio.CancelledError:
            cf_future.cancel()
            raise

    def shutdown(self) -> None:
        """Cleanly close the shared browser/driver and stop the background event loop."""
        with self._thread_lock:
            loop = self._loop
            thread = self._thread
            self._loop = None
            self._thread = None

        if loop is None or loop.is_closed():
            self._browser = None
            self._pw = None
            self._async_lock = None
            return

        with contextlib.suppress(Exception):
            fut = asyncio.run_coroutine_threadsafe(self._close_browser_and_driver(), loop)
            fut.result(timeout=10.0)
        with contextlib.suppress(Exception):
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        self._async_lock = None
