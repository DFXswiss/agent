"""Commands for the pages that had only the raw signed call (ADR-4749 section 4, the actions without a number;
11-agent-access.md section 8.4): each action of these rows of the parity matrix has a command of its own, which checks
its options before anything is sent, names what it asks for and follows the pages of a list.

- `orchestrator show`: the user's hosted orchestrator with the `status` the hub computes (`GET /v1/me/orchestrator`,
  row hosted-orchestrator-open; twin of `web/src/core/agents/hosted.ts`).
- `task sessions --task`: every session of a task, newest first, with the total (`GET /v1/tasks/{task}/sessions`, row
  task-sessions-all; `web/src/core/tasks/sessions.ts`).
- `task ci-runs --task`: the runs of the platform's own checks of a task with the checks that wait
  (`GET /v1/tasks/{task}/ci-runs`, row task-ci-runs; `web/src/core/ci/runs.ts`).
- `pulls counts|list|history|all|states --org`: the overview of the open pull requests (`GET
  /v1/orgs/{org}/pulls/open-counts`, `open-list`, `open-history`, `open-all` and `states`, row open-pulls;
  `web/src/core/repos/openCounts.ts`, `openHistory.ts`, `openAll.ts`, `web/src/core/pulls/hubState.ts`).
- `pulls overview show|set --org`: the repositories of that overview (`GET` and `PUT /v1/orgs/{org}/pull-overview`,
  row pull-overview-setting). `set` takes the whole list, one `owner/name` each, checked and without a repeated one
  before it is sent, as the page checks its lines; `--clear` stores the empty list.
- `github owner show|entries --org --owner`: the overview of a GitHub owner and its full lists (`GET
  /v1/orgs/{org}/github/{owner}` and `/entries`, row github-owner; `web/src/core/github/owner.ts`).
- `pr records <pull> --org` and `pr findings --org --record`: the platform's records of one pull request and the
  findings of one record (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` and `GET
  /v1/orgs/{org}/records/{record}/findings`, row pr-records; `web/src/core/records/api.ts`).

An option outside what the hub's contract takes is `invalid_argument` and nothing is sent. An answer without its list
is `response_invalid`, never an empty list. `--all` follows the hub's cursor: the rows of every page in one list, the
other fields of the first page and the cursor of the last one; a cursor that does not move is `response_invalid`, and
after `MAX_PAGES` pages the answer keeps the hub's cursor, so nothing is cut without a word (`pages` names how many
were read). No command of this module gives an agent a right: the hub judges every request by the key that signed it,
as for the raw call.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from agent_platform import pulls as pull_refs
from agent_platform.account import Account, unverified
from agent_platform.commands import Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_runner.crypto.ids import is_uuid7

MAX_PAGES = 50
"""The most pages one `--all` reads."""
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
CURSOR_RE = re.compile(r"[A-Za-z0-9_-]{1,256}")
PERSON_RE = re.compile(r"none|hidden")
MAX_OVERVIEW = 50
"""The most repositories of the overview's setting (`api/org-pull-overview-put.request.json`)."""
AGES = ("24h", "3d", "7d")
ALL_AGES = ("day", "week", "month", *AGES)
KINDS = ("feature", "release", "all")
STATES = ("draft", "conflict", "red", "review_defects", "review_missing", "waiting", "ready", "review")
NEXTS = ("session", "person", "author", "merge", "ci", "hub", "release")
SORTS = ("newest", "oldest", "changed", "state")
DAYS = ("1", "7", "30")
ENTRY_LISTS = ("test-results", "response-times")
BRANCHES = ("develop", "staging")
ENTRY_STATES = ("red", "due", "fresh", "ignored", "never", "slow", "expiring", "invalid", "skipped")
ORDERS = ("position", "class")
FORM = "3"
"""The form of the answers of the overview the web client reads (`form=3`)."""


@dataclass(frozen=True)
class Paging:
    """How one list pages: the name of its rows, of the cursor in the answer and of the option that takes it."""

    rows: str
    cursor: str
    param: str


def _invalid(reason: str) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason)


