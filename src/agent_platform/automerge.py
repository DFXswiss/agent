"""Auto-merge per task and per pull request (ADR-695 sections 1 and 10, contracts/changes/ADR-695.md): the agent tool's
side of the settings the hub decides on. Nothing here merges: the hub merges every finished pull request into `develop`
by default (ADR-695, owner decision of 2026-12-14) - since ADR-1276 only one whose head is in a class that changes
nothing in production, read only for a link left `inherit` while the task's mode is off, and since 2026-12-26 only one
that a task of an admin of the organization created (`not_admin` otherwise) -, a person sets a link `off`
to opt out, and the platform - never a session - merges, never a release (`staging`, `main`) and never a change of a
protected path.

- `task create --auto-merge` is the short form of `--mode auto_merge` (`with_auto_merge`): the working mode of the task.
- `pr auto-merge --task <task> --pr <owner/name#n | address | n> on|off|inherit [--approvals N] [--check NAME ...]
  [--quiet-minutes M]`: the setting of the task's link to the pull request (`PUT /v1/workgroups/{wg}/pr-links/{epoch}/
  {tag}/auto-merge`, `wg:write` or an admin of the organization) with the optional extra conditions of decision D1; the
  link is found as `pr show` finds it (its tag under every epoch the user holds of the task's workgroup), a bare number
  among the task's own links. `pr show` and `pr list` print the link's `auto_merge` as the hub serves it, and who or
  what holds it where it is not in effect (`auto_merge_held`, `pulls.open_row`).
- `wg auto-merge --wg <wg>`: the workgroup's switch and merge account (`GET /v1/workgroups/{wg}/auto-merge`);
  with `--on`/`--off`, `--identity <id>` or `--no-identity` the same route's `PUT` (an admin of the organization; the
  value not given stays as the hub has it).
- `wg merge-orders --wg <wg>`: the workgroup's merge orders (ADR-1433, `GET /v1/workgroups/{wg}/merge-orders`); with
  `--person <user> --repo <owner/name> [--base <branch>] [--until <time>]` an admin sets one (`POST`), with `--end <id>`
  ends one (`POST .../{id}/end`). The hub merges every covered pull request once its conditions hold; a session never
  sets an order and never merges.
- `pr merge-after --pr <pull> [review1|inherit]` and `task merge-after --task <task> [review1|inherit]`: whether an
  admin released the pull request, or every pull request the task created, to merge after a clean Review 1; with a value
  an admin sets it (`agent_platform.mergeafter`, ADR-1153).
"""

from __future__ import annotations

import argparse
from typing import Any

from agent_platform import mergeafter, pulls, tasks, weblinks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.pullstate import Hub
from agent_runner.crypto.ids import is_uuid7

MODE = "auto_merge"
RELEASE_KEYS = frozenset({"enabled", "identity_id", "set_by", "set_at"})
AFTER_HELP = "review1 (release it) or inherit (take it back: the next level decides); without it: shown"


def with_auto_merge(modes: list[str] | None, auto_merge: bool) -> list[str] | None:
    """The modes of `task create` with `--auto-merge` added once (the flag has no other effect)."""
    if not auto_merge:
        return modes
    chosen = list(modes or [])
    return chosen if MODE in chosen else [*chosen, MODE]


def conditions_of(approvals: int | None, checks: list[str] | None, quiet: int | None) -> dict[str, Any] | None:
    """The extra conditions of the options (D1), None when none is given; `invalid_argument` with `reason:
    conditions` out of the contract's ranges."""
    found: dict[str, Any] = {}
    if approvals is not None:
        found["github_approvals"] = approvals
    if checks:
        found["checks"] = list(dict.fromkeys(checks))
    if quiet is not None:
        found["quiet_minutes"] = quiet
    if not found:
        return None
    if not pulls.valid_conditions(found):
        raise PlatformError("invalid_argument", reason="conditions")
    return found


def _by_number(account: Account, org: str, wg: str, task: str, number: int) -> dict[str, Any]:
    """The task's own link of pull request `number` (a bare number names a link of the task, never another one)."""
    links, _skipped = pulls.wg_links(account, org, wg, task)
    found = [link for link in links if link["number"] == number]
    repos = sorted({str(link["repo"]) for link in found})
    if len(repos) > 1:
        raise PlatformError("invalid_argument", reason="ambiguous", repos=repos)
    if not found:
        raise PlatformError("pr_not_linked")
    return found[0]


