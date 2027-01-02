"""An act of the person on GitHub through their own account, from the command line (ADR-3819; the twin of
`web/src/core/personacts/acts.ts`): `pr ready`, `pr merge`, `merge target` and `merge request` use it for a repository
the hub does not keep, and `pr ready` and `pr merge` with `--own-account` for every other one. `pr approve`, `pr close`
and `pr reopen` are such acts in every repository, and so are `workflow-run rerun` and `workflow-run start` with
`--own-account` (`run_act`).

The tool never calls GitHub and decides nothing (KONZEPT E-58):

- **The facts** (`page`): what the hub keeps of the pull request for this person, their right on GitHub and what holds
  each act (`GET /v1/orgs/{org}/person-acts`). A repository the hub does not keep it reads once in the background after
  `POST /v1/orgs/{org}/person-pulls`; the tool waits for that read at most `READ_WAIT_S`.
- **The account.** While the hub does not know the person's GitHub account, the tool names its number from the person's
  own sealed record (`PUT /v1/me/github-account`); the operator's account kept there is not theirs, so it is not named,
  the person is told to connect their own, and no act is ordered, also where the hub still holds a number. A record
  this tool cannot open is still a connected account: the tool names nothing then, and goes on with the account the hub
  holds or has GitHub name to the central executor, which opens the record itself. The number gives no right and proves
  nothing. For a repository the hub does not keep it reads and shows nothing until GitHub
  itself named the account for the record connected now: the tool then asks the central executor to check the connection
  (`credential.check` of the kind `github`), which hands the hub GitHub's answer (`prove`), and names the pull request
  again.
- **The order** (`give`): the act with the account, the base, the head and every open condition the page names
  (`POST /v1/orgs/{org}/person-acts`), for a merge also its method: the one named, else the one the hub proposes; one
  that only a rule of the base excludes is a condition more (`METHOD_RULED`): GitHub judges it.
- **Who signs it** (`_signed`, ADR-4749). An agent with full access seals the act to the central executor and signs it
  itself: with its own key, whose access the executor proves from its own verified logs, or with the person's identity
  when it holds that one. It needs no browser, no sign-in and no passkey of the person, who is told of the act. Where
  that is not possible - no log names the agent's full access yet, or every executor is of a version from before - the
  order goes with `request` null and is a step of the person: the hub shows them exactly this act, their browser signs
  it with the confirmation, and only then the same request goes through. Where no executor is there at all nobody is
  asked (`no_device`): the person's signature would reach none either. A local agent and the hosted orchestrator act
  alike; an agent acting as a session is refused (`mode_needs_instruction`).
- **The outcome.** The tool reads the page until the act ended. A merge or a Ready that GitHub took is `verified` once
  the hub's own read of the pull request shows it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from agent_platform import creds, devicereq, refusals
from agent_platform.account import Account, unverified
from agent_platform.errors import ACT_BLOCKED, ACT_UNCLEAR, PlatformError
from agent_platform.hub import segment
from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.wraps import require_full_agent

ACTS = "/v1/orgs/{org}/person-acts"
PULLS = "/v1/orgs/{org}/person-pulls"
ACT = "/v1/orgs/{org}/person-acts/{act}"
ACCOUNT = "/v1/me/github-account"
KIND = "github.person_act"
"""The device request that carries an act to the central executor."""
SIGNS = "github.person_act_agent"
"""The feature of an executor that takes the request of an agent with full access (`agent_runner.sync.ws.FEATURES`)."""
SEALED = ("number", "base", "head_sha", "method", "run_id", "workflow", "branch", "node_id", "approval")
"""The fields of the sealed body beside `act`, `repo` and `failed_only`; null where they are not of the act."""
READIES = frozenset({"merge", "ready"})
"""The acts that may take a draft out of draft: only they name the pull request's node ID."""
ASKS_PERSON = frozenset({"peer_outdated"})
"""Why the hub takes no request the agent signed although the person may still confirm the same act: the executor was
replaced by an older one."""
UNPROVEN = frozenset({"account_unknown", "account_unconfirmed"})
"""Why the hub reads nothing for the person yet: no account named, or GitHub did not name it yet."""
METHOD = "squash"
"""The method of a merge while the hub does not know what GitHub allows there."""
METHOD_REFUSED = "method_not_allowed"
METHOD_RULED = "method_ruled"
"""The condition of a merge with a method the repository allows and a rule of the base excludes."""
RUN_UNREAD = "run_unread"
"""The condition of a re-run in a repository the hub does not keep."""
PROVE_WAIT_S = 60
READ_WAIT_S = 60
"""How long the tool waits for the hub's read of a pull request."""
RIGHT_WAIT_S = 130
"""How long it waits for the first read of the person's right in a repository the hub keeps (every two minutes)."""
SEEN_WAIT_S = 20
"""How long it waits until the hub's own read shows what the act did."""
POLL_S = 2.0
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
"""The wait and the clock (tests replace them)."""
UNCLEAR = frozenset({"act_unclear", "act_unanswered", "act_unconfirmed"})
"""The outcomes after which GitHub may have done the act all the same."""
READ_ENDS = {"unknown": "pull_unknown", "unread": "pull_unread", None: "pull_unread"}
TEXTS = {
    "pull_unknown": (
        "GitHub shows the platform no such pull request: the number is wrong, the platform's GitHub connection does not"
        " reach the repository, or your GitHub account may not read it."
    ),
    "pull_unread": "The hub could not read the pull request at GitHub yet; run the command again in a minute.",
    "release_base": (
        "The hub does not keep this repository, and the base is a release branch there: staging, or a main or master"
        " beside a develop or staging branch or that is not the repository's default branch. Nothing is written on it"
        " here: merge into its integration branch instead; a release is done on github.com."
    ),
    "release_approval_required": "A release of this repository goes with its own approval, on the pull request's page.",
    "account_unknown": "Connect your GitHub account first (agent-platform github connect, or Settings).",
    "account_unopened": (
        "Your GitHub account is connected, but this tool cannot open its record, so it cannot name the account. Run the"
        " command again, or connect your account anew (agent-platform github connect)."
    ),
    "account_unconfirmed": (
        "The platform could not have GitHub confirm that the connected account is yours: its central executor is not"
        " reachable, or GitHub refuses the stored sign-in. Run the command again, or connect your account anew"
        " (agent-platform github connect)."
    ),
    METHOD_REFUSED: "The repository does not allow this merge method.",
    "node_mismatch": "The hub knows the pull request under another ID; run the command again.",
    "run_unknown": "The hub knows no such run of this repository.",
    "run_active": "The run has not ended yet.",
    "nothing_failed": "The run has no failed job; use --all to run every job again.",
    "right_unread": "The hub has not read your right on GitHub yet; run the command again in two minutes.",
    "right_missing": "GitHub does not give your account the right to do this.",
    "not_open": "The pull request is not open.",
    "not_closed": "The pull request is not closed: nothing to reopen.",
    "not_draft": "The pull request is no draft: nothing to take out of draft.",
    "own_pull": "GitHub takes no approval from the author of the pull request.",
    "not_mergeable": "The pull request conflicts with its base.",
    "facts_missing": "The hub has not read everything of the pull request yet; run the command again in a minute.",
    "stale_head": "The head of the pull request moved; run the command again for the new head.",
    "base_mismatch": "The base of the pull request changed.",
    "account_changed": "Another GitHub account of yours is connected by now; run the command again to confirm it.",
    "conditions_changed": "More is open than you were shown; run the command again to confirm the new list.",
    "human_only": (
        "No log of your organizations names this agent's full access yet, or the platform's central executor is not"
        " updated yet and takes only your own signature. Confirm the full access once in the web client (Settings,"
        " Agents); the agent then signs every such act itself. This one act you can also give on the pull request's"
        " page."
    ),
    "confirmation_declined": "The person declined it.",
    "confirmation_required": "The person has not confirmed it in time; run the command again.",
    "mode_needs_instruction": "An agent acting as a session gives no act of a person.",
    "no_device": "The platform's central executor is not reachable right now.",
    "act_not_connected": "Your GitHub account is not connected.",
    "act_no_access": "Your GitHub account has no access to do this.",
    "act_refused": "GitHub refused it.",
    "act_stale": "The pull request or what holds it changed before it was written; run the command again.",
    "act_invalid": "The central executor did not take the request, because it did not match the hub's.",
    "act_unclear": "GitHub's answer was lost; look at the pull request before you try again.",
    "act_unanswered": "No executor answered in time; look at the pull request before you try again.",
}
"""One sentence per code the hub answers here."""


