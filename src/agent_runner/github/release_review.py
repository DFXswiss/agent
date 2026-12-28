"""Device request `github.release_review` (ADR-1821 section 7, as amended on 2026-12-28): the GitHub approval of a
release of DFXswiss/agent, written by the platform's GitHub App (`APP_SLUG`) in the name of the person who just approved
the release with a passkey they sign in with or a dedicated approval passkey. The person needs no GitHub account, and
whether they connected one plays no part.

Only the central executor carries it out (rule E-62): a device no valid central certificate names - every runner device,
of the platform or of an organization - answers `failed` `forbidden` before it reads anything (`central.role.current`,
as the handlers of `central_models` do). The hub offers and stores the request for a central executor only; this
is the executor's own check. Such an answer carries no outcome: an approval by hand at GitHub still counts.

The body (`contracts/requests/github.release_review.request.json`) is `{text, signature, key}`: the release text, the
armored WebAuthn SSHSIG of the approval and the approval key's P-256 point. The executor trusts neither the hub nor the
body alone and writes only when every check holds, in this order:

1. the request was signed by the person's own identity, never by an agent or a session (`Flow.person`);
2. the text parses strictly (`release_text`), the signature verifies over exactly this text with that key, for the
   RP ID and the origin of the hub this executor is enrolled at (`relying`, never a value of the request), with user
   presence and user verification (`crypto.deploysig.sshsig.verify_webauthn`), and the text has not expired;
3. the App's record belongs to an organization the person is an active member of, by the verified log, and opens on
   this device (`credentials.acting.opened_for_release`); no personal record and no other App is ever used;
4. the hub lets it write (`POST /v1/device/requests/{id}/release-review`, `agent_hub.release.review.ask`): from its
   own database it judges that the pull request is open from `staging` into `main` at exactly the text's head and that
   `main` is still at the text's base, and names the accounts whose approval of that head it keeps;
5. **the hub names exactly this text**: `release` of that answer is the ID of the release request whose passkey
   approval the hub verified, the SHA-256 of its text, and equals the one of the text in the body
   (`Release.request_id`). The body is sealed, so the hub never saw it; without this check a body with a signed text
   of another pull request or commit would be written under the hub's answer for the approved one. It is compared
   on every answer before a write, before anything else of the answer is used; another value, a missing or a
   malformed one ends `review_invalid`.

Then it submits one review `APPROVE` with `commit_id` the text's head, no text. It changes no other review. The hub's
word only holds a write back or lets it happen: what is written, for which commit and in whose name follows from
checks 1 to 3, all from the one text that check 5 ties to the approval. So the App never approves by itself: without a
person's passkey over exactly this release there is no review.

**That write is the only request about the pull request** (rule E-93, points 3 and 8): no read before it, none after it
and none between two tries; beside it GitHub is only told to make the App's token for this write, for the installation
the App's record names (`ops.write_client`): nothing is read there.
Whether the review stands is confirmed by the hub's database, which its background read of the pull
request fills: the executor asks the hub every `PAUSE_S` seconds until the App's bot account is among the approvals, at
most `LIMIT_S`.

**Never a blind second review.** After every write, also one whose answer was lost (a lost connection, `5xx`, a rate
limit), the hub answers `wait` until facts read after the write show what came of it, and lets the executor write
again only when they show no approval; the hub also bounds the writes of a request (`exhausted`). A permission older
than `GRANT_S` is not used, and a write ends after `WRITE_S`, the opening of the App's record and its tokens included,
so both lie within the hub's `SETTLE`.

**Made is given.** After an answer of GitHub that names the review as made it never writes again and only waits for
the hub to keep it (`_confirmed`): a release that ends meanwhile, an expired text or a refusal of the hub takes
nothing back, so the outcome is `given`. Only an account the hub names as one whose review GitHub does not count is
still `review_no_access`.

The answer is `{step: "done", outcome}`; the outcome also goes to the hub as a plain code beside the sealed answer
(`Flow.respond`), since the merge waits for it: `given`; `review_not_connected` (this device cannot open the App's
record, or the App is not installed on the repository, or its record names no installation there); `review_no_access`
(GitHub refuses the App the write); `review_refused` (GitHub refused the review, for example for a pull request of the
App itself); `review_stale`; `review_invalid`; `review_unreachable` (nobody confirmed the review);
`review_facts_missing` (the hub had no fresh facts, and nothing was written). The executor cannot tell whether the
target allowlists the key: the hub checked that before it released the request, and the merge and the target check it
again.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from agent_runner.central import role
from agent_runner.credentials import acting
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import app, ops, release_text
from agent_runner.github.client import GitHubError
from agent_runner.github.release_text import Release
from agent_runner.requests.service import Flow
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "github.release_review"
APP_SLUG = "dfx-agent"
"""The platform's GitHub App, which writes the review; the hub counts its approval of a release under the same name
(`agent_hub.automerge.rules.visual_copy.APP_LOGINS`)."""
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
DEFAULT_PORTS = {"http": 80, "https": 443}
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
    """`(RP ID, origin)` of the hub this executor is enrolled at, from its own configuration; the origin as browsers
    and the hub write it (`agent_hub.config`), without the default port of its scheme."""
    parts = urlsplit(hub_url)
    name = str(parts.hostname)
    host = name if parts.port in (None, DEFAULT_PORTS.get(parts.scheme)) else f"{name}:{parts.port}"
    return name, f"{parts.scheme}://{host}"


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
    release: object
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
    named = (str(answer.get("state")), answer.get("reason"), answer.get("release"))
    return Verdict(*named, *(frozenset(found) for found in lists))


async def _account(flow: Flow) -> int:
    """The ID of the App's bot account, from the App's record alone (check 3)."""
    async with acting.opened_for_release(flow.context, flow.user, APP_SLUG) as found:
        return found.user_id


async def _write(flow: Flow, release: Release, account: int) -> bool:
    """The review; True when GitHub's answer names it as made, False for an answer that does not tell (`UNCLEAR`)."""
    try:
        async with (
            asyncio.timeout(WRITE_S),
            acting.opened_for_release(flow.context, flow.user, APP_SLUG) as found,
            ops.write_client(flow.context, found, KIND, release_text.REPO) as github,
        ):
            if found.user_id != account:
                raise Ended(NOT_CONNECTED)  # another App since the request began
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
        if app.refusal(error) == app.REFUSED_PERMISSIONS:
            raise Ended(NO_ACCESS) from None  # the installation grants less than the write asks for
        if error.kind not in UNCLEAR:
            raise Ended(KINDS.get(error.kind, REFUSED)) from None
        return False
    made = answer.data if isinstance(answer.data, dict) else {}
    by = made.get("user")
    if isinstance(by, dict) and by.get("id") != account:
        raise Ended(NOT_CONNECTED)  # the token is another account's than the App's record says
    return (made.get("state"), made.get("commit_id")) == ("APPROVED", release.head)


