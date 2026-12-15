"""Headless Chromium access to the scene: one page per renderer, software WebGL, one JPEG per requested time."""
from __future__ import annotations

# Software WebGL: the container has no GPU. SwiftShader rasterises on the CPU quota (about 1.2 core-seconds per
# 1280x720 frame, measured), which is also why more render workers do not make a single container faster.
CHROMIUM_ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
JPEG_QUALITY = 0.92
PAGE_LOAD_TIMEOUT_MS = 60_000
SCENE_READY_TIMEOUT_MS = 120_000

RENDER_FRAME_JS = (
    "(t) => { window.__RENDER_AT__(t); "
    f"return document.querySelector('canvas').toDataURL('image/jpeg', {JPEG_QUALITY}); }}"
)


async def open_scene_page(playwright, url: str, width: int, height: int):
    """Open ``url`` in a fresh browser and wait for the scene. Returns ``(browser, page, page_errors)``."""
    browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
    page = await browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
    page_errors: list[str] = []
    page.on("pageerror", lambda error: page_errors.append(str(error)[:300]))
    page.on("console", lambda msg: page_errors.append("console: " + msg.text[:300]) if msg.type == "error" else None)
    await page.goto(url, wait_until="domcontentloaded", timeout=PAGE_LOAD_TIMEOUT_MS)
    await page.wait_for_function("() => Boolean(window.__IMG2THREEJS_READY__)", timeout=SCENE_READY_TIMEOUT_MS)
    return browser, page, page_errors
