"""Unit tests for Issue #2274: Playwright Chromium executable_path fallback."""

from types import SimpleNamespace
from unittest.mock import patch

from package.utils.playwright_utils import (
    build_chromium_launch_kwargs,
    resolve_chromium_executable_path,
)


class TestResolveChromiumExecutablePath:
    """Verify fallback resolution when Playwright's pinned revision binary is absent."""

    def test_uses_explicit_env_override_when_file_exists(self, tmp_path, monkeypatch):
        custom = tmp_path / "custom-chrome"
        custom.write_text("#!/bin/sh\n")
        monkeypatch.setenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", str(custom))

        resolved = resolve_chromium_executable_path(browser_type=None, headless=True)
        assert resolved == str(custom)

    def test_returns_none_when_default_playwright_binaries_exist(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", raising=False)
        chrome = tmp_path / "chromium-1259" / "chrome-linux64" / "chrome"
        chrome.parent.mkdir(parents=True)
        chrome.write_text("")
        shell = tmp_path / "chromium_headless_shell-1259" / "chrome-headless-shell-linux64" / "chrome-headless-shell"
        shell.parent.mkdir(parents=True)
        shell.write_text("")

        bt = SimpleNamespace(executable_path=str(chrome))
        assert resolve_chromium_executable_path(browser_type=bt, headless=True) is None

    def test_falls_back_to_installed_ms_playwright_revision_on_mismatch(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", raising=False)
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))

        # Revision 1255 exists, while Playwright expects missing revision 1259.
        old_chrome = tmp_path / "chromium-1250" / "chrome-linux64" / "chrome"
        old_chrome.parent.mkdir(parents=True)
        old_chrome.write_text("")

        newer_chrome = tmp_path / "chromium-1255" / "chrome-linux64" / "chrome"
        newer_chrome.parent.mkdir(parents=True)
        newer_chrome.write_text("")

        missing_chrome = tmp_path / "chromium-1259" / "chrome-linux64" / "chrome"
        bt = SimpleNamespace(executable_path=str(missing_chrome))

        resolved = resolve_chromium_executable_path(browser_type=bt, headless=True)
        assert resolved == str(newer_chrome)

    def test_falls_back_to_full_chrome_when_headless_shell_missing(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", raising=False)
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))

        # Full chromium-1259 exists, but chromium_headless_shell-1259 is missing.
        chrome = tmp_path / "chromium-1259" / "chrome-linux64" / "chrome"
        chrome.parent.mkdir(parents=True)
        chrome.write_text("")

        bt = SimpleNamespace(executable_path=str(chrome))
        resolved = resolve_chromium_executable_path(browser_type=bt, headless=True)
        assert resolved == str(chrome)

    def test_falls_back_to_system_google_chrome_when_ms_playwright_empty(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", raising=False)
        ms_dir = tmp_path / "ms-playwright"
        ms_dir.mkdir()
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(ms_dir))

        fake_chrome = tmp_path / "google-chrome"
        fake_chrome.write_text("#!/bin/sh\n")

        missing_chrome = ms_dir / "chromium-1259" / "chrome-linux64" / "chrome"
        bt = SimpleNamespace(executable_path=str(missing_chrome))

        with patch(
            "package.utils.playwright_utils.shutil.which",
            side_effect=lambda name: str(fake_chrome) if name == "google-chrome" else None,
        ):
            resolved = resolve_chromium_executable_path(browser_type=bt, headless=True)

        assert resolved == str(fake_chrome)

    def test_build_chromium_launch_kwargs_injects_resolved_executable_path(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", raising=False)
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))

        chrome = tmp_path / "chromium-1255" / "chrome-linux64" / "chrome"
        chrome.parent.mkdir(parents=True)
        chrome.write_text("")
        bt = SimpleNamespace(executable_path=str(tmp_path / "chromium-1259" / "chrome-linux64" / "chrome"))

        kwargs = build_chromium_launch_kwargs(bt, headless=True, args=["--no-sandbox"])
        assert kwargs["headless"] is True
        assert kwargs["args"] == ["--no-sandbox"]
        assert kwargs["executable_path"] == str(chrome)
