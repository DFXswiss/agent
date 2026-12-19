"""`pr merge`: an authorized person or their agent tells the hub to merge a pull request now, and the hub does it
(ADR-1822, on ADR-1660 and ADR-1433; the owner's order of 2026-12-19).

The hub alone decides and carries out every merge. This command only asks it and reports what it answered, in one
step: it reads the pull request as the hub keeps it (ADR-1137), asks the hub to merge exactly that head into exactly
that base (`POST /v1/workgroups/{wg}/merge-requests`, ADR-1660 section 2), follows the request until it ended or
`--wait` seconds passed, and answers either the merge commit or every blocker, one line each.

- **Who may.** The hub decides: a person with write rights in the workgroup and a merge grant of that repository and
  base (`merge grant-set`, set by a merge manager), never a session (`mode_needs_instruction`); the person's hosted
  orchestrator asks for its person (ADR-1528, ADR-1750). A refusal of the hub is a blocker line (`no_grant`,
  `forbidden`, `mode_needs_instruction`, `frozen`, ...), and nothing is merged.
- **What the hub checks.** At the current head, right before its single write: not a draft, the base is the
  integration branch, Review 1 and Review 2 of exactly the head without defects, the required checks green, no
  conflict, no protected path, the repository's and the workgroup's merge rules (ADR-1660 sections 4 and 5, ADR-1658).
  A refused request names every failing rule (`blockers`, ADR-1822); the tool prints them as the hub sent them.
- **Never a release.** `pr merge` never asks for `staging` or `main`: a pull request into a release base is reported
  as blocked (`release_base`) without a request; a release stays `merge request --release` under a release grant.
- **The workgroup.** `--wg`, else the workgroup of the task the hub links to the pull request (`task.id` of the hub's
  row, `GET /v1/tasks/{task}`); a pull request without a task is blocked (`no_task`).
- **Every ready one.** `pr merge --all --repo <owner>/<name>` asks for every open pull request of the repository the
  hub keeps, but drafts and release pull requests (reported as blocked from the hub's row, never asked), and reports
  `merged`, `blocked` and `pending` (still queued when `--wait` ended) per pull request.
- **Live requests.** A request of the same pull request that is still queued or running (`duplicate`) is followed
  instead of asked again.

The tool never calls GitHub, never merges and decides nothing (KONZEPT E-58): every line comes from the hub.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from agent_platform import mergerequests, pulls, sessions
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.pullstate import PULLS, Hub
from agent_runner.crypto.ids import uuid7

WAIT_DEFAULT = 600
WAIT_MAX = 3600
POLL_SECONDS = 5.0
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
"""The wait and the clock of the follow (tests replace them)."""

LOCAL_TEXTS = {
    "not_kept": "The hub keeps no such pull request of the repository for your organizations.",
    "not_open": "The pull request is not open.",
    "draft": "The pull request is a draft.",
    "release_base": "pr merge never merges into staging or main; a release is merge request --release.",
    "no_task": "The hub links the pull request to no task, and it merges only a pull request of a task.",
    "no_grant": "No merge grant covers you, this repository and this base (merge grant-set, by a merge manager).",
    "forbidden": "You have no write rights in the workgroup.",
    "mode_needs_instruction": "A session never asks for a merge; a person or their hosted orchestrator does.",
    "frozen": "The organization's merges are frozen (merge freeze).",
    "not_found": "The hub links the pull request to no task of this workgroup.",
    "stale_head": "The head moved while asking; ask again.",
    "base_mismatch": "The base changed while asking; ask again.",
}
"""One sentence per blocker the tool reports before a request exists: a fact of the hub's row, or the hub's refusal of
the request (ADR-1660 section 2). A refused request brings its own lines (`blockers`)."""


def _blocker(code: str) -> dict[str, str]:
    return {"code": code, "text": LOCAL_TEXTS.get(code, "The hub refused the request.")}


def _blocked(ref: str, codes: list[dict[str, str]], **fields: Any) -> dict[str, Any]:
    return {"pull": ref, "outcome": "blocked", "merge_sha": None, "blockers": codes, **fields}


def lines_of(result: dict[str, Any]) -> list[str]:
    """The answer in lines (module docstring): the merge commit, or one line per blocker, or that it still waits."""
    head = f"{result['outcome']}: {result['pull']}"
    if result["outcome"] == "merged":
        return [f"{head} -> {result['merge_sha']}"]
    if result["outcome"] == "pending":
        return [f"{head} (request {result.get('request_id')} still {result.get('state')}; merge show --follow)"]
    return [head, *(f"  - {item['code']}: {item['text']}" for item in result.get("blockers") or [])]


# --- the hub's row ---


def _orgs(account: Account, wg: str | None) -> list[str]:
    if wg is not None:
        return [find_org(account, uuid_argument(wg))]
    return [str(item.get("org_id")) for item in account.me().get("orgs", []) if isinstance(item, dict)]


def _org_of(hub: Hub, orgs: list[str], repo: str) -> str | None:
    """The first organization whose hub keeps the repository."""
    return next((org for org in orgs if repo.lower() in hub.repos(org)), None)


def _task_of(row: dict[str, Any]) -> str | None:
    task = row.get("task")
    found = task.get("id") if isinstance(task, dict) else None
    return found if isinstance(found, str) else None


class _Places:
    """The workgroup of each task, read once per command."""

    def __init__(self, account: Account, wg: str | None) -> None:
        self.account, self.wg = account, wg
        self.known: dict[str, str] = {}

    def of(self, row: dict[str, Any]) -> str | None:
        if self.wg is not None:
            return self.wg
        task = _task_of(row)
        if task is None:
            return None
        if task not in self.known:
            self.known[task] = str(sessions.task_row(self.account, task)["wg_id"])
        return self.known[task]


def _precheck(row: dict[str, Any]) -> str | None:
    """A blocker the hub's row states already, so no request is sent (module docstring)."""
    if row.get("state") != "open":
        return "not_open"
    if mergerequests.is_release(row.get("base")):
        return "release_base"
    if row.get("draft") is True:
        return "draft"
    return None