def _number(value: int | None, most: int, reason: str) -> str | None:
    if value is None:
        return None
    if not 1 <= value <= most:
        raise _invalid(reason)
    return str(value)


def _uuid(value: str | None) -> str | None:
    return None if value is None else uuid_argument(value)


def _match(value: str | None, pattern: re.Pattern[str], reason: str) -> str | None:
    if value is not None and pattern.fullmatch(value) is None:
        raise _invalid(reason)
    return value


def _person(value: str | None) -> str | None:
    """`--person`: a member's ID, `none` (nobody is responsible) or `hidden`, as the page's filter."""
    if value is None or PERSON_RE.fullmatch(value) is not None or is_uuid7(value):
        return value
    raise _invalid("person")


def target(path: str, query: Mapping[str, str | None]) -> str:
    """`path` with the options that were given, in the order they are named."""
    given = {name: value for name, value in query.items() if value is not None}
    return f"{path}?{urlencode(given)}" if given else path


def _following(answer: Mapping[str, Any], paging: Paging) -> str | None:
    """The cursor of the next page, None on the last one; a page that says `more` without one is `response_invalid`."""
    found = answer.get(paging.cursor)
    if answer.get("more") is False or found is None:
        if answer.get("more") is True:
            raise unverified("response_invalid")
        return None
    if isinstance(found, bool) or not isinstance(found, (str, int)):
        raise unverified("response_invalid")
    return str(found)


def paged(account: Account, path: str, query: Mapping[str, str | None], paging: Paging, every: bool) -> dict[str, Any]:
    """One page of a list, or with `every` all of them (module docstring)."""
    first = account.call("GET", target(path, query))
    rows = rows_of(first, paging.rows)
    if not every:
        return first
    last, pages, asked = first, 1, query.get(paging.param)
    while pages < MAX_PAGES:
        cursor = _following(last, paging)
        if cursor is None:
            break
        if cursor == asked:
            raise unverified("response_invalid")
        asked = cursor
        last = account.call("GET", target(path, {**query, paging.param: cursor}))
        rows = rows + rows_of(last, paging.rows)
        pages += 1
    moved = {name: last[name] for name in (paging.cursor, "more") if name in last}
    return {**first, **moved, paging.rows: rows, "pages": pages}


# --- the hosted orchestrator, the sessions and the CI runs of a task ---


def orchestrator_show(account: Account) -> dict[str, Any]:
    answer = account.call("GET", "/v1/me/orchestrator")
    rows_of(answer, "orchestrators")
    if "orchestrator" not in answer:
        raise unverified("response_invalid")
    return answer


SESSIONS = Paging("sessions", "next_before", "before")
RUNS = Paging("runs", "next_before", "before")


def task_sessions(account: Account, args: Any) -> dict[str, Any]:
    query = {
        "parent": _uuid(args.parent),
        "before": _match(args.before, CURSOR_RE, "before"),
        "limit": _number(args.page_size, 200, "page_size"),
    }
    path = f"/v1/tasks/{segment(uuid_argument(args.task))}/sessions"
    return paged(account, path, query, SESSIONS, args.all)


def task_ci_runs(account: Account, args: Any) -> dict[str, Any]:
    if (args.waiting_run is None) != (args.waiting_before is None):
        raise _invalid("waiting")
    query = {
        "before": _match(args.before, CURSOR_RE, "before"),
        "limit": _number(args.page_size, 20, "page_size"),
        "events": _number(args.events, 20, "events"),
        "sort": args.sort,
        "waiting_run": _uuid(args.waiting_run),
        "waiting_before": _uuid(args.waiting_before),
    }
    path = f"/v1/tasks/{segment(uuid_argument(args.task))}/ci-runs"
    answer = paged(account, path, query, RUNS, args.all)
    rows_of(answer, "waiting")
    return answer


# --- the overview of the open pull requests ---


def _org(args: Any) -> str:
    return f"/v1/orgs/{segment(uuid_argument(args.org))}"


def _filters(args: Any) -> dict[str, str | None]:
    return {"wg": _uuid(args.wg), "person": _person(args.person), "age": args.age}


