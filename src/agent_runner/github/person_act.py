"""Device request `github.person_act` (ADR-3726): one act of a person on GitHub through that person's own connected
account - a merge, Ready, an approval, a close, a reopening, a re-run or a start of a workflow -, as they may do it on
github.com, also past the platform's own conditions.

Only the central executor carries it out (rule E-62): every other device answers `failed` `forbidden` before it reads
anything (`central.role.current`), with no outcome.

The body (`contracts/requests/github.person_act.request.json`) names the act with its head pinned. The executor trusts
neither the hub nor the body alone and writes only when every check holds, in this order:

1. the request was signed by the person's own identity (`Flow.person`), which is also so for what an agent asked and the
   person confirmed in their browser (`agent_hub.stepconfirm.gate.ACT`), or by the person's agent with full access
   (ADR-4749, `_of_agent`): the executor takes the kind of access only from this device's own verified logs, for the
   key that signed. Nothing else of the person is asked for. The agent of a session and a revoked agent are refused.
   An agent that holds the person's identity signs with it, as the person does; the hub names it in the act and judges
   its access there;
2. the body has the form of its act (`_formed`), a re-run of the failed jobs alone with `failed_only`; the merge
   of a release of DFXswiss/agent carries the approval of the release text, which verifies as in
   `release_review` and names exactly this pull request and head, and no other act carries one (`_governed`);
3. the person's own GitHub account is connected on their record, read anew from the hub, and named there, never a
   GitHub App's record or the operator's account (`credentials.acting.opened_for_approval`);
4. the hub lets it write with exactly that record (`POST /v1/device/requests/{id}/person-act` with the record's
   signature and the account it names, `agent_hub.personacts.store.ask`). While GitHub named no account for the record
   (`account_unconfirmed`), the same client asks GitHub first whose token it holds (`_confirm`, one `GET /user`):
   another account than the record names writes nothing;
5. the hub names exactly the act of the body: it judged another act than this one otherwise, since the body is sealed.
   While it reads the pull request of a repository it does not keep anew (`read_awaited`), it is asked again
   (`READ_WAIT_S`). A draft it names to mark ready must be the `node_id` the person signed, which only a merge and
   Ready carry;
6. directly before the write the permission still stands (`_stands`, ADR-4749). For a request an agent signed, this
   device's own verified logs, read anew for this act, still name that key's access `full`; then the hub is asked once
   more, for every request (`permitted`), since it alone knows whose agent gave an act the person's identity signed.
   Logs that could not be read anew and a hub that gave no answer say nothing: nothing is written, and the act ends
   `act_unclear`. An access the logs or the hub name as gone writes nothing and ends the act `act_no_access`. The
   decision is the log's and the hub's; this device only carries it out.

A refusal of the hub ends the act `act_invalid`, and it is one only where the hub says that it serves the request no
more (`_refused`, judged as `requests.service.RequestService.confirm` judges it): `403`, `404` and `key_revoked`.
Everything else that comes instead of an answer says nothing about a right and refused nothing - a `429`, a `5xx`,
any other refusal, a timeout, no connection, an answer that does not verify -: the act ends `act_unclear`.

Then it writes the act (`_write`): the merge with the pinned `sha`, a draft marked ready first, which must be the pull
request of the act by GitHub's own answer before anything is merged. GitHub judges the account's right at that write,
so nobody gains one. No read of a pull request goes before it and none after it (rule E-93). GitHub pins the head of a
merge and an approval only: Ready, a close and a reopening take the pull request as it stands then, and a draft stays
ready when GitHub refuses its merge. No merge pins the branch it goes into: the hub compares it before it lets the merge
be written, and a draft once more with GitHub's answer to Ready.

**One write.** The hub gives one permission per request and never a second one, so a lost answer (`act_unclear`) is
never followed by a blind repeat: the hub's own facts show what came of it.

The answer is `{step: "done", outcome, login?}`; the outcome also goes to the hub as a plain code beside the sealed
answer: `done`; `act_not_connected`; `act_no_access` (GitHub gives the account no right, or the access the act was
given with ended); `act_refused` (GitHub refused it, for example a check it requires); `act_stale` (the pull request
or its conditions moved); `act_invalid`; `act_unclear`.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any

from agent_runner.central import role
from agent_runner.credentials import acting
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.wraps import require_full_agent
from agent_runner.github import account_check, ops, ready_shapes, release_review, release_text
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.orgs.book import book_for
from agent_runner.requests.service import Flow
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "github.person_act"
DONE = "done"
NOT_CONNECTED = "act_not_connected"
NO_ACCESS = "act_no_access"
REFUSED = "act_refused"
STALE = "act_stale"
INVALID = "act_invalid"
UNCLEAR = "act_unclear"
OUTCOMES = frozenset({DONE, NOT_CONNECTED, NO_ACCESS, REFUSED, STALE, INVALID, UNCLEAR})
KINDS = {
    "unauthorized": NOT_CONNECTED,
    "forbidden": NO_ACCESS,
    "not_found": NO_ACCESS,
    "conflict": STALE,
    **dict.fromkeys(release_review.UNCLEAR, UNCLEAR),
}
"""The outcome of GitHub's refusal by its kind (`GitHubError.kind`); every other one is `act_refused`."""
RULE_HOLDS = frozenset({405})
"""GitHub answers a merge one of its rules holds with `405`: a refusal, though the client has no kind for it."""
REASONS = {
    "written": UNCLEAR,
    "account_unknown": NO_ACCESS,
    "account_unconfirmed": NO_ACCESS,
    "right_unread": NO_ACCESS,
    "right_missing": NO_ACCESS,
    "rights_lost": NO_ACCESS,
}
"""The outcome of an act the hub ended, by its reason; every other one is `act_stale`."""
FIELDS = ("act", "repo", "number", "base", "head_sha", "method", "run_id", "workflow", "branch")
"""The act as the body and the hub's answer name it."""
ONLY = "failed_only"
"""A re-run of the failed jobs alone: beside `FIELDS`, in a `rerun` alone, and never any other value than true."""
PULL = frozenset({"number", "base", "head_sha"})
NEEDS: dict[str, frozenset[str]] = {
    "merge": PULL | {"method"},
    "ready": PULL,
    "approve": PULL,
    "close": PULL,
    "reopen": PULL,
    "rerun": frozenset({"run_id"}),
    "dispatch": frozenset({"workflow", "branch"}),
}
"""The fields each act names besides `act` and `repo`; every other one is null."""
FORMS = {
    "repo": re.compile(r"[a-z0-9_.-]{1,100}/[a-z0-9_.-]{1,100}"),
    "base": re.compile(r"[A-Za-z0-9._/-]{1,255}"),
    "head_sha": re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}"),
    "method": re.compile(r"merge|squash|rebase"),
    "workflow": re.compile(r"[A-Za-z0-9._-]{1,95}\.ya?ml"),
    "branch": re.compile(r"[A-Za-z0-9._/-]{1,255}"),
}
NODE = re.compile(r"[A-Za-z0-9_=+/-]{1,128}")
READIES = frozenset({"merge", "ready"})
"""The acts that may mark a draft ready, so the only ones whose body names a node ID."""
WRITE_S = 60.0
"""The longest the write takes, the opening of the person's record and the Ready before a merge included."""
AWAITED = "read_awaited"
"""The hub reads the pull request anew before it judges the write; it gave no permission yet."""
UNCONFIRMED = "account_unconfirmed"
"""GitHub named no account for the opened record yet; the hub gave no permission yet."""
CHANGED = 409
"""The hub's answer to the account of a record that is not the person's present one any more."""
AGAIN_S = 2.0
READ_WAIT_S = 30.0
"""How often and how long the hub is asked again; after that the act is `act_stale`."""


