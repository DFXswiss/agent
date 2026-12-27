"""The model gateway of a trial: the one process that holds the token of the model access.

Run as `python3 -I gateway.py <fd>`: the listening socket is inherited as `<fd>`, and one JSON line on standard input
holds `{url, token, kind, key}`, so the token is in no command line and no environment. Only a request that carries the
dummy key `key` is forwarded, and only to the paths of `PATHS`; the credential headers are replaced by the real ones.
Each request is reported as one JSON line `{path, model, status}` on standard output - never a header or a body - and
the token is taken out of every line of an answer. An answer the model API broke off is reported once more, with status
502, and a refusal that names the account's credit or limits with `account`. The process ends when its standard input is
closed.

`Gateway` starts and ends the process for the runner. Python standard library only, except for the runner's side.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

URL_ENV = "HARNESS_EVAL_MODEL_URL"
TOKEN_FILE_ENV = "HARNESS_EVAL_MODEL_TOKEN_FILE"
TOKEN_ENV = "HARNESS_EVAL_MODEL_TOKEN"
"""Refused: the environment of a process stays readable in `/proc` for as long as it or its parent runs."""
KIND_ENV = "HARNESS_EVAL_MODEL_KIND"
KINDS = ("api_key", "bearer")
PATHS = ("/v1/messages", "/v1/messages/count_tokens")
DROPPED = frozenset(
    {"authorization", "x-api-key", "host", "content-length", "connection", "accept-encoding", "transfer-encoding"}
)
"""Request headers that are not passed on: the credentials, and what belongs to the one connection."""
KEPT = ("content-type", "request-id", "retry-after", "x-should-retry")
"""Headers of an answer that are passed back; every other one stays here."""
TIMEOUT_S = 600.0
MAX_BODY = 64 * 1024 * 1024
HIDDEN = b"[hidden]"
MAX_ERROR = 1024 * 1024
MESSAGES = PATHS[0]
OK = 200
BROKEN = 502
OWN = (400, 413)
"""A refusal of the request itself, for example of a conversation that grew too long."""
ACCOUNT_RE = re.compile(rb"credit|billing|quota|usage limit", re.IGNORECASE)
"""A refusal with status 400 that is about the account and not about the request."""
ERROR_RE = re.compile(rb"event:\s*error\b")
STOP_RE = re.compile(rb"event:\s*message_stop\b")
MODEL_RE = re.compile(r"[A-Za-z0-9._:/@+-]{1,200}")


@dataclass(frozen=True)
class Access:
    """Where the model is and how it is paid; `repr` never shows the token."""

    url: str
    token: str
    kind: str

    def __repr__(self) -> str:
        return f"Access(url={self.url!r}, kind={self.kind!r})"

    def headers(self) -> dict[str, str]:
        if self.kind == "api_key":
            return {"x-api-key": self.token}
        return {"authorization": f"Bearer {self.token}"}


class AccessMissing(ValueError):
    """The environment holds no usable model access; the message names every reason and never a value."""


def access_from(env: Mapping[str, str]) -> Access:
    problems = [f"{name} is not set ({what})" for name, what in _NEEDED.items() if not env.get(name, "").strip()]
    url, file, kind = (env.get(name, "").strip() for name in (URL_ENV, TOKEN_FILE_ENV, KIND_ENV))
    if env.get(TOKEN_ENV):
        problems.append(f"{TOKEN_ENV} is set: hand the token over in a file and name that file in {TOKEN_FILE_ENV}")
    token = _token_in(file, problems) if file else ""
    if kind and kind not in KINDS:
        problems.append(f"{KIND_ENV} is none of {', '.join(KINDS)}")
    if url and (urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname):
        problems.append(f"{URL_ENV} is no http(s) address")
    if any(char.isspace() for char in token):
        problems.append(f"the file of {TOKEN_FILE_ENV} holds more than one word")
    if problems:
        raise AccessMissing("no model access: " + "; ".join(problems))
    return Access(url.rstrip("/"), token, kind)


def _token_in(file: str, problems: list[str]) -> str:
    """The token in `file`, which only its user or root may read; what is wrong with it goes to `problems`."""
    try:
        with open(file, encoding="utf-8") as source:
            found = os.fstat(source.fileno())
            if not stat.S_ISREG(found.st_mode) or found.st_mode & 0o077 or found.st_uid not in (0, os.geteuid()):
                problems.append(f"the file of {TOKEN_FILE_ENV} is readable for others: give it the mode 0600")
                return ""
            token = source.read(MAX_ERROR).strip()
    except (OSError, ValueError) as error:
        problems.append(f"the file of {TOKEN_FILE_ENV} cannot be read ({type(error).__name__})")
        return ""
    if not token:
        problems.append(f"the file of {TOKEN_FILE_ENV} is empty")
    return token


_NEEDED = {
    URL_ENV: "the address of the model API, without /v1",
    TOKEN_FILE_ENV: "a file with its API key or bearer token",
    KIND_ENV: f"what the token is: {' or '.join(KINDS)}",
}


class Handler(BaseHTTPRequestHandler):
    """One request of the agent."""

    access: Access
    key: str
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        """Nothing is logged but `_report`."""

    def do_HEAD(self) -> None:
        self._refuse(200, "")

    def do_GET(self) -> None:
        self._refuse(404, "This gateway forwards model requests only.")

    def do_POST(self) -> None:
        path = self.path.partition("?")[0]
        size = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(size) if size <= MAX_BODY else b""
        given = (self.headers.get("x-api-key"), (self.headers.get("authorization") or "").removeprefix("Bearer "))
        if self.key not in given:
            self._refuse(401, "The key is not the one of this trial.")
        elif path not in PATHS:
            self._refuse(404, "This gateway forwards model requests only.")
        elif size > MAX_BODY:
            self._report(b"", 413)
            self._refuse(413, "The request is too large.")
        else:
            self._forward(body)

    def _refuse(self, status: int, message: str) -> None:
        error = {"type": "error", "error": {"type": "gateway_error", "message": message}}
        data = json.dumps(error).encode() if message else b""
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.send_header("connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def _forward(self, body: bytes) -> None:
        target = urlsplit(self.access.url)
        kind = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        connection = kind(str(target.hostname), target.port, timeout=TIMEOUT_S)
        headers = {name: value for name, value in self.headers.items() if name.lower() not in DROPPED}
        try:
            connection.request("POST", target.path + self.path, body, headers | self.access.headers())
            answer = connection.getresponse()
        except (OSError, http.client.HTTPException) as error:
            connection.close()
            self._report(body, BROKEN)
            self._refuse(BROKEN, f"The model API did not answer ({type(error).__name__}).")
            return
        with closing(connection):
            self._answer(body, answer)

    def _answer(self, body: bytes, answer: http.client.HTTPResponse) -> None:
        said = b""
        if answer.status == OK:
            self._report(body, OK)
        else:
            with contextlib.suppress(OSError, http.client.HTTPException):
                said = answer.read(MAX_ERROR)
            self._report(body, answer.status, account=ACCOUNT_RE.search(said) is not None)
        self.send_response(answer.status)
        for name in KEPT:
            if value := answer.getheader(name):
                self.send_header(name, value)
        self.send_header("connection", "close")
        self.end_headers()
        self.close_connection = True
        # a cut answer ends the connection on both sides: the agent program sees that it is incomplete and asks again
        with contextlib.suppress(OSError):
            if answer.status != OK:
                self._pass(said)
            elif self._stream(body, answer):
                self._report(body, BROKEN)

    def _pass(self, data: bytes) -> None:
        self.wfile.write(data.replace(self.access.token.encode(), HIDDEN))
        self.wfile.flush()

    def _stream(self, body: bytes, answer: http.client.HTTPResponse) -> bool:
        """Pass a granted answer on; True when the model API broke it off without saying so."""
        ended = not (answer.getheader("content-type") or "").startswith("text/event-stream")
        while True:
            # by line: an answer is a stream of events or one JSON line, and the token holds no line break
            try:
                line = answer.readline()
            except (OSError, http.client.HTTPException):
                return True
            if not line:
                return not ended or bool(answer.length)
            if ERROR_RE.match(line):
                self._report(body, BROKEN)
                ended = True
            ended = ended or STOP_RE.match(line) is not None
            self._pass(line)

    def _report(self, body: bytes, status: int, *, account: bool = False) -> None:
        try:
            model = json.loads(body).get("model")
        except (ValueError, AttributeError):
            model = None
        named = model if isinstance(model, str) and MODEL_RE.fullmatch(model) else None
        found = {"path": self.path.partition("?")[0], "model": named, "status": status}
        sys.stdout.write(json.dumps(found | ({"account": True} if account else {})) + "\n")
        sys.stdout.flush()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, listener: socket.socket, handler: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(("127.0.0.1", 0), handler, bind_and_activate=False)
        self.socket.close()
        self.socket = listener

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A connection the agent cut: nothing to report."""