# --- one request ---


def _live(account: Account, wg: str, repo: str, number: int) -> dict[str, Any] | None:
    """The live request of the pull request in the workgroup's list, None without one."""
    for item in mergerequests.merge_list(account, wg)["requests"]:
        if item["repo"].lower() == repo.lower() and item["number"] == number and item["state"] in mergerequests.LIVE:
            return dict(item)
    return None


def _ask(account: Account, wg: str, ref: str, row: dict[str, Any]) -> dict[str, Any]:
    """Ask the hub for one merge of exactly the row's head into its base; the request, or the blocked result."""
    repo, number = str(row["repo"]), int(row["number"])
    body = {
        "repo": repo.lower(),
        "number": number,
        "base": row["base"],
        "head_sha": row["head_sha"],
        "idempotency_key": uuid7(),
    }
    try:
        answer = account.call("POST", f"/v1/workgroups/{segment(wg)}/merge-requests", body)
    except PlatformError as error:
        code, reason = error.fields.get("hub_error"), error.detail.get("reason")
        if error.code != "hub_refused" or not isinstance(code, str):
            raise
        if reason == "duplicate":
            live = _live(account, wg, repo, number)
            if live is not None:
                return {"request": live}
        return _blocked(ref, [_blocker(reason if isinstance(reason, str) else code)], wg_id=wg)
    found = mergerequests.request_of(answer.get("request", answer))
    if (found["repo"].lower(), found["number"], found["head_sha"]) != (repo.lower(), number, row["head_sha"]):
        raise unverified("response_invalid")
    return {"request": found}


def _settled(ref: str, wg: str, request: dict[str, Any]) -> dict[str, Any]:
    """The result of a request as the hub keeps it (module docstring)."""
    state = request["state"]
    fields = {"wg_id": wg, "request_id": request["id"], "state": state, "head_sha": request["head_sha"]}
    if state == "merged":
        return {"pull": ref, "outcome": "merged", "merge_sha": request["merge_sha"], "blockers": None, **fields}
    if state in mergerequests.LIVE:
        return {"pull": ref, "outcome": "pending", "merge_sha": None, "blockers": None, **fields}
    blockers = request.get("blockers")
    if blockers is not None and not (
        isinstance(blockers, list)
        and all(isinstance(item, dict) and mergerequests.CODE.fullmatch(str(item.get("code"))) for item in blockers)
        and all(isinstance(item.get("text"), str) for item in blockers)
    ):
        raise unverified("response_invalid")
    if not blockers:
        reason = request.get("reason") or state
        blockers = [{"code": reason, "text": f"The hub ended the request {state}."}]
    return {**_blocked(ref, blockers), "outcome": "blocked" if state == "refused" else state, **fields}


def _follow(account: Account, waiting: dict[str, tuple[str, str]], wait: int) -> dict[str, dict[str, Any]]:
    """Read the requests `{request_id: (wg, ref)}` from their workgroups' lists until each ended or `wait` passed."""
    ends = CLOCK() + wait
    found: dict[str, dict[str, Any]] = {}
    while True:
        for wg in dict.fromkeys(place for place, _ in waiting.values()):
            for item in mergerequests.merge_list(account, wg)["requests"]:
                if item["id"] in waiting:
                    found[item["id"]] = item
        live = [ident for ident in waiting if found.get(ident, {}).get("state", "queued") in mergerequests.LIVE]
        if not live or CLOCK() >= ends:
            return found
        SLEEP(POLL_SECONDS)


def _wait(wait: int | None) -> int:
    chosen = WAIT_DEFAULT if wait is None else wait
    if not 0 <= chosen <= WAIT_MAX:
        raise PlatformError("invalid_argument", reason="wait")
    return chosen