class Ended(Exception):
    """The request ends without a confirmed act, with this outcome."""

    def __init__(self, outcome: str) -> None:
        super().__init__(outcome)
        self.outcome = outcome


def _well(name: str, value: object) -> bool:
    form = FORMS.get(name)
    if form is None:
        return type(value) is int and value > 0
    return isinstance(value, str) and form.fullmatch(value) is not None


def _formed(body: dict[str, Any]) -> dict[str, Any]:
    """The act of the body (check 2 of the module docstring); `act_invalid` for anything else."""
    needs = NEEDS.get(str(body.get("act")))
    only = {ONLY: True} if body.get("act") == "rerun" and body.get(ONLY) is True else {}
    if needs is None or set(body) != {*FIELDS, *only, "node_id", "approval"}:
        raise Ended(INVALID)
    node = body["node_id"]
    if node is None:
        misses = body["act"] == "ready"
    else:
        misses = body["act"] not in READIES or not isinstance(node, str) or NODE.fullmatch(node) is None
    if misses:
        raise Ended(INVALID)
    named = needs | {"repo"}
    if not all(_well(name, body[name]) if name in named else body[name] is None for name in FIELDS[1:]):
        raise Ended(INVALID)
    return {name: body[name] for name in FIELDS} | only


def _full(flow: Flow) -> bool:
    """Whether this device's own verified logs prove that the agent that signed the request has full access now
    (`require_full_agent`). The organizations it decides for are the ones it acts in by its own book, never one the hub
    or the request names: the log the book keeps for one of them names the agent `full` under the very key the request
    was verified with, and none names it a session's or says it is revoked."""
    book = book_for(flow.context)
    logs = {org: log.state for org in book.acting_orgs() if (log := book.log(org)) is not None}
    states = list(logs.values())
    members = [found for state in states if (found := state.member(flow.requester)) is not None]
    if any(found.access == agent_format.ACCESS_SESSION for found in members):
        return False
    for org, state in logs.items():
        try:
            found = require_full_agent(state, org, flow.user, flow.requester, states)
        except CryptoError:
            continue
        if b64u_decode(found.sig) == flow.request.user_sig:
            return True
    return False


