"""Native stdio clients. The Docker process stdout is saved byte-for-byte."""
from __future__ import annotations

import contextlib
import json
import subprocess
import uuid

from profiles import HOME, MODEL, PROJECT


class ProtocolError(RuntimeError):
    pass


class Session:
    def __init__(self, job, command):
        self.job = job
        self.command = command
        self.serial = 0
        self.pending = []

    def __enter__(self):
        logs = self.job.logs
        self.files = contextlib.ExitStack()
        self.inlog, self.outlog, stderr = [
            self.files.enter_context((logs / f"{self.job.cli}.{kind}").open("ab", buffering=0))
            for kind in ("stdin.jsonl", "stream.jsonl", "stderr.log")]
        self.child = subprocess.Popen(self.job.command(*self.command),
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr)
        return self

    def send(self, obj):
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode()
        self.inlog.write(data)
        self.child.stdin.write(data)
        self.child.stdin.flush()

    def receive(self):
        while True:
            line = self.child.stdout.readline()
            if not line:
                raise ProtocolError(f"{self.job.cli} closed stdout before completion, rc={self.child.wait()}")
            self.outlog.write(line)
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if "method" in message and "id" in message:
                raise ProtocolError("Unexpected interactive request: " + message["method"])
            return message

    def call(self, method, **params):
        self.serial += 1
        self.send({"jsonrpc": "2.0", "id": self.serial, "method": method, "params": params})
        while True:
            msg = self.receive()
            if msg.get("id") == self.serial:
                if "error" in msg:
                    raise ProtocolError(f"{method}: {msg['error']}")
                return msg.get("result")
            if msg.get("method") in {"turn/completed", "session.query.completed"}:
                self.pending.append(msg)

    def wait(self, method, match):
        while True:
            msg = self.pending.pop(0) if self.pending else self.receive()
            if msg.get("method") == method and match(msg.get("params", {})):
                return msg["params"]

    def __exit__(self, exc_type, *_):
        try:
            self.child.stdin.close()
            if exc_type:
                self.child.terminate()
            for line in self.child.stdout:
                self.outlog.write(line)
            rc = self.child.wait()
            self.job.note("native_exit", rc=rc)
            if rc and not exc_type:
                raise ProtocolError(f"{self.job.cli} exited {rc}")
        finally:
            self.files.close()


def codex(job, objective):
    with Session(job, ["codex", "app-server"]) as rpc:
        rpc.call("initialize", clientInfo={"name": "codemotion", "version": "1.0"},
                 capabilities={"experimentalApi": True})
        rpc.send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        options = dict(cwd=PROJECT, model=MODEL, modelProvider="whitebox",
                       approvalPolicy="never", sandbox="danger-full-access")
        if job.session:
            result = rpc.call("thread/resume", threadId=job.session, **options)
        else:
            result = rpc.call("thread/start", **options)
        thread = result["thread"]
        job.bind(thread["id"], thread.get("path"))
        if len(objective) > 4000:
            # Native objectives have a 4,000-character ceiling. Keep the entire input
            # as a normal user message on the same thread, including validation feedback.
            rpc.call("turn/start", threadId=job.session, input=[{"type": "text", "text": objective}])
            objective = ("Complete all requirements of the latest user message and /goal.txt, "
                         "including any corrections required by the delivery check.")
        rpc.call("thread/goal/set", threadId=job.session, objective=objective, status="active")
        while True:
            data = rpc.wait("turn/completed", lambda p: p["threadId"] == job.session)
            if data["turn"]["status"] != "completed":
                raise ProtocolError(f"Codex turn ended with {data['turn']['status']}: {data['turn'].get('error')}")
            goal = rpc.call("thread/goal/get", threadId=job.session)["goal"]
            state = goal.get("status") if goal else None
            job.note("codex_goal", status=state)
            if state == "complete":
                break
            if state != "active":
                raise ProtocolError(f"Codex goal status {state!r}")


def dsh(job, objective):
    with Session(job, ["dsh", "sdk", "--patch", HOME + "/.dsh/whitebox.patch.yml"]) as rpc:
        rpc.call("initialize", cwd=PROJECT, provider="deepseek-official", model=MODEL,
                 maxTokens=job.limits.output)
        resumed = bool(job.session)
        if resumed:
            rpc.call("session/resume", sessionId=job.session, permissionMode="danger-full-access")
        else:
            job.bind("session-" + str(uuid.uuid4()))
        prompt = "/goal resume" if resumed and job.resume and objective == job.objective else "/goal " + objective
        result = rpc.call("session/query", sessionId=job.session,
                          contentBlocks=[{"type": "text", "text": prompt}])
        if result["kind"] != "command":
            raise ProtocolError("SDK did not recognize /goal as a native command")
        finished = rpc.wait("session.query.completed", lambda p: p["sessionId"] == job.session)
        job.note("dsh_goal", reason=finished["finishReason"])
        rpc.call("shutdown")
        if finished["finishReason"] != "completed":
            raise ProtocolError(f"dsh goal ended with {finished['finishReason']}")


def opencode(job, objective):
    cmd = ["opencode", "run", "--format", "json", "--thinking", "--auto"]
    if job.session:
        cmd += ["--session", job.session]
    elif job.mode in {"probe", "fixture"}:
        # Keep the skill probe in one inference slot while the other runs continue.
        cmd += ["--title", "CodeMotion skill probe"]
    error = None
    with Session(job, cmd + [objective]) as session:
        session.child.stdin.close()
        for line in session.child.stdout:
            session.outlog.write(line)
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("sessionID") and not job.session:
                job.bind(event["sessionID"])
            if event.get("type") == "error":
                error = event.get("error") or "OpenCode error"
    if not job.session or error:
        raise ProtocolError(f"OpenCode session did not finish: {error!r}")


def opencode_v2(job, objective):
    final = None
    with Session(job, ["python3", "-Bu", "/opencode2.py"]) as proc:
        proc.send({"sid": job.session, "goal": objective, "model": MODEL})
        proc.child.stdin.close()
        for line in proc.child.stdout:
            proc.outlog.write(line)
            event = json.loads(line)
            if event["type"] == "session":
                job.bind(event["sessionID"])
            elif event["type"] == "goal":
                goal = event["goal"]
                final = goal["status"]
                job.note("opencode_goal", goal_id=goal["id"], status=final, rounds=goal["rounds"],
                         reason=goal.get("reason"))
    if final != "complete":
        raise ProtocolError(f"OpenCode goal status: {final!r}")


DRIVERS = {"codex": codex, "opencode": opencode, "opencode-v2": opencode_v2, "dsh": dsh}
