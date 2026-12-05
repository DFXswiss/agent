"""HOT-55 reproduction driver: model requests and hook calls of every active session through the real API process, the
runner's journal reads/acks and metrics calls on the control socket, and a sampler of both processes (VmRSS, Threads).

Usage: python3 driver.py <work dir> <api port> <control socket> <control token> <seconds> <csv>
Env REPRO_BODY_MAX (largest model request body, bytes), REPRO_PAUSE (seconds between a session's rounds).
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import random
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORK, PORT, CONTROL, TOKEN = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]
SECONDS, CSV = float(sys.argv[5]), sys.argv[6]
BODY_MAX = int(os.environ.get("REPRO_BODY_MAX", str(3 * 1024 * 1024)))
PAUSE = float(os.environ.get("REPRO_PAUSE", "0.5"))
MODEL = "claude-opus-5-5"
counts = {"model": 0, "hooks": 0, "errors": 0, "journal": 0}
count_lock = threading.Lock()
MODEL_CALLS = os.environ.get("REPRO_MODEL", "1") == "1"
decisions: list[tuple[float, float]] = []
"""``(wall time, seconds)`` of every PreToolUse decision (the hook's HTTP call through the API process and api.sock)."""
stop = threading.Event()
FILLER = "lorem ipsum dolor sit amet def return class import self " * 4000


def bump(name: str) -> None:
    with count_lock:
        counts[name] += 1


class Upstream(BaseHTTPRequestHandler):
    """A model provider that streams a short answer with usage (server-sent events)."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        remaining = length
        while remaining:
            remaining -= len(self.rfile.read(min(remaining, 1 << 20)))
        start: dict[str, object] = {
            "type": "message_start",
            "message": {
                "id": "msg_x",
                "type": "message",
                "role": "assistant",
                "model": MODEL,
                "usage": {"input_tokens": length // 4, "output_tokens": 1},
            },
        }
        events: list[tuple[str, dict[str, object]]] = [("message_start", start)]
        for _ in range(random.randint(5, 60)):
            delta = {"type": "text_delta", "text": FILLER[: random.randint(50, 900)]}
            events.append(("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": delta}))
        end: dict[str, object] = {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 500},
        }
        events.extend([("message_delta", end), ("message_stop", {"type": "message_stop"})])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("request-id", f"req_{random.randrange(10**9)}")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for name, data in events:
            chunk = f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()
            self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
        self.wfile.write(b"0\r\n\r\n")


class Unix(http.client.HTTPConnection):
    def __init__(self) -> None:
        super().__init__("localhost", timeout=60)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(CONTROL)


def control(method: str, target: str, body: object = None) -> tuple[int, bytes]:
    connection = Unix()
    try:
        data = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": f"Bearer {TOKEN}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, target, body=data, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def api(target: str, body: bytes, token: str) -> int:
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    try:
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
        }
        connection.request("POST", target, body=body, headers=headers)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


TOOLS = [
    {
        "name": f"tool_{i}",
        "description": FILLER[:1500],
        "input_schema": {
            "type": "object",
            "properties": {"file_path": {"type": "string", "description": FILLER[:300]}},
        },
    }
    for i in range(40)
]


def session_worker(sid: str, token: str, workspace: str, upstream: int, gone: threading.Event) -> None:
    """One session's agent: a model request with a growing conversation, then one to three tool calls (hooks)."""
    status, body = control(
        "PUT",
        f"/v1/sessions/{sid}/credential",
        {
            "upstream_base_url": f"http://127.0.0.1:{upstream}",
            "auth_header": "x-api-key",
            "auth_value": "test-key-not-real-0123456789",
            "extra_headers": [],
            "access": "api_key",
            "models_allowed": [{"model_id": MODEL, "context_window": 1_000_000}],
        },
    )
    if status != 200:
        sys.stderr.write(f"credential {status} {body[:300]!r}\n")
        bump("errors")
        return
    local = random.Random(sid)
    history: list[dict[str, object]] = []
    size = 0
    n = 0
    while not gone.is_set() and not stop.is_set():
        n += 1
        add = local.choice((2000, 10000, 40000, 120000))
        if size + add < BODY_MAX:
            history.append(
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": FILLER[:add]}]}
            )
            history.append({"role": "assistant", "content": [{"type": "text", "text": FILLER[: add // 4]}]})
            size += add + add // 4
        request = {
            "model": MODEL,
            "max_tokens": 32000,
            "stream": True,
            "system": FILLER[:20000],
            "tools": TOOLS,
            "messages": history or [{"role": "user", "content": "hi"}],
        }
        try:
            if not MODEL_CALLS:
                pass
            elif api("/model/v1/messages?beta=true", json.dumps(request).encode(), token) == 200:
                bump("model")
            else:
                bump("errors")
            for _ in range(local.randint(1, 3)):
                path = f"{workspace}/repos/o/r/d{n % 40}/f{n}.py"
                pre = {
                    "session_id": "c",
                    "transcript_path": "/x",
                    "cwd": workspace,
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Read",
                    "tool_input": {"file_path": path},
                    "tool_use_id": f"toolu_{n}",
                }
                began = time.monotonic()
                api("/hooks/PreToolUse", json.dumps(pre).encode(), token)
                with count_lock:
                    decisions.append((time.time(), time.monotonic() - began))
                response = FILLER[: local.choice((5000, 40000, 200000))]
                if local.random() < 0.05:
                    response = response * 10
                post = dict(
                    pre,
                    hook_event_name="PostToolUse",
                    tool_response={"type": "text", "file": {"filePath": path, "content": response}},
                )
                api("/hooks/PostToolUse", json.dumps(post).encode(), token)
                if local.random() < 0.2:
                    written = f"{workspace}/new{n}.txt"
                    write = {
                        "session_id": "c",
                        "transcript_path": "/x",
                        "cwd": workspace,
                        "hook_event_name": "PostToolUse",
                        "tool_name": "Write",
                        "tool_input": {"file_path": written, "content": FILLER[:30000]},
                        "tool_response": {"type": "create", "filePath": written},
                        "tool_use_id": f"toolw_{n}",
                    }
                    api("/hooks/PostToolUse", json.dumps(write).encode(), token)
                bump("hooks")
        except (OSError, http.client.HTTPException):
            bump("errors")
        gone.wait(PAUSE)


def runner() -> None:
    """The runner's journal loop: long poll, acknowledge."""
    after = 0
    while not stop.is_set():
        try:
            status, body = control("GET", f"/v1/journal?after={after}&limit=1000&wait=2")
            if status == 200:
                records = json.loads(body)["records"]
                if records:
                    after = records[-1]["seq"]
                    control("POST", "/v1/journal/ack", {"through": after})
                    with count_lock:
                        counts["journal"] += len(records)
            else:
                time.sleep(1)
        except (OSError, http.client.HTTPException, ValueError, KeyError):
            time.sleep(1)


def metrics() -> None:
    while not stop.wait(15):
        with contextlib.suppress(OSError, http.client.HTTPException):
            control("GET", "/v1/metrics")


def status_of(pid: str) -> tuple[int, int]:
    rss = threads = 0
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1]) * 1024
            elif line.startswith("Threads:"):
                threads = int(line.split()[1])
    except OSError:
        pass
    return rss, threads


def main() -> int:
    up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    up.daemon_threads = True
    threading.Thread(target=up.serve_forever, daemon=True).start()
    upstream = up.server_address[1]
    threading.Thread(target=runner, daemon=True).start()
    threading.Thread(target=metrics, daemon=True).start()
    workers: dict[str, threading.Event] = {}
    started = time.monotonic()
    control_pid = (WORK / "control.pid").read_text().strip()
    api_pid = (WORK / "api.pid").read_text().strip()
    next_sample = 0.0
    with open(CSV, "w") as out:
        out.write(
            "t_s,active,created,control_rss_mb,api_rss_mb,control_threads,api_threads,model,hooks,journal,errors\n"
        )
        # the run ends after SECONDS or once <work>/stop exists (wakeups.sh ends it after its window)
        while time.monotonic() - started < SECONDS and not (WORK / "stop").exists():
            try:
                state = json.loads((WORK / "sessions.json").read_text())
            except (OSError, ValueError):
                time.sleep(0.5)
                continue
            active = state["active"]
            for sid, meta in active.items():
                if sid not in workers and meta.get("working", True):
                    gone = threading.Event()
                    workers[sid] = gone
                    arguments = (sid, meta["token"], meta["workspace"], upstream, gone)
                    threading.Thread(target=session_worker, args=arguments, daemon=True).start()
            for sid in [sid for sid in workers if sid not in active]:
                workers.pop(sid).set()
            now = time.monotonic() - started
            if now >= next_sample:
                next_sample = now + 10
                c_rss, c_threads = status_of(control_pid)
                a_rss, a_threads = status_of(api_pid)
                with count_lock:
                    snap = dict(counts)
                line = (
                    f"{now:.0f},{len(active)},{state['created']},{c_rss / 1e6:.1f},{a_rss / 1e6:.1f},{c_threads},"
                    f"{a_threads},{snap['model']},{snap['hooks']},{snap['journal']},{snap['errors']}"
                )
                out.write(line + "\n")
                out.flush()
                print(line, flush=True)
            time.sleep(0.5)
    stop.set()
    with count_lock:
        taken = list(decisions)
    (WORK / "decisions.json").write_text(json.dumps(taken), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
