"""`pair` (11-agent-access.md sections 5.1 and 8.2): fresh keys, the pairing at the hub, the link in the user's
browser and the loopback handover.

The link names the pairing and the listener's port and is never a program argument, as for `register` (below): the
browser opens a redirect file (`0600`, a random name in the state directory, removed when the wait ends) whose only
content forwards to the link (`redirect_path`, `write_redirect`). A sandboxed browser (a snap or Flatpak package)
cannot read the state directory and shows an error page: for that case and for a browser that shows no page, stderr
names `pair --no-browser` and the file (never the link). `--no-browser` prints the link on stderr instead.

The listener binds `127.0.0.1` on a port the OS draws. It accepts exactly one kind of request: `POST /agent-pairing`
with `Host: 127.0.0.1:<port>` and a form body (`application/x-www-form-urlencoded`, the fields `p`, `r`, `k` once
each, plus `u`, the user ID, see below) whose `p` is this pairing (constant-time comparison), `r` a well-formed
32-byte secret and `k` a well-formed 32-byte key. Everything else (another method, path, host, content type, a
foreign pairing, a malformed or wrong `r`) is answered `404` with an empty body and no CORS headers and does not end
the wait; nothing of such a request is logged. The browser hands `r` over with a top-level form POST, never in a URL
(no history entry).

The claim is bound to the user (`HKDF(r, P || "agent-claim\\0" || canonical({"agent", "user"}))`, section 3), but
neither the link nor the hub tells a confirmed agent its user before the claim. The handover therefore carries the
user ID as the form field `u` (decisions/KOR-24.md); a handover without it ends the pairing as `pairing_failed`
(`user_id_missing`).

With a candidate `r` the tool claims (`POST /v1/agent/claim` with `HKDF(r, ...)`; `r` itself is never sent). A wrong
`r` is refused by the hub (`claim_invalid`) and treated like any bad request. After a successful claim the tool opens
the user's anchor with its key and `r` - the user's public keys and the delegation certificate (`user_ct`, ADR-082
section 2; the certificate must verify under those keys for this agent's keys and the generation of the answer) or,
for an account of an agent alone and an old confirmation form, the user's identity (`bundle_ct`; such an agent
converts itself later when the hub asks, `convert.py`) - checks the user's keys against `GET /v1/me`, stores the
state and answers `303` to
`<origin>/settings?agent=connected` (`?agent=failed` when the claimed identity does not open or does not match;
`pairing_failed`). The origin comes from the tool's own state, never from the request. The wait ends after
`PAIRING_TIMEOUT_S` (`pairing_timeout`).

A pairing adds one agent next to the user's other agents, on this or any other computer and on the platform (ADR-432):
it never revokes or replaces another agent at the hub. A state directory holds one agent, so a pairing in a directory
that holds one replaces only the earlier agent's local state; that agent stays connected until the user revokes it.

No silent replacement (ADR-082 section 9.14): `pair` and `register` (also `--remote`) on a computer whose state
directory holds a pairing (`state.json`, also a damaged one) refuse with `already_paired` before anything reaches the
hub, unless `--replace` comes with `--reason <text>` (`guard_existing`). The reason opens the request message the
confirming page shows ("Replaces the agent paired on this computer: <reason>") and is kept, with the replaced and the
new agent, in `replacements.jsonl` of the state directory once the new pairing is stored (`_store`).

`register` (section 5.2) is the same pairing behind an invitation: the tool reads the invitation link (stdin or
environment, never the command line), checks it at the hub, and opens `<origin>/invite#<code>&<pairing>&u=<display
name>` in the user's browser. The user creates the passkey; the registration's sign-in is the pairing-tagged
ceremony, and the page confirms and hands over like `/connect`. The link carries the invitation code, so it is never
printed and never a program argument (which other local users could read in the process list): the browser opens a
redirect file (`0600`, in the state directory, removed when the wait ends) whose only content forwards to the link;
stderr names that file, as for `pair`.
The hub address comes from the invitation link; it must be `https` (plain `http` only for a loopback hub, as in
tests), and the result names it.

`Pairing` also serves the pairing from another computer (`remote`, ADR-067; the commands are in
`agent_platform.remote`): it registers with `remote: true`, requires the answer to echo `remote: true` and a nonce
(else `hub_too_old`, so it never proceeds with a loopback pairing it did not ask for), builds the link without a port
(`m=remote`) and the agent code, and completes with a handover the tool fetched from the hub (`complete`).
"""

