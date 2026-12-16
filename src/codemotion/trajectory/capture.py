"""Read the compacted CodeMotion HTTP store without materializing a session."""

from __future__ import annotations

import collections
import json
import sqlite3

import zstandard

try:
    from orjson import loads
except ImportError:
    loads = json.loads


class Capture:
    def __init__(self, root, rec):
        path = (root / rec["capture"]).resolve()
        self.db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        self.db.execute("pragma cache_size=-6144")
        self.dec = zstandard.ZstdDecompressor()
        self.reqs = {}
        self.duplicates = set()
        self._by_message = None
        self.others = []
        with (root / rec["trace"]).open("rb") as f:
            for line in f:
                a = loads(line)
                if a.get("record_type") != "exchange" or a["response_status"] != 200:
                    continue
                target = a.get("request_target", "").split("?")[0]
                if not target.endswith("/messages"):
                    continue
                request_id = next(
                    (v for k, v in a.get("response_headers", []) if k.lower() == "request-id"), None
                )
                info = (a["id"], a["started_at"], a.get("response_complete", False))
                if request_id:
                    if request_id in self.reqs:
                        self.duplicates.add(request_id)
                    self.reqs[request_id] = info
                else:
                    self.others.append(info)
        self.index = {
            i: (q, s) for i, q, s in self.db.execute("select id,request,response from exchanges")
        }
        self.gaps = {k for k, in self.db.execute("select id from gaps")}

    def close(self):
        self.db.close()

    def read(self, eid, side):
        name = self.index[eid][side]
        row = self.db.execute("select size from files where path=?", (name,)).fetchone()
        if not row:
            raise KeyError(eid)
        payload = bytearray()
        for offset, packed in self.db.execute(
            "select off,data from spans join chunks using(key) where path=? order by off", (name,)
        ):
            if offset != len(payload):
                raise ValueError("capture_offset_gap")
            payload.extend(self.dec.decompress(packed))
        if len(payload) != row[0]:
            raise ValueError("incomplete_body")
        return payload

    def exchange(self, request_id):
        if request_id in self.duplicates:
            raise ValueError("ambiguous_request_id")
        return self.reqs.get(request_id)

    def by_message_id(self, message_id):
        """Old sidechain files do not always carry requestId or requestRef."""
        if self._by_message is None:
            found = {}
            for info in [*self.reqs.values(), *self.others]:
                eid = info[0]
                if eid in self.gaps:
                    continue
                try:
                    msg = self.response(eid)
                except (KeyError, ValueError):
                    continue
                mid = msg.get("id")
                if mid:
                    found[mid] = None if mid in found else info
            self._by_message = found
        return self._by_message.get(message_id)

    def request(self, eid):
        return loads(self.read(eid, 0))

    def response(self, eid):
        return decode_message(self.read(eid, 1))


def decode_message(raw):
    if raw[:1] == b"{":
        return loads(raw)
    message = None
    finish = False
    delta = collections.defaultdict(list)
    for line in raw.splitlines():
        if not line.startswith(b"data:"):
            continue
        item = loads(line[5:])
        event = item["type"]
        if event == "message_start":
            message = item["message"]
        elif event == "content_block_start":
            if item["index"] != len(message["content"]):
                raise ValueError("unexpected_block_order")
            message["content"].append(item["content_block"])
        elif event == "content_block_delta":
            d = item["delta"]
            prop = {
                "input_json_delta": "partial_json",
                "thinking_delta": "thinking",
                "text_delta": "text",
                "signature_delta": "signature",
            }.get(d["type"])
            if not prop:
                raise ValueError("unknown_delta")
            delta[item["index"], prop].append(d[prop])
        elif event == "message_delta":
            message.update(item["delta"])
            message.setdefault("usage", {}).update(item.get("usage") or {})
        elif event == "message_stop":
            finish = True
        elif event == "error":
            raise ValueError("in_stream_error")
    if not message or not finish:
        raise ValueError("no_message_stop")
    for (i, k), parts in delta.items():
        block = message["content"][i]
        text = "".join(parts)
        if k == "partial_json":
            block["input"] = loads(text or "{}")
        else:
            block[k] = block.get(k, "") + text
    return message
