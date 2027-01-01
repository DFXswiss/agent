"""The situation view of the agent tool (KOR-39, ADR-076 section 7; twin of the web client's home, 06-web.md section
4.0): `status --attention [--org ORG]`, `task list --org ORG --state needs-decision|blocked|working|pending|unknown|
done|waiting|no-agent [--mine] [--limit N]` and `status --overview [--org ORG]` (the start page's numbers of the open
tasks: working, waiting for something other than a person, on a silent device, waiting for a person, no agent;
contracts/changes/HOME-COUNTS.md, contracts/changes/TASK-WAITS.md - with its tiles, the situations, and
`open_total`, summed over the user's orgs by the hub, `GET /v1/me/attention/summary`, contracts/changes/HOME-TOTALS.md),
and `status --steps` (the tasks assigned to the user over all their orgs, contracts/changes/OPEN-STEPS.md).

The hub derives one attention record per task (`GET /v1/orgs/{org}/attention`, paged with `next_before`, and
`/attention/summary`); the tool adds what only the client can read: the task titles (`task.meta`), the workgroup and
owner names (the verified profile events) and, for the reasons `question` and `approval`, the question - the sealed
`operation.params` event of the operation the record names (`GET /v1/scopes/{wg}/events?kinds=operation.params&task=
&ref=`), opened only after the reader checks (device author, kind rule, signature) and only when its body names that
operation and the asking type. Items that do not fit the API shape are left out and counted (`unverified`). An entry
carries the hub's `wait_until` (ADR-081 section 5: `blocked/quota_wait`, `needs_decision/quota_choice` and, FIX-02
amendment 2026-12-11, `blocked/model_retry` continue by themselves at that time; HOT-52, `pending/github_wait` is
checked again at that time, when it goes on by itself or is held again, ADR-1051 addendum of 2026-12-21; null
otherwise, and from a hub of an older release). An entry names the task's main agent (`agent`: `<name>
#<number>`, KOR-52, `agentnames`) and what the hub derives of the
record for every client (contracts/changes/ATTENTION-STATE.md): the state word `agent_state` with its `since_kind`,
the `overview` and `situation` of the open task, the `next_action` and the person it `waits_for`; the tool computes
none of them, and an overview list keeps the items whose `overview` the hub names as that overview. An entry carries
the task's link `url` (`agent_platform.weblinks`).
"""

from __future__ import annotations

from typing import Any, cast
from urllib.parse import urlencode

from agent_platform.account import Account
from agent_platform.agentnames import Named, agent_fields, read_names
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.reader import scope_events
from agent_platform.taskkeys import Keys
from agent_platform.tasks import open_verified
from agent_platform.weblinks import task_url
from agent_runner.crypto.ids import is_uuid7

CATEGORIES = {
    "needs-decision": "needs_decision",
    "blocked": "blocked",
    "working": "working",
    "pending": "pending",
    "unknown": "unknown",
    "done": "done",
}
"""Command-line state -> API category."""
OVERVIEWS = {"waiting": "waiting", "no-agent": "no_agent"}
"""Command-line state -> API overview of the open tasks (`working`, `pending` and `unknown` are the categories with the
same tasks)."""
OVERVIEW_NAMES = {
    "open_working": "working",
    "open_pending": "pending",
    "open_unknown": "unknown",
    "open_waiting": "waiting",
    "open_no_agent": "no_agent",
}
"""The summary counts of the overview and their names in the answer of `task overview`."""
SITUATIONS = (
    "answer",
    "person",
    "merge",
    "decision",
    "stuck",
    "paused",
    "pull",
    "result",
    "todo",
    "unknown",
    "pending",
    "working",
)
"""The situations of the open tasks, the start page's tiles (HOT-53, `agent_hub.attention.derive.SITUATIONS`); the
summary counts them as `open_<situation>`."""
LATER = frozenset({"open_pull", "open_pending", "open_unknown"})
"""The counts a hub of an older release does not name (the situation `pull`; the waits of ADR-4759): each is left out of
that hub's answer."""
ASKING = {"question": "human.question", "approval": "human.approval"}
"""Reason -> the operation type whose `operation.params` holds the question; no session asks a new one (ADR-2911), a
question asked before stays readable until it is answered."""
SUMMARY_KEYS = ("needs_decision", "needs_decision_mine", "blocked", "working", "done_since")
ATTENTION_KEYS = (
    "category",
    "reason",
    "ref_kind",
    "ref_id",
    "since",
    "seq",
    "subagents_total",
    "subagents_active",
    "updated_at",
    "wait_until",
    "agent_state",
    "since_kind",
    "overview",
    "situation",
    "next_action",
    "hub_next",
    "stands_since",
    "waits_for",
)
PAGE_MAX = 100
LIST_DEFAULT = 100
LIST_MAX = 1000
STATUS_MAX = 1000


