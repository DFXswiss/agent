"""The gateway routes of the relay-only families on port 7700 (ADR-1027, ADR-538 section 3).

The further agent programs point their model traffic at the guest gateway, never at a provider:

* ``codex-app-server`` - model provider ``base_url`` ``http://127.0.0.1:7700/model/openai/v1`` with the Responses wire;
  ``POST /model/openai/v1/responses``. The body must be a JSON object with a string ``model``, ``store`` false (the
  provider keeps no conversation) and ``stream`` true, as the program sends it (carried over from #431).
* ``antigravity-cli`` - ``GOOGLE_GEMINI_BASE_URL`` ``http://127.0.0.1:7700/model/google``;
  ``POST /model/google/v1beta/models/<model>:<generateContent|streamGenerateContent|countTokens>``, the model in the
  path (``alt=sse`` is the only query parameter passed on).

Each request goes through these steps; the first that fails answers:

1. **Session** - the session token as ``Authorization: Bearer``, ``x-api-key`` or ``x-goog-api-key`` (exactly one
   distinct value), resolved by the control process for the connecting UID: else ``401 unauthorized``.
2. **Relay** - the session's relay credential (``relay.RelayCredential``, an opened session grant): without one ``503
   combination_unavailable`` detail ``relay``. Nothing else can stand in for it: the store takes only relay
   credentials, so no provider key and no other upstream exist on this path.
3. **Family** - the route's family must be the credential's: a session reaches only its own program's family (``403
   family_mismatch``).
4. **Body and model** - as above; a model outside the session's allow-list ``400 model_not_allowed``.
5. **Turn** - only inside a turn the platform confirmed (op ``turn.check``, as for the first program, ADR-064): else
   ``403 turn_unconfirmed``. A failing op confirms nothing.
6. **Forward** - to ``<relay base>/<wire><path>`` (wire ``openai-responses`` or ``gemini``, ADR-1027 section 7) with
   the credential's headers (every session credential removed,
   the grant added) and ``Accept-Encoding: identity``; the relay's status, content type and body stream back unchanged.
   A relay that cannot be reached is ``502 relay_unreachable``.

Answers of the gateway itself are ``{"error": {"code", "message", "detail"?}}``. The grant never appears in an answer,
a journal record or a log line.
"""

from __future__ import annotations

import http.client
import re
import ssl
import threading
from collections.abc import Callable, Iterator
from email.message import Message
from typing import Any
from urllib.parse import urlencode

from agent_guest import peer
from agent_guest.apisock import ApiClient, ApiSockError, AuthLimited
from agent_guest.relay import DETAIL_RELAY, UNAVAILABLE, RelayCredential
from agent_guest.routing import Request, Response, json_response, parse_json

CHUNK = 64 * 1024
CONNECT_TIMEOUT = 30.0
READ_TIMEOUT = 600.0
OPENAI_PATH = "/v1/responses"
GOOGLE_PATH_RE = re.compile(r"/v1beta/models/([A-Za-z0-9][A-Za-z0-9._-]{0,127}):(generateContent|streamGenerateContent|countTokens)")
FORWARDED_QUERY = {"google": frozenset({"alt"}), "openai": frozenset()}
TOKEN_HEADERS = ("x-api-key", "x-goog-api-key")


def relay_error(status: int, code: str, message: str, detail: str | None = None) -> Response:
    error: dict[str, Any] = {"code": code, "message": message}
    if detail is not None:
        error["detail"] = detail
    return json_response({"error": error}, status)


def relay_token(headers: Message) -> str | None:
    """The session token of a request (step 1); None if absent or ambiguous."""
    found: set[str] = set()
    authorization = headers.get_all("Authorization") or []
    if len(authorization) > 1:
        return None
    if authorization:
        scheme, _, token = authorization[0].partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        found.add(token.strip())
    for name in TOKEN_HEADERS:
        values = headers.get_all(name) or []
        if len(values) > 1:
            return None
        if values and values[0].strip():
            found.add(values[0].strip())
    return found.pop() if len(found) == 1 else None


