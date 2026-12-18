"""Merge requests and merge policies in the agent tool (contracts/changes/HUB-MERGE-REQUESTS.md; the twin of the web
client's merge views): `merge target|request|list|show|withdraw` and `merge policies|policy-set|policy-end`.

The hub alone decides and carries out every merge (ADR-1433, ADR-1316). A person asks it to merge exactly one head of
one pull request; the tool never calls GitHub, never merges and computes no state, reason or right: it prints what the
hub answered (KONZEPT E-58).

- **The switch.** Every command asks the hub first (`features.merge_requests` of the signed `GET /v1/config`): while it
  is not true the command ends as `hub_refused` with `reason` `merge_requests_off`, before any other request.
- **The exact target.** `merge request` reads the hub's `merge_target` first and asks only when the `--base` and the
  full `--head` the person typed are exactly the hub's (else `hub_refused` with `reason` `target_moved` and the hub's
  `base` and `head_sha`), when a release route is confirmed with `--release` (and only then), and when the hub says the
  caller may ask (`may_request`; else `hub_refused` with the hub's `refusal` as `reason`). The hub checks all of it
  again and pins the request to that head: a request never follows a new head.
- **Refusals of the hub.** `409 target_moved` and `409 duplicate` keep their code as `reason` with the hub's facts
  (`base`, `head_sha`, or the open request's `request_id`); `403 grant_missing` is `reason` `no_grant`; every other
  refusal comes as it is (`forbidden`, `not_found`, `final`, `request_invalid`).
- **Live progress.** `merge show --follow` reads the request again every `FOLLOW_SECONDS` until it is final or
  `--timeout` seconds passed; it reads the hub only, never GitHub.
- **Policies.** Only a person with the separate right `org:merge_policy` sets or ends one; the hub refuses everyone
  else (`forbidden`) and the list's `can_manage` says whether the caller holds it. A policy names one workgroup, one
  repository, one base and its persons; a release route needs `--release`, and an `unattended` policy never covers one.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from agent_platform import pulls
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_runner.crypto.ids import is_uuid7

FEATURE = "merge_requests"
CONFIG = "/v1/config"
SWITCHED_OFF = "merge_requests_off"
ROUTES = ("feature", "release")
STATES = ("received", "queued", "checking", "merging", "merged", "denied", "withdrawn", "stale", "failed")
FINAL = frozenset({"merged", "denied", "withdrawn", "stale", "failed"})
STEPS = ("authorized", "revalidated", "queued", "merging", "verified")
STEP_STATES = ("pending", "running", "done", "failed", "skipped")
EVENTS = (
    "requested",
    "confirmed",
    "queued",
    "revalidated",
    "denied",
    "withdrawn",
    "stale",
    "merging",
    "merged",
    "failed",
    "frozen",
    "unfrozen",
)
ACTORS = ("person", "policy", "hub")
PR_STATES = ("open", "closed", "merged")
KINDS = ("grant", "unattended")
LISTS = ("open", "ended")
PAGE = 50
FOLLOW_SECONDS = 5.0
FOLLOW_DEFAULT = 600
FOLLOW_MAX = 3600
SHA = re.compile(r"[0-9a-f]{40}")
CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")
REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,200}")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")

SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
"""The wait and the clock of `--follow` (tests replace them)."""


# --- the switch and the hub ---


def enabled(account: Account) -> bool:
    """Whether the hub has merge requests switched on: only its own `true` (module docstring)."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


Work = Callable[[Account, Any, Context], dict[str, Any]]


def command(work: Work) -> Work:
    """A command's work that asks the switch once, before any other request of it."""

    def run(account: Account, args: Any, context: Context) -> dict[str, Any]:
        if not enabled(account):
            raise PlatformError("hub_refused", reason=SWITCHED_OFF)
        return work(account, args, context)

    return run


def _detail_text(detail: dict[str, object], key: str, form: re.Pattern[str]) -> str | None:
    value = detail.get(key)
    return value if isinstance(value, str) and form.fullmatch(value) else None


