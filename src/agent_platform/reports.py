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
days up to 43 workgroups, 3 at 1,000, 1 at 2,000). The tool reads at most `PAGES_MAX` pages of one report, the first
included - every day of the longest sprint (366 days) while a page holds at least 19 days, up to 209 workgroups.
Where the hub's pages are shorter still, the answer says so plainly: `complete` false, `next_from` the first day
missing and `continue` the command that reads on from there; a complete answer has `complete` true.

**Joined figures.** A joined report says what one page over all the days read would say. A sprint's figures are the
state now, the same on every page. A topic's are joined (`_topic_joined`): created against resolved sums `created`
and `resolved` over the pages (`net` their difference) and carries `created_sum` and `resolved_sum` on from page to
page; the cumulative flow's `open` is that of the last begun day read, and every begun day holds a band for every
status that any page holds (count 0 where its page had none), in the hub's order. A page of more statuses than the hub
keeps folds the rest into its band `other` (`agent_hub.reports.view`, "Cumulative flow"); on the days of such a page a
status the page left out has count null - its tasks are in that page's `other` -, and `other` is 0 on the days of a
page that folded none. An incomplete answer covers the days read.

**Snapshots.** Every page is a request of its own and so a snapshot of its own of the hub's projection: a change the
hub's job projects between two pages shows from the later page on, the days of the earlier page keep the state they
were read in, and a joined sprint's figures are those of the last page. The difference stays within the lag each page
names (`projected_at`, `current`; `agent_hub.reports.view`, "Freshness"); the joined answer names those of the last
page. The tool joins the pages as they come and asks for no common snapshot - the hub has none across requests.

**Rebuilding.** While the hub's projection is being built - before its job first stood at the head of the audit
chain, and from `agent-hub reports-reset` until it stands there again - every page answers `rebuilding` true and no
figures (`agent_hub.reports.view`, "Rebuilding"). The tool then answers that page alone, whichever page of the report
it was: `rebuilding` true, `complete` false and `continue` the same command to run again later; it joins no figures
of earlier pages to it. Every answer names `rebuilding`.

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
"""The most pages of one report read, the first included (module docstring, "Pages"): 20 pages of at least 19 days
hold the longest sprint (366 days)."""
WINDOW_DEFAULT = 30
"""The days of a topic's report without `--from` and `--to` (`agent_hub.reports.view.WINDOW_DEFAULT`)."""
SPRINT_KINDS = ("burndown", "burnup")
CATEGORIES = ("todo", "inProgress", "completed")
"""The order of the cumulative flow's bands (`agent_hub.reports.projection.CATEGORIES`); the band `OTHER` comes last."""
OTHER = "other"
"""The category of the band of the statuses a page of the cumulative flow folds (`agent_hub.reports.view.OTHER`)."""


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise unverified("response_invalid")
    return value


def _path(org: str, *parts: str) -> str:
    return "/".join((f"/v1/orgs/{segment(uuid_argument(org))}", *parts))


def _get(account: Account, path: str, params: dict[str, str | None]) -> dict[str, Any]:
    query = {name: value for name, value in params.items() if value is not None}
    return _object(_object(account.call("GET", path + ("?" + urlencode(query) if query else ""))).get("report"))


def _pages(account: Account, path: str, first: dict[str, Any], params: dict[str, str | None]) -> list[dict[str, Any]]:
    """The pages of a report from its `first` page on, at most `PAGES_MAX` in all (module docstring, "Pages"); every
    following page is asked with `params` and the `next_from` of the page before."""
    pages = [first]
    while len(pages) < PAGES_MAX:
        following = pages[-1].get("next_from")
        if not isinstance(following, str) or _rebuilding(pages[-1]):
            break
        pages.append(_get(account, path, {**params, "from": following}))
    return pages


def _rebuilding(page: dict[str, Any]) -> bool:
    return page.get("rebuilding") is True


def _rebuilt(pages: list[dict[str, Any]], tz: str, org: str, command: str) -> dict[str, Any] | None:
    """The answer while the hub's projection is being built, None otherwise (module docstring, "Rebuilding")."""
    found = [page for page in pages if _rebuilding(page)]
    if not found:
        return None
    return {"org_id": org, "tz": tz, "rebuilding": True, "complete": False, "continue": command, "report": found[0]}


def _completeness(pages: list[dict[str, Any]], command: str) -> dict[str, Any]:
    """`complete`, and for an incomplete answer `continue`: `command` (without `--from`) from the first day missing."""
    following = pages[-1].get("next_from")
    if not isinstance(following, str):
        return {"complete": True}
    return {"complete": False, "continue": f"{command} --from {following}"}


def _days(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_object(day) for page in pages for day in page.get("days") or []]


def _joined(pages: list[dict[str, Any]], days: list[dict[str, Any]]) -> dict[str, Any]:
    """One report of `pages`: the last page's fields, every day, the first page's `from`."""
    return {**pages[-1], "days": days, "from": pages[0].get("from"), "next_from": pages[-1].get("next_from")}