def serve(listener: socket.socket, access: Access, key: str) -> Server:
    """The gateway on `listener`, answering in a thread of its own."""
    server = Server(listener, type("TrialHandler", (Handler,), {"access": access, "key": key}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv: list[str]) -> int:
    given = json.loads(sys.stdin.readline())
    access = Access(given["url"], given["token"], given["kind"])
    server = serve(socket.socket(fileno=int(argv[0])), access, given["key"])
    while sys.stdin.readline():
        pass
    server.shutdown()
    return 0


class Gateway:
    """The runner's side: the process, and what it forwarded."""

    def __init__(self, listener: socket.socket, access: Access, key: str) -> None:
        self.requests: list[dict[str, Any]] = []
        self.port = int(listener.getsockname()[1])
        number = listener.fileno()
        self._process = subprocess.Popen(
            [sys.executable, "-I", os.path.abspath(__file__), str(number)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": os.defpath},
            pass_fds=(number,),
            text=True,
        )
        listener.close()
        assert self._process.stdin is not None
        self._process.stdin.write(
            json.dumps({"url": access.url, "token": access.token, "kind": access.kind, "key": key}) + "\n"
        )
        self._process.stdin.flush()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            self.requests.append(json.loads(line))

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def refused(self) -> int | None:
        """The status of the newest request for an answer when the model API refused it or broke off, else None."""
        last = next((item["status"] for item in reversed(self.requests) if item["path"] == MESSAGES), OK)
        return None if last == OK else int(last)

    def refused_the_session(self) -> bool:
        """The newest refusal is about the request the session made of its work: the model answered before, so neither
        the access nor the way the program asks is the reason."""
        asked = [item for item in self.requests if item["path"] == MESSAGES]
        answered = any(item["status"] == OK for item in asked)
        return answered and asked[-1]["status"] in OWN and not asked[-1].get("account")

    def close(self) -> None:
        assert self._process.stdin is not None
        assert self._process.stdout is not None
        self._process.stdin.close()
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._reader.join(timeout=10)
        self._process.stdout.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