def task_link(account: Account, task: str, ref: str) -> dict[str, Any]:
    """The link of `ref` to `task` (module docstring): `pr_not_linked` without one, `invalid_argument` with `reason:
    linked_elsewhere` (and the `tasks`) when the pull request is linked to other tasks only."""
    row = tasks.task_answer(account, task)["task"]
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    text = ref.strip()
    if text.isdigit():
        number = int(text)
        if not 1 <= number <= pulls.NUMBER_MAX:
            raise PlatformError("invalid_argument", reason="pull_request")
        return _by_number(account, org, wg, task, number)
    links = pulls.lookup(account, pulls.parse_ref(text), wg)
    mine = [link for link in links if link["task_id"] == task]
    if not mine:
        if links:
            raise PlatformError(
                "invalid_argument", reason="linked_elsewhere", tasks=sorted({str(link["task_id"]) for link in links})
            )
        raise PlatformError("pr_not_linked")
    return max(mine, key=lambda link: int(link["epoch"]))


def pr_auto_merge(
    account: Account, task: str, ref: str, setting: str, conditions: dict[str, Any] | None
) -> dict[str, Any]:
    """Set the auto-merge of the task's link to the pull request; the answer is the link's `auto_merge` as the hub
    decided it (`effective`, `state`, `reason`: KONZEPT E-58, the tool computes none of it)."""
    task = uuid_argument(task)
    if setting not in pulls.AUTO_MERGE_SETTINGS:
        raise PlatformError("invalid_argument", reason="setting")
    link = task_link(account, task, ref)
    target = f"/v1/workgroups/{segment(link['wg_id'])}/pr-links/{link['epoch']}/{segment(link['tag'])}/auto-merge"
    body: dict[str, Any] = {"setting": setting}
    if conditions is not None:
        body["conditions"] = conditions
    answer = account.call("PUT", target, body)
    if not pulls.valid_auto_merge(answer):
        raise unverified("response_invalid")
    pull = None if link["repo"] is None else (str(link["repo"]), int(link["number"]))
    return {
        "task_id": task,
        "url": weblinks.task_url(account, link.get("org_id"), task),
        "wg_id": link["wg_id"],
        "repo": link["repo"],
        "number": link["number"],
        "epoch": link["epoch"],
        "tag": link["tag"],
        "auto_merge": answer,
        "auto_merge_line": pulls.auto_merge_line(answer, pull=pull),
    }


def _release(answer: dict[str, Any]) -> dict[str, Any]:
    """The workgroup's switch as the hub serves it (`workgroup-auto-merge.response`), else `response_invalid`."""
    identity, by, at = answer.get("identity_id"), answer.get("set_by"), answer.get("set_at")
    if (
        set(answer) != RELEASE_KEYS
        or not isinstance(answer["enabled"], bool)
        or not (identity is None or isinstance(identity, str))
        or not (by is None or isinstance(by, str))
        or not (at is None or isinstance(at, str))
    ):
        raise unverified("response_invalid")
    return dict(answer)


def wg_auto_merge(
    account: Account, wg: str, enabled: bool | None, identity: str | None, no_identity: bool = False
) -> dict[str, Any]:
    """The workgroup's auto-merge switch and merge account: shown without a change, else set (module docstring)."""
    if not is_uuid7(wg) or (identity is not None and (no_identity or not is_uuid7(identity))):
        raise PlatformError("invalid_argument")
    target = f"/v1/workgroups/{segment(wg)}/auto-merge"
    if enabled is None and identity is None and not no_identity:
        return {"wg_id": wg, **_release(account.call("GET", target))}
    body: dict[str, Any] = {}
    if enabled is None or (identity is None and not no_identity):
        shown = _release(account.call("GET", target))
        body = {"enabled": shown["enabled"], "identity_id": shown["identity_id"]}
    if enabled is not None:
        body["enabled"] = enabled
    if no_identity or identity is not None:
        body["identity_id"] = identity
    return {"wg_id": wg, **_release(account.call("PUT", target, body))}


ORDER_KEYS = frozenset({"id", "person_id", "repo", "base", "until", "set_by", "set_at", "ended_by", "ended_at"})