class RelayStore:
    """Session ID -> relay credential, in the API process's memory only; thread-safe. It holds nothing but
    ``RelayCredential``: a plaintext provider credential has no type to be stored as."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, RelayCredential] = {}

    def provide(self, session_id: str, credential: RelayCredential) -> None:
        if not isinstance(credential, RelayCredential):
            raise TypeError("only relay credentials")
        with self._lock:
            self._entries[session_id] = credential

    def lookup(self, session_id: str) -> RelayCredential | None:
        with self._lock:
            return self._entries.get(session_id)

    def retain(self, active: set[str]) -> None:
        with self._lock:
            for name in [name for name in self._entries if name not in active]:
                del self._entries[name]


class _Refused(Exception):
    def __init__(self, response: Response) -> None:
        super().__init__(response.status)
        self.response = response


class RelayGateway:
    """The forwarding of the relay-only families (module docstring)."""

    def __init__(
        self,
        control: ApiClient,
        store: RelayStore | None = None,
        *,
        peer_table: str = "",
        fail_open: bool = False,
        connect_timeout: float = CONNECT_TIMEOUT,
        read_timeout: float = READ_TIMEOUT,
        tls: Callable[[], ssl.SSLContext] = ssl.create_default_context,
    ) -> None:
        self.control = control
        self.store = store or RelayStore()
        self.peer_table = peer_table
        self.fail_open = fail_open
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.tls = tls

    def forward(self, request: Request, family: str, path: str) -> Response:
        try:
            session_id = self._session(request)
            credential = self.store.lookup(session_id)
            if credential is None:
                message = "Model access of this program runs only through the central model relay, not provisioned."
                raise _Refused(relay_error(503, UNAVAILABLE, message, DETAIL_RELAY))
            if credential.family != family:
                raise _Refused(relay_error(403, "family_mismatch", "This route is not the session's model family."))
            raw, body = self._body(request)
            model = self._model(family, path, body)
            if credential.policy.context_window(model) is None:
                raise _Refused(relay_error(400, "model_not_allowed", "The model is not allowed for this session."))
            self._gate(session_id)
            return self._send(request, credential, family, path, raw)
        except _Refused as refused:
            return refused.response

    # ------------------------------------------------------------------------------------------------ steps

    def _session(self, request: Request) -> str:
        try:
            token = relay_token(request.headers)
            session = self.control.resolve_session(token, peer.peer_uid(self.peer_table, request.server, request.peer))
        except AuthLimited as error:
            raise _Refused(relay_error(429, "rate_limited", "Too many failed session-token checks.")) from error
        if session is None:
            raise _Refused(relay_error(401, "unauthorized", "The session token is missing or not valid."))
        return str(session["id"])

    @staticmethod
    def _body(request: Request) -> tuple[bytes, dict[str, Any]]:
        assert request.stream is not None
        raw = request.stream.read()
        try:
            data = parse_json(raw)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise _Refused(relay_error(400, "request_invalid", "The request body must be a JSON object."))
        return raw, data

    @staticmethod
    def _model(family: str, path: str, body: dict[str, Any]) -> str:
        if family == "openai":
            model = body.get("model")
            if path != OPENAI_PATH or not isinstance(model, str):
                raise _Refused(relay_error(400, "request_invalid", "A Responses request with a model is required."))
            if body.get("store") is not False or body.get("stream") is not True:
                raise _Refused(relay_error(400, "request_invalid", "Requests must set store false and stream true."))
            return model
        match = GOOGLE_PATH_RE.fullmatch(path)
        if match is None:
            raise _Refused(relay_error(404, "not_found", "The gateway does not serve this route."))
        return match.group(1)

    def _gate(self, session_id: str) -> None:
        if self.fail_open:
            return
        try:
            answer = self.control.call("turn.check", {"session_id": session_id})
        except ApiSockError:
            answer = {}
        if answer.get("confirmed") is not True:
            raise _Refused(relay_error(403, "turn_unconfirmed", "The platform did not confirm a prompt for this turn."))

    def _send(self, request: Request, credential: RelayCredential, family: str, path: str, data: bytes) -> Response:
        query = {name: value for name, value in request.query.items() if name in FORWARDED_QUERY[family]}
        target = f"{credential.base_path}/{credential.wire}{path}" + (f"?{urlencode(query)}" if query else "")
        connection: http.client.HTTPConnection | None = None
        try:
            connection = self._connect(credential)
            connection.putrequest("POST", target, skip_accept_encoding=True)
            for name, value in credential.upstream_headers(request.headers.items()):
                connection.putheader(name, value)
            connection.putheader("Accept-Encoding", "identity")
            connection.putheader("Content-Length", str(len(data)))
            connection.endheaders(data)
            upstream = connection.getresponse()
        except (OSError, http.client.HTTPException, ValueError):
            if connection is not None:
                connection.close()
            return relay_error(502, "relay_unreachable", "The central model relay could not be reached.")
        content_type = upstream.getheader("Content-Type") or "application/json"
        return Response(status=upstream.status, body=_Stream(connection, upstream), content_type=content_type)

    def _connect(self, credential: RelayCredential) -> http.client.HTTPConnection:
        connection: http.client.HTTPConnection
        if credential.scheme == "https":
            connection = http.client.HTTPSConnection(
                credential.host, credential.port, timeout=self.connect_timeout, context=self.tls()
            )
        else:
            connection = http.client.HTTPConnection(credential.host, credential.port, timeout=self.connect_timeout)
        connection.connect()
        assert connection.sock is not None
        connection.sock.settimeout(self.read_timeout)
        return connection


class _Stream:
    """The relay's answer, chunk by chunk; ``close`` ends the connection (also when the client went away)."""

    def __init__(self, connection: http.client.HTTPConnection, upstream: http.client.HTTPResponse) -> None:
        self.connection = connection
        self.upstream = upstream

    def __iter__(self) -> Iterator[bytes]:
        try:
            while chunk := self.upstream.read1(CHUNK):
                yield chunk
        except (OSError, http.client.HTTPException):
            return
        finally:
            self.close()

    def close(self) -> None:
        self.connection.close()


_GATEWAYS: dict[tuple[int, str, bool], RelayGateway] = {}
_GATEWAYS_LOCK = threading.Lock()


def relay_gateway_for(control: ApiClient, peer_table: str = "", *, fail_open: bool = False) -> RelayGateway:
    """One relay gateway per API process and control client (its store lives as long as the process)."""
    key = (id(control), peer_table, fail_open)
    with _GATEWAYS_LOCK:
        found = _GATEWAYS.get(key)
        if found is None:
            found = _GATEWAYS[key] = RelayGateway(control, peer_table=peer_table, fail_open=fail_open)
        return found
