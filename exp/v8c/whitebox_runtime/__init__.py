"""Code that runs inside the agent container: capture proxy, stop hook, attempt judging, whitebox rendering.

The package is baked into the image at /opt/whitebox and put on PYTHONPATH, so nothing the agent runs depends on a
host mount. The orchestrator (whitebox_orchestrator, host side) and this package meet only through the environment
contract in :mod:`whitebox_runtime.environment`.
"""

__version__ = "1.0.0"
