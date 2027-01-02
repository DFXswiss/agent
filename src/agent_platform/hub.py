"""Talking to the hub (11-agent-access.md sections 4 and 8.3).

- `anon_request`: the anonymous endpoints (`GET /v1/config`, `POST /v1/agent-pairings`, `POST /v1/invites/lookup`).
  The hub does not sign answers to unsigned requests; what the tool takes from them is checked otherwise (the hub key
  is pinned from `/v1/config` at pairing; the pairing answer must name the pairing; an invitation package is
  authenticated by its code). In session mode (`agent_platform.relay`) there is no anonymous request:
  `not_in_session`. A lookup carries the proof of the code (`lookup_body`).
- `AgentClient`: every other request, signed with `agent-request-v1` under the key ID `agent.<32 hex>` by the
  runner's signed client (`agent_runner.sync.http.HubClient`), whose answers must be signed by the pinned hub key; in
  session mode its transport is the guest's relay (`relay.RelayTransport`), the checks stay the same.

Failures become `PlatformError`s: a connection failure `hub_unreachable`; a request that went out and got no complete
answer in time `hub_timeout` (`no_answer` draws the line); a verified refusal `hub_refused` with the hub's code
(`hub_error`, a code of the closed list `agent_runner.sync.codes`) and the refusal's `detail` kept on the error (not
printed); a `409 peer_outdated` also names the devices that must update first (`devices`, when the hub's
`detail.devices` lists UUIDs, ADR-078 section 3); an answer that does not verify `hub_refused` with `reason` (a closed
code of the signed client).

The limit of the key (`429 rate_limited`, 03-api.md section 1) is waited out: a request the hub refuses for the rate
was not processed (`agent_hub.http.pipeline`), so `AgentClient.call` sends the same body again, signed anew, after the
hub's `Retry-After` (`RATE_FALLBACK_S` without one), as long as the waits of the call stay within `RATE_WAIT_MAX_S`;
then the refusal is the call's failure (with `retry_after`). The same body again is also what makes a write safe whose
first send may have reached the hub with its answer lost (the signed client's one repeat on a reused connection): the
hub answers the repeat of an identical body as a repeat (tasks by `task_id`, device requests by their ID), never with a
second record. A caller that handles the refusal itself (a route's own limit, such as community posts, or a loop that
paces its reads) runs within `Account.rate_refusals`, which turns `AgentClient.wait_rate` off.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from agent_platform import refusals, relay
from agent_platform.errors import PlatformError, unanswered
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.invite import InviteSecrets, sign_lookup
from agent_runner.crypto.keys import Identity
from agent_runner.sync.codes import HUB_ERROR_CODES
from agent_runner.sync.http import LANES, HubClient, HubRefusal, HubTransportError, encode_body

ANON_TIMEOUT_S = 30.0
MAX_ANON_BYTES = 4 * 1024 * 1024
RATE_WAIT_MAX_S = 30.0
"""The waits for the key's limit within one call at most (module docstring): the bucket of an agent refills 10
requests a second (`agent_hub.http.limits`), so a refusal names one second; 30 s outlast a burst of the user's other
commands, and a call still refused after them fails as before."""
RATE_FALLBACK_S = 1.0
"""The wait after a `429 rate_limited` without a usable `Retry-After` (the refill of one request of the bucket)."""
CONFIRMATIONS = "/v1/me/step-confirmations"
CONFIRM_POLL_S = 3.0
"""How often `AgentClient.call` looks whether the person decided a step confirmation it waits for."""
CONFIRM_WAIT_MAX_S = 300.0
"""How long `AgentClient.call` waits for the person's decision at most: the time a confirmation stays open."""
OPEN, CONFIRMED, DECLINED, EXPIRED, USED = "open", "confirmed", "declined", "expired", "used"
UNKNOWN = "unknown"
"""What `AgentClient.confirmation_state` says of a confirmation: the hub's states, and `unknown` for every answer that
names none of them."""
ORCHESTRATION_REASONS = frozenset(
    {"claim_held", "claim_not_held", "led_by_other", "lead_not_held", "lead_name_missing", "no_orchestrator"}
)
"""The hub's refusals among the orchestrators of a user, shown with who holds the claim or the lead and until when, and
of a step that needs the hosted one while there is none (`agent_platform.missionclaim`)."""
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")


