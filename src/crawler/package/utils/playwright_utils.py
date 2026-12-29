"""Playwright browser launch helpers with Chromium executable_path fallback (Issue #2274)."""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any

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
