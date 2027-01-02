"""Device request `github.request` (ADR-5867): one request to GitHub's REST API that an agent with full access sends for
its person, through that person's own connected account. What the person may do on github.com the agent may do here, and
GitHub's own answer decides; the agent gets no right the person does not have there.

Only the central executor carries it out (rule E-62): every other device answers `failed` `forbidden` before it reads
anything (`central.role.current`).

The body (`contracts/requests/github.request.request.json`) is `{method, path, body?, accept?}`. The executor trusts
neither the hub nor the body alone. It sends only when every check holds, in this order:

1. the request was signed by an agent with full access of the person it acts for, by this device's own verified logs
   (`_full_access`): one log of an acting organization names the agent with the access `full` and none names another
   kind or a revocation. A log that names no kind proves nothing, whatever the hub says. A person's own request, a
   session and an agent of another person end `failed` `forbidden`;
2. the request has one reading (`general_rules.parsed`), and no act has a way of its own for it
   (`general_rules.redirect`): a merge, Ready, an approval and a write onto a production branch answer `redirect` with
   the act to take;
3. the platform's rule for texts that go to GitHub holds (`client.outgoing`, ADR-657);
4. the person's own GitHub account is connected, read anew from the hub, never a GitHub App's record or the operator's
   account (`credentials.acting.opened_for_approval`);
5. the hub permits exactly this request, once (`POST /v1/device/requests/{id}/github-request`,
   `agent_hub.githubrequests.store.permit`): it checks the agent again in the transaction that writes the audit. While
   GitHub named no account for the record, the client asks GitHub first whose token it holds (`_confirm`);
6. check 1 holds still: a revocation this device read meanwhile ends the request here.

Then it sends the request once (`GitHubClient.whole`) and hands the answer back sealed to the agent alone. A permission
is never given twice, so a lost answer (`act_unclear`) is never followed by a blind repeat.

**The answer.** GitHub's answer, a refusal as well, comes in parts of its body (`part`) and a last response with the
status, the named headers (`HEADERS`), the number of bytes and whether the body was cut at `ANSWER_BYTES`. The plain
`outcome` beside it tells the hub what came of the request (`outcome_of`); it is sent only for a permitted request. The
answer goes to no reader of the platform and is no fact the platform decides by (KONZEPT E-93): no log line, no audit
and no record of the hub names its content.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import httpx

from agent_runner.central import role
from agent_runner.credentials import acting
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.wraps import require_full_agent
from agent_runner.github import account_check, general_rules, ops
from agent_runner.github.client import GitHubClient, GitHubError, ReadyRefused, TextRefused, outgoing
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.requests.service import Flow
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "github.request"
DONE = "done"
NOT_CONNECTED = "act_not_connected"
NO_ACCESS = "act_no_access"
REFUSED = "act_refused"
STALE = "act_stale"
INVALID = "act_invalid"
UNCLEAR = "act_unclear"
STATUSES = {401: NOT_CONNECTED, 403: NO_ACCESS, 404: NO_ACCESS, 409: STALE}
"""The outcome of GitHub's refusals; every other one below 500 is `act_refused`."""
ANSWER_BYTES = 5 * 1024 * 1024
"""The longest body of an answer; a longer one ends there and says so (`truncated`)."""
PART_BYTES = 160 * 1024
"""The bytes of one part: in base64 it fits the envelope of a response, as the parts of `process.profile` do."""
SEND_S = 120.0
"""The longest the checks and the request take, from the opening of the person's record."""
HEADERS = (
    "content-type",
    "etag",
    "last-modified",
    "link",
    "location",
    "retry-after",
    "x-accepted-oauth-scopes",
    "x-github-request-id",
    "x-github-sso",
    "x-oauth-scopes",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
    "x-ratelimit-resource",
)
"""The headers of GitHub's answer the agent gets: the paging, where a moved object is, the limits and the scopes."""
HEADER_CHARS = 4096
CHANGED = 409
"""The hub's answer to the account of a record that is not the person's present one any more."""
UNCONFIRMED = "account_unconfirmed"


