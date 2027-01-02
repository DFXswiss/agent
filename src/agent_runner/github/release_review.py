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

1. the request was signed by the person's own identity (`Flow.person`), or by the person's agent with full access
   (**An agent with full access**), never by a session or an agent paired to one;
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

**An agent with full access** (ADR-5312 section 9, ADR-4880 section 7). The person's agent with full access approves a
release with its own key and orders the review with the same act. Its body is `{text, signature, key, agent_proof}`:
the Ed25519 SSHSIG of its own key over the text in `dfx-deploy-prd`, that key, and the statement it signed for the act
`release_approve` on this release in its organization (`{challenge, expires, signature}`). The executor takes it only
when all of this holds, and asks for nothing of the person:

- the executor names the organization itself, never the request or the hub: the one whose App record it writes with
  (`credentials.acting.org_for_release`). Only the verified log of that organization proves the agent: an active agent
  of this active person with the access `full`, revoked in no verified log of the person
  (`crypto.log.wraps.require_full_agent`);
- the statement verifies with the agent's key of that log over what the executor builds itself: its organization, the
  act, the request ID and the SHA-256 of the text of the body, on the executor's own clock and once
  (`require_full_act`);
- `key` is the agent's key of the log, and the SSHSIG verifies with it over exactly the text;
- **the hub is asked before every write** (check 4): it serves the request of a revoked agent no more, so its answer
  is a refusal, which ends the request, and nothing is written; without an answer nothing is written either, and the
  executor asks again (**A refusal and no answer are two reasons**). Its answer names in `agent` the
  agent and the generation the approval is stored with, and the executor writes only when both are those of the agent
  its log proves (`_stands`). When the approval counts no longer the hub answers `ended` `unapproved`.

An agent whose log proves no kind of access, a session's agent and a body of the person's form from an agent end
`review_invalid`.

**A refusal and no answer are two reasons** (ADR-5312 section 9). In both nothing is written.

- The hub refuses the question before the write: it says that it serves the request no more (`403`, `404`, also for
  the request of a revoked agent, and `key_revoked`; `requests.service.serves_no_more`, the rule of `Flow.confirm`).
  The request ends at once with the hub's own code (`RequestClosed`; the log line `closed … code=<code>`) and without
  an outcome: the hub ended the request itself and takes no answer to it, so there is nothing to report and nothing
  to ask again.
- The hub gives no answer that says anything about the request: no answer at all, one that does not verify, `429`,
  every `5xx` and every other refusal. Nobody refused, so the executor asks again every `PAUSE_S` seconds like after
  a `wait`, and only when its time is over the outcome is `review_unreachable`. That outcome is one after which the
  same release text is approved again (`agent_hub.release.review.RENEWABLE`).

**No answer is never a refusal of the agent.** `review_unreachable` names what could not be reached - the hub, or the
verified log of the executor's organization, which the device does not hold - and never `review_invalid` or a lack of
rights, because what could not be read proves nothing against anybody.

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
App itself); `review_stale`; `review_invalid`; `review_unreachable` (nobody confirmed the review, or the hub gave no
answer until the time was over);
`review_facts_missing` (the hub had no fresh facts, and nothing was written). The executor cannot tell whether the
target allowlists the key: the hub checked that before it released the request, and the merge and the target check it
again.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Iterable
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
from agent_runner.crypto.log import wraps
from agent_runner.crypto.log.state import OrgState
from agent_runner.github import app, ops, release_text
from agent_runner.github.client import GitHubError
from agent_runner.github.release_text import Release
from agent_runner.orgs.book import book_for
from agent_runner.requests.service import Flow, RequestClosed, serves_no_more
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "github.release_review"
ACT = "release_approve"
"""The act an agent proves when it approves a release (`agent_hub.agents.production.APPROVE`)."""
AGENT_BODY = frozenset({"text", "signature", "key", "agent_proof"})
AGENT_PROOF = frozenset({"challenge", "expires", "signature"})
UNAPPROVED = "unapproved"
"""The hub's reason for a request of an agent whose own approval of the release does not count."""
USED = "release_review_used"
"""The attribute of the request service that keeps the challenges this executor took (`_used`)."""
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
class Proven:
    """The agent a request stands for, as the verified log of the executor's organization proves it: its ID and the
    generation of its certificate."""

    id: str
    gen: int | None