def refusal(error: PlatformError) -> PlatformError:
    """A refusal of the hub in the tool's words (module docstring), else as it came."""
    code, detail, status = error.fields.get("hub_error"), error.detail, error.fields.get("status")
    if code == "target_moved":
        facts: dict[str, object] = {}
        base, head = _detail_text(detail, "base", BRANCH), _detail_text(detail, "head_sha", SHA)
        if base is not None:
            facts["base"] = base
        if head is not None:
            facts["head_sha"] = head
        return PlatformError("hub_refused", hub_error=code, status=status, reason="target_moved", **facts)
    if code == "duplicate":
        found = detail.get("id")
        extra = {"request_id": found} if isinstance(found, str) and is_uuid7(found) else {}
        return PlatformError("hub_refused", hub_error=code, status=status, reason="duplicate", **extra)
    if code == "grant_missing":
        return PlatformError("hub_refused", hub_error=code, status=status, reason="no_grant")
    return error


def call(account: Account, method: str, path: str, body: object | None = None) -> dict[str, Any]:
    """One request to a merge route, its refusal in the tool's words (`refusal`)."""
    try:
        return account.call(method, path, body)
    except PlatformError as error:
        raise refusal(error) from None


# --- the forms the hub serves (contracts/changes/HUB-MERGE-REQUESTS.md) ---


def _is_time(value: object) -> bool:
    return isinstance(value, str) and TIME.fullmatch(value) is not None


def _is_code(value: object) -> bool:
    return isinstance(value, str) and CODE.fullmatch(value) is not None


def _is_id(value: object) -> bool:
    return isinstance(value, str) and is_uuid7(value)


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _is_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= pulls.NUMBER_MAX


def _is_policy_ref(value: object) -> bool:
    if value is None:
        return True
    return (
        isinstance(value, dict)
        and set(value) == {"id", "version"}
        and _is_id(value["id"])
        and isinstance(value["version"], int)
        and not isinstance(value["version"], bool)
        and value["version"] >= 1
    )


TARGET_KEYS = frozenset(
    {
        "repo",
        "number",
        "base",
        "head_sha",
        "route",
        "pr_state",
        "draft",
        "read_at",
        "may_request",
        "refusal",
        "open_request",
    }
)


def target_of(answer: object) -> dict[str, Any]:
    """A `merge_target` as the hub serves it, else `response_invalid`."""
    if not isinstance(answer, dict) or set(answer) != TARGET_KEYS:
        raise unverified("response_invalid")
    ok = (
        isinstance(answer["repo"], str)
        and REPO.fullmatch(answer["repo"]) is not None
        and _is_number(answer["number"])
        and isinstance(answer["base"], str)
        and BRANCH.fullmatch(answer["base"]) is not None
        and _is_sha(answer["head_sha"])
        and answer["route"] in ROUTES
        and answer["pr_state"] in PR_STATES
        and isinstance(answer["draft"], bool)
        and _is_time(answer["read_at"])
        and isinstance(answer["may_request"], bool)
        and (answer["refusal"] is None or _is_code(answer["refusal"]))
        and (answer["open_request"] is None or _is_id(answer["open_request"]))
        # the hub names a refusal exactly when the caller may not ask
        and (answer["refusal"] is None) == answer["may_request"]
    )
    if not ok:
        raise unverified("response_invalid")
    return dict(answer)


def _reasons(value: object) -> bool:
    if not isinstance(value, list) or len(value) > 50:
        return False
    for item in value:
        if not isinstance(item, dict) or not set(item) <= {"code", "detail"} or not _is_code(item.get("code")):
            return False
        if "detail" in item and not _is_code(item["detail"]):
            return False
    return True


def _progress(value: object) -> bool:
    if not isinstance(value, list) or len(value) > len(STEPS):
        return False
    for item in value:
        if not isinstance(item, dict) or set(item) != {"step", "state", "at"}:
            return False
        if item["step"] not in STEPS or item["state"] not in STEP_STATES:
            return False
        if not (item["at"] is None or _is_time(item["at"])):
            return False
    return True


REQUEST_KEYS = frozenset(
    {
        "id",
        "wg_id",
        "repo",
        "number",
        "base",
        "head_sha",
        "route",
        "requested_by",
        "requested_at",
        "updated_at",
        "decided_by",
        "policy",
        "state",
        "reasons",
        "progress",
        "merged_sha",
        "can_withdraw",
    }
)