from __future__ import annotations

import functools
import hmac
import html
import os
import secrets
import select
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from agent_platform import refusals
from agent_platform.errors import PlatformError
from agent_platform.hub import AgentClient, anon_request, lookup_body, refused
from agent_platform.state import Home
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto import invite as invite_format
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.keys import Identity
from agent_runner.sync.http import hub_origin

PAIRING_TIMEOUT_S = 600.0
POLL_S = 0.5
MAX_FORM_BYTES = 4096
FORM_TYPE = "application/x-www-form-urlencoded"
PATH = "/agent-pairing"
DISPLAY_NAME_MAX = 80
# what JavaScript's `String.prototype.trim` removes (the web's rule for the display name, `account/genesis.ts`)
JS_TRIM = (
    "\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")
REASON_MAX = 200
OPEN_YOURSELF = "agent-platform: the browser could not be started; open the link yourself"


@dataclass(frozen=True)
class Handover:
    """A well-formed handover of this pairing."""

    secret: bytes
    root_key: str
    user_id: str | None


def parse_form(body: bytes, pairing_id: str) -> Handover | None:
    """The handover of a form body, None for anything else (foreign pairing, malformed `r` or `k`)."""
    try:
        fields = parse_qs(body.decode("ascii"), keep_blank_values=True, strict_parsing=True)
    except (UnicodeDecodeError, ValueError):
        return None
    if set(fields) - {"u"} != {"p", "r", "k"} or any(len(values) != 1 for values in fields.values()):
        return None
    user_id = fields["u"][0] if "u" in fields else None
    if user_id is not None and not is_uuid7(user_id):
        return None
    if not hmac.compare_digest(fields["p"][0].encode(), pairing_id.encode()):
        return None
    try:
        secret = b64u_decode(fields["r"][0], 32)
        root_key = b64u_encode(b64u_decode(fields["k"][0], 32))
    except (CryptoError, ValueError):
        return None
    return Handover(secret, root_key, user_id)


def default_browser(platform: str = sys.platform) -> str:
    return "open" if platform == "darwin" else "xdg-open"