def pulls_counts(account: Account, args: Any) -> dict[str, Any]:
    query = {
        **_filters(args),
        "limit": _number(args.page_size, 50, "page_size"),
        "form": FORM,
        "show": "uncounted" if args.uncounted else None,
    }
    answer = account.call("GET", target(f"{_org(args)}/pulls/open-counts", query))
    rows_of(answer, "repos")
    return answer


OPEN_LIST = Paging("pulls", "next", "after")


def pulls_list(account: Account, args: Any) -> dict[str, Any]:
    after = _number(args.after, 9_999_999_999, "after")
    query = {"repo": _match(args.repo, REPO_RE, "repo"), "after": after, **_filters(args), "form": FORM}
    return paged(account, f"{_org(args)}/pulls/open-list", query, OPEN_LIST, args.all)


FORM_WG = "2"
"""The form of the history of one workgroup: the hub's course of `form=3` counts what the page's total counts and knows
no workgroup (`agent_hub.pulls.routes.get_open_history`), so a workgroup's history is the snapshots' one, whose person
is one of that workgroup."""


def pulls_history(account: Account, args: Any) -> dict[str, Any]:
    group = _uuid(args.wg)
    form = FORM if group is None else FORM_WG
    query = {"days": args.days, "age": args.age, "wg": group, "person": _person(args.person), "form": form}
    answer = account.call("GET", target(f"{_org(args)}/pulls/open-history", query))
    rows_of(answer, "points")
    return answer


def pulls_all(account: Account, args: Any) -> dict[str, Any]:
    query = {
        "kind": args.kind,
        "repo": _match(args.repo, REPO_RE, "repo"),
        "state": args.state,
        "next": args.next,
        **_filters(args),
        "sort": args.sort,
        "after": _uuid(args.after),
        "limit": _number(args.page_size, 50, "page_size"),
        "form": FORM,
    }
    return paged(account, f"{_org(args)}/pulls/open-all", query, OPEN_LIST, args.all)


def pulls_states(account: Account, args: Any) -> dict[str, Any]:
    answer = paged(account, f"{_org(args)}/pulls/states", {"after": _uuid(args.after)}, OPEN_LIST, args.all)
    rows_of(answer, "repos")
    return answer


def _setting(answer: dict[str, Any]) -> dict[str, Any]:
    repos = answer.get("repos")
    if not isinstance(repos, list) or not all(isinstance(repo, str) for repo in repos) or "set_at" not in answer:
        raise unverified("response_invalid")
    return answer


def overview_show(account: Account, args: Any) -> dict[str, Any]:
    return _setting(account.call("GET", f"{_org(args)}/pull-overview"))


def overview_repos(names: list[str], clear: bool) -> list[str]:
    """The list `pulls overview set` stores: each `owner/name`, none twice (compared without case, as GitHub names
    them), at most `MAX_OVERVIEW`; `--clear` is the empty list and takes no name."""
    if clear != (not names):
        raise _invalid("overview_repos")
    seen: set[str] = set()
    for name in names:
        if REPO_RE.fullmatch(name) is None or name.split("/", 1)[1] in (".", "..") or name.lower() in seen:
            raise _invalid("overview_repos")
        seen.add(name.lower())
    if len(names) > MAX_OVERVIEW:
        raise _invalid("overview_repos")
    return list(names)


def overview_set(account: Account, args: Any) -> dict[str, Any]:
    repos = overview_repos(list(args.repos), args.clear)
    return _setting(account.call("PUT", f"{_org(args)}/pull-overview", {"repos": repos}))


# --- the overview of a GitHub owner ---


def _owner(args: Any) -> str:
    return f"{_org(args)}/github/{segment(str(_match(args.owner, OWNER_RE, 'owner')))}"


def owner_show(account: Account, args: Any) -> dict[str, Any]:
    answer = account.call("GET", target(_owner(args), {"limit": _number(args.page_size, 50, "page_size")}))
    rows_of(answer, "repos")
    return answer


ENTRIES = Paging("entries", "next", "after")