def key_id(agent_id: str) -> str:
    """`agent.<32 hex>`: the agent ID without dashes."""
    return "agent." + agent_id.replace("-", "")


def segment(value: str) -> str:
    """One path segment (IDs are UUIDs; anything else is quoted)."""
    return quote(value, safe="")


def refused(
    code: str, status: int, retry_after: int | None = None, detail: dict[str, object] | None = None
) -> PlatformError:
    """A verified refusal; `retry_after` the seconds of the hub's `Retry-After` (a `429 rate_limited`), `detail` the
    refusal's detail (module docstring)."""
    extra: dict[str, object] = {} if retry_after is None else {"retry_after": retry_after}
    found = detail or {}
    devices = found.get("devices")
    if code == "peer_outdated" and isinstance(devices, list) and devices and all(is_uuid7(d) for d in devices):
        extra["devices"] = devices
    if code == "confirmation_required":
        # a step of the person (ADR-1750 gap G1): the person confirms exactly this request, then it is repeated
        extra["reason"] = "confirmation_required"
        ident, expires = found.get("confirmation_id"), found.get("expires_at")
        if isinstance(ident, str) and is_uuid7(ident):
            extra["confirmation_id"] = ident
        if isinstance(expires, str) and TIME.fullmatch(expires):
            extra["expires_at"] = expires
    if code == "forbidden" and found.get("reason") in ("confirmation_declined", "human_only"):
        extra["reason"] = found["reason"]
    if code == "combination_fixed":
        # a pinned task's model of another program: its `next` names the way out, a new task (ADR-1027)
        extra["reason"] = "combination_fixed"
    if code == "conflict" and found.get("reason") in ORCHESTRATION_REASONS:
        extra["reason"] = found["reason"]
        extra.update({name: found[name] for name in ("holder", "until") if name in found})
    error = PlatformError("hub_refused", hub_error=code, status=status, **extra)
    error.detail = dict(found)
    return error


def declined() -> PlatformError:
    """The refusal of a step the person declined, as the hub itself words it."""
    return refused("forbidden", 403, None, {"reason": "confirmation_declined"})


def rate_pause(error: PlatformError) -> float | None:
    """The seconds to wait before the same request again when `error` is the hub's `429 rate_limited` (its
    `retry_after`, else `RATE_FALLBACK_S`); None for every other failure."""
    if error.code != "hub_refused" or error.fields.get("hub_error") != "rate_limited":
        return None
    wait = error.fields.get("retry_after")
    return float(wait) if isinstance(wait, int) else RATE_FALLBACK_S


def no_answer(cause: str | None, sent: bool | None = None) -> PlatformError:
    """The failure of a request without an answer: `cause` is the class of the transport's error (or a cause of the
    signed client, `HubTransportError.cause`), `sent` whether the request began to go out where that is known.

    `hub_timeout` says that the hub was reached and did not answer in time, so it is given only where that is true:
    - `ReadTimeout`: the connection stood, the request was out and the answer, or its rest, did not come;
    - `DeadlineExceeded` (the lane's bound of a whole attempt) once the request began to go out. A transfer that only
      trickles ends this way too; the client cannot tell it from a slow answer.

    Everything else is `hub_unreachable`: no connection (`ConnectError`, `ConnectTimeout`), none free on this computer
    (`PoolTimeout`, `ClientRebuilt`, a deadline before the send), a request that did not go out completely
    (`WriteTimeout`: the connection stalled, the hub had nothing to answer yet) and a connection that broke
    (`ReadError`, `WriteError`, `RemoteProtocolError`), which is no timeout. In session mode the relay reports every
    failure as one of these (`agent_platform.relay`). For a write both codes leave the outcome open
    (`may_have_taken_effect`)."""
    late = cause == "ReadTimeout" or (cause == "DeadlineExceeded" and sent is True)
    return PlatformError("hub_timeout" if late else "hub_unreachable")