def open_browser(environ: Mapping[str, str], url: str, fallback: str = OPEN_YOURSELF) -> None:
    """Start `AGENT_PLATFORM_BROWSER` (else the system's opener) with the URL as its only argument."""
    program = environ.get("AGENT_PLATFORM_BROWSER", "") or default_browser()
    try:
        subprocess.Popen(
            [program, url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        print(fallback, file=sys.stderr)


def hub_config(origin: str) -> tuple[dict[str, str], object]:
    """The hub's response key `{id, public_key}` and the platform root key of `GET /v1/config` (as given)."""
    config = anon_request(origin, "GET", "/v1/config")
    hub_key = config.get("hub_key")
    try:
        if not isinstance(hub_key, dict):
            raise CryptoError("header_invalid")
        b64u_decode(hub_key.get("public_key"), 32)
        pinned = {"id": str(hub_key.get("id")), "public_key": str(hub_key["public_key"])}
    except CryptoError:
        raise PlatformError("hub_refused", reason="response_invalid") from None
    return pinned, config.get("platform_root_key")


def guard_existing(home: Home, replace: bool, reason: str | None) -> str | None:
    """Before a new pairing (module docstring): `already_paired` (with the agent ID when the state names one) while this
    computer holds a pairing - a `state.json`, also a damaged one - unless `--replace` comes with a `--reason` (one
    line, 1-`REASON_MAX` characters; anything else, also either option alone, is `invalid_argument` `replace_reason`).
    An unsound `replacements.jsonl` is `state_damaged` here, before anything reaches the hub (`Home.check_journal`).
    Returns the reason to log."""
    if replace != (reason is not None) or (reason is not None and not valid_reason(reason)):
        raise PlatformError("invalid_argument", reason="replace_reason")
    home.check_journal()
    try:
        state = home.load()
    except PlatformError as error:
        if error.code == "not_paired":
            return reason
        state = {}
    if not replace:
        agent = state.get("agent_id")
        raise PlatformError("already_paired", **({"agent_id": agent} if isinstance(agent, str) else {}))
    return reason


def replace_options(sub: Any) -> None:
    """`--replace --reason` of `pair`, `register` and `recover` (`guard_existing`, ADR-082 section 9.14)."""
    sub.add_argument("--replace", action="store_true", help="replace the pairing this computer holds (needs --reason)")
    sub.add_argument("--reason", help="why the pairing of this computer is replaced (one line, up to 200 characters)")


def valid_reason(text: str) -> bool:
    """A reason of `--replace`: one line of 1-`REASON_MAX` characters without a control character."""
    return 0 < len(text) <= REASON_MAX and all(ord(char) >= 0x20 and char != "\x7f" for char in text)


def with_reason(message: str | None, reason: str | None) -> str | None:
    """The request message the confirming page shows: the reason of a replacement first, then the agent's message."""
    if reason is None:
        return message
    text = f"Replaces the agent paired on this computer: {reason}"
    return text if message is None else f"{text} | {message}"


class _WrongSecret(Exception):
    """The hub refused the claim (`claim_invalid`): a wrong `r`, treated like any bad request."""


class Pairing:
    """One pairing: keys, the hub's pinned key and the claim."""

    def __init__(
        self,
        home: Home,
        hub: str,
        name: str,
        host: str,
        *,
        remote: bool = False,
        message: str | None = None,
        reason: str | None = None,
    ) -> None:
        try:
            self.origin = hub_origin(hub).base_url
        except ValueError:
            raise PlatformError("invalid_argument") from None
        self.reason = reason
        """The reason of `--replace` (`guard_existing`): on the confirming page and in `replacements.jsonl`."""
        self.replacing = home.stored_agent() if reason is not None else None
        """The agent stored here when this pairing started with a reason: the only one it may journal as replaced
        once a `key_revoked` deleted that state before this pairing stored its own (`Home.replace_state`)."""
        try:
            agent_crypto.check_label({"name": name, "host": host})
            if message is not None:
                agent_crypto.check_message(message)
        except CryptoError:
            raise PlatformError("invalid_argument") from None
        own, message = message, with_reason(message, reason)
        if message is not None and message != own:
            try:
                agent_crypto.check_message(message)
            except CryptoError:  # each fits, but the reason in front of the message makes it too long for the request
                raise PlatformError("invalid_argument", reason="replace_reason") from None
        self.home, self.name, self.host, self.remote = home, name, host, remote
        self.message = message
        self.agent: Identity = agent_crypto.new_agent()
        self.pairing_id = uuid7()
        self.nonce = b""
        self.expires_at = ""
        self.result: dict[str, Any] | None = None
        self.failure: PlatformError | None = None
        self.user_pub: dict[str, str] = {}
        """The user's public keys the claim opened (set by a successful claim)."""

    def register(self) -> None:
        self.hub_key, self.config_root = hub_config(self.origin)
        body: dict[str, Any] = {
            "pairing_id": self.pairing_id,
            "pub": {"kem": self.agent.public()["kem"], "sig": self.agent.public()["sig"]},
            "pop": agent_crypto.sign_pop(self.agent, self.pairing_id),
        }
        if self.remote:
            body["remote"] = True
        try:
            answer = anon_request(self.origin, "POST", "/v1/agent-pairings", body)
        except PlatformError as error:
            if self.remote and error.fields.get("hub_error") == "request_invalid":
                raise PlatformError("hub_too_old") from None
            raise
        if answer.get("pairing_id") != self.pairing_id:
            raise PlatformError("hub_refused", reason="response_invalid")
        self.expires_at = str(answer.get("expires_at"))
        if self.remote:
            try:
                if answer.get("remote") is not True:
                    raise CryptoError("header_invalid")
                self.nonce = b64u_decode(answer.get("nonce"), agent_crypto.NONCE_BYTES)
            except CryptoError:
                raise PlatformError("hub_too_old") from None

    @classmethod
    def restore(cls, home: Home, pending: Mapping[str, Any], agent: Identity) -> Pairing:
        """The pending remote pairing of `pending.json` with its private keys (`state_damaged` when unsound)."""
        try:
            label = pending["label"]
            pairing = cls(home, str(pending["hub"]), str(label["name"]), str(label["host"]), remote=True)
            pairing.nonce = b64u_decode(pending["nonce"], agent_crypto.NONCE_BYTES)
            pairing.hub_key = {"id": str(pending["hub_key"]["id"]), "public_key": str(pending["hub_key"]["public_key"])}
            b64u_decode(pairing.hub_key["public_key"], 32)
            if not is_uuid7(pending["pairing_id"]):
                raise CryptoError("header_invalid")
        except (KeyError, TypeError, CryptoError, PlatformError):
            raise PlatformError("state_damaged") from None
        pairing.pairing_id = str(pending["pairing_id"])
        pairing.agent = agent
        reason, replacing = pending.get("reason"), pending.get("replacing")
        pairing.reason = reason if isinstance(reason, str) else None
        pairing.replacing = replacing if isinstance(replacing, str) and pairing.reason is not None else None
        pairing.config_root = pending.get("platform_root_key")
        pairing.expires_at = str(pending.get("expires_at"))
        return pairing

    def fingerprint(self) -> str:
        return agent_crypto.fingerprint(self.agent.kem_public(), self.agent.sig_public())

    def _message_parameter(self) -> str:
        """`&t=<message>`, the agent's personal message to the user (rule E-28), or nothing."""
        return "" if self.message is None else f"&t={quote(self.message, safe='')}"

    def _last_parameters(self) -> str:
        """What ends every pairing link: the agent's message, then `&v=<form>`, the newest certificate form this tool
        reads (ADR-5003), so the page signs the kind of access into the certificate."""
        return f"{self._message_parameter()}&v={agent_crypto.CERT_VERSION_CHAINED}"

    def remote_fragment(self) -> str:
        """`p=<id>&f=<fp>&m=remote&a=<name>&h=<host>[&t=<message>]&v=<form>`: the parameters of a remote pairing
        link."""
        name, host = quote(self.name, safe=""), quote(self.host, safe="")
        return f"p={self.pairing_id}&f={self.fingerprint()}&m=remote&a={name}&h={host}{self._last_parameters()}"

    def agent_code(self) -> str:
        """The agent code the user types on the page, shown as `XXXXX-XXXXX`."""
        code = agent_crypto.agent_code(self.pairing_id, self.fingerprint(), self.nonce, self.origin)
        return agent_crypto.format_code(code)

    def client(self) -> AgentClient:
        return AgentClient(self.origin, self.pairing_id, self.agent, b64u_decode(self.hub_key["public_key"], 32))

    def complete(self, client: AgentClient, handover: Handover) -> dict[str, Any]:
        """Claim with a verified handover of a remote pairing and store the state (`pairing_failed` when the claim is
        refused or the identity does not match)."""
        try:
            user_id, first = self._verified_claim(client, handover)
        except _WrongSecret:
            raise PlatformError("pairing_failed", reason="claim_invalid") from None
        self._store(user_id, first, handover)
        assert self.result is not None
        return self.result

    def complete_session(self, client: AgentClient, handover: Handover, user_pub: Mapping[str, str]) -> dict[str, Any]:
        """Claim with the handover of a session pairing (`agent_platform.session`) and store the state only when the
        user's keys the claim opened are `user_pub`, the keys the runner took from its verified log
        (`pairing_failed` otherwise)."""
        try:
            user_id, first = self._verified_claim(client, handover)
        except _WrongSecret:
            raise PlatformError("pairing_failed", reason="claim_invalid") from None
        if self.user_pub != dict(user_pub):
            raise PlatformError("pairing_failed", reason="identity_mismatch")
        self._store(user_id, first, handover)
        assert self.result is not None
        return self.result

    def fragment(self, port: int) -> str:
        fp = self.fingerprint()
        name, host = quote(self.name, safe=""), quote(self.host, safe="")
        return f"p={self.pairing_id}&f={fp}&c={port}&a={name}&h={host}{self._last_parameters()}"

    def link(self, port: int) -> str:
        return f"{self.origin}/connect#{self.fragment(port)}"

    def claim(self, handover: Handover) -> bool:
        """True when the claim succeeded (state stored or `failure` set); False for a wrong `r`."""
        client = self.client()
        try:
            return self._claim(client, handover)
        finally:
            client.close()

    def _claim(self, client: AgentClient, handover: Handover) -> bool:
        try:
            self._store(*self._verified_claim(client, handover), handover)
        except _WrongSecret:
            return False
        except PlatformError as error:
            self.failure = error
        return True

    def _verified_claim(self, client: AgentClient, handover: Handover) -> tuple[str, dict[str, Any]]:
        """`(user ID, claim answer)` after the identity opened and matched; `PlatformError` otherwise."""
        user_id = handover.user_id
        if user_id is None:
            raise PlatformError("pairing_failed", reason="user_id_missing")
        claim = agent_crypto.claim(handover.secret, self.pairing_id, user_id)
        try:
            first = client.call("POST", "/v1/agent/claim", {"claim": b64u_encode(claim)})
        except PlatformError as error:
            if error.fields.get("hub_error") == "claim_invalid":
                refusals.settled(error)  # not the browser's secret: the wait for the right one goes on
                raise _WrongSecret from None
            raise
        try:
            if first.get("identity") == "own":
                anchor = agent_crypto.open_user(
                    self.agent.kem, handover.secret, self.pairing_id, user_id, str(first.get("user_ct"))
                )
                # any form, also the one that names the kind of access (ADR-4880) and the one another agent of the user
                # signed, with the chain to the user's signature (ADR-5003)
                agent_crypto.chained_access(
                    b64u_decode(anchor["sig"], 32),
                    anchor["cert"],
                    first.get("chain"),
                    agent_id=self.pairing_id,
                    pub=self.agent.public(),
                    user_id=user_id,
                    gen=first.get("gen"),
                )
                user_pub = {"kem": anchor["kem"], "sig": anchor["sig"]}
            else:
                identity = agent_crypto.open_identity(
                    self.agent.kem, handover.secret, self.pairing_id, user_id, str(first.get("bundle_ct"))
                )
                user_pub = identity.public()
            me = client.call("GET", "/v1/me")
            expected = {"kem_pub": user_pub["kem"], "sig_pub": user_pub["sig"]}
            same_user = me.get("user_id") == user_id and first.get("agent_id") == self.pairing_id
            if me.get("identity") != expected or not same_user:
                raise CryptoError("decrypt_failed")
        except CryptoError:
            raise PlatformError("pairing_failed", reason="identity_mismatch") from None
        if isinstance(self.config_root, str) and self.config_root != handover.root_key:
            raise PlatformError("pairing_failed", reason="platform_root_mismatch")
        self.user_pub = {"kem": user_pub["kem"], "sig": user_pub["sig"]}
        return user_id, first

    def _store(self, user_id: str, first: Mapping[str, Any], handover: Handover) -> None:
        # never silent (ADR-082 section 9.14): journaled with the reason (or that one completed meanwhile) first; only
        # the local state goes, the agent itself stays connected until the user revokes it (ADR-432)
        self.home.replace_state(self.pairing_id, self.reason, self.replacing)
        where = self.home.store_keys(self.pairing_id, self.agent)
        self.home.save(
            {
                "hub": self.origin,
                "hub_key": self.hub_key,
                "platform_root_key": handover.root_key,
                "agent_id": self.pairing_id,
                "user_id": user_id,
                "label": {"name": self.name, "host": self.host},
                **(
                    {"user_ct": str(first["user_ct"]), "gen": first["gen"]}
                    if first.get("identity") == "own"
                    else {"bundle_ct": str(first["bundle_ct"])}
                ),
                **({"chain": first["chain"]} if "chain" in first else {}),
                "secret": b64u_encode(handover.secret),
                "key_store": where,
            }
        )
        self.result = {"agent_id": self.pairing_id, "user_id": user_id}


def make_handler(pairing: Pairing, port: int, done: Callable[[], None]) -> type[BaseHTTPRequestHandler]:
    expected_host = f"127.0.0.1:{port}"

    class Handler(BaseHTTPRequestHandler):
        server_version = "agent-platform"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _not_found(self) -> None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            self._not_found()

        do_PUT = do_DELETE = do_OPTIONS = do_HEAD = do_PATCH = do_GET

        def do_POST(self) -> None:
            handover = self._handover()
            if handover is None or not pairing.claim(handover):
                self._not_found()
                return
            outcome = "connected" if pairing.failure is None else "failed"
            self.send_response(303)
            self.send_header("Location", f"{pairing.origin}/settings?{urlencode({'agent': outcome})}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            done()

        def _handover(self) -> Handover | None:
            if self.path != PATH or self.headers.get_all("Host") != [expected_host]:
                return None
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != FORM_TYPE:
                return None
            try:
                length = int(self.headers.get("Content-Length") or "")
            except ValueError:
                return None
            if not 0 < length <= MAX_FORM_BYTES:
                return None
            return parse_form(self.rfile.read(length), pairing.pairing_id)

    return Handler


HandlerFor = Callable[[int, Callable[[], None]], type[BaseHTTPRequestHandler]]
"""`handler_for(port, done)`: the request handler of a loopback listener; it calls `done()` when the wait is over."""


class _Loopback6(HTTPServer):
    address_family = socket.AF_INET6


def _ipv6_twin(port: int) -> HTTPServer | None:
    """A listener on `::1` with the same port, None where the computer has no IPv6 loopback or the port is taken."""
    try:
        return _Loopback6(("::1", port), BaseHTTPRequestHandler)
    except OSError:
        return None


def serve_loopback(
    handler_for: HandlerFor,
    on_ready: Callable[[int], None],
    timeout: float,
    expired: PlatformError,
    *,
    ipv6: bool = False,
) -> None:
    """Serve a listener on `127.0.0.1` (a free port) - with `ipv6` also on `::1` with the same port, for a redirect to
    `localhost`, which a browser may resolve to either - until the handler calls `done` or `timeout` seconds passed
    (`expired` is raised). Only loopback addresses are bound. Every accepted connection gets at most the time that is
    left (the handler's socket timeout, `StreamRequestHandler.timeout`), so a connection that sends nothing never holds
    the loop past the deadline, and every listener waits for a connection at most `POLL_S` (`server.timeout`), also
    when `select` reported one that is gone before it is accepted. Used by the pairing (`listen`) and the mailbox
    sign-in (`mailsignin`)."""
    finished: list[bool] = []
    servers = [HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)]
    port = servers[0].server_address[1]
    twin = _ipv6_twin(port) if ipv6 else None
    servers += [twin] if twin is not None else []
    handler = handler_for(port, lambda: finished.append(True))
    for server in servers:
        server.RequestHandlerClass = handler
    deadline = time.monotonic() + timeout
    try:
        on_ready(port)
        while not finished:
            left = deadline - time.monotonic()
            if left <= 0:
                raise expired
            handler.timeout = left
            ready, _, _ = select.select(servers, [], [], min(POLL_S, left))
            for server in ready:
                # bounded as well: a connection `select` reported may be gone before `accept` (BSD and macOS
                # drop an aborted connection from the accept queue); `handle_request` would wait for the next
                server.timeout = min(POLL_S, left)
                server.handle_request()
    finally:
        for server in servers:
            server.server_close()


def listen(pairing: Pairing, on_ready: Callable[[int], None], timeout: float | None = None) -> None:
    """Serve the loopback listener until one claim ends the pairing or the timeout passes (`pairing_timeout`)."""
    wait = PAIRING_TIMEOUT_S if timeout is None else timeout
    serve_loopback(functools.partial(make_handler, pairing), on_ready, wait, PlatformError("pairing_timeout"))


def pair(
    home: Home,
    environ: Mapping[str, str],
    *,
    hub: str,
    name: str,
    host: str,
    browser: bool,
    message: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    pairing = Pairing(home, hub, name, host, message=message, reason=reason)
    pairing.register()
    opened: list[str] = []

    redirect = redirect_path(home, "pair")

    def ready(port: int) -> None:
        url = pairing.link(port)
        opened.append(url)
        print("agent-platform: waiting for the confirmation in the browser (10 minutes)", file=sys.stderr)
        if browser:
            write_redirect(home, redirect, url)
            open_browser(environ, redirect.as_uri())
            print(
                "agent-platform: if the browser shows an error page or no page, run pair --no-browser"
                f" (a sandboxed browser cannot read {redirect})",
                file=sys.stderr,
            )
        else:
            print(f"agent-platform: open {url}", file=sys.stderr)

    try:
        listen(pairing, ready)
    finally:
        redirect.unlink(missing_ok=True)
    if pairing.failure is not None:
        raise pairing.failure
    assert pairing.result is not None
    return {**pairing.result, "hub": pairing.origin, "link": opened[0]}


def parse_invite(text: str) -> tuple[str, bytes]:
    """The hub origin and the code of an invitation link `<origin>/invite#<code>` (`invalid_argument` otherwise)."""
    parts = urlsplit(text.strip())
    if parts.path != "/invite" or parts.query or not parts.fragment:
        raise PlatformError("invalid_argument")
    if parts.scheme != "https" and (parts.scheme != "http" or parts.netloc.rsplit(":", 1)[0] not in LOOPBACK_HOSTS):
        raise PlatformError("invalid_argument")
    try:
        origin = hub_origin(f"{parts.scheme}://{parts.netloc}").base_url
        code = invite_format.parse_code(parts.fragment.split("&", 1)[0])
    except (ValueError, CryptoError):
        raise PlatformError("invalid_argument") from None
    return origin, code


def register(
    home: Home,
    environ: Mapping[str, str],
    *,
    invite: str,
    display_name: str,
    name: str,
    host: str,
    message: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """A new account through an invitation, with this agent paired (module comment, 11-agent-access.md section 5.2)."""
    origin, code = parse_invite(invite)
    member = display_name.strip(JS_TRIM)
    if not 1 <= len(member) <= DISPLAY_NAME_MAX:
        raise PlatformError("invalid_argument")
    lookup = anon_request(origin, "POST", "/v1/invites/lookup", lookup_body(invite_format.invite_secrets(code)))
    if lookup.get("registered") is True:
        raise refused("invite_registered", 409)
    pairing = Pairing(home, origin, name, host, message=message, reason=reason)
    pairing.register()
    code_text = invite_format.format_code(code)

    redirect = redirect_path(home, "invite")

    def ready(port: int) -> None:
        url = f"{origin}/invite#{code_text}&{pairing.fragment(port)}&u={quote(member, safe='')}"
        write_redirect(home, redirect, url)
        print("agent-platform: waiting for the user to create a passkey in the browser (10 minutes)", file=sys.stderr)
        open_browser(
            environ,
            redirect.as_uri(),
            "agent-platform: the browser could not be started; run the command where the user's browser runs",
        )
        print(f"agent-platform: if the browser shows no page, open {redirect}", file=sys.stderr)

    try:
        listen(pairing, ready)
    finally:
        redirect.unlink(missing_ok=True)
    if pairing.failure is not None:
        raise pairing.failure
    assert pairing.result is not None
    return {**pairing.result, "hub": origin, "scope": lookup.get("scope")}


def redirect_path(home: Home, kind: str) -> Path:
    """Where `write_redirect` puts the page of one wait: a random name, so the browser's argument names nothing of the
    link (neither the pairing nor the invitation); absolute, so it has a `file://` URI also for a relative
    `AGENT_PLATFORM_HOME`."""
    return (home.path / f"{kind}-{secrets.token_hex(16)}.html").absolute()


def write_redirect(home: Home, path: Path, url: str) -> None:
    """A page that only forwards to `url`, readable by the user alone (module comment)."""
    home.ensure_dir()
    target = html.escape(url, quote=True)
    page = '<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
    page += f'<meta http-equiv="refresh" content="0;url={target}"><title>agent.dfx.swiss</title>'
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(page)
