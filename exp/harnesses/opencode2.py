"""Drive the v2.5.1 goal plugin using its private in-container HTTP server."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

PORT = 8198
LOCATION = "?location%5Bdirectory%5D=/home/node/project"
OUTPUT = Path.home() / ".local/state/codemotion"


def emit(kind, **data):
    print(json.dumps({"type": kind, "time": time.time(), **data}, ensure_ascii=False), flush=True)


def api(path, body=None, *, stream=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api" + path + LOCATION, data=data, headers={
        "Authorization": "Basic " + base64.b64encode(b"opencode:EMPTY").decode(),
        "Content-Type": "application/json",
    })
    try:
        response = urllib.request.urlopen(req)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf8", "replace")
        if exc.code == 503 and "service_starting" in detail:
            raise ConnectionRefusedError(detail) from exc
        raise RuntimeError(f"{path}: {exc.code}: {detail[:800]}") from exc
    if stream:
        return response
    with response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def listen(response, sid):
    with response, (OUTPUT / (sid + ".sse")).open("ab", buffering=0) as events:
        for line in response:
            events.write(line)


def client(sid, goal, model):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    server = subprocess.Popen(["opencode", "serve", "--hostname", "127.0.0.1", "--port", str(PORT)],
                              stdout=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    try:
        while server.poll() is None:
            try:
                commands = api("/command").get("data", [])
                if any(row["name"] == "goal" for row in commands):
                    break
            except (ConnectionRefusedError, urllib.error.URLError):
                pass
            time.sleep(.25)
        else:
            raise RuntimeError("OpenCode service exited before registering the goal command")
        emit("commands", names=[item["name"] for item in commands])
        if not sid:
            session = api("/session", {
                "title": "CodeMotion", "model": {"providerID": "whitebox", "id": model},
                "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
            })["data"]
            sid = session["id"]
        elif api("/session/" + sid)["data"]["id"] != sid:
            raise RuntimeError("wrong OpenCode session")
        emit("session", sessionID=sid)
        feed = api("/event", stream=True)
        threading.Thread(target=listen, args=(feed, sid), daemon=True).start()

        def read_goal():
            return api("/rpc/opencode.goal/get", {"input": {"sessionID": sid}})["output"]

        prior = read_goal()
        if len(goal) > 4000:
            # Keep corrections as well as the original objective on every attempt.
            path = OUTPUT / (sid + ".objective.txt")
            path.write_text(goal)
            goal = f"Read and fulfill the complete objective in {path}, including any validation feedback."
        # The native slash-command parser trims its arguments. A trailing
        # newline in /goal.txt must not turn a resume into a replacement goal.
        objective = "resume" if prior and prior["status"] == "paused" and prior["objective"] == goal.strip() else goal
        if prior:
            emit("prior_goal", sessionID=sid, goal=prior)
        api("/session/" + sid + "/command", {"name": "goal", "text": objective})
        last = None
        while server.poll() is None:
            current = read_goal()
            if current != last:
                emit("goal", sessionID=sid, goal=current)
                last = current
            if current and current["status"] != "active":
                break
            time.sleep(.5)
        if last is None:
            raise RuntimeError("goal state unavailable")
        exported = api("/experimental/session/" + sid + "/export")
        (OUTPUT / (sid + ".json")).write_text(json.dumps(exported, ensure_ascii=False) + "\n")
        if last["status"] != "complete":
            raise RuntimeError(f"goal {last['status']}: {last.get('reason')}")
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            # This server belongs to this one invocation. Its database and log
            # live in the mounted home even on an unclean shutdown.
            server.kill()
            server.wait()


if __name__ == "__main__":
    client(**json.loads(sys.stdin.readline()))
