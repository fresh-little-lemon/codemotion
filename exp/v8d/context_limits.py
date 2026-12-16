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


def limits(context, medium_output=32000):
    if context <= 100000:
        raise ValueError("Claude Code needs 100000 tokens for compact and positive room for output")
    if medium_output not in (32000, 64000):
        raise ValueError("Select 32000 or 64000 for medium contexts")
    if context <= 131072:
        output = context - 100000
    elif context <= 1000000:
        output = medium_output
    else:
        output = 128000
    compact = context - output
    if compact < 100000:
        raise ValueError(f"{context} - {output} = {compact} is below the Claude Code minimum of 100000")
    return Limits(context, compact, output)