def request_of(answer: object) -> dict[str, Any]:
    """A `merge_request` as the hub serves it, else `response_invalid`."""
    if not isinstance(answer, dict) or set(answer) != REQUEST_KEYS:
        raise unverified("response_invalid")
    ok = (
        _is_id(answer["id"])
        and _is_id(answer["wg_id"])
        and isinstance(answer["repo"], str)
        and REPO.fullmatch(answer["repo"]) is not None
        and _is_number(answer["number"])
        and isinstance(answer["base"], str)
        and BRANCH.fullmatch(answer["base"]) is not None
        and _is_sha(answer["head_sha"])
        and answer["route"] in ROUTES
        and (answer["requested_by"] is None or _is_id(answer["requested_by"]))
        and _is_time(answer["requested_at"])
        and _is_time(answer["updated_at"])
        and answer["decided_by"] in ("person", "policy")
        and _is_policy_ref(answer["policy"])
        and answer["state"] in STATES
        and _reasons(answer["reasons"])
        and _progress(answer["progress"])
        and (answer["merged_sha"] is None or _is_sha(answer["merged_sha"]))
        and isinstance(answer["can_withdraw"], bool)
        # a policy's decision names its policy, a person's request names its person; only merged names a commit
        and ((answer["decided_by"] == "policy") == (answer["policy"] is not None and answer["requested_by"] is None))
        and ((answer["merged_sha"] is not None) == (answer["state"] == "merged"))
        and not (answer["state"] in FINAL and answer["can_withdraw"])
    )
    if not ok:
        raise unverified("response_invalid")
    return dict(answer)


EVENT_KEYS = frozenset({"at", "event", "actor_kind", "actor_id", "policy", "head_sha", "reason"})


def event_of(answer: object) -> dict[str, Any]:
    """A `merge_request_event` as the hub serves it, else `response_invalid`."""
    if not isinstance(answer, dict) or set(answer) != EVENT_KEYS:
        raise unverified("response_invalid")
    ok = (
        _is_time(answer["at"])
        and answer["event"] in EVENTS
        and answer["actor_kind"] in ACTORS
        and (answer["actor_id"] is None or _is_id(answer["actor_id"]))
        and (answer["actor_id"] is not None) == (answer["actor_kind"] == "person")
        and _is_policy_ref(answer["policy"])
        and _is_sha(answer["head_sha"])
        and (answer["reason"] is None or _is_code(answer["reason"]))
    )
    if not ok:
        raise unverified("response_invalid")
    return dict(answer)


POLICY_KEYS = frozenset(
    {
        "id",
        "version",
        "wg_id",
        "repo",
        "base",
        "kind",
        "persons",
        "release",
        "until",
        "set_by",
        "set_at",
        "ended_by",
        "ended_at",
    }
)


def policy_of(answer: object) -> dict[str, Any]:
    """A `merge_policy` as the hub serves it, else `response_invalid`."""
    if not isinstance(answer, dict) or set(answer) != POLICY_KEYS:
        raise unverified("response_invalid")
    persons = answer["persons"]
    ok = (
        _is_id(answer["id"])
        and _is_policy_ref({"id": answer["id"], "version": answer["version"]})
        and _is_id(answer["wg_id"])
        and isinstance(answer["repo"], str)
        and REPO.fullmatch(answer["repo"]) is not None
        and isinstance(answer["base"], str)
        and BRANCH.fullmatch(answer["base"]) is not None
        and answer["kind"] in KINDS
        and isinstance(persons, list)
        and 1 <= len(persons) <= 100
        and all(_is_id(person) for person in persons)
        and isinstance(answer["release"], bool)
        # an unattended policy never covers a release route
        and not (answer["kind"] == "unattended" and answer["release"])
        and (answer["until"] is None or _is_time(answer["until"]))
        and _is_id(answer["set_by"])
        and _is_time(answer["set_at"])
        and (answer["ended_by"] is None or _is_id(answer["ended_by"]))
        and (answer["ended_at"] is None or _is_time(answer["ended_at"]))
        and (answer["ended_by"] is None) == (answer["ended_at"] is None)
    )
    if not ok:
        raise unverified("response_invalid")
    return dict(answer)


# --- the work ---


def _wg(wg: str) -> str:
    if not is_uuid7(wg):
        raise PlatformError("invalid_argument", reason="wg")
    return wg


def _base(wg: str) -> str:
    return f"/v1/workgroups/{segment(_wg(wg))}"


def merge_target(account: Account, wg: str, ref: str) -> dict[str, Any]:
    """The exact target of the pull request as the hub holds it (`merge_target`)."""
    repo, number = pulls.parse_ref(ref)
    query = urlencode({"repo": repo, "number": number})
    return target_of(call(account, "GET", f"{_base(wg)}/merge-target?{query}"))


