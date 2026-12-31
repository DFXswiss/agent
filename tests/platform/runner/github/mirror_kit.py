"""A small Git mirror for the runner's tests (ADR-4717): an HTTP server on the loopback interface that answers
`POST /<owner>/<name>.git/git-upload-pack` from an object store of the GitHub double, or as a test tells it to."""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from agent_doubles.github import gitpack
from agent_runner.github import gitmirror, gitmirror_facts

from .run10_kit import R10

TICKET = "eyJ2IjoxfQ.c2lnbmF0dXJl"


@dataclass
class Reply:
    """One answer: `declared` is its `Content-Length` (default: the length of `body`); `held` waits before the status,
    `cut` after the body, until the server closes."""

    status: int = 200
    body: bytes = b""
    declared: int | None = None
    held: bool = False
    cut: bool = False
    headers: dict[str, str] = field(default_factory=dict)


def refusal(status: int, code: str) -> Reply:
    """The mirror's error form."""
    return Reply(status, json.dumps({"error": code}).encode())


class FakeMirror:
    """The server; `asked` holds the path, the headers and the body of every request."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self.asked: list[tuple[str, dict[str, str], bytes]] = []
        self.reply: Callable[[bytes], Reply] = self.served
        self.closing = threading.Event()
        mirror = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                sent = {name.lower(): value for name, value in self.headers.items()}
                mirror.asked.append((self.path, sent, body))
                reply = mirror.reply(body)
                if reply.held:
                    mirror.closing.wait(20)
                with contextlib.suppress(OSError):  # the client may have given up
                    self.send_response(reply.status)
                    for name, value in reply.headers.items():
                        self.send_header(name, value)
                    declared = len(reply.body) if reply.declared is None else reply.declared
                    self.send_header("Content-Length", str(declared))
                    self.end_headers()
                    self.wfile.write(reply.body)
                    self.wfile.flush()
                    if reply.cut:
                        mirror.closing.wait(20)

            def log_message(self, *_args: Any) -> None:
                """Nothing: the test's output stays its own."""

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def served(self, body: bytes) -> Reply:
        """What GitHub would answer to the same body."""
        wants, kept = gitpack.parse_fetch(body), gitpack.limits(body)
        if any(self.store.kind(want) is None for want in wants):
            return refusal(404, "commit_missing")
        cut = None if kept.depth is None else gitpack.shallow(self.store, wants, kept.depth)[1]
        return Reply(body=gitpack.answer(gitpack.pack(self.store, wants, kept), cut))


@contextlib.contextmanager
def fake_mirror(store: Any) -> Iterator[FakeMirror]:
    found = FakeMirror(store)
    thread = threading.Thread(target=found.server.serve_forever, daemon=True)
    thread.start()
    try:
        yield found
    finally:
        found.closing.set()
        found.server.shutdown()
        found.server.server_close()
        thread.join()


def hub_grants(r: R10, url: str) -> None:
    """A hub that answers a ticket of the mirror at `url` to every registration that names a repository for it."""

    def decide(body: dict[str, Any]) -> dict[str, Any] | None:
        if gitmirror_facts.DATA not in body:
            return None
        return {"state": "accepted", gitmirror_facts.DATA: {"url": url, "ticket": TICKET}}

    r.ok.hub.decider = decide
    r.ok.pipeline.env.desired = {"limits": {"api": gitmirror_facts.HUB_API, gitmirror_facts.DATA: True}}


def attempts(r: R10) -> dict[tuple[str, str], int]:
    """The counted reads from the mirror by operation type and outcome."""
    calls = r.ok.env.context.github_settings.meter.calls
    return {(kind, outcome): count for (kind, label, outcome), count in calls.items() if label == gitmirror.LABEL}


def lines(r: R10) -> list[str]:
    """The log lines of the reads from the mirror."""
    return [line for line in r.ok.lines if line.startswith("runner.github mirror ")]
