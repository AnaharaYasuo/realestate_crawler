# Playwright & Headless Chrome Lifecycle Specification (#2569)

## Purpose
Prevent Chromium (`chrome-headless-shell.exe` / `chrome.exe`) and Playwright Node.js driver leaks on memory-constrained 8 GB hosts, which caused `0xe0000008` OOM crashes.

## Rules
1. **No persistent browsers keyed by ephemeral event loops**: `KenbiyaParser._fetch_chrome_waf_cookies` must use `async with async_playwright() as pw:` and always close `context` and `browser` inside a `finally:` block so neither Chrome nor the Node.js driver outlives the warmup call.
2. **Router controller cleanup**: `router_controller.py` must wrap `browser.close()` in `try ... finally:` so exceptions during LuCI RPC calls never leak headless Chrome processes.