def owner_entries(account: Account, args: Any) -> dict[str, Any]:
    query = {
        "list": args.list,
        "repo": _match(args.repo, NAME_RE, "repo"),
        "branch": args.branch,
        "state": args.state,
        "after": _number(args.after, 9_999_999, "after"),
    }
    return paged(account, f"{_owner(args)}/entries", query, ENTRIES, args.all)


# --- the records of a pull request ---


def pr_records(account: Account, args: Any) -> dict[str, Any]:
    repo, number = pull_refs.parse_ref(args.pull)
    owner, name = repo.split("/", 1)
    path = f"{_org(args)}/pulls/{segment(owner)}/{segment(name)}/{number}"
    answer = account.call("GET", target(path, {"blockers": _number(args.blockers, 64, "blockers")}))
    if answer.get("number") != number or not isinstance(answer.get("repo"), str):
        raise unverified("response_invalid")
    return answer


FINDINGS = Paging("findings", "next", "after")


def pr_findings(account: Account, args: Any) -> dict[str, Any]:
    query = {
        "after": _number(args.after, 50, "after"),
        "limit": _number(args.page_size, 50, "page_size"),
        "order": args.order,
    }
    path = f"{_org(args)}/records/{segment(uuid_argument(args.record))}/findings"
    answer = paged(account, path, query, FINDINGS, args.all)
    if not isinstance(answer.get("record"), dict):
        raise unverified("response_invalid")
    return answer


# --- commands ---

ORG_HELP = "the organization's ID"
ALL_HELP = f"every page in one answer (at most {MAX_PAGES} pages; `pages` names how many were read)"
PAGE_HELP = "the rows of one page"


def _filter_options(sub: Any, ages: tuple[str, ...] = AGES) -> None:
    sub.add_argument("--wg", help="only the pull requests of this workgroup")
    sub.add_argument("--person", help="only those this member is responsible for: a user ID, none or hidden")
    sub.add_argument("--age", choices=ages, help="only those open for longer than this")


def register(tree: Tree) -> None:
    _register_orchestrator(tree)
    _register_task(tree)
    _register_pulls(tree)
    _register_owner(tree)
    _register_records(tree)


def _register_orchestrator(tree: Tree) -> None:
    group = tree.group("orchestrator", "the user's hosted orchestrator")
    tree.command(
        group,
        "show",
        lambda account, args, context: orchestrator_show(account),
        "the hosted orchestrator with its task, session, agent and the status the hub computes",
        example="agent-platform orchestrator show",
        words="orchestrator hosted gehostet status phase zustand läuft running resumable",
        then="agent-platform task show --task <task_id>",
    )


def _register_task(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "sessions",
        lambda account, args, context: task_sessions(account, args),
        "every session of a task page by page, newest first, with the total of the list",
        example="agent-platform task sessions --task <task_id> [--parent <session_id>] [--all]",
        words="sessions sitzungen aufgabe alle liste kinder children subagents total gesamt",
        then="agent-platform session show --session <session_id>",
    )
    sub.add_argument("--task", required=True, help="the task ID")
    sub.add_argument("--parent", help="only the sessions this session started")
    sub.add_argument("--before", help="the `next_before` of the page before")
    sub.add_argument("--page-size", type=int, help=f"{PAGE_HELP} (1-200)")
    sub.add_argument("--all", action="store_true", help=ALL_HELP)
    sub = tree.command(
        group,
        "ci-runs",
        lambda account, args, context: task_ci_runs(account, args),
        "the runs of the platform's own checks of a task page by page with their total, and the checks that wait",
        example="agent-platform task ci-runs --task <task_id> [--sort oldest] [--all]",
        words="ci runs läufe checks prüfungen aufgabe liste wartend waiting total gesamt",
        then="agent-platform task ci --task <task_id>",
    )
    sub.add_argument("--task", required=True, help="the task ID")
    sub.add_argument("--before", help="the `next_before` of the page before")
    sub.add_argument("--page-size", type=int, help=f"{PAGE_HELP} (1-20)")
    sub.add_argument("--events", type=int, help="the newest events of each run (1-20)")
    sub.add_argument("--sort", choices=("newest", "oldest"), help="newest (default) or oldest first")
    sub.add_argument("--waiting-run", help="with --waiting-before: the next page of the waiting checks")
    sub.add_argument("--waiting-before", help="the `waiting_next_before` of the page before")
    sub.add_argument("--all", action="store_true", help=ALL_HELP)