def text_of(code: str) -> str:
    return TEXTS.get(code, "The hub refused it.")


def _page_of(answer: object, repo: str, number: int) -> dict[str, Any]:
    """The hub's page in the form the tool reads, else `response_invalid`. A hub from before ADR-3819 names no
    `outside`: it shows only what it keeps."""
    if (
        not isinstance(answer, dict)
        or (answer.get("repo"), answer.get("number")) != (repo.lower(), number)
        or not isinstance(answer.get("right"), dict)
        or not isinstance(answer.get("acts"), list)
        or not isinstance(answer.get("newest"), list)
        or not isinstance(answer.get("outside"), dict | None)
    ):
        raise unverified("response_invalid")
    return {**answer, "outside": answer.get("outside")}


def _read(account: Account, org: str, repo: str, number: int) -> dict[str, Any] | None:
    """The page, None where the hub answers `not_found`: it does not keep the pull request and nobody named it."""
    query = urlencode({"repo": repo.lower(), "number": number})
    try:
        answer = account.call("GET", f"{ACTS.format(org=segment(org))}?{query}")
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return None
        raise
    return _page_of(answer, repo, number)


def _ask_read(account: Account, org: str, repo: str, number: int) -> dict[str, Any] | None:
    try:
        answer = account.call("POST", PULLS.format(org=segment(org)), {"repo": repo.lower(), "number": number})
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            refusals.settled(error)  # it only asks the hub to read; the caller says what no organization names
            return None  # a repository the hub keeps, without such a pull request
        raise
    return _page_of(answer, repo, number)