def may_have_taken_effect(error: PlatformError) -> bool:
    """Whether a write that failed with `error` may have been carried out all the same: its answer was lost, did not
    come in time or did not verify, or the hub refused a repeat for the rate (the signed client's repeat after a send
    whose answer was lost); any other verified refusal of the hub, a key the hub does not accept, and every failure of
    the tool itself before a send (`invalid_argument` and the other codes) mean the hub did nothing."""
    if unanswered(error):
        return True
    hub_error = error.fields.get("hub_error")
    return error.code == "hub_refused" and (not isinstance(hub_error, str) or hub_error == "rate_limited")


def lookup_body(secrets: InviteSecrets) -> dict[str, str]:
    """The body of `POST /v1/invites/lookup`: the code's `invite_id` and its proof `lookup_sig` (an org invitation is
    answered only with it, 03-api.md section 4.1)."""
    return {"invite_id": secrets.invite_id, "lookup_sig": sign_lookup(secrets)}


def anon_request(origin: str, method: str, path: str, body: object | None = None) -> dict[str, Any]:
    """One anonymous request; the JSON object of a 2xx answer (`not_in_session` in session mode). A write that fails
    goes into the ledger of the running command, as in `AgentClient.call`."""
    if relay.relay_path() is not None:
        raise PlatformError("not_in_session")
    with refusals.recorded(method, path, body):
        return _anon_request(origin, method, path, body)


def _anon_request(origin: str, method: str, path: str, body: object | None) -> dict[str, Any]:
    content = None if body is None else encode_body(body)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    try:
        with httpx.Client(timeout=ANON_TIMEOUT_S, follow_redirects=False, trust_env=False) as client:
            response = client.request(method, origin + path, content=content, headers=headers)
    except httpx.HTTPError as error:
        raise no_answer(type(error).__name__) from None
    try:
        data = json.loads(response.content[:MAX_ANON_BYTES])
    except ValueError:
        data = None
    if response.status_code >= 400:
        code = data.get("error") if isinstance(data, dict) else None
        if isinstance(code, str) and code in HUB_ERROR_CODES:
            raise refused(code, response.status_code)
        raise PlatformError("hub_refused", reason="response_invalid", status=response.status_code)
    if not isinstance(data, dict) or not 200 <= response.status_code < 300:
        raise PlatformError("hub_refused", reason="response_invalid", status=response.status_code)
    return data


class _TimedClient(HubClient):
    """The signed client that calls `start` when a request is signed and built, right before it goes out, also for the
    one repeat on a stale connection. What `start` raises ends the request; a repeat then failed as one whose answer was
    lost, since the first attempt went out."""

    def __init__(self, *, start: Callable[[], None], **named: Any) -> None:
        self._start = start
        self._attempted = False
        super().__init__(**named)

    def _new_client(self, lane: str) -> httpx.AsyncClient:
        client = super()._new_client(lane)
        if lane in LANES:  # not the probe, which is no request of a command
            client.event_hooks = {"request": [self._begin]}
        return client

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        self._attempted = False
        return await super().request(method, target, body)

    async def _begin(self, _request: httpx.Request) -> None:
        try:
            self._start()
        except PlatformError:
            if not self._attempted:
                raise
            raise HubTransportError("hub_unreachable", reused=True, cause="DeadlineExceeded", sent=True) from None
        self._attempted = True


