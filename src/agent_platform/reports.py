"""The five reports in the agent tool (ADR-906 section 7; work package WM-12): `report burndown`, `report burnup`,
`report velocity`, `report flow` and `report created`.

Every command belongs to work management and asks the hub's switch first (`agent_platform.work`). Every figure is the
hub's (`agent_hub.reports.view`), computed from its projections of the audit rows over the tasks you read; this tool
computes none and sends the time zone of this machine (`agent_platform.querydays.machine_zone`), so the days of a report
are the days of this machine.

- **`report burndown`** and **`report burnup`** answer a sprint's report over all its days: the hub's pages are read
  one after the other (`next_from`) and joined; `--from` starts at a later day of the sprint.
- **`report velocity`** answers the closed sprints of a board, newest first, `--limit` per page (1 to 20, default 7)
  before the sprint number `--before`, and the hub's `next_before`.
- **`report flow`** (cumulative flow) and **`report created`** (created against resolved) answer a topic's days from
  `--from` to `--to` (at most 92 days; without both the last 30 days of this machine), likewise joined from the hub's
  pages.

**Pages.** The hub's page is shorter the more workgroups of the scope you read (`agent_hub.reports.view.page_days`: 92
days up to 43 workgroups, 3 at 1,000, 1 at 2,000). The tool reads at most `PAGES_MAX` pages of one report - every
day of the longest sprint (366 days) while a page holds at least 19 days, up to 209 workgroups. Where the hub's pages
are shorter still, the answer says so plainly: `complete` false, `next_from` the first day missing and `continue` the
command that reads on from there; a complete answer has `complete` true. The figures of a joined report are those of
its last page (the topic's sums then start at that page's first day, as the hub computes them per page).

The hub's refusals keep their form (`hub_refused` with `hub_error`).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

from agent_platform import querydays, work
from agent_platform.account import Account, unverified
from agent_platform.commands import Tree
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment

PAGES_MAX = 20
"""The most pages of one report read (module docstring, "Pages"): 20 pages of at least 19 days hold the longest sprint
(366 days)."""
WINDOW_DEFAULT = 30
"""The days of a topic's report without `--from` and `--to` (`agent_hub.reports.view.WINDOW_DEFAULT`)."""
SPRINT_KINDS = ("burndown", "burnup")


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise unverified("response_invalid")
    return value


def _path(org: str, *parts: str) -> str:
    return "/".join((f"/v1/orgs/{segment(uuid_argument(org))}", *parts))


def _get(account: Account, path: str, params: dict[str, str | None]) -> dict[str, Any]:
    query = {name: value for name, value in params.items() if value is not None}
    return _object(_object(account.call("GET", path + ("?" + urlencode(query) if query else ""))).get("report"))


