"""Run v8c capture on a per-item Unix socket. Only the model endpoint is reachable."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import socketserver
import threading
import uuid

PATHS = {
    "codex": {"/v1/responses"},
    "opencode": {"/v1/chat/completions"},
    "opencode-v2": {"/v1/chat/completions"},
    "dsh": {"/v1/messages", "/v1/messages/count_tokens"},
}


@contextlib.contextmanager
def capture(cli: str, trace_file: Path, upstream: str, output_tokens: int):
    # One run.py process per item. The imported v8c proxy reads its configuration once.
    os.environ.update(TRACE_FILE=str(trace_file), UPSTREAM=upstream,
                      CAPTURE_RETAIN_EXCHANGES="0", UPSTREAM_TIMEOUT_S="900")
    from whitebox_runtime import capture_proxy as proxy

    class OnlyModel(proxy.ProxyHandler):
        def _handle(self):
            route = self.path.partition("?")[0]
            files = cli == "dsh" and route == "/v1/files"
            if self.command != "POST" or (not files and route not in PATHS[cli]):
                self.send_error(403, "Only this model route is available")
                return
            if cli != "codex" and not files:
                super()._handle()
                return
            # Codex config has no max_output_tokens. Keep the exact client body and
            # headers in addition to the v8c exchange for the adapted gateway request.
            key = uuid.uuid4().hex
            base = trace_file.parent / "native" / key
            body = proxy._Sidecar(base.with_suffix(".request.bin"))
            chunked = "chunked" in self.headers.get("Transfer-Encoding", "").lower()
            raw = proxy._Sidecar(base.with_suffix(".transfer.bin")) if chunked else None
            base.with_suffix(".json").write_text(json.dumps({
                "request_line": self.requestline, "headers": list(self.headers.raw_items()),
                "request_body_file": body.path.name,
                "request_transfer_body_file": (raw or body).path.name,
            }) + "\n")
            try:
                proxy._read_request_body(self, body, raw)
            finally:
                body.close()
                if raw:
                    raw.close()
            if files:
                # The deployment has Messages but no Files service. Trigger
                # dsh's own inline fallback and retain these multipart uploads too.
                response = b'{"type":"error","error":{"type":"not_found_error","message":"Files API unavailable"}}'
                base.with_suffix(".response.bin").write_bytes(response)
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                proxy._append_jsonl(str(trace_file.parent / "native" / "files.jsonl"), {
                    "id": key, "request_body_bytes": body.bytes, "response_status": 404,
                    "response_headers": [s.decode("latin1") for s in self._headers_buffer],
                    "response_body_bytes": len(response), "local": True,
                })
                self.end_headers()
                self.wfile.write(response)
                return
            payload = json.loads(body.path.read_bytes())
            payload["max_output_tokens"] = min(payload.get("max_output_tokens") or output_tokens, output_tokens)
            forwarded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
            original = self.rfile
            try:
                del self.headers["Content-Length"], self.headers["Transfer-Encoding"]
                self.headers["Content-Length"] = str(len(forwarded))
                self.headers["X-CodeMotion-Request"] = key
                self.rfile = io.BytesIO(forwarded)
                super()._handle()
            finally:
                self.rfile = original

    # The filesystem path on H4 is longer than sockaddr_un.sun_path. Bind through
    # an open directory fd instead of creating files outside the run directory.
    directory = os.open(trace_file.parent, os.O_RDONLY | os.O_DIRECTORY)
    sock = trace_file.parent / "model.sock"
    try:
        with socketserver.ThreadingUnixStreamServer(f"/proc/self/fd/{directory}/{sock.name}", OnlyModel) as server:
            proxy._journal("proxy_start", pid=os.getpid(), started_at=proxy.PROXY_STARTED_AT,
                           upstream_origin=proxy.UPSTREAM, trace_file=proxy.TRACE_FILE,
                           wire_dir=str(Path(proxy.WIRE_DIR) / proxy.PROXY_RUN_ID),
                           retain_exchanges=0, capture_mode="full")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield sock
            finally:
                server.shutdown()
                thread.join()
        proxy._journal("proxy_stop", signal=None, inflight=list(proxy._inflight.values()))
    finally:
        os.close(directory)
        sock.unlink(missing_ok=True)
