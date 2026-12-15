"""Checks made before any frame is rendered: the scene contract, timeline coverage, and render determinism."""
from __future__ import annotations

import base64
import io

from .browser import RENDER_FRAME_JS, open_scene_page
from .status import RenderFailure

DETERMINISM_MAX_MEAN_DIFF = 1.0     # mean absolute luma difference (0-255) tolerated between two renders of one time
FLAT_FRAME_LUMA_STD_MAX = 2.0


async def check_scene(playwright, url: str, width: int, height: int, reference_s: float, tolerance_s: float) -> float:
    """Verify the scene can be rendered into a faithful video; returns the scene's timeline length in seconds.

    Raises :class:`RenderFailure` with stage ``contract``, ``duration`` or ``determinism`` and a message that tells
    the agent what to change.
    """
    import numpy as np
    from PIL import Image

    try:
        browser, page, page_errors = await open_scene_page(playwright, url, width, height)
    except Exception as exc:  # noqa: BLE001 - any failure to load is the scene's, and the agent needs the text
        raise RenderFailure("contract", "the scene did not become ready (window.__IMG2THREEJS_READY__ never true): "
                                        f"{str(exc)[:300]}") from exc
    try:
        found = await page.evaluate("() => ({render: typeof window.__RENDER_AT__, "
                                    "duration: window.__MEDIA2THREEJS_DURATION__})")
        if found["render"] != "function" or not isinstance(found["duration"], (int, float)) or found["duration"] <= 0:
            raise RenderFailure(
                "contract", "the scene must expose window.__RENDER_AT__(t) (function: set the scene to time t seconds "
                "and render) and window.__MEDIA2THREEJS_DURATION__ (number, timeline length in seconds). "
                f"Found __RENDER_AT__={found['render']}, __MEDIA2THREEJS_DURATION__={found['duration']!r}. "
                f"Page errors: {page_errors[:3]}")
        scene_s = float(found["duration"])
        if scene_s < reference_s - tolerance_s:
            raise RenderFailure(
                "duration", f"the scene timeline is {scene_s:.1f} s but the reference is {reference_s:.1f} s. The "
                "whitebox must cover the complete reference: extend the scene's timeline/shots to the full length, "
                "rebuild, and run whitebox-render again.")

        async def luma(at_s: float):
            data_url = await page.evaluate(RENDER_FRAME_JS, at_s)
            image = Image.open(io.BytesIO(base64.b64decode(data_url.split(",", 1)[1]))).convert("L")
            return np.asarray(image, dtype=np.float32)

        covered_s = min(reference_s, scene_s)
        first = await luma(covered_s / 2)
        await luma(covered_s / 6)
        await luma(covered_s * 0.9)
        again = await luma(covered_s / 2)
        difference = float(np.abs(first - again).mean())
        if difference > DETERMINISM_MAX_MEAN_DIFF:
            raise RenderFailure(
                "determinism", f"rendering the same time twice gave different images (mean abs luma diff "
                f"{difference:.2f}/255): window.__RENDER_AT__(t) must be a pure function of t. Chunked rendering and "
                "re-renders only make sense if the scene carries no state between calls (reset any accumulated "
                "state / animation mixer time inside __RENDER_AT__).")
        if first.std() < FLAT_FRAME_LUMA_STD_MAX:
            raise RenderFailure("contract", f"the frame at t={covered_s / 2:.0f}s is blank/flat; the scene is not "
                                            f"being drawn to the canvas. Page errors: {page_errors[:3]}")
        return scene_s
    finally:
        await browser.close()