def _settled(found: Verdict, release: Release, account: int, *, wrote: bool) -> bool:
    """Whether the hub keeps the approval of `account` already; `Ended` when its answer lets no review happen any more.
    A write, a wait and an approval count only for the release of the body (check 5 of the module docstring).
    After a write (`wrote`) whose answer was lost, a kept approval counts also when the release ended meanwhile: the
    review was made. Without a write an ended release gets none."""
    if wrote and found.release == release.request_id and account in found.approved:
        return True
    if found.state == "ended" and found.reason != "exhausted":
        raise Ended(INVALID if found.reason == "expired" else STALE)
    if found.release != release.request_id:
        raise Ended(INVALID)
    if account in found.approved:
        return True
    if account in found.no_access:
        raise Ended(NO_ACCESS)
    if found.state == "ended":
        raise Ended(UNREACHABLE)
    return False


async def _give(flow: Flow, release: Release, account: int) -> None:
    """Asks the hub until the review of `account` is confirmed, and writes when the hub lets it (module docstring)."""
    clock = flow.service.clock
    end = clock() + min(LIMIT_S, flow.remaining() - PAUSE_S)
    wrote, reason = False, None
    while True:
        if flow.service.sync.wall() >= release.not_after.timestamp():
            raise Ended(INVALID)
        asked = clock()
        found = await _ask(flow)
        reason = None if found is None else found.reason
        if found is not None and _settled(found, release, account, wrote=wrote):
            return
        if found is not None and found.state == "write" and clock() - asked <= GRANT_S:
            wrote = True
            if await _write(flow, release, account):
                await _confirmed(flow, account, end)
                return
        if clock() + PAUSE_S > end:
            raise Ended(FACTS_MISSING if reason == "facts_missing" and not wrote else UNREACHABLE)
        await flow.sleep(PAUSE_S)


async def _confirmed(flow: Flow, account: int, end: float) -> None:
    """GitHub named the review as made: waits until the hub keeps it, so an account that may not push is told
    (`review_no_access`). Whatever else the hub answers, or no answer, is no failure of the review: the merge waits for
    the facts that count it."""
    while flow.service.clock() + PAUSE_S <= end:
        await flow.sleep(PAUSE_S)
        try:
            found = await _ask(flow)
        except HubRefusal:
            return
        if found is None:
            continue
        if account in found.no_access:
            raise Ended(NO_ACCESS)
        if account in found.approved or found.state != "wait":
            return


async def _reviewed(flow: Flow) -> None:
    """Every check and the review; `Ended` when none was given."""
    if not flow.person:
        raise Ended(INVALID)
    now = datetime.fromtimestamp(flow.service.sync.wall(), UTC)
    release = approved(flow.body, str(flow.context.config.hub_url), now)
    try:
        # the record is closed while the hub is asked, and opened for each write
        await _give(flow, release, await _account(flow))
    except (CredentialUnavailable, ops.NotConnected, app.NotInstalled) as error:
        reason = error.reason if isinstance(error, CredentialUnavailable) else type(error).__name__
        flow.service.line(f"release_review request_id={flow.id} app={reason}")
        raise Ended(NOT_CONNECTED) from None
    except (HubRefusal, HubTransportError):
        raise Ended(UNREACHABLE) from None


async def give(flow: Flow) -> None:
    """The handler of `github.release_review` (module docstring)."""
    if not role.current(flow.context):
        flow.service.line(f"release_review request_id={flow.id} refused=not_central")
        await flow.respond({"step": "failed", "code": "forbidden"}, final=True)
        return
    try:
        await _reviewed(flow)
    except Ended as ended:
        flow.service.line(f"release_review request_id={flow.id} outcome={ended.outcome}")
        await flow.respond({"step": "done", "outcome": ended.outcome}, final=True, outcome=ended.outcome)
        return
    flow.service.line(f"release_review request_id={flow.id} outcome={GIVEN}")
    await flow.respond({"step": "done", "outcome": GIVEN}, final=True, outcome=GIVEN)