def _waits(page: dict[str, Any]) -> bool:
    return page["outside"] is not None and page["outside"].get("waiting") is True


def _until(
    account: Account, org: str, page: dict[str, Any], done: Callable[[dict[str, Any]], bool], seconds: float
) -> dict[str, Any]:
    """The page read again until `done` holds or `seconds` passed."""
    ends = CLOCK() + seconds
    while not done(page) and CLOCK() < ends:
        SLEEP(POLL_S)
        page = _read(account, org, str(page["repo"]), int(page["number"])) or page
    return page


@dataclass(frozen=True)
class Own:
    """The person's own connected GitHub account; `number` None when this tool cannot open its record."""

    number: int | None


def own_account(account: Account) -> Own | None:
    """The GitHub account of the person's sealed record, None without a record of an account they connected
    themselves: the operator's account is not theirs, and the executor opens it for no act
    (`credentials.acting.opened_for_approval`)."""
    record = creds.fetch_record(account, "github")
    if record is None:
        return None
    try:
        _version, _header, body = creds.opened_body(account, "github", record)
    except creds.Unverifiable:
        return Own(None)
    if body.get("source") == "operator":
        return None
    number = body.get("user_id")
    return Own(number if isinstance(number, int) and not isinstance(number, bool) else None)


def name_account(account: Account) -> Own | None:
    """Tell the hub its number (`own_account`); nothing is named where there is none."""
    own = own_account(account)
    if own is not None and own.number is not None:
        account.call("PUT", ACCOUNT, {"account_id": own.number})
    return own


def prove(account: Account) -> bool:
    """Have the central executor ask GitHub whose account is connected (module docstring); False when nothing came of
    it, which the hub's page then says (`account_unconfirmed`)."""
    try:
        device, keys, _can = devicereq.serving_device(account, None, "person_act")
    except PlatformError as error:
        if error.code == "no_device":
            return False
        raise
    prepared = devicereq.submit(account, (device, keys), "credential.check", {"kind": "github"})
    ended = devicereq.wait(account, prepared, PROVE_WAIT_S, frozenset({"done", "failed"}))
    return ended.get("valid") is True


