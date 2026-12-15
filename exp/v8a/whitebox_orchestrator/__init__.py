"""Host-side orchestrator: runs one Claude Code container per source video, with API capture and delivery checks.

The orchestrator is stdlib-only and must run as a non-root user (Claude Code refuses root). It talks to the agent
containers only through ``docker`` and through the environment contract of ``whitebox_runtime.environment``.
"""

__version__ = "1.0.0"