def _count(value: Any) -> int:
    return value if isinstance(value, int) else 0


def _band_order(band: dict[str, Any]) -> tuple[int, str]:
    category = band.get("category")
    return (CATEGORIES.index(category) if category in CATEGORIES else len(CATEGORIES)), str(band.get("status_id") or "")


def _topic_joined(pages: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """The pages of a topic's report joined so that they say what one page over all their days would say (module
    docstring, "Joined figures")."""
    days = _days(pages)
    if name == "created-resolved":
        created = resolved = 0
        joined_days = []
        for page in pages:
            carried = (created, resolved)
            for item in page.get("days") or []:
                day = _object(item)
                if day.get("created_sum") is not None:
                    day = {
                        **day,
                        "created_sum": _count(day["created_sum"]) + carried[0],
                        "resolved_sum": _count(day.get("resolved_sum")) + carried[1],
                    }
                joined_days.append(day)
            figures = _object(page.get("figures") or {})
            created += _count(figures.get("created"))
            resolved += _count(figures.get("resolved"))
        return {
            **_joined(pages, joined_days),
            "figures": {"created": created, "resolved": resolved, "net": created - resolved},
        }
    # the cumulative flow: the bands of every page, and `open` of the last begun day
    seen = {
        (band.get("category"), band.get("status_id")): band
        for day in days
        for band in (_object(item) for item in day.get("bands") or [])
    }
    keys = sorted(seen, key=lambda key: _band_order(seen[key]))
    joined_days = []
    for day in days:
        if day.get("bands") is None:
            joined_days.append(day)
            continue
        counts = {(band.get("category"), band.get("status_id")): band.get("count") for band in day["bands"]}
        # a page that folded statuses into the band `other` holds the tasks of a status it left out there, not none
        folded = (OTHER, None) in counts
        bands = [
            {
                "category": key[0],
                "status_id": key[1],
                "count": None if folded and key not in counts else _count(counts.get(key)),
            }
            for key in keys
        ]
        joined_days.append({**day, "bands": bands})
    opens = [_object(page.get("figures") or {}).get("open") for page in pages]
    begun = [value for value in opens if value is not None]
    return {**_joined(pages, joined_days), "figures": {"open": begun[-1] if begun else None}}


def sprint_report(account: Account, org: str, sprint: str, kind: str, *, start: str | None = None) -> dict[str, Any]:
    """`report burndown` and `report burnup` (module docstring): the pages of the sprint's report, joined."""
    zone = querydays.machine_zone()
    path = _path(org, "sprints", segment(uuid_argument(sprint)), "reports", kind)
    command = f"agent-platform report {kind} --org {org} --sprint {sprint}"
    params: dict[str, str | None] = {"tz": zone, "from": start}
    pages = _pages(account, path, _get(account, path, params), params)
    again = command if start is None else f"{command} --from {start}"
    rebuilt = _rebuilt(pages, zone, org, again)
    if rebuilt is not None:
        return rebuilt
    joined = _joined(pages, _days(pages))
    return {"org_id": org, "tz": zone, "rebuilding": False, **_completeness(pages, command), "report": joined}


def velocity(
    account: Account, org: str, board: str, *, limit: str | None = None, before: str | None = None
) -> dict[str, Any]:
    """`report velocity` (module docstring)."""
    path = _path(org, "boards", segment(uuid_argument(board)), "reports", "velocity")
    page = _get(account, path, {"limit": limit, "before": before})
    return {"org_id": org, "rebuilding": _rebuilding(page), "report": page}


def topic_report(
    account: Account, org: str, topic: str, name: str, *, start: str | None = None, end: str | None = None
) -> dict[str, Any]:
    """`report flow` and `report created` (module docstring): the pages of the window, joined."""
    zone = querydays.machine_zone()
    path = _path(org, "topics", segment(uuid_argument(topic)), "reports", name)
    first = _get(account, path, {"tz": zone, "from": start, "to": end})
    short = "flow" if name == "cumulative-flow" else "created"
    base = f"agent-platform report {short} --org {org} --topic {topic}"
    asked = "".join(f" --{flag} {value}" for flag, value in (("from", start), ("to", end)) if value is not None)
    rebuilt = _rebuilt([first], zone, org, base + asked)
    if rebuilt is not None:
        return rebuilt
    # the window's last day: the one asked, or the end of the default window the hub chose
    last = end or (date.fromisoformat(str(first.get("from"))) + timedelta(days=WINDOW_DEFAULT - 1)).isoformat()
    pages = _pages(account, path, first, {"tz": zone, "from": None, "to": last})
    rebuilt = _rebuilt(pages, zone, org, base + asked)
    if rebuilt is not None:
        return rebuilt
    command = f"{base} --to {last}"
    joined = _topic_joined(pages, name)
    return {"org_id": org, "tz": zone, "rebuilding": False, **_completeness(pages, command), "report": joined}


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