def merge_request(account: Account, wg: str, ref: str, *, base: str, head: str, release: bool) -> dict[str, Any]:
    """Ask the hub to merge exactly `head` of the pull request into `base` (module docstring, "The exact target")."""
    if BRANCH.fullmatch(base) is None:
        raise PlatformError("invalid_argument", reason="base")
    if SHA.fullmatch(head) is None:
        raise PlatformError("invalid_argument", reason="head")
    target = merge_target(account, wg, ref)
    if target["base"] != base or target["head_sha"] != head:
        raise PlatformError("hub_refused", reason="target_moved", base=target["base"], head_sha=target["head_sha"])
    if (target["route"] == "release") != release:
        reason = "release_unconfirmed" if release is False else "release_mismatch"
        raise PlatformError("invalid_argument", reason=reason, route=target["route"])
    if not target["may_request"]:
        raise PlatformError("hub_refused", reason=target["refusal"])
    body = {"repo": target["repo"], "number": target["number"], "base": base, "head_sha": head}
    answer = call(account, "POST", f"{_base(wg)}/merge-requests", body)
    return {"wg_id": wg, "merge_request": request_of(answer.get("merge_request"))}


def merge_list(
    account: Account, wg: str, *, state: str, ref: str | None, limit: int | None, cursor: str | None
) -> dict[str, Any]:
    """One page of the workgroup's merge requests, newest first."""
    if state not in LISTS:
        raise PlatformError("invalid_argument", reason="state")
    if limit is not None and not 1 <= limit <= PAGE:
        raise PlatformError("invalid_argument", reason="limit")
    query: dict[str, object] = {"state": state, "limit": limit or PAGE}
    if ref is not None:
        repo, number = pulls.parse_ref(ref)
        query.update({"repo": repo, "number": number})
    if cursor is not None:
        query["cursor"] = cursor
    answer = call(account, "GET", f"{_base(wg)}/merge-requests?{urlencode(query)}")
    items, after = answer.get("items"), answer.get("next_cursor")
    if set(answer) != {"items", "next_cursor"} or not isinstance(items, list):
        raise unverified("response_invalid")
    if not (after is None or (isinstance(after, str) and 0 < len(after) <= 200)):
        raise unverified("response_invalid")
    return {"wg_id": wg, "items": [request_of(item) for item in items], "next_cursor": after}


def _shown(account: Account, wg: str, request: str) -> dict[str, Any]:
    if not is_uuid7(request):
        raise PlatformError("invalid_argument", reason="request")
    answer = call(account, "GET", f"{_base(wg)}/merge-requests/{segment(request)}")
    history, cut = answer.get("history"), answer.get("history_cut")
    if set(answer) != {"merge_request", "history", "history_cut"} or not isinstance(history, list):
        raise unverified("response_invalid")
    if not isinstance(cut, bool) or len(history) > 200:
        raise unverified("response_invalid")
    found = request_of(answer["merge_request"])
    if found["id"] != request or found["wg_id"] != wg:
        raise unverified("response_invalid")
    return {"wg_id": wg, "merge_request": found, "history": [event_of(row) for row in history], "history_cut": cut}


def merge_show(account: Account, wg: str, request: str, follow: bool, timeout: int | None) -> dict[str, Any]:
    """The request with its decision history; with `follow` read again until final or `timeout` (module docstring)."""
    limit = FOLLOW_DEFAULT if timeout is None else timeout
    if not 1 <= limit <= FOLLOW_MAX or (timeout is not None and not follow):
        raise PlatformError("invalid_argument", reason="timeout")
    shown = _shown(account, wg, request)
    if not follow:
        return shown
    ends = CLOCK() + limit
    seen = [shown["merge_request"]["state"]]
    while shown["merge_request"]["state"] not in FINAL and CLOCK() < ends:
        SLEEP(FOLLOW_SECONDS)
        shown = _shown(account, wg, request)
        if shown["merge_request"]["state"] != seen[-1]:
            seen.append(shown["merge_request"]["state"])
    return {**shown, "followed": seen, "final": shown["merge_request"]["state"] in FINAL}


def merge_withdraw(account: Account, wg: str, request: str) -> dict[str, Any]:
    """Withdraw an open request (the requester, or a holder of `org:merge_policy`; the hub decides)."""
    if not is_uuid7(request):
        raise PlatformError("invalid_argument", reason="request")
    answer = call(account, "POST", f"{_base(wg)}/merge-requests/{segment(request)}/withdraw", {})
    return {"wg_id": wg, "merge_request": request_of(answer.get("merge_request"))}


