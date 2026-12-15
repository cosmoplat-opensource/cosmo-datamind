"""Bounded browser cleanup for standalone acceptance scripts."""
import asyncio
import os
from contextlib import asynccontextmanager

from playwright.async_api import async_playwright


# 未指定浏览器目录时，允许复用 macOS 和 Linux 上的本机浏览器。
BROWSER_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
)


def browser_executable():
    """显式指定可执行文件时优先使用。指定了 Playwright 浏览器目录时使用配套版本。"""
    managed = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.environ.get("GITHUB_ACTIONS") == "true"
    candidates = () if managed else BROWSER_CANDIDATES
    for path in (os.environ.get("DATAMIND_BROWSER_EXECUTABLE"), *candidates):
        if path and os.path.isfile(path):
            return path
    return None


async def launch_chromium(runtime):
    return await runtime.chromium.launch(executable_path=browser_executable())


@asynccontextmanager
async def managed_playwright():
    runtime = await async_playwright().start()
    try:
        yield runtime
    finally:
        await asyncio.wait_for(runtime.stop(), timeout=15)


async def close_browser(browser, timeout=15):
    async def close():
        # Close owned contexts explicitly before the browser/driver handshake.
        for context in browser.contexts:
            await context.close()
        await browser.close()

    print("  浏览器检查完成，正在关闭测试上下文…", flush=True)
    await asyncio.wait_for(close(), timeout=timeout)