def _order(answer: object) -> dict[str, Any]:
    """A merge order as the hub serves it (`objects.json#/$defs/merge_order`), else `response_invalid`."""
    if not isinstance(answer, dict) or set(answer) != ORDER_KEYS:
        raise unverified("response_invalid")
    texts = ("id", "person_id", "repo", "base", "set_by", "set_at")
    if not all(isinstance(answer[key], str) for key in texts):
        raise unverified("response_invalid")
    if not all(answer[key] is None or isinstance(answer[key], str) for key in ("until", "ended_by", "ended_at")):
        raise unverified("response_invalid")
    return dict(answer)


def wg_merge_orders(
    account: Account,
    wg: str,
    *,
    person: str | None = None,
    repo: str | None = None,
    base: str | None = None,
    until: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """The workgroup's merge orders (ADR-1433): listed without an option; `person` with `repo` (and optionally `base`,
    `until`) sets one, `end` ends one - an admin of the organization, never a session (the hub refuses it)."""
    setting = person is not None or repo is not None or base is not None or until is not None
    if not is_uuid7(wg) or (setting and (person is None or repo is None or end is not None)):
        raise PlatformError("invalid_argument")
    if (person is not None and not is_uuid7(person)) or (end is not None and not is_uuid7(end)):
        raise PlatformError("invalid_argument")
    target = f"/v1/workgroups/{segment(wg)}/merge-orders"
    if end is not None:
        return {"wg_id": wg, "order": _order(account.call("POST", f"{target}/{segment(end)}/end", {}))}
    if setting:
        body: dict[str, Any] = {"person_id": person, "repo": repo}
        if base is not None:
            body["base"] = base
        if until is not None:
            body["until"] = until
        return {"wg_id": wg, "order": _order(account.call("POST", target, body))}
    answer = account.call("GET", target)
    found = answer.get("orders") if isinstance(answer, dict) else None
    if not isinstance(found, list) or set(answer) != {"orders", "cut"} or not isinstance(answer["cut"], bool):
        raise unverified("response_invalid")
    # `cut`: the hub left out older ended orders (it answers every open one and the newest ended ones)
    return {"wg_id": wg, "orders": [_order(entry) for entry in found], "cut": answer["cut"]}


def pr_merge_after(account: Account, ref: str, setting: str | None, org: str | None = None) -> dict[str, Any]:
    """The release of one pull request, shown or set (`agent_platform.mergeafter`)."""
    repo, number = pulls.parse_ref(ref)
    mine = [str(item.get("org_id")) for item in account.me().get("orgs", []) if isinstance(item, dict)]
    if org is not None:
        org = uuid_argument(org)
        mine = [found for found in mine if found == org]
    if not mine:
        raise PlatformError("no_org")
    hub = Hub(account)
    place = mine[0] if len(mine) == 1 else next((o for o in mine if repo.lower() in hub.repos(o)), mine[0])
    answer = mergeafter.of_pull(account, place, repo, number, setting)
    return {"org_id": place, "merge_release": answer, "line": mergeafter.line(answer)}


def task_merge_after(account: Account, task: str, setting: str | None) -> dict[str, Any]:
    """The release of one task, shown or set (`agent_platform.mergeafter`)."""
    answer = mergeafter.of_task(account, uuid_argument(task), setting)
    return {"merge_release": answer, "line": mergeafter.task_line(answer)}


def _pr_after(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return pr_merge_after(account, args.pr, args.setting, args.org)


def _task_after(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return task_merge_after(account, args.task, args.setting)


def _orders(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return wg_merge_orders(
        account, args.wg, person=args.person, repo=args.repo, base=args.base, until=args.until, end=args.end
    )


def _pr(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    conditions = conditions_of(args.approvals, args.check, args.quiet_minutes)
    return pr_auto_merge(account, args.task, args.pr, args.setting, conditions)


def _wg(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    enabled = True if args.on else False if args.off else None
    return wg_auto_merge(account, args.wg, enabled, args.identity, args.no_identity)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks")
    sub = tree.command(
        group,
        "auto-merge",
        _pr,
        "auto-merge of a task's pull request: on, off (the opt-out) or inherit (the default: merged once finished),"
        " with optional extra conditions; the platform merges once the hub's conditions hold, never a release into"
        " staging or main and never a protected path",
        writes=True,
        example="agent-platform pr auto-merge --task <task_id> --pr <owner>/<name>#<n> on",
        words="automerge automatisch mergen zusammenführen selbst pullrequest bedingungen auto merge self-merge"
        " conditions",
        then="agent-platform pr show <owner>/<name>#<n>",
    )
    sub.add_argument(
        "setting", choices=list(pulls.AUTO_MERGE_SETTINGS), help="on, off (the opt-out), or inherit (the default)"
    )
    sub.add_argument("--task", required=True, help="the task the pull request is linked to")
    sub.add_argument("--pr", required=True, help=f"{pulls.PULL_HELP}, or the number of one of the task's links")
    sub.add_argument("--approvals", type=int, help="extra condition: GitHub approvals of the head (0-10)")
    sub.add_argument("--check", action="append", help="extra condition: a check or status that must pass, repeatable")
    sub.add_argument("--quiet-minutes", type=int, help="extra condition: minutes since the last push (0-1440)")
    sub = tree.command(
        group,
        "merge-after",
        _pr_after,
        "whether this pull request merges after a clean Review 1 with Review 2 following the merge, and by whose word:"
        " shown, released (review1) or taken back (inherit) by an admin of the organization; never into staging or"
        " main",
        writes=True,
        example="agent-platform pr merge-after --pr <owner>/<name>#<n> review1",
        words="merge freigeben freigabe release review 1 ohne review 2 warten einzelner pullrequest admin inherit"
        " zurücknehmen",
        then="agent-platform pr show <owner>/<name>#<n>",
    )
    sub.add_argument("setting", nargs="?", choices=mergeafter.SETTINGS, help=AFTER_HELP)
    sub.add_argument("--pr", required=True, help=pulls.PULL_HELP)
    sub.add_argument("--org", help="the organization (default: the first of yours whose hub keeps the repository)")
    sub = tree.command(
        tree.group("task", "tasks (sealed and opened on this computer)"),
        "merge-after",
        _task_after,
        "whether every pull request the task created merges after a clean Review 1 with Review 2 following the merge:"
        " shown, released (review1) or taken back (inherit) by an admin of the organization",
        writes=True,
        example="agent-platform task merge-after --task <task_id> review1",
        words="merge freigeben freigabe release review 1 ohne review 2 warten aufgabe alle pullrequests admin inherit"
        " zurücknehmen",
        then="agent-platform pr list --task <task_id>",
    )
    sub.add_argument("setting", nargs="?", choices=mergeafter.SETTINGS, help=AFTER_HELP)
    sub.add_argument("--task", required=True, help="the task whose pull requests it holds for, now and later")
    group = tree.group("wg", "workgroups")
    sub = tree.command(
        group,
        "auto-merge",
        _wg,
        "the workgroup's auto-merge switch and merge account (shown; set by admins of the organization)",
        writes=True,
        example="agent-platform wg auto-merge --wg <wg_id>",
        words="automerge schalter arbeitsgruppe mergekonto auto merge switch merge account",
        then="agent-platform pr auto-merge --task <task_id> --pr <owner>/<name>#<n> on",
    )
    sub.add_argument("--wg", required=True)
    switch = sub.add_mutually_exclusive_group()
    switch.add_argument("--on", action="store_true", help="switch auto-merge on for the workgroup (admins)")
    switch.add_argument("--off", action="store_true", help="stop every auto-merge of the workgroup at once (admins)")
    account = sub.add_mutually_exclusive_group()
    account.add_argument("--identity", help="the merge account: a company account's identity ID (`github accounts`)")
    account.add_argument("--no-identity", action="store_true", help="remove the merge account (nothing merges)")
    sub = tree.command(
        group,
        "merge-orders",
        _orders,
        "the workgroup's merge orders (shown; set and ended by admins of the organization, never by a session): the hub"
        " merges every pull request of a person in a repository into develop once both reviews and the checks pass",
        writes=True,
        example="agent-platform wg merge-orders --wg <wg_id> --person <user_id> --repo <owner>/<name>",
        words="mergeauftrag zentral merge order hub mergen alle pull requests einer person merge orders",
        then="agent-platform wg merge-orders --wg <wg_id>",
    )
    sub.add_argument("--wg", required=True)
    sub.add_argument("--person", help="set an order: the person whose tasks' pull requests the hub merges")
    sub.add_argument("--repo", help="set an order: the repository, owner/name")
    sub.add_argument("--base", help="set an order: the base (default develop; never staging or main)")
    sub.add_argument("--until", help="set an order: pull requests opened before this time (YYYY-MM-DDTHH:MM:SS.mmmZ)")
    sub.add_argument("--end", help="end the order with this ID")
