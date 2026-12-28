"""An act of the person on GitHub through their own account, from the command line (ADR-3726; the twin of
`web/src/core/personacts/acts.ts`): `pr ready`, `pr merge`, `merge target` and `merge request` use it for a repository
the hub does not keep, and `pr ready` and `pr merge` with `--own-account` for every other one.

The tool never calls GitHub, signs no act and decides nothing (KONZEPT E-58):

- **The facts** (`page`): what the hub keeps of the pull request for this person, their right on GitHub and what holds
  each act (`GET /v1/orgs/{org}/person-acts`). A repository the hub does not keep it reads once in the background after
  `POST /v1/orgs/{org}/person-pulls`; the tool waits for that read at most `READ_WAIT_S`.
- **The account.** While the hub does not know the person's GitHub account, the tool names its number from the person's
  own sealed record (`PUT /v1/me/github-account`). The number gives no right: the hub reads the right of that account at
  GitHub, and the central executor compares it with the record it opens itself.
- **The order** (`give`): the act with the base, the head and every open condition the page names
  (`POST /v1/orgs/{org}/person-acts` with `request` null). It is a step of the person: the hub shows them exactly this
  act, their browser signs it with the confirmation, and only then the same request goes through. A local agent and the
  hosted orchestrator ask alike; an agent acting as a session is refused (`mode_needs_instruction`).
- **The outcome.** The tool reads the page until the act ended. A merge or a Ready that GitHub took is `verified` once
  the hub's own read of the pull request shows it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlencode

from agent_platform import creds
from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.hub import segment

ACTS = "/v1/orgs/{org}/person-acts"
PULLS = "/v1/orgs/{org}/person-pulls"
ACCOUNT = "/v1/me/github-account"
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
        "The hub does not keep this repository, so nothing merges into its main, master or staging here: merge into its"
        " integration branch (develop) instead; a release into those bases is merged on github.com."
    ),
    "release_approval_required": "A release of this repository goes with its own approval, on the pull request's page.",
    "account_unknown": "Connect your GitHub account first (agent-platform github connect, or Settings).",
    "right_unread": "The hub has not read your right on GitHub yet; run the command again in two minutes.",
    "right_missing": "GitHub does not give your account the right to do this.",
    "not_open": "The pull request is not open.",
    "not_draft": "The pull request is no draft: nothing to take out of draft.",
    "not_mergeable": "The pull request conflicts with its base.",
    "facts_missing": "The hub has not read everything of the pull request yet; run the command again in a minute.",
    "stale_head": "The head of the pull request moved; run the command again for the new head.",
    "base_mismatch": "The base of the pull request changed.",
    "conditions_changed": "More is open than you were shown; run the command again to confirm the new list.",
    "human_only": (
        "The hub takes this act only with your confirmation by passkey in the browser; without a passkey, give it on"
        " the pull request's page."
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
    """The hub's page in the form the tool reads, else `response_invalid`."""
    if (
        not isinstance(answer, dict)
        or (answer.get("repo"), answer.get("number")) != (repo.lower(), number)
        or not isinstance(answer.get("right"), dict)
        or not isinstance(answer.get("acts"), list)
        or not isinstance(answer.get("newest"), list)
        or not isinstance(answer.get("outside"), dict | None)
    ):
        raise unverified("response_invalid")
    return answer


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


def name_account(account: Account) -> bool:
    """Tell the hub the number of the person's GitHub account from their sealed record; False without such a record."""
    record = creds.fetch_record(account, "github")
    if record is None:
        return False
    try:
        _version, _header, body = creds.opened_body(account, "github", record)
    except creds.Unverifiable:
        return False
    number = body.get("user_id")
    if type(number) is not int:
        return False
    account.call("PUT", ACCOUNT, {"account_id": number})
    return True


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
    found = [(org, _until(account, org, item, lambda now: not _waits(now), READ_WAIT_S)) for org, item in asked]
    if not found:
        return None
    org, best = next((item for item in found if item[1]["outside"].get("outcome") == "read"), found[0])
    return org, _with_right(account, org, best)


def _with_right(account: Account, org: str, found: dict[str, Any]) -> dict[str, Any]:
    """The page once the hub knows the person's account and its right, as far as that comes in time."""
    if found["right"].get("reason") == "account_unknown":
        if not name_account(account):
            return found
        found = _read(account, org, str(found["repo"]), int(found["number"])) or found
    if found["outside"] is not None:
        return _until(account, org, found, lambda now: not _waits(now), READ_WAIT_S)
    return _until(account, org, found, lambda now: now["right"].get("reason") != "right_unread", RIGHT_WAIT_S)