def _run(account: Account, places: _Places, items: list[tuple[str, dict[str, Any]]], wait: int) -> list[dict[str, Any]]:
    """Ask for every `(ref, row)` that the row does not block, follow the requests and report each pull request."""
    results: dict[str, dict[str, Any]] = {}
    waiting: dict[str, tuple[str, str]] = {}
    for ref, row in items:
        code = _precheck(row)
        wg = None if code is not None else places.of(row)
        if code is None and wg is None:
            code = "no_task"
        if code is not None or wg is None:
            results[ref] = _blocked(ref, [_blocker(code or "no_task")])
            continue
        asked = _ask(account, wg, ref, row)
        if "request" not in asked:
            results[ref] = asked
            continue
        request = asked["request"]
        results[ref] = _settled(ref, wg, request)
        if request["state"] in mergerequests.LIVE:
            waiting[request["id"]] = (wg, ref)
    if waiting and wait > 0:
        for ident, request in _follow(account, waiting, wait).items():
            wg, ref = waiting[ident]
            results[ref] = _settled(ref, wg, request)
    return [{**result, "lines": lines_of(result)} for result in results.values()]


def pr_merge(account: Account, ref: str, *, wg: str | None, wait: int | None) -> dict[str, Any]:
    """`pr merge <pull>`: ask the hub to merge one pull request now and report the merge commit or every blocker."""
    seconds = _wait(wait)
    repo, number = pulls.parse_ref(ref)
    shown = f"{repo}#{number}"
    hub = Hub(account)
    org = _org_of(hub, _orgs(account, wg), repo)
    row = None if org is None else hub.row(org, repo, number)
    if row is None:
        result = _blocked(shown, [_blocker("not_kept")])
        return {**result, "lines": lines_of(result)}
    [result] = _run(account, _Places(account, wg), [(shown, row)], seconds)
    return result


def _open_rows(account: Account, org: str, repo: str) -> list[dict[str, Any]]:
    """The open pull requests of the repository as the hub keeps them, page by page (`pullstate.Hub.rows`)."""
    found: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        query = {"repo": repo.lower(), "state": "open", **({"after": after} if after else {})}
        page = account.call("GET", f"{PULLS.format(org=segment(org))}?{urlencode(query)}")
        items = page.get("pulls")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise unverified("response_invalid")
        found.extend(item for item in items if str(item.get("repo", "")).lower() == repo.lower())
        following = page.get("next")
        if page.get("more") is not True or not isinstance(following, str) or following == after:
            return found
        after = following


def pr_merge_all(account: Account, repo: str, *, wg: str | None, wait: int | None) -> dict[str, Any]:
    """`pr merge --all --repo`: ask for every open pull request of the repository that is no draft and no release,
    and report merged, blocked and pending ones (module docstring)."""
    seconds = _wait(wait)
    if mergerequests.REPO.fullmatch(repo) is None:
        raise PlatformError("invalid_argument", reason="repo")
    hub = Hub(account)
    org = _org_of(hub, _orgs(account, wg), repo)
    if org is None:
        raise PlatformError("hub_refused", hub_error="not_found", reason="not_kept")
    rows = sorted(_open_rows(account, org, repo), key=lambda item: int(item.get("number", 0)))
    items = [(f"{repo.lower()}#{int(item['number'])}", item) for item in rows]
    results = _run(account, _Places(account, wg), items, seconds)
    groups = {name: [r for r in results if r["outcome"] == name] for name in ("merged", "blocked", "pending")}
    others = [r for r in results if r["outcome"] not in groups]
    return {
        "repo": repo.lower(),
        "org_id": org,
        **groups,
        "ended": others,
        "counts": {name: len(found) for name, found in {**groups, "ended": others}.items()},
        "lines": [line for result in results for line in result["lines"]],
    }


# --- the command ---


def _merge(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.all:
        if args.pull is not None or args.repo is None:
            raise PlatformError("invalid_argument", reason="all_needs_repo")
        return pr_merge_all(account, args.repo, wg=args.wg, wait=args.wait)
    if args.pull is None or args.repo is not None:
        raise PlatformError("invalid_argument", reason="pull_request")
    return pr_merge(account, args.pull, wg=args.wg, wait=args.wait)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks (the index is sealed; the state is the hub's own)")
    sub = tree.command(
        group,
        "merge",
        mergerequests.command(_merge),
        "tell the hub to merge a pull request now (or --all --repo: every ready one); the hub checks every condition at"
        " the current head and answers the merge commit or one line per blocker - never into staging or main",
        writes=True,
        example="agent-platform pr merge <owner>/<name>#<n>",
        words="mergen zusammenführen jetzt sofort alle bereit merge now ready all hub blocker blockiert",
        then="agent-platform merge list --wg <wg_id>",
    )
    sub.add_argument("pull", nargs="?", help=pulls.PULL_HELP)
    sub.add_argument("--all", action="store_true", help="every open pull request of --repo that is no draft")
    sub.add_argument("--repo", help="with --all: <owner>/<name>")
    sub.add_argument("--wg", help="the workgroup (default: the workgroup of the pull request's task)")
    sub.add_argument(
        "--wait", type=int, help=f"seconds to wait for the hub's merge, 0-{WAIT_MAX} (default {WAIT_DEFAULT})"
    )