def _because(found: dict[str, Any], reason: str) -> dict[str, Any]:
    """The page with why no right of the person is known."""
    return {**found, "right": {**found["right"], "reason": reason}}


def _proven(account: Account, asked: list[tuple[str, dict[str, Any]]]) -> tuple[bool, list[tuple[str, dict[str, Any]]]]:
    """Whether the hub reads for this person, and the pages after the proof where it needed one: each pull request is
    named again then, so it waits for its read at once."""
    if not any(item["right"].get("reason") in UNPROVEN for _org, item in asked):
        return True, asked
    if name_account(account) is None:
        return False, [(org, _because(item, "account_unknown")) for org, item in asked]
    if not prove(account):
        return False, [(org, _because(item, "account_unconfirmed")) for org, item in asked]
    return True, [(org, _ask_read(account, org, str(item["repo"]), int(item["number"])) or item) for org, item in asked]


def page(account: Account, orgs: Iterable[str], repo: str, number: int) -> tuple[str, dict[str, Any]] | None:
    """The organization and the page of the pull request (module docstring, "The facts"): of the first organization that
    keeps it, else of the first whose GitHub connection reads it; None where none names it at all."""
    asked: list[tuple[str, dict[str, Any]]] = []
    for org in orgs:
        kept = _read(account, org, repo, number)
        if kept is not None and kept["outside"] is None:
            return org, _with_right(account, org, kept)
        named = _ask_read(account, org, repo, number)
        if named is not None:
            asked.append((org, named))
    if not asked:
        return None
    proven, asked = _proven(account, asked)
    if not proven:
        return asked[0]
    found = [(org, _until(account, org, item, lambda now: not _waits(now), READ_WAIT_S)) for org, item in asked]
    return next((item for item in found if item[1]["outside"].get("outcome") == "read"), found[0])


def _refused(found: dict[str, Any], reason: str) -> dict[str, Any]:
    """The page with every act refused for `reason`."""
    acts = [{**item, "refusal": reason} for item in found["acts"] if isinstance(item, dict)]
    return {**_because(found, reason), "acts": acts}


def _with_right(account: Account, org: str, found: dict[str, Any]) -> dict[str, Any]:
    """The page of a kept pull request once the hub knows the person's account and its right, as far as that comes in
    time. Without an account of their own every act is refused here, whatever number the hub still holds: the executor
    would refuse it after the person confirmed it. One whose record this tool cannot open is the one the hub holds;
    while it holds none, the central executor names it (`prove`)."""
    own = own_account(account)
    if own is None:
        return _refused(found, "account_unknown")
    held = found["right"].get("account_id")
    if held is None or own.number not in (None, held):
        if own.number is not None:
            account.call("PUT", ACCOUNT, {"account_id": own.number})
        elif not prove(account):
            return _refused(found, "account_unconfirmed")
        found = _read(account, org, str(found["repo"]), int(found["number"])) or found
    return _until(account, org, found, lambda now: now["right"].get("reason") != "right_unread", RIGHT_WAIT_S)


def _result(ref: str, outcome: str, *codes: str, **fields: Any) -> dict[str, Any]:
    blockers = [{"code": code, "text": text_of(code)} for code in codes] or None
    return {"pull": ref, "outcome": outcome, "merge_sha": None, "own_account": True, "blockers": blockers, **fields}


def unread(found: dict[str, Any]) -> str | None:
    """Why the page holds no facts of the pull request, None when it does."""
    if found.get("state") is not None:
        return None
    reason = found["right"].get("reason")
    return str(reason) if reason in UNPROVEN else READ_ENDS.get(found["outside"].get("outcome"), "pull_unread")


def _refusal(error: PlatformError) -> str:
    """The code of a refusal of the hub that says nothing was ordered, or `no_device`, before the hub was asked at all;
    anything else is raised."""
    if error.code == "no_device":
        return error.code
    reason = error.detail.get("reason") or error.fields.get("reason") or error.fields.get("hub_error")
    if error.code != "hub_refused" or reason not in TEXTS:
        raise error
    refusals.settled(error)  # the outcome names it (`named`), or the order goes once more with what the hub named
    return str(reason)


