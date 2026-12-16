"""Claude Code budgets for new CodeMotion batches. Counts are tokens, not bytes."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Limits:
    context: int
    compact: int
    output: int

    def apply(self, model, config):
        model["context_window"] = self.context
        config["auto_compact_window"] = self.compact
        config.pop("auto_compact_pct", None)
        env = config.setdefault("claude_env", {})
        env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(self.output)
        env.pop("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE", None)
        for key in ("CLAUDE_CODE_MAX_CONTEXT_TOKENS", "CLAUDE_CODE_AUTO_COMPACT_WINDOW"):
            env.pop(key, None)


def limits(context):
    if context in (128000, 131072):
        return Limits(context, 100000, context - 100000)
    output = 128000 if context > 262144 else 32000
    compact = context - output
    if compact < 100000:
        raise ValueError("Claude Code auto-compact <100000 needs an explicit profile")
    return Limits(context, compact, output)