async def _of_agent(flow: Flow) -> dict[str, Any]:
    """The body of a request the person's agent signed (check 1); `act_invalid` for every agent but one with full
    access, and for an act with an approval, which only the person signs. The logs are read anew once, since the person
    may have just given the access. Logs that could not be read anew, because the hub was not reached or did not
    answer in form, say nothing about the agent: the act ends `act_unclear` then, as for every other word of the hub
    that did not come (`_acted`), and never as a refusal of the agent."""
    if flow.body.get("approval") is not None:
        raise Ended(INVALID)
    if not _full(flow):
        await flow.service.refresh()
        if not _full(flow):
            raise Ended(INVALID if flow.service.refresh_complete else UNCLEAR)
    return flow.body


def _governed(flow: Flow, act: dict[str, Any]) -> None:
    """The approval of the body: due for the merge of a release of DFXswiss/agent, and for that alone."""
    approval = flow.body["approval"]
    release_merge = act["act"] == "merge" and (act["repo"], act["base"]) == (
        release_text.REPO.lower(),
        release_text.BASE,
    )
    if not release_merge:
        if approval is not None:
            raise Ended(INVALID)
        return
    if not isinstance(approval, dict):
        raise Ended(INVALID)
    now = datetime.fromtimestamp(flow.service.sync.wall(), UTC)
    try:
        release = release_review.approved(approval, str(flow.context.config.hub_url), now)
    except release_review.Ended:
        raise Ended(INVALID) from None
    if (release.pull, release.head, "merge") != (act["number"], act["head_sha"], act["method"]):
        raise Ended(INVALID)


def _refused(refusal: HubRefusal) -> bool:
    """Whether the hub refused (module docstring): it says that it serves the request no more. Any other status or
    code says nothing about a right."""
    from agent_runner.assignments.teardown import KEY_REVOKED  # noqa: PLC0415 - it reads areas that import this one

    return refusal.status in (403, 404) or refusal.code == KEY_REVOKED