DONE = {
    "merge": "merged",
    "ready": "ready",
    "approve": "approved",
    "close": "closed",
    "reopen": "reopened",
    "rerun": "rerun",
    "dispatch": "started",
}
"""The outcome of each act GitHub took."""
UNDER_WAY = frozenset({*DONE.values(), "released", "handed", "pending"})
"""The outcomes of an act that came about, or that the hub or the person took and that waits by design (`pending`,
`handed`): the answer says which."""


def named(result: dict[str, Any], act: str, *, part: bool = False) -> dict[str, Any]:
    """The result of `act` with an entry in `refused` when it did not come about (`blocked`, `failed`, `cancelled`) or
    nobody knows (`unclear`); `part`: other acts of the same command did."""
    outcome = result["outcome"]
    if outcome not in UNDER_WAY:
        codes = [item["code"] for item in result.get("blockers") or []]
        step = ACT_UNCLEAR if outcome == "unclear" else ACT_BLOCKED
        why = PlatformError("hub_refused", reason=codes[0] if codes else outcome, outcome=outcome, next=step)
        (refusals.refuse if part else refusals.not_done)(act, why, pull=result["pull"])
    return result


def _full(account: Account) -> bool:
    """Whether the executor will take this agent's own signature: one verified log of its person names the agent's full
    access, and none names it a session's or says it is revoked (the executor's rule,
    `agent_runner.github.person_act._full`)."""
    states = [log.state for log in account.user_logs()]
    members = [found for state in states if (found := state.member(account.agent_id)) is not None]
    if any(found.access == agent_format.ACCESS_SESSION for found in members):
        return False
    for state in states:
        try:
            require_full_agent(state, state.org, account.user_id, account.agent_id, states)
        except CryptoError:
            continue
        return True
    return False


def _reachable(account: Account) -> bool:
    """Whether a central executor is there that takes the person's own signature, which every version does."""
    try:
        devicereq.serving_device(account, None, "person_act")
    except PlatformError as error:
        if error.code == "no_device":
            return False
        raise
    return True


def _signed(account: Account, order: dict[str, Any]) -> dict[str, Any] | None:
    """The act sealed to the central executor and signed by this agent (module docstring, "Who signs it"); None where
    the person signs it, `no_device` where nobody's signature reaches an executor."""
    own = account.identity is None
    if own and not _full(account):
        return None
    try:
        # the person's own signature every executor takes
        device, keys, _can = devicereq.serving_device(account, None, "person_act", feature=SIGNS if own else None)
    except PlatformError as error:
        if own and error.code == "no_device" and _reachable(account):
            return None
        raise
    act = {name: value for name, value in order.items() if name != "account_id"}
    return devicereq.sealed(account, (device, keys), KIND, {**dict.fromkeys(SEALED), **act})[1]


def _ordered(account: Account, org: str, order: dict[str, Any], given: list[str]) -> dict[str, Any]:
    """Order the act past exactly the conditions `given`, signed by this agent or else by the person; the act as the
    hub made it."""
    path, sent = ACTS.format(org=segment(org)), {**order, "passed_over": given}
    request = _signed(account, order)
    try:
        made = account.call("POST", path, {**sent, "request": request}).get("act")
    except PlatformError as error:
        if request is None or error.fields.get("hub_error") not in ASKS_PERSON:
            raise
        refusals.again(error)
        made = account.call("POST", path, {**sent, "request": None}).get("act")
    if not isinstance(made, dict) or not isinstance(made.get("id"), str) or not isinstance(made.get("state"), str):
        raise unverified("response_invalid")
    return made


def _order(
    account: Account, org: str, found: dict[str, Any], act: str, given: list[str], *, method: str | None
) -> dict[str, Any]:
    order = {
        "act": act,
        "repo": found["repo"],
        "number": found["number"],
        "base": found["base"],
        "head_sha": found["head_sha"],
        **({} if method is None else {"method": method}),
        **({} if act not in READIES or found.get("node_id") is None else {"node_id": found["node_id"]}),
        "account_id": found["right"].get("account_id"),
    }
    return _ordered(account, org, order, given)


