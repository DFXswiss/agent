"""Device request `github.release_review` (ADR-1821 section 7): the GitHub approval of a release of DFXswiss/agent by
the person who just approved it with their approval passkey, through that person's own connected account.

Only the central executor carries it out (rule E-62): a device no valid central certificate names - every runner device,
of the platform or of an organization - answers `failed` `forbidden` before it reads anything (`central.role.current`,
as the handlers of `central_models` do). The hub offers and stores the request for a central executor only; this
is the executor's own check. Such an answer carries no outcome: an approval by hand at GitHub still counts.

The body (`contracts/requests/github.release_review.request.json`) is `{text, signature, key}`: the release text, the
armored WebAuthn SSHSIG of the approval and the approval key's P-256 point. The executor trusts neither the hub nor the
body and writes only when every check holds, in this order:

1. the request was signed by the person's own identity, never by an agent or a session (`Flow.person`);
2. the text parses strictly (`release_text`), the signature verifies over exactly this text with that key, for the
   RP ID and the origin of the hub this executor is enrolled at (`relying`, never a value of the request), with user
   presence and user verification (`crypto.deploysig.sshsig.verify_webauthn`), and the text has not expired;
3. the person's own GitHub account is connected on their record and named there: a GitHub App's record and the
   operator's account are never used, so no bot and no account of the platform ever approves;
4. the hub lets it write (`POST /v1/device/requests/{id}/release-review`, `agent_hub.release.review.ask`): from its
   own database it judges that the pull request is open from `staging` into `main` at exactly the text's head and that
   `main` is still at the text's base, and names the accounts whose approval of that head it keeps.

Then it submits one review `APPROVE` with `commit_id` the text's head, no text. It changes no other review. The hub's
word only holds a write back or lets it happen: what is written, for which commit and in whose name follows from
checks 1 to 3 alone.

**That write is the only request to GitHub** (rule E-93, points 3 and 8): no read before it, none after it and none
between two tries. Whether the review stands is confirmed by the hub's database, which its background read of the pull
request fills: the executor asks the hub every `PAUSE_S` seconds until the person's account is among the approvals, at
most `LIMIT_S`.

**Never a blind second review.** After every write, also one whose answer was lost (a lost connection, `5xx`, a rate
limit), the hub answers `wait` until facts read after the write show what came of it, and lets the executor write
again only when they show no approval; at most `WRITES` writes. After an answer of GitHub that names the review as
made it never writes again. A permission older than `GRANT_S` is not used, and a write ends after `WRITE_S`, so both
lie within the hub's `SETTLE`.

The answer is `{step: "done", outcome, login?}`; the outcome also goes to the hub as a plain code beside the sealed
answer (`Flow.respond`), since the merge waits for it: `given`; `review_not_connected`; `review_no_access`;
`review_refused` (GitHub refused it, for example for the person's own pull request); `review_stale`; `review_invalid`;
`review_unreachable` (nobody confirmed the review); `review_facts_missing` (the hub had no fresh facts, and nothing was
written). The executor cannot tell whether the target allowlists the key: the hub checked that before it
released the request, and the merge and the target check it again.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from agent_runner.central import role
from agent_runner.credentials.cache import CredentialUnavailable, opened
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import app, ops, release_text
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.release_text import Release
from agent_runner.requests.service import Flow
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "github.release_review"
GIVEN = "given"
NOT_CONNECTED = "review_not_connected"
NO_ACCESS = "review_no_access"
REFUSED = "review_refused"
STALE = "review_stale"
INVALID = "review_invalid"
UNREACHABLE = "review_unreachable"
FACTS_MISSING = "review_facts_missing"
OUTCOMES = frozenset({GIVEN, NOT_CONNECTED, NO_ACCESS, REFUSED, STALE, INVALID, UNREACHABLE, FACTS_MISSING})
KINDS = {"unauthorized": NOT_CONNECTED, "forbidden": NO_ACCESS, "not_found": NO_ACCESS}
"""The outcome of a refusal by its kind (`GitHubError.kind`); every other definite one is `review_refused`."""
UNCLEAR = frozenset({"unreachable", "server_error", "rate_limited", "invalid_response"})
"""Answers that do not tell whether GitHub took the review: the hub's facts tell it (module docstring)."""
WRITES = 3
PAUSE_S = 10.0
LIMIT_S = 600.0
"""How long the executor asks the hub, less than the 15 minutes a device request lives; the hub reads the pull request
every 30 seconds."""
GRANT_S = 10.0
WRITE_S = 30.0
"""Together less than the 60 seconds after which the hub takes a write as finished (`release.review.SETTLE`)."""


class Ended(Exception):
    """The request ends without a review, with this outcome."""

    def __init__(self, outcome: str) -> None:
        super().__init__(outcome)
        self.outcome = outcome


def relying(hub_url: str) -> tuple[str, str]:
    """`(RP ID, origin)` of the hub this executor is enrolled at, from its own configuration."""
    parts = urlsplit(hub_url)
    return str(parts.hostname), f"{parts.scheme}://{parts.netloc}"


def approved(body: dict[str, Any], hub_url: str, now: datetime) -> Release:
    """Checks 2 of the module docstring: the release the approval signs; `review_invalid` for anything else."""
    text, signature, key = body.get("text"), body.get("signature"), body.get("key")
    if set(body) != {"text", "signature", "key"} or not all(isinstance(v, str) for v in (text, signature, key)):
        raise Ended(INVALID)
    release = release_text.parse(str(text))
    if release is None or now >= release.not_after:
        raise Ended(INVALID)
    rp_id, origin = relying(hub_url)
    try:
        sshsig.verify_webauthn(
            sshsig.blob_of_armored(str(signature)),
            str(text).encode("ascii"),
            point=b64u_decode(str(key)),
            application=rp_id,
            origin=origin,
        )
    except CryptoError:
        raise Ended(INVALID) from None
    return release


