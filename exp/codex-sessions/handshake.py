"""A live local Codex app-server session exercise. Does not touch any running thread."""

import argparse
import json
import os
import queue
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class Connection:
    def __init__(self, process):
        self.process = process
        self.inbox = queue.Queue()
        self.serial = 0
        self.events = []
        threading.Thread(target=self._recv, daemon=True).start()

    def _recv(self):
        for line in self.process.stdout:
            try:
                self.inbox.put(json.loads(line))
            except ValueError:
                continue
        self.inbox.put(None)

    def write(self, obj):
        self.process.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def receive(self):
        data = self.inbox.get(timeout=180)
        if data is None:
            raise RuntimeError("Codex app-server closed its output")
        if "method" in data and "id" in data:
            raise RuntimeError("unexpected server request " + data["method"])
        return data

    def call(self, method, **params):
        self.serial += 1
        self.write(dict(jsonrpc="2.0", id=self.serial, method=method, params=params))
        while True:
            msg = self.receive()
            if msg.get("id") == self.serial:
                if "error" in msg:
                    err = msg["error"]
                    raise RuntimeError(f"{method} {err['code']} {err['message'][:140]}")
                return msg["result"]
            self.events.append(msg)

    def wait(self, method, condition):
        while True:
            msg = self.events.pop(0) if self.events else self.receive()
            if msg.get("method") == method and condition(msg["params"]):
                return msg["params"]


@contextmanager
def connect(cwd):
    exe = shutil.which("codex.cmd" if os.name == "nt" else "codex")
    if not exe:
        raise FileNotFoundError("codex")
    child = subprocess.Popen(
        [exe, "--yolo", "app-server"],
        cwd=cwd,
        text=True,
        encoding="utf-8",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        rpc = Connection(child)
        rpc.call(
            "initialize",
            clientInfo={"name": "codemotion_check", "version": "1.0"},
            capabilities={"experimentalApi": True},
        )
        rpc.write(dict(jsonrpc="2.0", method="initialized", params={}))
        yield rpc
    finally:
        child.stdin.close()
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            child.terminate()
            child.wait()


def inp(text):
    return [{"type": "text", "text": text}]


def completed(rpc, sid, tid):
    result = rpc.wait("turn/completed", lambda v: v["threadId"] == sid and v["turn"]["id"] == tid)
    if result["turn"]["status"] != "completed":
        raise RuntimeError("turn did not complete: " + result["turn"]["status"])
    turns = rpc.call("thread/turns/list", threadId=sid, itemsView="full", limit=4)["data"]
    turn = next(t for t in turns if t["id"] == tid)
    return [item["text"] for item in turn["items"] if item["type"] == "agentMessage"]


def handshake(cwd):
    token = uuid.uuid4().hex[:10]
    with connect(cwd) as rpc:
        # This thread receives no user content, provider keys or machine details.
        created = rpc.call(
            "thread/start",
            model="gpt-6.2-sol",
            cwd=str(cwd),
            approvalPolicy="never",
            sandbox="danger-full-access",
            ephemeral=False,
            config={"model_reasoning_effort": "low"},
        )
        sid = created["thread"]["id"]
        print(
            "created",
            sid,
            created["model"],
            created["approvalPolicy"],
            created.get("reasoningEffort"),
            flush=True,
        )
        tid = rpc.call(
            "turn/start",
            threadId=sid,
            effort="low",
            input=inp(
                "Communication test. Use no tools or files. Reply with only the exact code in the latest message. Code BASE."
            ),
        )["turn"]["id"]
        steer = rpc.call(
            "turn/steer",
            threadId=sid,
            expectedTurnId=tid,
            input=inp("Code ACK-" + token + ". Reply with ACK-" + token + " and nothing else."),
        )
        if steer["turnId"] != tid:
            raise RuntimeError("turn mismatch")
        pending = rpc.call(
            "thread/queue/add",
            threadId=sid,
            clientUserMessageId=str(uuid.uuid4()),
            input=inp("Do not use tools. Return only the previous ACK code with ACK changed to DONE."),
        )
        qid = pending["queuedSubmission"]["id"]
        print("steer accepted", tid, "queued", qid, flush=True)
        first = completed(rpc, sid, tid)
        print("first reply", first[-1][:100] if first else "empty", flush=True)
        # The owning app-server drains its queue after the active turn.
        # A manual queue/start racing that transition can lose the acknowledgement.
        started = rpc.wait("turn/started", lambda p: p["threadId"] == sid and p["turn"]["id"] != tid)
        next_turn = started["turn"]["id"]
        second = completed(rpc, sid, next_turn)
        print("second reply", second[-1][:100] if second else "empty", flush=True)
        if (
            not first
            or not second
            or first[-1].strip() != "ACK-" + token
            or second[-1].strip() != "DONE-" + token
        ):
            raise RuntimeError("correlation failed")
        if rpc.call("thread/queue/list", threadId=sid)["data"]:
            raise RuntimeError("queue did not drain")
        print("verified", sid, token, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true", help="make two real, short model calls")
    if not parser.parse_args().test:
        parser.error("pass --test to start a fresh session")
    handshake(Path.cwd().resolve())