def _methods(result: dict[str, Any], allowed: object) -> dict[str, Any]:
    """The refusal of a merge method with the ones the repository allows, as the hub names them."""
    if not isinstance(allowed, list) or not allowed:
        return result
    names = [str(name) for name in allowed]
    text = f"The repository does not allow this merge method. It allows: {', '.join(names)} (--method)."
    return {**result, "blockers": [{"code": METHOD_REFUSED, "text": text}], "allowed_methods": names}


def _made(found: dict[str, Any], ident: str) -> dict[str, Any]:
    """The act on the page; one the newest ones no longer list still counts as waiting."""
    listed = (item for item in found["newest"] if isinstance(item, dict) and item.get("id") == ident)
    return next(listed, {"state": "waiting"})


def _undone(made: dict[str, Any]) -> tuple[str, ...]:
    """The outcome of an act GitHub did not take, or not yet, and its code: `pending`, `failed` or `unclear`."""
    if made["state"] == "waiting":
        return ("pending",)
    code = str(made.get("outcome"))
    return ("unclear" if code in UNCLEAR else "failed", code)


SHOWS: dict[str, tuple[str, object]] = {
    "merge": ("state", "merged"),
    "ready": ("draft", False),
    "close": ("state", "closed"),
    "reopen": ("state", "open"),
}
"""What the hub's own read shows once GitHub took the act; it shows no approval."""


def _shows(found: dict[str, Any], act: str, head: str) -> bool:
    """The hub's own read shows what the act did, at exactly the head it named."""
    name, value = SHOWS[act]
    return found.get("head_sha") == head and found[name] == value


def give(
    account: Account, org: str, found: dict[str, Any], act: str, *, method: str | None = None, wait: int
) -> dict[str, Any]:
    """Order `act` on the pull request of `found` (`page`) for the person and report what came of it (module docstring):
    the word of `DONE`, `blocked` with why nothing was ordered, `failed` with GitHub's or the executor's refusal,
    `unclear` or `pending`. Whatever did not come about is no success of the command (`named`)."""
    return named(_given(account, org, found, act, method=method, wait=wait), act)


def _given(
    account: Account, org: str, found: dict[str, Any], act: str, *, method: str | None, wait: int
) -> dict[str, Any]:
    ref = f"{found['repo']}#{found['number']}"
    why = unread(found)
    offered = next((item for item in found["acts"] if isinstance(item, dict) and item.get("act") == act), None)
    if why is not None or offered is None:
        return _shown(_result(ref, "blocked", why or "pull_unread"))
    if offered.get("refusal") is not None:
        return _shown(_result(ref, "blocked", str(offered["refusal"])))
    outside = found["outside"] or {}
    if act == "merge":
        method = method or outside.get("method") or METHOD
        if outside.get("methods") and method not in outside["methods"]:
            return _shown(_methods(_result(ref, "blocked", METHOD_REFUSED), outside["methods"]))
    given = [str(code) for code in offered.get("conditions") or []]
    if act == "merge" and method in (outside.get("ruled") or []):  # a hub from before names none
        given.append(METHOD_RULED)
    head = str(found["head_sha"])
    try:
        made = _order(account, org, found, act, given, method=method)
    except PlatformError as error:
        refused = _result(ref, "blocked", _refusal(error))
        return _shown(_methods(refused, error.detail.get("allowed_methods")))
    ident = str(made["id"])
    now = _until(account, org, found, lambda item: _made(item, ident)["state"] != "waiting", wait)
    ended = _made(now, ident)
    fields: dict[str, Any] = {"act_id": ident, "head_sha": head, "passed_over": given}
    if ended["state"] != "done":
        return _shown(_result(ref, *_undone(ended), **fields))
    if act in SHOWS:
        seen = _until(account, org, now, lambda item: _shows(item, act, head), min(wait, SEEN_WAIT_S))
        fields["verified"] = _shows(seen, act, head)
    return _shown(_result(ref, DONE[act], **fields))