def _register_pulls(tree: Tree) -> None:
    group = tree.group("pulls", "the overview of the open pull requests of an organization")
    sub = tree.command(
        group,
        "counts",
        lambda account, args, context: pulls_counts(account, args),
        "the open pull requests per repository of the overview's setting, with the hub's total and figures",
        example="agent-platform pulls counts --org <org_id> [--person <user_id>] [--age 3d]",
        words="offene pull requests übersicht zahlen anzahl repository open counts overview total figures",
        then="agent-platform pulls list --org <org_id> --repo <owner/name>",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    _filter_options(sub)
    sub.add_argument("--page-size", type=int, help="the most repositories named (1-50)")
    sub.add_argument("--uncounted", action="store_true", help="name the repositories without a count")
    sub = tree.command(
        group,
        "list",
        lambda account, args, context: pulls_list(account, args),
        "the open pull requests of one repository of the overview, page by page",
        example="agent-platform pulls list --org <org_id> --repo <owner/name> [--all]",
        words="offene pull requests repository liste open list overview",
        then="agent-platform pr records <owner>/<name>#<n> --org <org_id>",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub.add_argument("--repo", required=True, help="the repository, owner/name")
    sub.add_argument("--after", type=int, help="the `next` of the page before")
    _filter_options(sub)
    sub.add_argument("--all", action="store_true", help=ALL_HELP)
    sub = tree.command(
        group,
        "history",
        lambda account, args, context: pulls_history(account, args),
        "the open pull requests over time: the points of the chart with its slots, gaps and state",
        example="agent-platform pulls history --org <org_id> [--days 7]",
        words="offene pull requests verlauf diagramm zeit history chart over time points",
        then="agent-platform pulls counts --org <org_id>",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub.add_argument("--days", choices=DAYS, help="the span in days")
    _filter_options(sub)
    sub = tree.command(
        group,
        "all",
        lambda account, args, context: pulls_all(account, args),
        "every open pull request of the overview in one list, with the page's filters and orders",
        example="agent-platform pulls all --org <org_id> [--kind feature] [--state red] [--sort oldest] [--all]",
        words="alle offenen pull requests liste filter sortierung every open all list filter sort state next",
        then="agent-platform pr records <owner>/<name>#<n> --org <org_id>",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub.add_argument("--kind", choices=KINDS, help="feature, release or all pull requests")
    sub.add_argument("--repo", help="only this repository, owner/name")
    sub.add_argument("--state", choices=STATES, help="only this state")
    sub.add_argument("--next", choices=NEXTS, help="only those whose next step is this one's")
    _filter_options(sub, ALL_AGES)
    sub.add_argument("--sort", choices=SORTS, help="the order of the list")
    sub.add_argument("--after", help="the `next` of the page before")
    sub.add_argument("--page-size", type=int, help=f"{PAGE_HELP} (1-50)")
    sub.add_argument("--all", action="store_true", help=ALL_HELP)
    sub = tree.command(
        group,
        "states",
        lambda account, args, context: pulls_states(account, args),
        "the states the hub stores of the pull requests outside the core repositories, and what it could not read",
        example="agent-platform pulls states --org <org_id> [--all]",
        words="pull requests zustand gespeichert states stored outside unreadable pending",
        then="agent-platform pulls counts --org <org_id>",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub.add_argument("--after", help="the `next` of the page before")
    sub.add_argument("--all", action="store_true", help=ALL_HELP)
    overview = tree.group("overview", "the repositories of the overview of the open pull requests", parent=group)
    sub = tree.command(
        overview,
        "show",
        lambda account, args, context: overview_show(account, args),
        "the organization's list of the repositories of the overview and when it was set",
        example="agent-platform pulls overview show --org <org_id>",
        words="übersicht einstellung repositories liste overview setting repositories list",
        then="agent-platform pulls overview set --org <org_id> <owner/name>...",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub = tree.command(
        overview,
        "set",
        lambda account, args, context: overview_set(account, args),
        "store the organization's list of the repositories of the overview (org admins); the whole list at once",
        writes=True,
        example="agent-platform pulls overview set --org <org_id> <owner/name>...",
        words="übersicht einstellung speichern repositories overview setting save set repositories",
        then="agent-platform pulls counts --org <org_id>",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub.add_argument("repos", nargs="*", help=f"the repositories, owner/name each (at most {MAX_OVERVIEW})")
    sub.add_argument("--clear", action="store_true", help="store the empty list")


def _register_owner(tree: Tree) -> None:
    group = tree.group("github", "the GitHub connection")
    owner = tree.group("owner", "the overview page of a GitHub owner", parent=group)
    sub = tree.command(
        owner,
        "show",
        lambda account, args, context: owner_show(account, args),
        "the maintained repositories of a GitHub owner: pull requests by state, CI, what holds a release, the lists",
        example="agent-platform github owner show --org <org_id> --owner <owner>",
        words="github owner übersicht repositories gepflegt maintained overview release tests endpoints ignored",
        then="agent-platform github owner entries --org <org_id> --owner <owner> --list test-results",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub.add_argument("--owner", required=True, help="the GitHub owner's login")
    sub.add_argument("--page-size", type=int, help="the most rows of each list (1-50)")
    sub = tree.command(
        owner,
        "entries",
        lambda account, args, context: owner_entries(account, args),
        "the rows of the lists of test runs and response times of a GitHub owner's repositories, page by page",
        example="agent-platform github owner entries --org <org_id> --owner <owner> [--list test-results] "
        "[--state red] [--all]",
        words="github owner testläufe antwortzeiten einträge test runs response times entries red due ignored",
        then="agent-platform github owner show --org <org_id> --owner <owner>",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub.add_argument("--owner", required=True, help="the GitHub owner's login")
    sub.add_argument("--list", choices=ENTRY_LISTS, help="the list of test runs or of response times")
    sub.add_argument("--repo", help="only this repository (its name without the owner)")
    sub.add_argument("--branch", choices=BRANCHES, help="the branch whose lists are read")
    sub.add_argument("--state", choices=ENTRY_STATES, help="only the rows of this state")
    sub.add_argument("--after", type=int, help="the `next` of the page before")
    sub.add_argument("--all", action="store_true", help=ALL_HELP)


def _register_records(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks (the index is sealed; the state is the hub's own)")
    sub = tree.command(
        group,
        "records",
        lambda account, args, context: pr_records(account, args),
        "the platform's records of one pull request: the stored decision with its blockers, the reviews and records "
        "of the head and the earlier heads",
        example="agent-platform pr records <owner>/<name>#<n> --org <org_id>",
        words="pull request records aufzeichnungen entscheid blocker reviews befunde decision blockers head",
        then="agent-platform pr findings --org <org_id> --record <record_id>",
    )
    sub.add_argument("pull", help=pull_refs.PULL_HELP)
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub.add_argument("--blockers", type=int, help="the most blockers of the decision named (1-64)")
    sub = tree.command(
        group,
        "findings",
        lambda account, args, context: pr_findings(account, args),
        "one record of a pull request with its findings, page by page",
        example="agent-platform pr findings --org <org_id> --record <record_id> [--order class] [--all]",
        words="pull request record befunde findings review defects mängel liste",
        then="agent-platform pr records <owner>/<name>#<n> --org <org_id>",
    )
    sub.add_argument("--org", required=True, help=ORG_HELP)
    sub.add_argument("--record", required=True, help="the record ID (`pr records`)")
    sub.add_argument("--after", type=int, help="the `next` of the page before (1-50)")
    sub.add_argument("--page-size", type=int, help=f"{PAGE_HELP} (1-50)")
    sub.add_argument("--order", choices=ORDERS, help="by position (default) or by class")
    sub.add_argument("--all", action="store_true", help=ALL_HELP)