def approved_by_agent(
    body: dict[str, Any],
    state: OrgState,
    org: str,
    *,
    person: str,
    agent: str,
    now: datetime,
    first_use: Callable[[bytes, datetime], bool],
    others: Iterable[OrgState] = (),
) -> tuple[Release, Proven]:
    """Check 2 of the module docstring for a request the person's agent signed (**An agent with full access**): the
    release its own approval signs and the agent the log proves; `review_invalid` for anything else. `state` is the
    verified log of `org`, the organization of the App's record this executor writes with; `others` the other verified
    logs of the person, which only ever take the agent away."""
    text, signature, key, proof = (body.get(name) for name in ("text", "signature", "key", "agent_proof"))
    if set(body) != AGENT_BODY or not all(isinstance(v, str) for v in (text, signature, key)):
        raise Ended(INVALID)
    if not isinstance(proof, dict) or set(proof) != AGENT_PROOF or not all(isinstance(v, str) for v in proof.values()):
        raise Ended(INVALID)
    release = release_text.parse(str(text))
    if release is None or now >= release.not_after:
        raise Ended(INVALID)
    message = str(text).encode("ascii")
    try:
        signed = wraps.SignedAct(
            act=ACT,
            name=release.request_id,
            content=hashlib.sha256(message).digest(),
            person=person,
            agent_id=agent,
            challenge=b64u_decode(proof["challenge"]),
            expires=proof["expires"],
            signature=proof["signature"],
        )
        found = wraps.require_full_act(state, org, signed, now=now, first_use=first_use, others=others)
        raw = b64u_decode(str(key))
        if raw != b64u_decode(found.sig):
            raise Ended(INVALID)  # the approval key of an agent is its own key, the one its certificate names
        sshsig.verify_ed25519(sshsig.blob_of_armored(str(signature)), message, raw, sshsig.NS_PRD)
    except CryptoError:
        raise Ended(INVALID) from None
    return release, Proven(found.id, found.gen)


async def _agent_approved(flow: Flow, now: datetime) -> tuple[Release, Proven]:
    """`approved_by_agent` with what this executor holds itself: the organization of the App's record, its verified
    log and the other verified logs of the person."""
    if set(flow.body) != AGENT_BODY:
        raise Ended(INVALID)  # before a record is opened: the form of a person's request proves nothing for an agent
    org = await acting.org_for_release(flow.context, flow.user, APP_SLUG)
    book = book_for(flow.context)
    log = book.log(org)
    if log is None:
        # the device holds no verified log of the organization: nothing is written, and the reason is the missing
        # log, never a fault of the request or of the agent (what could not be read proves nothing against anybody)
        flow.service.line(f"release_review request_id={flow.id} log=missing")
        raise Ended(UNREACHABLE)
    others = [found.state for name in book.acting_orgs() if name != org and (found := book.log(name)) is not None]
    return approved_by_agent(
        flow.body,
        log.state,
        org,
        person=flow.user,
        agent=flow.requester,
        now=now,
        first_use=_used(flow.service).first_use,
        others=others,
    )


def _used(service: Any) -> wraps.UsedChallenges:
    """The challenges this executor took since it started, kept with its request service. The hub drew each of them
    and took it once for the approval itself; a second request with the same statement is refused here."""
    found = getattr(service, USED, None)
    if not isinstance(found, wraps.UsedChallenges):
        found = wraps.UsedChallenges()
        setattr(service, USED, found)
    return found


@dataclass(frozen=True)
class Verdict:
    """The hub's answer (`device-request-release-review.response.json`)."""

    state: str
    reason: object
    release: object
    approved: frozenset[object]
    no_access: frozenset[object]
    agent: object = None