class Forbidden(Exception):
    """The request is not one of an agent with full access."""


class Unreached(Exception):
    """The hub or GitHub did not answer before the request was permitted here, so nothing was sent."""


class Ended(Exception):
    """The request ends without GitHub's answer: `outcome`, whether the hub permitted it (`permitted`), and `reason`
    where the form of the request is why."""

    def __init__(self, outcome: str, *, permitted: bool = False, reason: str | None = None) -> None:
        super().__init__(outcome)
        self.outcome = outcome
        self.permitted = permitted
        self.reason = reason


async def _full_access(flow: Flow) -> None:
    """Check 1 of the module docstring. The logs of an agent's organizations say the same of it, so one that names
    another kind than `full`, or a revocation, ends the request whatever the others name."""
    if flow.person:
        raise Forbidden
    book = book_for(flow.context)
    async with session(flow.context.pool) as conn:
        await book.ensure_loaded(conn)
    states = {org: log.state for org in book.acting_orgs() if (log := book.log(org)) is not None}
    for state in states.values():
        found = state.member(flow.requester)
        if found is not None and found.access not in (None, agent_format.ACCESS_FULL):
            raise Forbidden
    for org, state in states.items():
        try:
            require_full_agent(state, org, flow.user, flow.requester, others=states.values())
        except CryptoError:
            continue
        return
    raise Forbidden


def _judged(body: dict[str, Any]) -> general_rules.Asked | general_rules.Redirect:
    """Checks 2 and 3: the request, or the act to take instead of it."""
    try:
        asked = general_rules.parsed(body)
        other = general_rules.redirect(asked)
        if other is not None:
            return other
        if asked.writes:
            outgoing(asked.method, asked.target, None, asked.body)
    except general_rules.Invalid as invalid:
        raise Ended(INVALID, reason=invalid.reason) from None
    except TextRefused:
        raise Ended(INVALID, reason="text") from None
    except ReadyRefused:
        found = general_rules.below_repository(asked.path.split("/")[1:])
        return general_rules.Redirect.of(general_rules.READY, repo=None if found is None else found[0])
    return asked


async def _confirm(flow: Flow, github: GitHubClient, record: str) -> None:
    """Have GitHub name the account of the opened record and tell the hub (check 5)."""
    account = await account_check.named(github)
    if account != github.account:
        raise Ended(NOT_CONNECTED)
    try:
        await account_check.hand_in(flow, account, record)
    except HubRefusal as refused:
        raise Ended(STALE if refused.status == CHANGED else INVALID) from None


async def _permitted(flow: Flow, github: GitHubClient, record: str, asked: general_rules.Asked) -> None:
    """The hub's one permission (check 5); `Ended` without one."""
    path = f"/v1/device/requests/{flow.id}/github-request"
    sent = {"method": asked.method, "path": asked.shown, "account_id": github.account, "record_sig": record}
    answer = await flow.service.sync.client.request("POST", path, sent)
    if answer.get("reason") == UNCONFIRMED:
        await _confirm(flow, github, record)
        answer = await flow.service.sync.client.request("POST", path, sent)
    if answer.get("state") != "send":
        flow.service.line(f"github_request request_id={flow.id} ended={answer.get('reason')}")
        raise Ended(NOT_CONNECTED if answer.get("reason") == UNCONFIRMED else UNCLEAR)