def _org_policies(org: str) -> str:
    return f"/v1/orgs/{segment(org)}/merge-policies"


def merge_policies(account: Account, org: str, wg: str | None) -> dict[str, Any]:
    """The organization's merge policies (every open one and the newest ended ones) and `can_manage`."""
    if not is_uuid7(org) or (wg is not None and not is_uuid7(wg)):
        raise PlatformError("invalid_argument")
    path = _org_policies(org) + (f"?{urlencode({'wg': wg})}" if wg is not None else "")
    answer = call(account, "GET", path)
    found, cut, manage = answer.get("policies"), answer.get("cut"), answer.get("can_manage")
    if set(answer) != {"policies", "cut", "can_manage"} or not isinstance(found, list):
        raise unverified("response_invalid")
    if not isinstance(cut, bool) or not isinstance(manage, bool):
        raise unverified("response_invalid")
    return {"org_id": org, "policies": [policy_of(item) for item in found], "cut": cut, "can_manage": manage}


def merge_policy_set(
    account: Account,
    wg: str,
    *,
    repo: str,
    base: str,
    kind: str,
    persons: list[str],
    release: bool,
    until: str | None,
) -> dict[str, Any]:
    """Set a policy (`org:merge_policy` only; the hub refuses everyone else)."""
    if not is_uuid7(wg) or REPO.fullmatch(repo) is None or BRANCH.fullmatch(base) is None:
        raise PlatformError("invalid_argument")
    if kind not in KINDS:
        raise PlatformError("invalid_argument", reason="kind")
    chosen = list(dict.fromkeys(persons))
    if not chosen or len(chosen) > 100 or not all(is_uuid7(person) for person in chosen):
        raise PlatformError("invalid_argument", reason="persons")
    if kind == "unattended" and release:
        raise PlatformError("invalid_argument", reason="release_unattended")
    if until is not None and TIME.fullmatch(until) is None:
        raise PlatformError("invalid_argument", reason="until")
    org = find_org(account, wg)
    body: dict[str, Any] = {
        "wg_id": wg,
        "repo": repo,
        "base": base,
        "kind": kind,
        "persons": chosen,
        "release": release,
    }
    if until is not None:
        body["until"] = until
    answer = call(account, "POST", _org_policies(org), body)
    return {"org_id": org, "policy": policy_of(answer.get("policy"))}


def merge_policy_end(account: Account, org: str, policy: str) -> dict[str, Any]:
    """End a policy (`org:merge_policy` only); a policy is ended, never deleted (rule E-66)."""
    if not is_uuid7(org) or not is_uuid7(policy):
        raise PlatformError("invalid_argument")
    answer = call(account, "POST", f"{_org_policies(org)}/{segment(policy)}/end", {})
    return {"org_id": org, "policy": policy_of(answer.get("policy"))}


# --- the commands ---