async def _ask(flow: Flow) -> Verdict | None:
    """Whether the hub lets the executor write now (check 4 of the module docstring). None when it gave no answer that
    says anything about the request, so the question is asked again; `RequestClosed` with the hub's own code when it
    refuses the question, because it serves the request no more (**A refusal and no answer are two reasons**)."""
    path = f"/v1/device/requests/{flow.id}/release-review"
    try:
        answer = await flow.service.sync.client.request("POST", path, {})
    except HubRefusal as refusal:
        flow.service.line(f"release_review request_id={flow.id} hub={refusal.code} status={refusal.status}")
        if serves_no_more(refusal):
            raise RequestClosed(refusal.code) from None
        return None
    except HubTransportError as error:
        flow.service.line(f"release_review request_id={flow.id} hub={error.reason}")
        return None
    approved, no_access = (
        frozenset(found if isinstance(found := answer.get(name), list) else []) for name in ("approved", "no_access")
    )
    return Verdict(
        state=str(answer.get("state")),
        reason=answer.get("reason"),
        release=answer.get("release"),
        approved=approved,
        no_access=no_access,
        agent=answer.get("agent"),
    )


def _stands(found: Verdict, proven: Proven | None) -> bool:
    """Whether the hub's answer names the approval of exactly the one who signed the request (**An agent with full
    access**): no agent for a request of the person, else the agent the log proves with the generation the hub stored
    its approval with."""
    if proven is None:
        return found.agent is None
    return found.agent == {"id": proven.id, "gen": proven.gen}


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


def _settled(found: Verdict, release: Release, account: int, proven: Proven | None = None, *, wrote: bool) -> bool:
    """Whether the hub keeps the approval of `account` already; `Ended` when its answer lets no review happen any more.
    A write, a wait and an approval count only for the release of the body (check 5 of the module docstring) and for
    the approval of the one who signed the request (`_stands`).
    After a write (`wrote`) whose answer was lost, a kept approval counts also when the release ended meanwhile: the
    review was made. Without a write an ended release gets none."""
    if wrote and found.release == release.request_id and account in found.approved:
        return True
    if found.state == "ended" and found.reason != "exhausted":
        raise Ended(INVALID if found.reason in ("expired", UNAPPROVED) else STALE)
    if found.release != release.request_id or not _stands(found, proven):
        raise Ended(INVALID)
    if account in found.approved:
        return True
    if account in found.no_access:
        raise Ended(NO_ACCESS)
    if found.state == "ended":
        raise Ended(UNREACHABLE)
    return False


async def _give(flow: Flow, release: Release, account: int, proven: Proven | None = None) -> None:
    """Asks the hub until the review of `account` is confirmed, and writes when the hub lets it (module docstring).
    `proven`: the agent whose approval the request stands for, None for the person's own."""
    clock = flow.service.clock
    end = clock() + min(LIMIT_S, flow.remaining() - PAUSE_S)
    wrote, reason = False, None
    while True:
        if flow.service.sync.wall() >= release.not_after.timestamp():
            raise Ended(INVALID)
        asked = clock()
        found = await _ask(flow)
        reason = None if found is None else found.reason
        if found is not None and _settled(found, release, account, proven, wrote=wrote):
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
        except RequestClosed:
            return  # the hub serves the request no more: the review GitHub named as made stays given
        if found is None:
            continue
        if account in found.no_access:
            raise Ended(NO_ACCESS)
        if account in found.approved or found.state != "wait":
            return


async def _reviewed(flow: Flow) -> None:
    """Every check and the review; `Ended` when none was given."""
    now = datetime.fromtimestamp(flow.service.sync.wall(), UTC)
    try:
        if flow.person:
            release, proven = approved(flow.body, str(flow.context.config.hub_url), now), None
        else:
            release, proven = await _agent_approved(flow, now)
        # the record is closed while the hub is asked, and opened for each write
        await _give(flow, release, await _account(flow), proven)
    except (CredentialUnavailable, ops.NotConnected, app.NotInstalled) as error:
        reason = error.reason if isinstance(error, CredentialUnavailable) else type(error).__name__
        flow.service.line(f"release_review request_id={flow.id} app={reason}")
        raise Ended(NOT_CONNECTED) from None
    except (HubRefusal, HubTransportError):
        # the hub did not hand out the App's record or its organization: not the question before the write (`_ask`)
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