def _org(account: Account, org: str) -> str:
    if not is_uuid7(org):
        raise PlatformError("invalid_argument")
    if org not in {str(item.get("org_id")) for item in account.me().get("orgs", [])}:
        raise PlatformError("no_org")
    return org


def _fits(attention: dict[str, Any], category: str, overview: str | None) -> bool:
    """Whether a record belongs to the list: its category, or the overview of the open tasks the hub names on it. A
    record of an older hub without the field is kept as the hub listed it for that overview (the hub filtered; the tool
    applies no rule of its own)."""
    if overview is None:
        return attention.get("category") == category
    return "overview" not in attention or attention["overview"] == overview


def _item(
    org: str, category: str, item: object, overview: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """`(task_row, attention_row)` of one list item, None when it does not fit the API shape."""
    if not isinstance(item, dict):
        return None
    task, attention = item.get("task"), item.get("attention")
    if not isinstance(task, dict) or not isinstance(attention, dict):
        return None
    task_id = task.get("task_id")
    if (
        not isinstance(task_id, str)
        or not is_uuid7(task_id)
        or attention.get("task_id") != task_id
        or not _fits(cast(dict[str, Any], attention), category, overview)
        or not is_uuid7(str(task.get("wg_id")))
        or task.get("org_id", org) != org
    ):
        return None
    return cast(dict[str, Any], task), cast(dict[str, Any], attention)


class Reader:
    """Reads one org's attention records and opens what belongs to them (names, titles, questions)."""

    def __init__(self, account: Account, org: str) -> None:
        self.account = account
        self.org = org
        self.keys = Keys(account)
        self.names = account.names(org)
        self.named: dict[str, Named] = {}
        self.unverified = 0

    def rows(
        self, category: str, *, mine: bool, limit: int, overview: str | None = None
    ) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """The records of one category (or of one overview of the open tasks) in the hub's order, every page up to
        `limit`."""
        found: list[tuple[dict[str, Any], dict[str, Any]]] = []
        before: str | None = None
        while len(found) < limit:
            which = {"category": category} if overview is None else {"overview": overview}
            query: dict[str, object] = {**which, "limit": min(PAGE_MAX, limit - len(found))}
            if mine:
                query["mine"] = 1
            if before is not None:
                query["before"] = before
            page = self.account.call("GET", f"/v1/orgs/{segment(self.org)}/attention?{urlencode(query)}")
            items = page.get("items")
            if not isinstance(items, list):
                raise PlatformError("hub_refused", reason="response_invalid")
            for item in items:
                row = _item(self.org, category, item, overview)
                if row is None:
                    self.unverified += 1
                else:
                    found.append(row)
            following = page.get("next_before")
            if not items or not isinstance(following, str) or not following or following == before:
                break
            before = following
        return found[:limit]

    def of(self, wg: str) -> Named:
        """The titles and main agents' names of a workgroup's tasks, read once."""
        if wg not in self.named:
            self.named[wg] = read_names(self.account, self.org, wg)
        return self.named[wg]

    def question(self, wg: str, task: str, attention: dict[str, Any]) -> str | None:
        """The question of a `question` / `approval` record, opened and verified; None when it cannot be read."""
        kind, ref = ASKING.get(str(attention.get("reason"))), attention.get("ref_id")
        if kind is None or not isinstance(ref, str) or not is_uuid7(ref):
            return None
        for item in scope_events(self.account, wg, {"kinds": "operation.params", "task": task, "ref": ref}):
            opened = open_verified(self.account, self.org, wg, item)
            body = None if opened is None or opened["task"] != task else opened.get("body")
            if not isinstance(body, dict) or body.get("operation_id") != ref or body.get("type") != kind:
                continue
            params = body.get("params")
            question = params.get("question") if isinstance(params, dict) else None
            if isinstance(question, str):
                return question
        return None

    def entry(self, task: dict[str, Any], attention: dict[str, Any], *, question: bool) -> dict[str, Any]:
        wg, task_id, owner = str(task["wg_id"]), str(task["task_id"]), task.get("owner_id")
        found: dict[str, Any] = {
            "task_id": task_id,
            "url": task_url(self.account, self.org, task_id),
            "wg_id": wg,
            "workgroup": self.names.workgroups.get(wg),
            "owner_id": owner,
            "owner": self.names.members.get(str(owner)),
            "state": task.get("state"),
            "title": self.of(wg).titles.get(task_id),
            **agent_fields(self.of(wg).agents, task),
            **self.keys.of(self.org, task),
            **{key: attention.get(key) for key in ATTENTION_KEYS},
            # only of a failed task whose wakes for an open pull request are used up (ADR-1517 section 10)
            **({"pulls_unfinished": True} if attention.get("pulls_unfinished") is True else {}),
        }
        if question and attention.get("reason") in ASKING:
            found["question"] = self.question(wg, task_id, attention)
        return found

    def counters(self) -> dict[str, Any]:
        """The hub's summary: the counters of the situation view and, from a hub that has them, the overview."""
        answer = self.account.call("GET", f"/v1/orgs/{segment(self.org)}/attention/summary")
        if not all(type(answer.get(key)) is int for key in SUMMARY_KEYS):
            raise PlatformError("hub_refused", reason="response_invalid")
        return answer


def _named(answer: dict[str, Any]) -> list[str]:
    """The summary counts of the overview the hub names (`LATER`: an older hub leaves some out)."""
    return [key for key in OVERVIEW_NAMES if key not in LATER or key in answer]


def _overview(answer: dict[str, Any]) -> dict[str, int] | None:
    """The numbers of the open tasks of a summary, None from a hub of an older release without any."""
    keys = _named(answer)
    if not all(type(answer.get(key)) is int for key in keys):
        return None
    return {OVERVIEW_NAMES[key]: answer[key] for key in keys}


def _numbers(answer: object) -> dict[str, Any]:
    """The start page's numbers of one summary of the hub: those of the overview, the situations (HOT-53) and
    `open_total`, every open task (HOME-TOTALS) - shown as the hub counted them, never added up here. A count of `LATER`
    is left out when the hub does not name it."""
    if not isinstance(answer, dict):
        raise PlatformError("hub_refused", reason="response_invalid")
    named = _named(answer)
    situations = [name for name in SITUATIONS if f"open_{name}" not in LATER or f"open_{name}" in answer]
    keys = (*named, *(f"open_{name}" for name in situations), "open_total")
    if not all(type(answer.get(key)) is int for key in keys):
        raise PlatformError("hub_refused", reason="response_invalid")
    return {
        **{OVERVIEW_NAMES[key]: answer[key] for key in named},
        "situations": {name: answer[f"open_{name}"] for name in situations},
        "open_total": answer["open_total"],
    }


def task_list(account: Account, org: str, state: str, *, mine: bool, limit: int) -> dict[str, Any]:
    """One category of the org's situation view, or one overview of its open tasks (`waiting`, `no-agent`), with titles
    (and the questions of `needs-decision` and `waiting`)."""
    category, overview = CATEGORIES.get(state), OVERVIEWS.get(state)
    if (category is None and overview is None) or not 1 <= limit <= LIST_MAX:
        raise PlatformError("invalid_argument")
    reader = Reader(account, _org(account, org))
    rows = reader.rows(category or "", mine=mine, limit=limit, overview=overview)
    asking = category == "needs_decision" or overview == "waiting"
    tasks = [reader.entry(task, attention, question=asking) for task, attention in rows]
    which = {"category": category} if overview is None else {"overview": overview}
    return {"org_id": org, **which, "tasks": tasks, "unverified": reader.unverified}


def _status_of(account: Account, org: str) -> dict[str, Any]:
    reader = Reader(account, org)
    answer = reader.counters()
    summary = {key: answer[key] for key in SUMMARY_KEYS}
    groups = {
        category: [
            reader.entry(task, attention, question=True)
            for task, attention in reader.rows(category, mine=False, limit=STATUS_MAX)
        ]
        for category in ("needs_decision", "blocked")
    }
    return {
        "org_id": org,
        "name": reader.names.org,
        "summary": summary,
        "overview": _overview(answer),
        **groups,
        "unverified": reader.unverified,
    }


def _across(account: Account) -> tuple[object, list[tuple[str, object]]]:
    """The hub's counters over every org of the user (`GET /v1/me/attention/summary`, HOME-TOTALS): their sums and
    `(org_id, summary)` of each org."""
    answer = account.call("GET", "/v1/me/attention/summary")
    entries = answer.get("orgs")
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise PlatformError("hub_refused", reason="response_invalid")
    each = [(entry.get("org_id"), entry.get("summary")) for entry in entries]
    if not all(isinstance(found, str) and is_uuid7(found) for found, _summary in each):
        raise PlatformError("hub_refused", reason="response_invalid")
    return answer.get("total"), [(cast(str, found), summary) for found, summary in each]


def overview(account: Account, org: str | None) -> dict[str, Any]:
    """The start page's numbers of the open tasks (`working`, `pending`, `unknown`, `waiting`, `no_agent`), its tiles,
    the situations (HOT-53), and `open_total`, every open task: over every org of the user as the hub sums them (or of
    one org), with the numbers of each org. The hub assigns every open task to one of them and one situation and
    computes every sum (rule E-58); the tool prints them."""
    total: object
    if org is not None:
        found = _org(account, org)
        total = account.call("GET", f"/v1/orgs/{segment(found)}/attention/summary")
        orgs: list[tuple[str, object]] = [(found, total)]
    else:
        total, orgs = _across(account)
    numbers = _numbers(total)
    each = [{"org_id": found, "name": account.names(found).org, **_numbers(summary)} for found, summary in orgs]
    return {
        "overview": {name: numbers[name] for name in OVERVIEW_NAMES.values() if name in numbers},
        "situations": numbers["situations"],
        "open_total": numbers["open_total"],
        "orgs": each,
    }


def steps(account: Account) -> dict[str, Any]:
    """The tasks assigned to the user (ADR-2911): every one that waits for them until it is closed, over all their
    organizations, in the hub's order - the most urgent first, then the longest waiting (`GET /v1/me/open-steps`).
    `complete` is false when more than `STATUS_MAX` wait."""
    orgs = {str(item.get("org_id")) for item in account.me().get("orgs", [])}
    readers: dict[str, Reader] = {}
    found: list[dict[str, Any]] = []
    unverified, before = 0, None
    while len(found) < STATUS_MAX:
        query: dict[str, object] = {"limit": PAGE_MAX, **({} if before is None else {"before": before})}
        page = account.call("GET", f"/v1/me/open-steps?{urlencode(query)}")
        items = page.get("items")
        if not isinstance(items, list):
            raise PlatformError("hub_refused", reason="response_invalid")
        for item in items:
            task = item.get("task") if isinstance(item, dict) else None
            org = str(task.get("org_id")) if isinstance(task, dict) else ""
            row = _item(org, "needs_decision", item) if org in orgs else None
            if row is None:
                unverified += 1
                continue
            if org not in readers:
                readers[org] = Reader(account, org)
            reader = readers[org]
            found.append({"org_id": org, "urgency": row[0].get("urgency"), **reader.entry(*row, question=False)})
        following = page.get("next_before")
        if not items or not isinstance(following, str) or not following or following == before:
            before = None
            break
        before = following
    return {"steps": found, "complete": before is None, "unverified": unverified}


def status(account: Account, org: str | None) -> dict[str, Any]:
    """The counters and every `needs_decision` and `blocked` entry of one org, or of every org of the user."""
    if org is not None:
        return {"attention": [_status_of(account, _org(account, org))]}
    orgs = [str(item.get("org_id")) for item in account.me().get("orgs", [])]
    return {"attention": [_status_of(account, found) for found in orgs]}