def _target(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return {"wg_id": args.wg, "target": merge_target(account, args.wg, args.pull)}


def _request(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_request(account, args.wg, args.pull, base=args.base, head=args.head, release=args.release)


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_list(account, args.wg, state=args.state, ref=args.pull, limit=args.page_size, cursor=args.cursor)


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_show(account, args.wg, args.request, args.follow, args.timeout)


def _withdraw(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_withdraw(account, args.wg, args.request)


def _policies(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_policies(account, args.org, args.wg)


def _policy_set(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_policy_set(
        account,
        args.wg,
        repo=args.repo,
        base=args.base,
        kind=args.kind,
        persons=args.person or [],
        release=args.release,
        until=args.until,
    )


def _policy_end(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return merge_policy_end(account, args.org, args.policy)


HEAD_HELP = "the full 40-digit head you confirm; the hub merges exactly this head or nothing"


def register(tree: Tree) -> None:
    group = tree.group("merge", "merge requests to the hub and merge policies (the hub alone merges, never GitHub)")
    sub = tree.command(
        group,
        "target",
        command(_target),
        "the exact target of a pull request as the hub holds it: base, head, route, and whether you may ask",
        example="agent-platform merge target <owner>/<name>#<n> --wg <wg_id>",
        words="mergeziel ziel kopf basis merge target head base confirm bestätigen",
        then="agent-platform merge request <owner>/<name>#<n> --wg <wg_id> --base <base> --head <sha>",
    )
    sub.add_argument("pull", help=pulls.PULL_HELP)
    sub.add_argument("--wg", required=True)
    sub = tree.command(
        group,
        "request",
        command(_request),
        "ask the hub to merge exactly one head of a pull request; a release route needs --release",
        writes=True,
        example="agent-platform merge request <owner>/<name>#<n> --wg <wg_id> --base develop --head <sha>",
        words="mergeanfrage anfragen mergen zusammenführen merge request ask hub",
        then="agent-platform merge show <request_id> --wg <wg_id> --follow",
    )
    sub.add_argument("pull", help=pulls.PULL_HELP)
    sub.add_argument("--wg", required=True)
    sub.add_argument("--base", required=True, help="the base you confirm (as `merge target` shows it)")
    sub.add_argument("--head", required=True, help=HEAD_HELP)
    sub.add_argument("--release", action="store_true", help="confirm a release route (develop->staging, ->main)")
    sub = tree.command(
        group,
        "list",
        command(_list),
        "the merge requests of a workgroup, newest first (open, or --state ended)",
        example="agent-platform merge list --wg <wg_id>",
        words="mergeanfragen liste merge requests list",
        then="agent-platform merge show <request_id> --wg <wg_id>",
    )
    sub.add_argument("--wg", required=True)
    sub.add_argument("--state", default="open", choices=list(LISTS))
    sub.add_argument("--pull", help="only this pull request: " + pulls.PULL_HELP)
    sub.add_argument("--page-size", type=int, help=f"1-{PAGE}")
    sub.add_argument("--cursor", help="the next_cursor of the page before")
    sub = tree.command(
        group,
        "show",
        command(_show),
        "a merge request with its reasons, progress and decision history; --follow reads it again until final",
        example="agent-platform merge show <request_id> --wg <wg_id> --follow",
        words="mergeanfrage verlauf fortschritt gründe merge request history progress reasons follow",
        then="agent-platform merge withdraw <request_id> --wg <wg_id>",
    )
    sub.add_argument("request")
    sub.add_argument("--wg", required=True)
    sub.add_argument("--follow", action="store_true", help="read again every few seconds until final")
    sub.add_argument("--timeout", type=int, help=f"with --follow: seconds, 1-{FOLLOW_MAX} (default {FOLLOW_DEFAULT})")
    sub = tree.command(
        group,
        "withdraw",
        command(_withdraw),
        "withdraw an open merge request (its requester, or a person with the merge policy right)",
        writes=True,
        example="agent-platform merge withdraw <request_id> --wg <wg_id>",
        words="zurückziehen abbrechen mergeanfrage withdraw cancel merge request",
        then="agent-platform merge list --wg <wg_id> --state ended",
    )
    sub.add_argument("request")
    sub.add_argument("--wg", required=True)
    sub = tree.command(
        group,
        "policies",
        command(_policies),
        "the merge policies of an organization (who may ask, what merges unattended) and whether you may manage them",
        example="agent-platform merge policies --org <org_id>",
        words="mergeregeln richtlinien berechtigung merge policies grants unattended",
        then="agent-platform merge policy-set --wg <wg_id> --repo <owner>/<name> --base develop --kind grant"
        " --person <user_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--wg", help="only the policies of this workgroup")
    sub = tree.command(
        group,
        "policy-set",
        command(_policy_set),
        "set a merge policy for one workgroup, repository and base (the separate merge policy right only)",
        writes=True,
        example="agent-platform merge policy-set --wg <wg_id> --repo <owner>/<name> --base develop --kind grant"
        " --person <user_id>",
        words="mergeregel setzen berechtigen merge policy set grant unattended",
        then="agent-platform merge policies --org <org_id>",
    )
    sub.add_argument("--wg", required=True)
    sub.add_argument("--repo", required=True, help="owner/name")
    sub.add_argument("--base", required=True)
    sub.add_argument("--kind", required=True, choices=list(KINDS))
    sub.add_argument("--person", action="append", help="a person the policy names, repeatable")
    sub.add_argument("--release", action="store_true", help="cover the release route of this base (grant only)")
    sub.add_argument("--until", help="the end (YYYY-MM-DDTHH:MM:SS.mmmZ)")
    sub = tree.command(
        group,
        "policy-end",
        command(_policy_end),
        "end a merge policy (the separate merge policy right only); a policy is ended, never deleted",
        writes=True,
        example="agent-platform merge policy-end <policy_id> --org <org_id>",
        words="mergeregel beenden merge policy end revoke",
        then="agent-platform merge policies --org <org_id>",
    )
    sub.add_argument("policy")
    sub.add_argument("--org", required=True)