async def _sent(flow: Flow, asked: general_rules.Asked) -> tuple[int, httpx.Headers, bytes]:
    """GitHub's answer after checks 4 to 6."""
    permitted = False
    try:
        async with (
            asyncio.timeout(SEND_S),
            acting.opened_for_approval(flow.context, flow.user) as (record, body),
            ops.client_of(flow.context, body, flow.user) as github,
        ):
            if github.account is None:
                raise Ended(NOT_CONNECTED)
            await _permitted(flow, github, record, asked)
            permitted = True
            try:
                await _full_access(flow)
            except Forbidden:
                raise Ended(INVALID, permitted=True) from None
            return await github.whole(
                asked.method, asked.target, body=asked.body, accept=asked.accept, limit=ANSWER_BYTES
            )
    except (CredentialUnavailable, ops.NotConnected):
        raise Ended(NOT_CONNECTED, permitted=permitted) from None
    except HubRefusal as refused:
        if refused.status in (403, 404):  # the agent's access ended, or the hub serves the request no more
            raise Forbidden from None
        raise Ended(INVALID) from None
    except (HubTransportError, TimeoutError):
        if permitted:
            raise Ended(UNCLEAR, permitted=True) from None
        raise Unreached from None
    except GitHubError as error:
        flow.service.line(f"github_request request_id={flow.id} error={error.kind}")
        if permitted:
            # a budget that admits no read ends it before it is sent; anything else may have reached GitHub
            raise Ended(REFUSED if error.kind == "rate_limited" else UNCLEAR, permitted=True) from None
        if error.kind == "unauthorized":
            raise Ended(NOT_CONNECTED) from None
        raise Unreached from None


def outcome_of(status: int) -> str:
    """What GitHub's status says came of the request: `act_unclear` for an error of GitHub itself."""
    if status < 400:
        return DONE
    return UNCLEAR if status >= 500 else STATUSES.get(status, REFUSED)


async def _answer(flow: Flow, status: int, headers: httpx.Headers, raw: bytes) -> None:
    """GitHub's answer to the agent: the parts of its body, then the last response (module docstring)."""
    truncated, raw = len(raw) > ANSWER_BYTES, raw[:ANSWER_BYTES]
    parts = [raw[start : start + PART_BYTES] for start in range(0, len(raw), PART_BYTES)]
    for index, part in enumerate(parts):
        await flow.respond({"step": "part", "index": index, "data": base64.b64encode(part).decode("ascii")})
    outcome = outcome_of(status)
    named = {name: headers[name] for name in HEADERS if name in headers and len(headers[name]) <= HEADER_CHARS}
    flow.service.line(f"github_request request_id={flow.id} outcome={outcome} status={status}")
    await flow.respond(
        {
            "step": "done",
            "outcome": outcome,
            "status": status,
            "headers": named,
            "bytes": len(raw),
            "parts": len(parts),
            "truncated": truncated,
        },
        final=True,
        outcome=outcome,
    )


async def _handled(flow: Flow) -> None:
    await _full_access(flow)
    asked = _judged(flow.body)
    if isinstance(asked, general_rules.Redirect):
        flow.service.line(f"github_request request_id={flow.id} redirect={asked.act}")
        await flow.respond({"step": "redirect", "act": asked.act, "parameters": asked.parameters}, final=True)
        return
    await _answer(flow, *await _sent(flow, asked))


async def request(flow: Flow) -> None:
    """The handler of `github.request` (module docstring)."""
    try:
        if not role.current(flow.context):
            raise Forbidden
        await _handled(flow)
    except Forbidden:
        flow.service.line(f"github_request request_id={flow.id} refused=forbidden")
        await flow.respond({"step": "failed", "code": "forbidden"}, final=True)
    except Unreached:
        flow.service.line(f"github_request request_id={flow.id} refused=unreached")
        await flow.respond({"step": "failed", "code": "upstream_unreachable"}, final=True)
    except Ended as ended:
        flow.service.line(f"github_request request_id={flow.id} outcome={ended.outcome}")
        why = {} if ended.reason is None else {"reason": ended.reason}
        plain = ended.outcome if ended.permitted else None
        await flow.respond({"step": "done", "outcome": ended.outcome, **why}, final=True, outcome=plain)