def _shown(result: dict[str, Any]) -> dict[str, Any]:
    """The result with its lines."""
    head = f"{result['outcome']}: {result['pull']}"
    lines = [f"  - {item['code']}: {item['text']}" for item in result["blockers"] or []]
    passed = result.get("passed_over")
    if result["outcome"] in DONE.values():
        head += " with your GitHub account"
        if passed:
            lines.append(f"  - passed over: {', '.join(passed)}")
        if result.get("verified") is False:
            lines.append("  ! GitHub took it, but the hub's own read does not show it yet: look at the pull request.")
    elif result["outcome"] == "pending":
        head += " (given, not written yet; the pull request's page shows what came of it)"
    return {**result, "lines": [head, *lines]}


# --- a re-run and a start ---


def _ordered_run(
    account: Account, org: str, body: dict[str, Any], given: list[str]
) -> tuple[dict[str, Any], list[str]]:
    """The act and what it passes over. The hub alone knows what holds a run: its first refusal names it, and the order
    goes once more with it."""
    try:
        return _ordered(account, org, body, given), given
    except PlatformError as error:
        present = error.detail.get("open_conditions")
        if _refusal(error) != "conditions_changed" or not isinstance(present, list) or not present:
            raise
    given = [str(code) for code in present]
    return _ordered(account, org, body, given), given


def rerun(account: Account, org: str, repo: str, run: int, *, every: bool, kept: bool, wait: int) -> dict[str, Any]:
    """Re-run the failed jobs of a run, or with `every` all of them, with the person's own account (`run_act`). In a
    repository the hub does not keep it knows neither the run nor the right (`run_unread`); GitHub judges both."""
    body = {"act": "rerun", "repo": repo, "run_id": run, **({} if every else {"failed_only": True})}
    given = [] if kept else [RUN_UNREAD]
    return run_act(account, org, body, given, {"run_id": run}, name=f"{repo} run {run}", wait=wait)


def start(account: Account, org: str, repo: str, workflow: str, branch: str, *, wait: int) -> dict[str, Any]:
    """Start a workflow on a branch with the person's own account (`run_act`)."""
    named_by = {"workflow": workflow, "branch": branch}
    body = {"act": "dispatch", "repo": repo, **named_by}
    return run_act(account, org, body, [], named_by, name=f"{repo} {workflow} on {branch}", wait=wait)


def run_act(
    account: Account, org: str, body: dict[str, Any], given: list[str], shown: dict[str, Any], *, name: str, wait: int
) -> dict[str, Any]:
    """Order the act `body` on a run or a workflow for the person, past `given` and what the hub names beside it, and
    report it: the word of `DONE`, `blocked`, `failed`, `unclear` or `pending`, with the fields `shown`."""

    def answer(outcome: str, *codes: str, **fields: Any) -> dict[str, Any]:
        blockers = [{"code": code, "text": text_of(code)} for code in codes] or None
        facts = {"pull": name, "repo": body["repo"], **shown, "own_account": True, "merge_sha": None}
        return named(_shown({**facts, "outcome": outcome, "blockers": blockers, **fields}), body["act"])

    own = name_account(account)
    if own is None:
        return answer("blocked", "account_unknown")
    if own.number is None:  # the hub shows no account beside a run, and the act is ordered for exactly one
        return answer("blocked", "account_unopened")
    try:
        made, given = _ordered_run(account, org, {**body, "account_id": own.number}, given)
    except PlatformError as error:
        return answer("blocked", _refusal(error))
    path = ACT.format(org=segment(org), act=segment(str(made["id"])))
    ends = CLOCK() + wait
    while made["state"] == "waiting" and CLOCK() < ends:
        SLEEP(POLL_S)
        found = account.call("GET", path).get("act")
        made = found if isinstance(found, dict) and isinstance(found.get("state"), str) else made
    fields: dict[str, Any] = {"act_id": str(made["id"]), "passed_over": given}
    if made["state"] == "done":
        return answer(DONE[body["act"]], **fields)
    return answer(*_undone(made), **fields)