def _joined(
    account: Account, path: str, params: dict[str, str | None], command: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """`(report, completeness)`: the pages of a report from `params` on, at most `PAGES_MAX`, joined (module docstring,
    "Pages"); `command` is the command that reads on, without `--from`."""
    first = found = _get(account, path, params)
    days = list(found.get("days") or [])
    for _ in range(PAGES_MAX - 1):
        following = found.get("next_from")
        if not isinstance(following, str):
            break
        found = _get(account, path, {**params, "from": following})
        days += list(found.get("days") or [])
    following = found.get("next_from")
    report = {**found, "days": days, "from": first.get("from"), "next_from": following}
    if not isinstance(following, str):
        return report, {"complete": True}
    return report, {"complete": False, "continue": f"{command} --from {following}"}


def sprint_report(account: Account, org: str, sprint: str, kind: str, *, start: str | None = None) -> dict[str, Any]:
    """`report burndown` and `report burnup` (module docstring): the pages of the sprint's report, joined."""
    zone = querydays.machine_zone()
    path = _path(org, "sprints", segment(uuid_argument(sprint)), "reports", kind)
    command = f"agent-platform report {kind} --org {org} --sprint {sprint}"
    report, completeness = _joined(account, path, {"tz": zone, "from": start}, command)
    return {"org_id": org, "tz": zone, **completeness, "report": report}


def velocity(
    account: Account, org: str, board: str, *, limit: str | None = None, before: str | None = None
) -> dict[str, Any]:
    """`report velocity` (module docstring)."""
    path = _path(org, "boards", segment(uuid_argument(board)), "reports", "velocity")
    return {"org_id": org, "report": _get(account, path, {"limit": limit, "before": before})}


def topic_report(
    account: Account, org: str, topic: str, name: str, *, start: str | None = None, end: str | None = None
) -> dict[str, Any]:
    """`report flow` and `report created` (module docstring): the pages of the window, joined."""
    zone = querydays.machine_zone()
    path = _path(org, "topics", segment(uuid_argument(topic)), "reports", name)
    first = _get(account, path, {"tz": zone, "from": start, "to": end})
    following = first.get("next_from")
    if not isinstance(following, str):
        return {"org_id": org, "tz": zone, "complete": True, "report": first}
    # the window's last day: the one asked, or the end of the default window the hub chose
    last = end or (date.fromisoformat(str(first.get("from"))) + timedelta(days=WINDOW_DEFAULT - 1)).isoformat()
    short = "flow" if name == "cumulative-flow" else "created"
    command = f"agent-platform report {short} --org {org} --topic {topic} --to {last}"
    rest, completeness = _joined(account, path, {"tz": zone, "from": following, "to": last}, command)
    report = {**rest, "days": [*(first.get("days") or []), *rest["days"]], "from": first.get("from")}
    return {"org_id": org, "tz": zone, **completeness, "report": report}


def _command(tree: Tree, group: Any, name: str, run: Any, text: str, **options: Any) -> Any:
    return tree.command(group, name, Account.reading(work.command(run)), text, **options)


def register(tree: Tree) -> None:
    reports = tree.group("report", "the reports of a sprint, a board and a topic (work management)")
    for kind, text in (
        ("burndown", "the burndown of a sprint: per day what is left, and the ideal line"),
        ("burnup", "the burnup of a sprint: per day its scope and what is done"),
    ):
        sub = _command(
            tree,
            reports,
            kind,
            lambda account, args, _context, kind=kind: sprint_report(
                account, args.org, args.sprint, kind, start=args.start
            ),
            text,
            example=f"agent-platform report {kind} --org <org_id> --sprint <sprint_id>",
            words=f"report {kind} bericht sprint diagramm chart",
            then="agent-platform sprint show --org <org_id> --sprint <sprint_id>",
        )
        sub.add_argument("--org", required=True)
        sub.add_argument("--sprint", required=True)
        sub.add_argument("--from", dest="start", help="a later first day of the sprint, YYYY-MM-DD")
    sub = _command(
        tree,
        reports,
        "velocity",
        lambda account, args, _context: velocity(account, args.org, args.board, limit=args.limit, before=args.before),
        "the velocity of a board: per closed sprint what it held at its start and what was done",
        example="agent-platform report velocity --org <org_id> --board <board_id>",
        words="report velocity geschwindigkeit bericht sprints",
        then="agent-platform sprint list --org <org_id> --board <board_id> --state closed",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--board", required=True)
    sub.add_argument("--limit", help="1 to 20 closed sprints, default 7")
    sub.add_argument("--before", help="the next_before of the page before")
    for name, route, text, window in (
        (
            "flow",
            "cumulative-flow",
            "the cumulative flow of a topic: per day its tasks per status",
            " --from 2026-11-01 --to 2026-11-30",
        ),
        (
            "created",
            "created-resolved",
            "created against resolved of a topic: per day the tasks that came and went",
            "",
        ),
    ):
        sub = _command(
            tree,
            reports,
            name,
            lambda account, args, _context, route=route: topic_report(
                account, args.org, args.topic, route, start=args.start, end=args.end
            ),
            text,
            example=f"agent-platform report {name} --org <org_id> --topic <topic_id>{window}",
            words=f"report {name} {route} bericht thema topic",
            then="agent-platform task overview --org <org_id>",
        )
        sub.add_argument("--org", required=True)
        sub.add_argument("--topic", required=True)
        sub.add_argument("--from", dest="start", help="the first day, YYYY-MM-DD (with --to)")
        sub.add_argument("--to", dest="end", help="the last day, YYYY-MM-DD, at most 91 days after --from")