def _result(ref: str, outcome: str, *codes: str, **fields: Any) -> dict[str, Any]:
    blockers = [{"code": code, "text": text_of(code)} for code in codes] or None
    return {"pull": ref, "outcome": outcome, "merge_sha": None, "own_account": True, "blockers": blockers, **fields}


def unread(found: dict[str, Any]) -> str | None:
    """Why the page holds no facts of the pull request, None when it does."""
    return None if found.get("state") is not None else READ_ENDS.get(found["outside"].get("outcome"), "pull_unread")


def _refusal(error: PlatformError) -> str:
    """The code of a refusal of the hub that says nothing was ordered; anything else is raised."""
    reason = error.detail.get("reason") or error.fields.get("reason") or error.fields.get("hub_error")
    if error.code != "hub_refused" or reason not in TEXTS:
        raise error
    return str(reason)


def _order(account: Account, org: str, found: dict[str, Any], act: str, given: list[str], method: str | None) -> Any:
    body = {
        "act": act,
        "repo": found["repo"],
        "number": found["number"],
        "base": found["base"],
        "head_sha": found["head_sha"],
        **({} if method is None else {"method": method}),
        "passed_over": given,
        "request": None,
    }
    made = account.call("POST", ACTS.format(org=segment(org)), body).get("act")
    if not isinstance(made, dict) or not isinstance(made.get("id"), str) or not isinstance(made.get("state"), str):
        raise unverified("response_invalid")
    return made


def _made(found: dict[str, Any], ident: str) -> dict[str, Any]:
    """The act on the page; one the newest ones no longer list still counts as waiting."""
    listed = (item for item in found["newest"] if isinstance(item, dict) and item.get("id") == ident)
    return next(listed, {"state": "waiting"})


def _shows(found: dict[str, Any], act: str, head: str) -> bool:
    """The hub's own read shows what the act did, at exactly the head it named."""
    return found.get("head_sha") == head and (found["state"] == "merged" if act == "merge" else found["draft"] is False)


def give(
    account: Account, org: str, found: dict[str, Any], act: str, *, method: str | None = None, wait: int
) -> dict[str, Any]:
    """Have the person give `act` (`merge` or `ready`) on the pull request of `found` (`page`) and report what came of
    it (module docstring): `merged` or `ready`, `blocked` with why nothing was ordered, `failed` with GitHub's or the
    executor's refusal, `unclear` or `pending`."""
    ref = f"{found['repo']}#{found['number']}"
    why = unread(found)
    offered = next((item for item in found["acts"] if isinstance(item, dict) and item.get("act") == act), None)
    if why is not None or offered is None:
        return _shown(_result(ref, "blocked", why or "pull_unread"))
    if offered.get("refusal") is not None:
        return _shown(_result(ref, "blocked", str(offered["refusal"])))
    given = [str(code) for code in offered.get("conditions") or []]
    head = str(found["head_sha"])
    try:
        made = _order(account, org, found, act, given, method)
    except PlatformError as error:
        return _shown(_result(ref, "blocked", _refusal(error)))
    ident = str(made["id"])
    now = _until(account, org, found, lambda item: _made(item, ident)["state"] != "waiting", wait)
    ended = _made(now, ident)
    fields = {"act_id": ident, "head_sha": head, "passed_over": given}
    if ended["state"] == "waiting":
        return _shown(_result(ref, "pending", **fields))
    if ended["state"] != "done":
        code = str(ended.get("outcome"))
        return _shown(_result(ref, "unclear" if code in UNCLEAR else "failed", code, **fields))
    seen = _until(account, org, now, lambda item: _shows(item, act, head), min(wait, SEEN_WAIT_S))
    done = "merged" if act == "merge" else "ready"
    return _shown(_result(ref, done, **fields, verified=_shows(seen, act, head)))


def _shown(result: dict[str, Any]) -> dict[str, Any]:
    """The result with its lines."""
    head = f"{result['outcome']}: {result['pull']}"
    lines = [f"  - {item['code']}: {item['text']}" for item in result["blockers"] or []]
    passed = result.get("passed_over")
    if result["outcome"] in ("merged", "ready"):
        head += " with your GitHub account"
        if passed:
            lines.append(f"  - passed over: {', '.join(passed)}")
        if not result["verified"]:
            lines.append("  ! GitHub took it, but the hub's own read does not show it yet: look at the pull request.")
    elif result["outcome"] == "pending":
        head += " (given, not written yet; the pull request's page shows what came of it)"
    return {**result, "lines": [head, *lines]}