async def _confirm(flow: Flow, github: GitHubClient, record: str) -> None:
    """Have GitHub name the account of the opened record and tell the hub (check 4); nothing is written with a token of
    another account than the one the record names, nor with a record the person removed or replaced meanwhile."""
    account = await account_check.named(github)
    if account != github.account:
        raise Ended(NOT_CONNECTED)
    try:
        await account_check.hand_in(flow, account, record)
    except HubRefusal as refused:
        if refused.status == CHANGED:
            raise Ended(STALE) from None
        raise Ended(INVALID if _refused(refused) else UNCLEAR) from None


async def _ask(flow: Flow, github: GitHubClient, record: str, act: dict[str, Any]) -> str | None:
    """The hub's one permission (check 4): the node ID of a draft to mark ready first, None without one."""
    path = f"/v1/device/requests/{flow.id}/person-act"
    sent = {"account_id": github.account, "record_sig": record}
    answer = await flow.service.sync.client.request("POST", path, sent)
    if answer.get("reason") == UNCONFIRMED:
        await _confirm(flow, github, record)
        answer = await flow.service.sync.client.request("POST", path, sent)
    waited = 0.0
    while answer.get("reason") == AWAITED and waited < READ_WAIT_S:
        await asyncio.sleep(AGAIN_S)
        waited += AGAIN_S
        answer = await flow.service.sync.client.request("POST", path, sent)
    if answer.get("state") != "write":
        reason = str(answer.get("reason"))
        flow.service.line(f"person_act request_id={flow.id} ended={reason}")
        raise Ended(REASONS.get(reason, STALE))
    node = answer.get("node_id")
    if answer.get("act") != act or node not in (None, flow.body["node_id"]):
        raise Ended(INVALID)
    return None if node is None else str(node)


async def _stands(flow: Flow, github: GitHubClient, record: str, act: dict[str, Any]) -> None:
    """The permission still stands directly before the write (check 6): nothing follows it but the write itself.

    For a request an agent signed, the logs are read anew for this act first, and only logs that were read anew count:
    without them nothing is known (`act_unclear`), and with them the agent has full access or the act ends
    `act_no_access`. Then the hub says for every request whether its permission stands; the answer that does not come
    is raised to `_acted`, which ends the act `act_unclear`."""
    if not flow.person:
        await flow.service.refresh()
        if not flow.service.refresh_complete:
            flow.service.line(f"person_act request_id={flow.id} ended=logs_unread")
            raise Ended(UNCLEAR)
        if not _full(flow):
            flow.service.line(f"person_act request_id={flow.id} ended=access_gone")
            raise Ended(NO_ACCESS)
    path = f"/v1/device/requests/{flow.id}/person-act"
    sent = {"account_id": github.account, "record_sig": record, "permitted": True}
    answer = await flow.service.sync.client.request("POST", path, sent)
    if answer.get("state") != "write":
        reason = str(answer.get("reason"))
        flow.service.line(f"person_act request_id={flow.id} ended={reason}")
        raise Ended(REASONS.get(reason, STALE))
    if answer.get("act") != act:
        raise Ended(INVALID)


async def _ready(github: GitHubClient, act: dict[str, Any], node: str) -> None:
    """Mark the draft ready; `act_unclear` unless GitHub names the pull request of the act as the one it marked. A merge
    ends `act_stale` when it goes into another branch by now, before anything is merged; the Ready alone is done."""
    with ready_shapes.person_ready(node):
        answer = await github.graphql(ready_shapes.TO_READY, {"id": node})
    found: Any = answer
    for name in ("markPullRequestReadyForReview", "pullRequest"):
        found = found.get(name) if isinstance(found, dict) else None
    repository = found.get("repository") if isinstance(found, dict) else None
    owner = repository.get("nameWithOwner") if isinstance(repository, dict) else None
    if owner is None or str(owner).lower() != act["repo"] or found.get("number") != act["number"]:
        raise Ended(UNCLEAR)
    if act["act"] == "merge" and found.get("baseRefName") != act["base"]:
        raise Ended(STALE)


