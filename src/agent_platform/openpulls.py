"""`pr list --open`: the open pull requests behind the counts of the page "Pull Requests" (ADR-1516 section 10,
contracts/changes/PULLS-OPEN-ROWS.md).

Every row comes from `GET /v1/orgs/{org}/pulls/open-all`, the read the page lists them with, whose rows one job of the
hub stores together with the page's figures. So the list holds what the count of the same filters counts, also pull
requests without a task, and the tool asks neither GitHub nor the sealed links.

The tool reads page after page (`PAGE` rows each) and adds what the hub cannot know or write: the person's name from the
member directory (names are sealed) and the link of the task's page. It works out no state. `total` is the hub's stored
figure for exactly these filters, null for a set of filters it stores none for; `count` is the number of the rows read.
Between two pages a pull request can come or go: each is listed once, and `count` and `total` can then differ by it."""

from __future__ import annotations

import argparse
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlencode

from agent_platform import tickets, weblinks
from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org

PAGE = 50
"""The rows of one page, the most the hub answers at once (`agent_hub.pulls.every.OPEN_ALL_MAX`)."""
FORM = "3"
"""The form of the answer in which a person counts over every workgroup the caller reads (`every.FORM`)."""
AGES = ("24h", "3d", "7d")
ALL, NONE = "all", "none"
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
REPOS_MAX = 20
"""The repositories one filter names at most (`agent_hub.pulls.every.REPOS_MAX`)."""
FILTERS = ("age", "person", "repo", "not_repo", "no_release")
"""The options that only `--open` knows (`refuse_without`)."""


def _invalid(reason: str) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason)


def _repos(names: Sequence[str] | None) -> str | None:
    """The repositories of a repeatable option as the hub takes them, None without one."""
    found = list(dict.fromkeys(name.strip() for name in names or ()))
    if any(REPO.fullmatch(name) is None for name in found) or len(found) > REPOS_MAX:
        raise _invalid("repo")
    return ",".join(found) or None


def _person(account: Account, args: argparse.Namespace) -> str | None:
    """`--person` as the hub takes it, None for everybody. Somebody who left the organization can still be the
    responsible person of an open pull request, so a user ID is not looked up."""
    if args.person in (None, ALL):
        return None
    if args.person == NONE:
        if args.wg is not None:
            raise _invalid("person_wg")  # a pull request of a workgroup has a responsible task
        return NONE
    return account.user_id if args.person == tickets.ME else uuid_argument(args.person)


def _query(account: Account, args: argparse.Namespace) -> dict[str, str]:
    """The filters of the command as the query of the hub."""
    asked = {
        "form": FORM,
        "limit": str(PAGE),
        "kind": "feature" if args.no_release else "all",
        "age": args.age,
        "person": _person(account, args),
        "wg": args.wg,
        "repo": _repos(args.repo),
        "not_repo": _repos(args.not_repo),
    }
    return {name: value for name, value in asked.items() if value is not None}


def _place(account: Account, args: argparse.Namespace) -> str:
    """The organization of `--wg` or `--org` (`no_org` for one the user does not belong to)."""
    if args.wg is not None:
        return find_org(account, uuid_argument(args.wg))
    org = uuid_argument(args.org)
    if org not in {str(item.get("org_id")) for item in account.me().get("orgs", []) if isinstance(item, dict)}:
        raise PlatformError("no_org")
    return org


def refuse_without(args: argparse.Namespace) -> None:
    """Refuse a filter of `--open` without it: the list of links would ignore it and answer more than was asked."""
    if any(getattr(args, name) for name in FILTERS):
        raise _invalid("open_only")


def pr_open(account: Account, args: argparse.Namespace) -> dict[str, Any]:
    """The rows of `pr list --open` (module docstring)."""
    if args.task is not None or any(
        (args.all, args.unknown, args.obligations, args.by_person, args.fresh, args.no_status)
    ):
        raise _invalid("open")
    org = _place(account, args)
    query = _query(account, args)
    rows: dict[str, dict[str, Any]] = {}
    after: str | None = None
    while True:
        page = {**query, **({} if after is None else {"after": after})}
        answer = account.call("GET", f"/v1/orgs/{segment(org)}/pulls/open-all?{urlencode(page)}")
        for row in rows_of(answer, "pulls"):
            rows[str(row.get("id"))] = row
        last, after = after, answer.get("next") if answer.get("more") is True else None
        if after is None:
            break
        if not isinstance(after, str) or after == last:
            raise unverified("response_invalid")
    names = tickets.person_names(account, org) if any(row.get("person_id") for row in rows.values()) else {}
    return {
        "org_id": org,
        "total": answer.get("total"),
        "count": len(rows),
        "page_size": PAGE,
        "uncounted": answer.get("uncounted"),
        "counted_at": answer.get("counted_at"),
        "pulls": [_shown(account, org, row, names) for row in rows.values()],
    }


def _shown(account: Account, org: str, row: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    """A row of the hub with the person's name and the link of the task; `person` and `task` are null without one."""
    person, task = row.get("person_id"), row.get("task")
    return {
        **{name: value for name, value in row.items() if name != "person_id"},
        "person": None if person is None else {"id": person, "name": names.get(str(person))},
        "task": {**task, "url": weblinks.task_url(account, org, task.get("id"))} if isinstance(task, dict) else None,
        "state_known": row.get("unknown_reason") is None,
    }


def add_options(sub: argparse.ArgumentParser) -> None:
    """The options of `pr list --open`."""
    sub.add_argument(
        "--open",
        action="store_true",
        help="instead of the links: every open pull request the page counts, also without a task, with its person,"
        " what holds it and who acts next (--org or --wg); the filters below narrow it",
    )
    sub.add_argument("--age", choices=AGES, help="with --open: open for longer than 24 hours, 3 days or 7 days")
    sub.add_argument(
        "--person", help="with --open: a user ID or me; none: without a responsible person; all: everybody (default)"
    )
    sub.add_argument("--repo", action="append", metavar="OWNER/NAME", help="with --open: only this one (repeatable)")
    sub.add_argument("--not-repo", action="append", metavar="OWNER/NAME", help="with --open: not this one (repeatable)")
    sub.add_argument("--no-release", action="store_true", help="with --open: without the release pull requests")