class AgentClient:
    """Signed requests of the agent with verified answers (synchronous facade over the runner's async client)."""

    before_request: Callable[[float], None] | None = None
    """Called before every request with 0, once more when it is signed and about to go out, and before every wait for
    the key's limit with its seconds; what it raises ends the call (`Account.until`)."""

    def __init__(
        self,
        origin: str,
        agent_id: str,
        agent: Identity,
        hub_key: bytes,
        *,
        on_revoked: Callable[[], None] = lambda: None,
    ) -> None:
        self._made = (origin, agent_id, agent, hub_key)
        self._loop = asyncio.new_event_loop()
        self._client = _TimedClient(
            start=self._start,
            hub_url=origin,
            key_id=key_id(agent_id),
            signing_key=agent.sig,
            hub_key=hub_key,
            transport=relay.transport(),
        )
        self.lead: str | None = None
        """The name this session declared among the user's orchestrators (`lead_as`)."""
        self._on_revoked = on_revoked
        self._revoked_lock = threading.Lock()
        """Held around `on_revoked`; shared with every `twin`, so a client and its twins never run it at once."""
        self.wait_rate = True
        """Whether `call` waits out the key's limit (module docstring); `Account.rate_refusals` turns it off."""
        self.wait_confirmation = True
        """Whether `call` waits for the person's decision on a step confirmation; `stepmemory.StepMemory` turns it off
        for a write of the tool's own upkeep."""

    def _start(self) -> None:
        """Ask `before_request` whether a request may still start."""
        if self.before_request is not None:
            self.before_request(0.0)

    def twin(self) -> AgentClient:
        """A client of the same agent with an event loop and connections of its own, for another thread: one client
        runs every request on its one loop (`run_until_complete`), so two threads must never share it - the second
        would fail with `RuntimeError: This event loop is already running` (the laptop bridge's off watch, Review 1 of
        #998 at b02d17f, defect 1). A revoked key runs the same `on_revoked` as this client (the revoked agent's state
        and keys are deleted on this computer, ADR-082 section 9.14, also when only the twin's request learns of it -
        Review 1 pass 2 of #998 at ad2eab0), under the lock this client shares with its twins, so the two never run it
        at once; it deletes only while the revoked agent is still the one stored. The caller closes it."""
        made = AgentClient(*self._made, on_revoked=self._on_revoked)
        made._revoked_lock = self._revoked_lock
        if self.lead is not None:
            made.lead_as(self.lead)
        return made

    def lead_as(self, name: str) -> None:
        """Declare this session's name with every request (`agent_platform.missionclaim.declare`)."""
        self.lead = name
        self._client.unsigned_headers["Agent-Lead"] = name

    def close(self) -> None:
        """Close the client and its event loop (once; a second call does nothing); asynchronous generators still open
        are closed first, so none is left to a task that never runs (`asyncio`'s "Task was destroyed but it is
        pending!" on stderr)."""
        if self._loop.is_closed():
            return
        self._loop.run_until_complete(self._client.aclose())
        self._loop.run_until_complete(self._loop.shutdown_asyncgens())
        self._loop.close()

    def upgrade(self, path: str) -> tuple[str, dict[str, str]]:
        """The WebSocket URL of `path` and the signed headers of its upgrade request (a VNC tunnel, ADR-106);
        `not_in_session` in session mode, whose relay carries no WebSocket."""
        if relay.relay_path() is not None:
            raise PlatformError("not_in_session")
        signed = self._client.signer.sign("GET", path, b"")
        return self._client.origin.ws_base_url + path, dict(signed.headers)

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        """The verified JSON object of a 2xx answer; `PlatformError` otherwise (`key_revoked` runs `on_revoked`). A
        `429 rate_limited` is waited out and the request sent again (module docstring) while `wait_rate` is on.

        A `403 confirmation_required` (a step of the person, ADR-1750 gap G1) names the next step on stderr once - the
        user confirms it in the web client with the passkey - and waits for the person's decision
        (`confirmation_state` every `CONFIRM_POLL_S`, at most `CONFIRM_WAIT_MAX_S`). Only a confirmed step is sent
        again, once and with exactly the same body: the confirmation is bound to that body, so a command that draws a
        new key or code each run (`credentials rotate`) still completes. A decline ends as `confirmation_declined`;
        an expiry, a confirmation used elsewhere, an unknown state and the end of the wait end with the first refusal
        and no second request, which would leave one more confirmation (ADR-5858). While `wait_confirmation` is off,
        for a write of the tool's own upkeep, the refusal is the answer at once (`agent_platform.stepmemory`).

        A write that fails goes into the ledger of the running command, so the command cannot answer success without
        accounting for it (`agent_platform.refusals`)."""
        with refusals.recorded(method, path, body):
            return self._call(method, path, body)

    def _call(self, method: str, path: str, body: object | None) -> dict[str, Any]:
        """`call` without the ledger."""
        try:
            return self._call_rate(method, path, body)
        except PlatformError as error:
            ident = error.fields.get("confirmation_id")
            asked = error.fields.get("reason") == "confirmation_required" and isinstance(ident, str)
            if not asked or not self.wait_confirmation:
                raise
            expires = error.fields.get("expires_at")
            print(
                f"agent-platform: this is a step of the person: ask your user to confirm it in the web client "
                f'(Settings, "Confirmations", with the passkey) before {expires or "it expires"}; '
                "waiting for the decision.",
                file=sys.stderr,
            )
            state = self._await_decision(str(ident), expires)
            if state == DECLINED:
                raise declined() from None
            if state != CONFIRMED:
                raise
        return self._call_rate(method, path, body)

    def _await_decision(self, ident: str, expires_at: object) -> str:
        """The state the confirmation `ident` left `open` for, `OPEN` when the wait ran out. A read without an answer
        decides nothing and is repeated; a refused one is `UNKNOWN`."""
        waited = 0.0
        while waited < CONFIRM_WAIT_MAX_S:
            time.sleep(CONFIRM_POLL_S)
            waited += CONFIRM_POLL_S
            try:
                state = self.confirmation_state(ident, expires_at)
            except PlatformError as error:
                if unanswered(error):
                    continue
                if error.code == "hub_refused":
                    return UNKNOWN
                raise
            if state != OPEN:
                return state
        return OPEN

    def confirmation_state(self, ident: str, expires_at: object) -> str:
        """The state of the step confirmation `ident` at the hub (`GET /v1/me/step-confirmations/{confirmation_id}`).

        A hub from before that read answers it `404 not_found`, as a newer one does for a confirmation it does not
        know. Then the list of the open ones decides: one still listed is `OPEN`; one that left the list before its
        `expires_at` by the local clock counts as `CONFIRMED`, and every other one as `EXPIRED`. That hub does not say
        whether the person confirmed or declined, and it answers the repetition of a declined request with the decline
        without a new confirmation."""
        try:
            found = self._call_rate("GET", f"{CONFIRMATIONS}/{segment(ident)}", None).get("state")
            return str(found) if found in (OPEN, CONFIRMED, DECLINED, EXPIRED, USED) else UNKNOWN
        except PlatformError as error:
            if error.fields.get("hub_error") != "not_found":
                raise
        listed = self._call_rate("GET", CONFIRMATIONS, None).get("confirmations")
        if not isinstance(listed, list):
            return UNKNOWN
        if any(isinstance(item, dict) and item.get("confirmation_id") == ident for item in listed):
            return OPEN
        try:
            in_time = datetime.now(UTC) < parse_time(expires_at)
        except CryptoError:
            return UNKNOWN
        return CONFIRMED if in_time else EXPIRED

    def _call_rate(self, method: str, path: str, body: object | None) -> dict[str, Any]:
        """One call with the key's limit waited out while `wait_rate` is on."""
        waited = 0.0
        while True:
            self._start()
            try:
                return self._request(method, path, body)
            except PlatformError as error:
                pause = rate_pause(error) if self.wait_rate else None
                if pause is None or waited + pause > RATE_WAIT_MAX_S:
                    raise
                if self.before_request is not None:
                    self.before_request(pause)
                time.sleep(pause)
                waited += pause

    def _request(self, method: str, path: str, body: object | None) -> dict[str, Any]:
        """One request (with the signed client's one repeat on a reused connection); its failure as `PlatformError`."""
        try:
            return self._loop.run_until_complete(self._client.request(method, path, body))
        except HubRefusal as refusal:
            if refusal.code == "key_revoked":
                with self._revoked_lock:
                    self._on_revoked()
                raise PlatformError("agent_revoked") from None
            if refusal.code == "key_unknown":
                raise PlatformError("not_paired", hub_error="key_unknown") from None
            raise refused(refusal.code, refusal.status, refusal.retry_after, refusal.detail) from None
        except HubTransportError as error:
            if error.reason == "hub_unreachable":
                raise no_answer(error.cause, error.sent) from None
            raise PlatformError("hub_refused", reason=error.reason) from None