async def _merge(github: GitHubClient, act: dict[str, Any]) -> None:
    answer = await github.request(
        "PUT",
        f"/repos/{act['repo']}/pulls/{act['number']}/merge",
        body={"sha": act["head_sha"], "merge_method": act["method"]},
    )
    if not isinstance(answer.data, dict) or answer.data.get("merged") is not True:
        raise Ended(UNCLEAR)


async def _write(github: GitHubClient, act: dict[str, Any], node: str | None) -> None:
    """The act at GitHub (module docstring)."""
    name, repo = act["act"], f"/repos/{act['repo']}"
    pull = f"{repo}/pulls/{act['number']}"
    if name == "ready" and node is None:
        raise Ended(INVALID)
    if node is not None:
        await _ready(github, act, node)
    if name == "merge":
        await _merge(github, act)
    elif name == "approve":
        await github.request("POST", f"{pull}/reviews", body={"event": "APPROVE", "commit_id": act["head_sha"]})
    elif name in ("close", "reopen"):
        await github.request("PATCH", pull, body={"state": "closed" if name == "close" else "open"})
    elif name == "rerun":
        again = "rerun-failed-jobs" if act.get(ONLY) else "rerun"
        await github.request("POST", f"{repo}/actions/runs/{act['run_id']}/{again}")
    elif name == "dispatch":
        await github.request(
            "POST", f"{repo}/actions/workflows/{act['workflow']}/dispatches", body={"ref": act["branch"]}
        )


async def _acted(flow: Flow) -> str | None:
    """Every check and the act; the login that wrote it (None when the record names none), `Ended` otherwise."""
    act = _formed(flow.body if flow.person else await _of_agent(flow))
    _governed(flow, act)
    try:
        async with (
            asyncio.timeout(WRITE_S),
            acting.opened_for_approval(flow.context, flow.user) as (record, body),
            ops.client_of(flow.context, body, flow.user) as github,
        ):
            if github.account is None:
                raise Ended(NOT_CONNECTED)
            node = await _ask(flow, github, record, act)
            await _stands(flow, github, record, act)
            await _write(github, act, node)
            return github.login
    except (CredentialUnavailable, ops.NotConnected):
        raise Ended(NOT_CONNECTED) from None
    except HubRefusal as refused:
        # only a refusal is one: what says nothing about a right refused nothing (module docstring)
        flow.service.line(f"person_act request_id={flow.id} hub_status={refused.status} code={refused.code}")
        raise Ended(INVALID if _refused(refused) else UNCLEAR) from None
    except (HubTransportError, TimeoutError):
        raise Ended(UNCLEAR) from None
    except GitHubError as error:
        flow.service.line(f"person_act request_id={flow.id} error={error.kind} status={error.status}")
        raise Ended(REFUSED if error.status in RULE_HOLDS else KINDS.get(error.kind, REFUSED)) from None


async def act(flow: Flow) -> None:
    """The handler of `github.person_act` (module docstring)."""
    if not role.current(flow.context):
        flow.service.line(f"person_act request_id={flow.id} refused=not_central")
        await flow.respond({"step": "failed", "code": "forbidden"}, final=True)
        return
    try:
        login = await _acted(flow)
    except Ended as ended:
        flow.service.line(f"person_act request_id={flow.id} outcome={ended.outcome}")
        await flow.respond({"step": "done", "outcome": ended.outcome}, final=True, outcome=ended.outcome)
        return
    flow.service.line(f"person_act request_id={flow.id} outcome={DONE}")
    named = {} if login is None else {"login": login}
    await flow.respond({"step": "done", "outcome": DONE, **named}, final=True, outcome=DONE)