@dataclass(frozen=True)
class Verdict:
    """The hub's answer (`device-request-release-review.response.json`)."""

    state: str
    reason: object
    approved: frozenset[object]
    no_access: frozenset[object]


async def _ask(flow: Flow) -> Verdict | None:
    """Whether the hub lets the executor write now (check 4 of the module docstring); None when it does not answer."""
    path = f"/v1/device/requests/{flow.id}/release-review"
    try:
        answer = await flow.service.sync.client.request("POST", path, {})
    except HubTransportError as error:
        flow.service.line(f"release_review request_id={flow.id} hub={error.reason}")
        return None
    lists = [found if isinstance(found := answer.get(name), list) else [] for name in ("approved", "no_access")]
    return Verdict(str(answer.get("state")), answer.get("reason"), *(frozenset(found) for found in lists))


@asynccontextmanager
async def _connected(flow: Flow) -> AsyncIterator[tuple[GitHubClient, int]]:
    """A client of the person's own connected account and that account's ID, both of their record (check 3)."""
    async with opened(flow.context, flow.user, "github") as body:
        if app.app_of(body) is not None or body.get("source") == "operator":
            raise Ended(NOT_CONNECTED)
        async with ops.client_of(flow.context, body, flow.user) as github:
            if github.account is None:
                raise Ended(NOT_CONNECTED)
            yield github, github.account


async def _write(flow: Flow, release: Release, account: int) -> bool:
    """The review; True when GitHub's answer names it as made, False for an answer that does not tell (`UNCLEAR`)."""
    try:
        async with _connected(flow) as (github, connected), asyncio.timeout(WRITE_S):
            if connected != account:
                raise Ended(NOT_CONNECTED)  # another account since the request began
            answer = await github.request(
                "POST",
                f"/repos/{release_text.REPO}/pulls/{release.pull}/reviews",
                body={"event": "APPROVE", "commit_id": release.head},
            )
    except TimeoutError:
        flow.service.line(f"release_review request_id={flow.id} error=timeout")
        return False
    except GitHubError as error:
        flow.service.line(f"release_review request_id={flow.id} error={error.kind} status={error.status}")
        if error.kind not in UNCLEAR:
            raise Ended(KINDS.get(error.kind, REFUSED)) from None
        return False
    made = answer.data if isinstance(answer.data, dict) else {}
    by = made.get("user")
    if isinstance(by, dict) and by.get("id") != account:
        raise Ended(NOT_CONNECTED)  # the token is another account's than the record says
    return (made.get("state"), made.get("commit_id")) == ("APPROVED", release.head)


async def _give(flow: Flow, release: Release, account: int) -> None:
    """Asks the hub until the review of `account` is confirmed, and writes when the hub lets it (module docstring)."""
    clock = flow.service.clock
    end = clock() + min(LIMIT_S, flow.remaining() - PAUSE_S)
    clear, unclear, reason = False, 0, None
    while True:
        if flow.service.sync.wall() >= release.not_after.timestamp():
            raise Ended(INVALID)
        asked = clock()
        found = await _ask(flow)
        reason = None if found is None else found.reason
        if found is not None and found.state == "ended":
            raise Ended(INVALID if found.reason == "expired" else STALE)
        if found is not None and account in found.approved:
            return
        if found is not None and account in found.no_access:
            raise Ended(NO_ACCESS)
        if found is not None and found.state == "write":
            if clear or unclear >= WRITES:
                break
            if clock() - asked <= GRANT_S:
                clear = await _write(flow, release, account)
                unclear += not clear
        if clock() + PAUSE_S > end:
            break
        await flow.sleep(PAUSE_S)
    if not clear:  # a review GitHub named as made is no failure: the merge waits for the facts that count it
        raise Ended(FACTS_MISSING if reason == "facts_missing" and not unclear else UNREACHABLE)


async def _reviewed(flow: Flow) -> str | None:
    """Every check and the review; the login that gave it (None when the record names none), `Ended` otherwise."""
    if not flow.person:
        raise Ended(INVALID)
    now = datetime.fromtimestamp(flow.service.sync.wall(), UTC)
    release = approved(flow.body, str(flow.context.config.hub_url), now)
    try:
        async with _connected(flow) as (github, account):
            login = github.login
        await _give(flow, release, account)  # the record is closed while the hub is asked, and opened for each write
    except (CredentialUnavailable, ops.NotConnected):
        raise Ended(NOT_CONNECTED) from None
    except (HubRefusal, HubTransportError):
        raise Ended(UNREACHABLE) from None
    return login


async def give(flow: Flow) -> None:
    """The handler of `github.release_review` (module docstring)."""
    if not role.current(flow.context):
        flow.service.line(f"release_review request_id={flow.id} refused=not_central")
        await flow.respond({"step": "failed", "code": "forbidden"}, final=True)
        return
    try:
        login = await _reviewed(flow)
    except Ended as ended:
        flow.service.line(f"release_review request_id={flow.id} outcome={ended.outcome}")
        await flow.respond({"step": "done", "outcome": ended.outcome}, final=True, outcome=ended.outcome)
        return
    flow.service.line(f"release_review request_id={flow.id} outcome={GIVEN}")
    named = {} if login is None else {"login": login}
    await flow.respond({"step": "done", "outcome": GIVEN, **named}, final=True, outcome=GIVEN)
