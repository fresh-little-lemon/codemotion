"""Observe Claude Code prompts via a local Messages endpoint. Run inside a networkless container."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
from http.server import ThreadingHTTPServer
import sys
import re

sys.path.insert(0, "/limits")
from probe_limits import Messages


class Endpoint(Messages):
    def do_POST(self):
        from io import BytesIO

        body = self.rfile.read(int(self.headers["Content-Length"]))
        if "count_tokens" not in self.path:
            self.server.inputs.append(json.loads(body))
        self.rfile = BytesIO(body)
        super().do_POST()


def probe(case):
    model, mode, effort, disable = case
    with tempfile.TemporaryDirectory() as home, ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as srv:
        work = Path(home) / "project"
        work.mkdir()
        (Path(home) / ".claude").mkdir()
        (Path(home) / ".claude/skills").symlink_to("/opt/skills")
        srv.inputs, srv.budgets = [], []
        Thread(target=srv.serve_forever, daemon=True).start()
        env = dict(
            os.environ,
            HOME=home,
            ANTHROPIC_BASE_URL=f"http://127.0.0.1:{srv.server_port}",
            ANTHROPIC_API_KEY="offline",
            ANTHROPIC_MODEL=model,
            CLAUDE_CODE_MAX_CONTEXT_TOKENS="262144",
            CLAUDE_CODE_MAX_OUTPUT_TOKENS="32000",
            CLAUDE_CODE_AUTO_COMPACT_WINDOW="230144",
            CLAUDE_CODE_ATTRIBUTION_HEADER="0",
            DISABLE_TELEMETRY="1",
            DISABLE_AUTOUPDATER="1",
            DISABLE_ERROR_REPORTING="1",
        )
        if disable:
            env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        cli = ["claude", "--dangerously-skip-permissions", "--output-format", "stream-json", "--verbose"]
        if effort == "settings":
            cli += ["--settings", json.dumps({"ultracode": True, "effortLevel": "xhigh"})]
        elif effort != "default":
            cli += ["--effort", effort]
        cli += [
            "-p",
            ("/goal " if mode == "goal" else "")
            + "Compare a reference and a reconstructed video for camera, layout and timing. Return just OK for this transport check.",
        ]
        process = subprocess.Popen(
            cli, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=work
        )
        # Only the first model request is of interest. End the offline fixture after that exchange.
        try:
            for line in process.stdout:
                if srv.inputs:
                    break
        finally:
            process.terminate()
            process.wait()
            srv.shutdown()
        if not srv.inputs:
            return dict(case=case, rc=process.returncode, error="no_request")
        row = srv.inputs[0]
        texts = []
        for group in [row.get("system", []), *[msg["content"] for msg in row.get("messages", [])]]:
            for block in group if isinstance(group, list) else [group]:
                if isinstance(block, str):
                    texts.append(block)
                elif block.get("type") == "text":
                    texts.append(block["text"])
        text = "\n".join(texts)
        tools = {tool["name"] for tool in row.get("tools", [])}
        reminders = re.findall(r"<system-reminder>(.*?)</system-reminder>", text, flags=re.I | re.S)
        return dict(
            case=case,
            api=row.get("output_config"),
            agent="Agent" in tools,
            workflow="Workflow" in tools,
            mentions=text.lower().count("ultracode"),
            reminders=[s.strip()[:140] for s in reminders if "ultracode" in s.lower()],
            signals=[l[:190] for l in text.splitlines() if "ultracode" in l.lower()][:4],
            prompt_length=len(text),
            keys=sorted(row.keys()),
        )


if __name__ == "__main__":
    cases = [
        ("deepseek-v4.1-flash", mode, effort, True)
        for mode in ("goal", "plain")
        for effort in ("default", "xhigh", "ultracode", "settings")
    ]
    cases.extend(
        (model, mode, "ultracode", disable)
        for mode in ("goal", "plain")
        for model, disable in [("deepseek-v4.1-flash", False), ("claude-opus-4-8", True)]
    )
    with ThreadPoolExecutor(3) as pool:
        for r in pool.map(probe, cases):
            print(json.dumps(r), flush=True)
