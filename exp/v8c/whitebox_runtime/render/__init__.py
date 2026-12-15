"""whitebox-render: the standard way to turn a media2threejs scene into whitebox.mp4.

Left to write its own renderer, every agent re-invents a serial capture loop against the live vite dev server:
about 5 frames/s, any later edit of the scene source triggers a page reload that kills the render ("Execution
context was destroyed"), the encoder then finalises whatever frames it had into a valid-looking but truncated mp4,
and the agent never learns about it. This package removes each of those: it renders a ``vite build`` snapshot,
checks the scene contract and that rendering is a pure function of time before spending minutes rendering, writes
the result to a temp file, validates it against the reference and only then replaces the target atomically, and
records every outcome in a status file the agent can poll and the Stop hook reads.

Scene contract (the vite template already provides ``__IMG2THREEJS_READY__`` and ``?capture=1``):

    window.__IMG2THREEJS_READY__       true once the scene is built
    window.__MEDIA2THREEJS_DURATION__  timeline length in seconds
    window.__RENDER_AT__(t)            synchronously pose the scene at time t (seconds) and render to the canvas;
                                       must be a pure function of t (no state carried between calls)
"""
