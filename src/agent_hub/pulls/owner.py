"""The overview page of a GitHub owner (`/github/<owner>`, ADR-2895): its figures and the lists behind them.

Both reads answer a member of the organization from the rows the hub keeps (ADR-1137 section 8), and nobody else: for
everyone else, and for an owner without a listed and coordinated repository of the organization, the answer is
`404 not_found`, the same one for each. GitHub is asked nothing here.

- `overview`: the head's figures (`totals`), the ignored entries that count again first (`IGNORED_MAX`), and per
  repository its open pull requests, its branches, its open release pull requests with what holds each of them
  (`_holds`), and its lists of test runs and response times on `develop` and `staging`.
- `entries`: one page (`PAGE`) of the rows of the lists on one branch, filtered by list, repository and state. The
  state `skipped` answers every ignored test: the ignored test runs of `develop` and the tests the code skips by a
  marker (`agent_hub.pulls.skips`), each with its file, line and kind (`marker`).

**The open pull requests** are counted once each, by the first of `PULL_STATES` that holds: `conflict`, `red` (the CI of
the head failed), `ready` (the stored `merge_ready` as `review_source.SHOWN` answers it), `review` (no draft, or a draft
whose head has a Review 1) and `progress`. A draft comes last on purpose: a conflict or a red check of a draft counts as
one. A release pull request (`hub.core_pull.release`) is none of them, it stands in `releases`.

**A row of a list** (`JUDGED`) is judged at the time of the request, by the rules of the checks of the lists
(`scripts/heavy_results_check.py`, `scripts/response_times_check.py`): `reason` says why it does not pass, `failed`
before everything else, then `never`, `unreadable`, `future` and `too_old` (`MAX_AGE`: a run once it is that old, a
response time once it is older, as each check judges it). Its `state` is `ignored` while its `ignored_until` lies ahead
by at most `IGNORE_AHEAD`, whatever its run says, else `red`, `due` or `fresh`. Such a row counts nowhere else. Beside
its state a row may be `slow` (a response time over the maximum of its endpoint, `MAXIMA`), `never`, `expiring` (fresh
or ignored now and no longer in `SOON`) or `invalid` (its `ignored_until` is no time or too far ahead).

**The state of a list** (`_list_state`): `none` (the branch keeps no such file), `unread` (the hub has not asked for it
yet), `current`, `failed` (GitHub does not answer for this file), `waiting` (GitHub names a newer file than the rows are
of), `refused` (that file could not be taken over, `reason` says why) and `gone` (the file is no longer there). The
counts are null while the hub holds no row of the list, never 0, and stay those of the last file otherwise. `read_at` of
the repository says when GitHub was asked last, and `problem` why its facts are not current.

A figure of the head sums the repositories that have it, and is null while none has; `missing` counts the ones whose
data is absent or not current, so an incomplete or older sum is named as one. A repository that keeps no list is none of
them. `total` of `entries` is null while the hub holds none of the lists asked for.

**The table of the ignored** (`_table`, ADR-3234): per repository how many response times and how many tests are
ignored, the most first. A cell's `state` is `none` where the repository keeps nothing that could be ignored, neither
a list nor a marker, `unread` until the hub knows it, `running`, `waiting` or `failed` while a figure is that of an
older read (`read_at`, never the time of a read that failed), else `current`; the tests' figure is the sum of `runs` and
`markers` as far as they are known.
The number of the markers was counted by the read itself (`hub.core_skip_read.markers`), never by a request; it is
`waiting` once the branch has a newer head. The rows of a list whose file is gone are ignored nowhere: neither the table
nor `skipped` counts or shows them. With `limit` the table holds only its first rows; their number is
`totals.repos` either way.

Every statement of an answer reads the same state of the database: the caller opens the transaction as `REPEATABLE READ`
(`agent_hub.pulls.routes`), so a list written meanwhile never makes a count differ from its rows.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.http import maximum, maximum_table
from agent_hub.pulls import overview as pull_overview
from agent_hub.pulls import review_source, skips
from agent_hub.pulls.lists import BRANCHES, LISTS, TESTS, TIMES
from agent_hub.release import exception

Connection = psycopg.Connection[Any]
MAX_AGE = timedelta(hours=72)
"""How old a run or a measurement may be (`images/harness/topics/tests.md`, the release `staging` -> `main`)."""
IGNORE_AHEAD = timedelta(days=30)
"""How far ahead an `ignored_until` may lie (ADR-2777 point 2)."""
SOON = timedelta(hours=12)
MAXIMA = json.dumps({f"{method} {route}": ms for (method, route), ms in maximum_table.MAXIMA.items()})
"""The endpoints with another maximum response time than the default (ADR-1191), as the list names them. The hub keeps
no maximum of a row (`hub.core_list_row`): these are of its build, and every other row is judged by the default."""
IGNORED_MAX = 10
PAGE = 100
"""The rows of one page of `entries`."""
PULL_STATES = ("conflict", "red", "ready", "review", "progress")
ROW_STATES = ("red", "due", "fresh", "ignored")
FLAGS = ("never", "slow", "expiring", "invalid")
FILTERS = (*ROW_STATES, *FLAGS)
"""The values of the filter `state` of `entries`, beside `SKIPPED`."""
SKIPPED = "skipped"
GATE = "release gate"
"""The commit status of a release (`.github/workflows/platform-release-gate.yml`); its items are `release gate / …`."""
GATE_LISTS = {TESTS: ("heavy test runs", "heavy results"), TIMES: ("response times",)}
"""The items of the gate the hub names by its own rows of the lists."""
GATE_LIGHT = "light checks"

_SHOWN = review_source.SHOWN
LISTED: LiteralString = (
    "listed AS MATERIALIZED (SELECT r.* FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL"
    " AND r.coordinated AND split_part(r.full_name, '/', 1) = %(owner)s)"
)
"""The listed and coordinated repositories of the owner. One whose name the hub does not know yet has no owner; `REPOS`
counts those of the organization, `missing.repos` of the answer."""

PULL_STATE: LiteralString = (
    "CASE WHEN p.mergeable = 'conflict' THEN 'conflict' WHEN p.ci = 'failure' THEN 'red' WHEN "
    + _SHOWN["merge_ready"]
    + " THEN 'ready' WHEN NOT p.draft OR ("
    + _SHOWN["review1_on_head"]
    + " AND "
    + _SHOWN["review1_result"]
    + " IS NOT NULL) THEN 'review' ELSE 'progress' END"
)

REPOS: LiteralString = (
    "WITH " + LISTED + ", counted AS (SELECT s.repo_id, jsonb_object_agg(s.state, s.n) AS counts FROM"
    " (SELECT x.repo_id, x.state, count(*) AS n FROM (SELECT p.repo_id, "
    + PULL_STATE
    + " AS state FROM listed r JOIN hub.core_pull p ON p.repo_id = r.id"
    + review_source.join()
    + " WHERE p.state = 'open' AND NOT p.release) x GROUP BY x.repo_id, x.state) s GROUP BY s.repo_id)"
    " SELECT r.id, r.full_name, r.private, r.read_at, r.read_error, r.read_failure, r.reconciled_at, c.counts,"
    " (SELECT coalesce(jsonb_agg(jsonb_build_object('name', b.name, 'ci', b.ci, 'head_sha', b.head_sha, 'read_at',"
    " b.read_at) ORDER BY b.listed_at, b.name), '[]'::jsonb) FROM hub.core_branch b WHERE b.repo_id = r.id"
    " AND b.unlisted_at IS NULL),"
    " (SELECT coalesce(jsonb_agg(jsonb_build_object('number', p.number, 'title', p.title, 'head', p.head, 'base',"
    " p.base, 'head_sha', p.head_sha, 'draft', p.draft, 'mergeable', p.mergeable, 'mergeable_current',"
    " p.mergeable_current) ORDER BY p.number DESC), '[]'::jsonb) FROM hub.core_pull p WHERE p.repo_id = r.id"
    " AND p.state = 'open' AND p.release),"
    " (SELECT count(*) FROM hub.core_repo u WHERE u.org_id = %(org)s AND u.unlisted_at IS NULL AND u.coordinated"
    " AND u.full_name IS NULL),"
    " EXISTS (SELECT 1 FROM hub.core_merge_rule mr WHERE mr.org_id = r.org_id AND mr.repo = lower(r.full_name)"
    " AND mr.base = 'main' AND mr.merge_after = 'release_gate')"
    " FROM listed r LEFT JOIN counted c ON c.repo_id = r.id ORDER BY r.listed_at, r.id"
)

JUDGED: LiteralString = (
    "judged AS MATERIALIZED (SELECT j.*, CASE WHEN j.ignored THEN 'ignored' WHEN j.reason = 'failed' THEN 'red'"
    " WHEN j.reason IS NOT NULL THEN 'due' ELSE 'fresh' END AS verdict,"
    " NOT j.ignored AND j.reason = 'never' AS never,"
    " NOT j.ignored AND j.list = '" + TIMES + "' AND coalesce(j.duration >"
    " coalesce((%(maxima)s::jsonb ->> j.entry)::double precision, %(maximum)s), false) AS slow,"
    " CASE WHEN j.ignored THEN j.ignored_until WHEN j.reason IS NULL THEN j.at + %(age)s END AS due_at"
    " FROM (SELECT r.full_name, e.repo_id, e.branch, e.list, e.entry, e.at, e.duration, e.cores, e.result,"
    " NULL::integer AS line, NULL::text AS kind,"
    " e.ignored_until, e.ignored_unreadable OR coalesce(e.ignored_until > %(now)s + %(ahead)s, false) AS invalid,"
    " coalesce(e.ignored_until > %(now)s AND e.ignored_until <= %(now)s + %(ahead)s, false) AS ignored,"
    " CASE WHEN e.result = 'fail' THEN 'failed' WHEN e.state = 'never' THEN 'never' WHEN e.state = 'unreadable'"
    " THEN 'unreadable' WHEN e.at > %(now)s THEN 'future' WHEN e.at + %(age)s < %(now)s"
    " OR (e.list = '" + TESTS + "' AND e.at + %(age)s = %(now)s) THEN 'too_old' END AS reason"
    " FROM listed r JOIN hub.core_branch b ON b.repo_id = r.id AND b.unlisted_at IS NULL"
    " JOIN hub.core_list_row e ON e.repo_id = r.id AND e.branch = b.name AND e.gone_at IS NULL {where}) j)"
)
"""The rows of the lists on the listed branches of the owner's repositories with what they say at `now` (module
docstring)."""
EXPIRING: LiteralString = "coalesce(due_at <= %(now)s + %(soon)s, false)"

LIST_COUNTS: LiteralString = (
    "WITH " + LISTED + ", " + JUDGED.replace("{where}", "") + ", counts AS (SELECT repo_id, branch, list,"
    " jsonb_build_object('total', count(*), "
    + ", ".join(f"'{name}', count(*) FILTER (WHERE verdict = '{name}')" for name in ROW_STATES)
    + ", "
    + ", ".join(f"'{name}', count(*) FILTER (WHERE {EXPIRING if name == 'expiring' else name})" for name in FLAGS)
    + ") AS counts FROM judged GROUP BY repo_id, branch, list)"
    " SELECT f.repo_id, f.branch, f.list, f.seen_sha, f.seen_at, f.blob_sha, f.written_at, f.refused_sha, f.refused,"
    " c.counts, f.failed_at FROM listed r JOIN hub.core_branch b ON b.repo_id = r.id AND b.unlisted_at IS NULL"
    " JOIN hub.core_list f ON f.repo_id = r.id AND f.branch = b.name"
    " LEFT JOIN counts c ON c.repo_id = f.repo_id AND c.branch = f.branch AND c.list = f.list"
)

_ENTRY: LiteralString = (
    "j.full_name, j.branch, j.list, j.entry, j.verdict, j.reason, j.at, j.duration, j.cores, j.result, j.slow,"
    " j.invalid, j.ignored_until, j.due_at, a.task_id, a.number, a.wg_id, j.line, j.kind"
)
_TARGET: LiteralString = (
    " LEFT JOIN LATERAL (SELECT q.task_id, q.number, t.wg_id FROM hub.entry_repair q"
    " LEFT JOIN hub.task t ON t.id = q.task_id LEFT JOIN hub.core_pull p ON p.repo_id = q.repo_id"
    " AND p.number = q.number WHERE q.repo_id = j.repo_id AND q.list = j.list AND q.entry = j.entry"
    " AND CASE WHEN q.task_id IS NULL THEN p.state = 'open' ELSE t.state <> 'closed' END) a ON true"
)
"""The open target that repairs the entry (`agent_hub.tasks.repairs`), by the key of `hub.entry_repair`."""
_SOONEST: LiteralString = "ignored_until, full_name, list, entry"
_WORST: LiteralString = "array_position(ARRAY['red', 'due', 'fresh', 'ignored'], verdict), full_name, list, entry"

IGNORED: LiteralString = (
    "WITH "
    + LISTED
    + ", "
    + JUDGED.replace("{where}", "AND e.branch = 'develop' AND e.ignored_until > %(now)s")
    + ", page AS (SELECT * FROM judged WHERE ignored ORDER BY "
    + _SOONEST
    + " LIMIT %(limit)s)"
    " SELECT " + _ENTRY + " FROM page j" + _TARGET + " ORDER BY " + _SOONEST.replace("ignored_until", "j.ignored_until")
)

SKIPS: LiteralString = (
    "WITH " + LISTED + " SELECT s.repo_id, s.read_at, s.started_at, s.failed_at, s.markers,"
    " coalesce(b.head_sha <> s.head_sha, false) FROM listed r JOIN hub.core_skip_read s ON s.repo_id = r.id"
    " LEFT JOIN LATERAL " + skips.BRANCH + " b ON true"
)
"""The hub's read of the markers of each repository, with their number and whether the branch has a newer head."""

IGNORED_TESTS: LiteralString = (
    ", skipped AS MATERIALIZED (SELECT full_name, repo_id, branch, list, entry, verdict, reason, at, duration, cores,"
    " result, slow, invalid, ignored_until, due_at, line, kind FROM judged j WHERE ignored AND EXISTS (SELECT 1"
    " FROM hub.core_list f WHERE f.repo_id = j.repo_id AND f.branch = j.branch AND f.list = j.list"
    " AND (f.seen_sha IS NOT NULL OR f.failed_at IS NOT NULL)) UNION ALL"
    " SELECT r.full_name, r.id, s.branch, '" + TESTS + "', k.path, 'ignored', NULL::text, NULL::timestamptz,"
    " NULL::double precision, NULL::integer, NULL::text, false, false, NULL::timestamptz, NULL::timestamptz, k.line,"
    " k.kind FROM listed r JOIN hub.core_skip_read s ON s.repo_id = r.id"
    " JOIN hub.core_skip k ON k.repo_id = r.id AND k.gone_at IS NULL"
    " WHERE %(repo)s::text IS NULL OR r.full_name = %(repo)s)"
)
"""The rows of `SKIPPED` (module docstring); a list that is gone (`_list_state`) has none."""

CHECKS: LiteralString = (
    "SELECT h.repo_id, c.head_sha, c.kind, c.workflow, c.name, c.status, c.conclusion, c.github_id"
    " FROM unnest(%(repos)s::uuid[], %(heads)s::text[]) AS h(repo_id, head_sha)"
    " JOIN hub.core_check c ON c.repo_id = h.repo_id AND c.head_sha = h.head_sha"
)
"""The checks of the heads of the open release pull requests, by their unique index."""


def _params(org: UUID, owner: str, now: datetime) -> dict[str, Any]:
    return {
        "org": org,
        "owner": owner,
        "now": now,
        "age": MAX_AGE,
        "ahead": IGNORE_AHEAD,
        "soon": SOON,
        "maximum": maximum.DEFAULT_MS,
        "maxima": MAXIMA,
    }


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def _json_time(value: str | None) -> str | None:
    """A time as `jsonb_build_object` writes a `timestamptz`, in the format of the API."""
    return None if value is None else format_time(datetime.fromisoformat(value))


def _problem(row: Sequence[Any], now: datetime) -> str | None:
    """Why the facts of a repository of `REPOS` are not current (`agent_hub.pulls.shown.SETTING`), else None."""
    read_at, read_error, read_failure, reconciled_at = row[3:7]
    if read_error is not None or read_failure is not None:
        return str(read_error or read_failure)
    if read_at is None or reconciled_at is None:
        return "never_read"
    return "stale" if read_at < now - timedelta(seconds=pull_overview.STALE_SECONDS) else None


# --- the lists ---


def _list_state(row: Sequence[Any]) -> tuple[str, str | None]:
    """The state of a file of `LIST_COUNTS` with the reason of a refused one (module docstring)."""
    seen, _seen_at, blob, _written_at, refused_sha, refused = row[3:9]
    if row[10] is not None:
        return "failed", None
    if seen is None:
        return ("none" if blob is None else "gone"), None
    if seen == blob:
        return "current", None
    return ("refused", str(refused)) if seen == refused_sha else ("waiting", None)


def _list(row: Sequence[Any] | None, listed: bool) -> dict[str, Any]:
    """A list of a repository as the answer has it; `row` is None for a file the hub has not asked for, `listed` whether
    the hub reads its branch at all."""
    if row is None:
        state = "unread" if listed else "none"
        return {"state": state, "reason": None, "seen_at": None, "written_at": None, "counts": None}
    state, reason = _list_state(row)
    counts = None if row[5] is None else row[9] or dict.fromkeys(("total", *FILTERS), 0)
    return {
        "state": state,
        "reason": reason,
        "seen_at": _time(row[4]),
        "written_at": _time(row[6]),
        "counts": counts,
    }


# --- the table of the ignored ---


Cell = dict[str, Any]
_STATES = ("failed", "running", "unread", "waiting", "current")
"""The states of a cell, the one that matters most first; `none` counts only where no other does."""


def _list_cell(item: Mapping[str, Any], problem: str | None, read_at: str | None) -> Cell:
    """The ignored rows of a list on `develop`; `read_at` is the last good read of the repository (`_last_good`). A list
    that is not current, also one GitHub failed on alone, has the time its rows were taken over."""
    state, counts = item["state"], item["counts"]
    if state in ("none", "gone"):
        return {"state": "none", "count": None, "read_at": None}
    if state in ("refused", "failed") or (state == "current" and problem not in (None, "stale")):
        shown = "failed"
    elif counts is None:
        shown = "unread"
    else:
        shown = "waiting" if state == "waiting" or problem is not None else "current"
    count = None if counts is None else counts["ignored"]
    # `seen_at` is when GitHub first named this file, so a later good read confirmed it
    at = item["written_at"] if state != "current" else max(filter(None, (item["seen_at"], read_at)), default=None)
    return {"state": shown, "count": count, "read_at": None if counts is None else at}


def _last_good(row: Sequence[Any]) -> str | None:
    """When GitHub last answered for a repository of `REPOS`, as far as the hub knows. A read error moves `read_at` to
    its own time (`store.set_read_error`); the start of the last complete reconciliation stays. Any other failure leaves
    `read_at` as it was (`store.set_read_failure`)."""
    return _time(row[3] if row[4] is None else row[6])


def _skip_cell(row: Sequence[Any] | None, now: datetime) -> Cell:
    """The markers of a repository by its row of `SKIPS`; one whose code has none keeps none."""
    if row is None:
        return {"state": "unread", "count": None, "read_at": None}
    read_at, started_at, failed_at, count, newer = row[1:6]
    ended = max((at for at in (read_at, failed_at) if at is not None), default=None)
    if ended is None or ended < started_at:
        state = "running" if now - started_at < skips.GIVE_UP else "failed"
    else:
        state = "failed" if failed_at is not None else "waiting" if newer else "current" if count else "none"
    # no marker found is no 0 while a newer read is still to say whether there is one
    return {"state": state, "count": count if count or state == "none" else None, "read_at": _time(read_at)}


def _joined(cells: Sequence[Cell]) -> Cell:
    """Several cells as one: their sum, the state that matters most and the oldest read."""
    states = {cell["state"] for cell in cells}
    state = next((name for name in _STATES if name in states), "none")
    if state == "none":
        read = [cell["read_at"] for cell in cells if cell["read_at"]]
        return {"state": state, "count": None, "read_at": max(read, default=None)}
    known = [cell for cell in cells if cell["count"] is not None]
    return {
        "state": state,
        "count": sum(cell["count"] for cell in known) if known else None,
        "read_at": min((cell["read_at"] for cell in known if cell["read_at"]), default=None),
    }


def _table(
    repos: Sequence[Mapping[str, Any]], good: Mapping[str, str | None], markers: Mapping[str, Cell]
) -> list[dict[str, Any]]:
    """The table of the ignored (module docstring); `good` is the last good read of each repository, by its name."""
    rows = []
    for repo in repos:
        held = repo["lists"]["develop"]
        times, runs = (_list_cell(held[name], repo["problem"], good[repo["repo"]]) for name in (TIMES, TESTS))
        found = markers[repo["repo"]]
        tests = {**_joined((runs, found)), "runs": runs["count"], "markers": found["count"]}
        rows.append({"repo": repo["repo"], "measurements": times, "tests": tests})

    def most(row: Mapping[str, Any]) -> tuple[int, str]:
        return -(row["measurements"]["count"] or 0) - (row["tests"]["count"] or 0), row["repo"]

    return sorted(rows, key=most)


def _markers(connection: Connection, rows: Sequence[Sequence[Any]], params: Mapping[str, Any]) -> dict[str, Cell]:
    """The cell of the markers of each repository of `REPOS`, by its name."""
    held = {row[0]: row for row in connection.execute(SKIPS, params).fetchall()}
    return {row[1]: _skip_cell(held.get(row[0]), params["now"]) for row in rows}


# --- what holds a release ---


Checks = tuple[exception.Check, ...]
"""The checks of a head, one per name with its state (`exception.listed`)."""


def _heads(connection: Connection, rows: Sequence[Sequence[Any]]) -> dict[tuple[UUID, str], Checks]:
    """The checks of the heads of the open release pull requests of `REPOS`."""
    heads = list(dict.fromkeys((row[0], item["head_sha"]) for row in rows for item in row[9]))
    if not heads:
        return {}
    checks: dict[tuple[UUID, str], list[Sequence[Any]]] = {}
    params = {"repos": [head[0] for head in heads], "heads": [head[1] for head in heads]}
    for row in connection.execute(CHECKS, params).fetchall():
        checks.setdefault((row[0], row[1]), []).append(row[1:])
    return {head: exception.listed(checks.get(head, ())) for head in heads}


def _of_gate(name: str) -> bool:
    """Whether a check is the release gate, an item of it or its own job; a longer word that starts alike is none."""
    return name == GATE or name.startswith(f"{GATE} / ")


def _list_holds(lists: Mapping[str, Mapping[str, Any]]) -> tuple[list[dict[str, Any]], set[str]]:
    """What the lists on `staging` hold a release with, and the items of the gate they stand for. A list that is not
    current holds it as that alone: its last figures are those of an older file, so they stand for no item of the gate,
    and the gate's own item stays visible."""
    holds: list[dict[str, Any]] = []
    known: set[str] = set()
    for name in LISTS:
        found = lists[name]
        if found["state"] == "none":
            continue
        if found["state"] != "current":
            holds.append({"kind": "list", "list": name, "state": found["state"]})
            continue
        counts = found["counts"]
        if counts is not None and (counts["red"] or counts["due"] or counts["invalid"]):
            holds.append(
                {"kind": "entries", "list": name, **{key: counts[key] for key in ("red", "due", "never", "invalid")}}
            )
            known.update(GATE_LISTS[name])
    return holds, known


def _gate_holds(gated: bool, checks: Checks, known: set[str]) -> list[dict[str, Any]]:
    """What the release gate says beside what the hub names itself (`known`): each item that did not pass by its name.
    The gate and its items are commit statuses; a check run of that name is the gate's own job and no item.
    A gate that did not pass and names no such item stands for itself, whatever else holds the release: only the gate
    knows all it waits for, for example the review comments of a release, which the hub does not judge.
    Where a release waits for the gate (`gated`: the organization's setting `hub.core_merge_rule`), a gate without a
    status is `missing`, as the merge assessment judges it."""
    states = {check.name: check.state for check in checks if check.run is None and _of_gate(check.name)}
    whole = states.pop(GATE, "missing" if gated else None)
    if whole == "passed":
        return []
    items = {name.removeprefix(f"{GATE} / "): state for name, state in states.items() if state != "passed"}
    holds = [{"kind": "gate", "item": item, "state": state} for item, state in items.items() if item not in known]
    if whole is not None and not items:
        holds.append({"kind": "gate", "item": GATE, "state": whole})
    return holds


def _holds(
    gated: bool, pull: Mapping[str, Any], checks: Checks, lists: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Everything the hub knows that holds a release pull request, the pull request's own reasons first; the lists and
    the gate only for one into `main`, which both judge."""
    holds: list[dict[str, Any]] = []
    if pull["mergeable"] == "conflict":
        holds.append({"kind": "conflict"})
    elif pull["mergeable"] is None or not pull["mergeable_current"]:
        holds.append({"kind": "merge_state"})
    if pull["draft"]:
        holds.append({"kind": "draft"})
    own = [check.state for check in checks if not _of_gate(check.name)]
    red, running = own.count("failed"), own.count("running")
    known: set[str] = set()
    if red or running:
        holds.append({"kind": "checks", "red": red, "running": running})
        known.add(GATE_LIGHT)
    if pull["base"] != "main":
        return holds
    found, named = _list_holds(lists)
    return [*holds, *found, *_gate_holds(gated, checks, known | named)]


# --- the answers ---


def _entry(row: Sequence[Any], readable: Collection[UUID]) -> dict[str, Any]:
    """One row of `_ENTRY`; a task of a workgroup the caller does not read without its ID, as
    `agent_hub.tasks.repairs` answers it."""
    task, number, wg = row[14:17]
    target: dict[str, Any] | None = None
    if number is not None:
        target = {"kind": "pull", "repo": row[0], "number": int(number)}
    elif task is not None:
        target = {"kind": "task", "task_id": str(task) if wg in readable else None}
    return {
        "repo": row[0],
        "branch": row[1],
        "list": row[2],
        "entry": row[3],
        "state": row[4],
        "reason": row[5],
        "at": _time(row[6]),
        "duration": row[7],
        "cores": row[8],
        "result": row[9],
        "slow": row[10],
        "invalid": row[11],
        "ignored_until": _time(row[12]),
        "due_at": _time(row[13]),
        "target": target,
        "marker": None if row[17] is None else {"line": int(row[17]), "kind": row[18]},
    }


def _repo(
    row: Sequence[Any], lists: Mapping[str, Mapping[str, Any]], heads: Mapping[Any, Checks], now: datetime
) -> dict[str, Any]:
    """One repository of the answer (module docstring); its pull requests are null until the hub read them once."""
    counts = None
    if row[6] is not None:
        by_state = {state: int((row[7] or {}).get(state, 0)) for state in PULL_STATES}
        counts = {"open": sum(by_state.values()), **by_state}
    releases = [
        {
            **{name: pull[name] for name in ("number", "title", "head", "base")},
            "holds": _holds(bool(row[11]), pull, heads[(row[0], pull["head_sha"])], lists["staging"]),
        }
        for pull in row[9]
    ]
    return {
        "repo": row[1],
        "private": row[2],
        "read_at": _time(row[3]),
        "problem": _problem(row, now),
        "pulls": counts,
        "branches": [{**item, "read_at": _json_time(item["read_at"])} for item in row[8]],
        "releases": releases,
        "lists": lists,
    }


FIGURES = {
    "tests_red": (TESTS, "red"),
    "tests_due": (TESTS, "due"),
    "times_due": (TIMES, "due"),
    "times_slow": (TIMES, "slow"),
}
"""The figures of the head from the counts of the lists on `develop`."""


def _sum(values: Sequence[int | None]) -> int | None:
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _totals(repos: Sequence[Mapping[str, Any]]) -> tuple[dict[str, int | None], dict[str, int]]:
    """The figures of the head and how many repositories each kind of data misses (module docstring)."""
    lists = {name: [repo["lists"]["develop"][name] for repo in repos] for name in LISTS}

    def figure(name: str, count: str) -> int | None:
        return _sum([None if item["counts"] is None else item["counts"][count] for item in lists[name]])

    totals: dict[str, int | None] = {
        "repos": len(repos),
        "pulls": _sum([None if repo["pulls"] is None else repo["pulls"]["open"] for repo in repos]),
        "ignored": _sum([figure(name, "ignored") for name in LISTS]),
        **{key: figure(name, count) for key, (name, count) in FIGURES.items()},
    }
    missing = {"pulls": sum(repo["problem"] is not None for repo in repos)}
    for name in LISTS:
        missing[name] = sum(
            item["state"] not in ("none", "current") or (item["state"] == "current" and repo["problem"] is not None)
            for item, repo in zip(lists[name], repos, strict=True)
        )
    return totals, missing


def _lists_of(rows: Sequence[Sequence[Any]], files: Sequence[Sequence[Any]]) -> dict[UUID, dict[str, Any]]:
    """Per repository of `REPOS` both lists on both branches."""
    held = {(row[0], row[1], row[2]): row for row in files}
    found: dict[UUID, dict[str, Any]] = {}
    for row in rows:
        listed = {item["name"] for item in row[8]}
        found[row[0]] = {
            branch: {name: _list(held.get((row[0], branch, name)), branch in listed) for name in LISTS}
            for branch in BRANCHES
        }
    return found


def _repos(connection: Connection, params: Mapping[str, Any]) -> list[Any]:
    """The rows of `REPOS`; `not_found` without one. Without JIT, whose compiling takes longer than the reads
    (`pull_overview.NO_JIT`)."""
    connection.execute(pull_overview.NO_JIT)
    rows = connection.execute(REPOS, params).fetchall()
    if not rows:
        raise HubError("not_found")
    return rows


def overview(
    connection: Connection,
    org: UUID,
    user: UUID,
    owner: str,
    *,
    now: datetime,
    records: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/github/{owner}` (module docstring) for the member `user`, `owner` in lower case; `records` is
    the switch `records_decide` (`review_source.params`), `limit` the rows of the table of the ignored, all without
    it."""
    params = {**_params(org, owner, now), **review_source.params(records), "limit": IGNORED_MAX}
    rows = _repos(connection, params)
    lists = _lists_of(rows, connection.execute(LIST_COUNTS, params).fetchall())
    heads = _heads(connection, rows)
    repos = [_repo(row, lists[row[0]], heads, now) for row in rows]
    readable = pull_overview.readable(connection, org, user)
    totals, missing = _totals(repos)
    good = {row[1]: _last_good(row) for row in rows}
    return {
        "owner": owner,
        "now": format_time(now),
        "totals": totals,
        "missing": {"repos": int(rows[0][10]), **missing},
        "ignored": [_entry(row, readable) for row in connection.execute(IGNORED, params).fetchall()],
        "ignored_by_repo": _table(repos, good, _markers(connection, rows, params))[:limit],
        "repos": repos,
    }


@dataclass(frozen=True)
class Filter:
    """The filters of `entries`: one of `LISTS` or both, a repository of the owner by its name in lower case, one of
    `BRANCHES`, one of `FILTERS` or `SKIPPED` (of the test runs on `develop` alone); `after` is the position of the last
    row of the page before."""

    list: str | None = None
    repo: str | None = None
    branch: str = "develop"
    state: str | None = None
    after: int = 0


def _where(found: Filter) -> LiteralString:
    """The condition of the filter `state` on the judged rows."""
    if found.state in (None, SKIPPED):
        return "true"
    if found.state in ROW_STATES:
        return "verdict = %(state)s"
    flags: Mapping[str, LiteralString] = {"never": "never", "slow": "slow", "expiring": EXPIRING, "invalid": "invalid"}
    return flags[found.state]


def entries(
    connection: Connection, org: UUID, user: UUID, owner: str, found: Filter, *, now: datetime, records: bool = False
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/github/{owner}/entries` (module docstring): one page of the rows, the worst first, for
    `state` `ignored` and `expiring` the ones whose time ends first. `repos` names the owner's repositories with the
    state of the lists asked for, so a repository without rows says why; `not_found` for a repository that is none of
    them, the same answer as for an unknown owner."""
    skipped = found.state == SKIPPED
    if skipped:
        found = replace(found, list=TESTS, branch="develop")
    params = {
        **_params(org, owner, now),
        **review_source.params(records),
        "branch": found.branch,
        "lists": list(LISTS) if found.list is None else [found.list],
        "repo": None if found.repo is None else f"{owner}/{found.repo}",
        "state": found.state,
        "after": found.after,
        "limit": PAGE + 1,
    }
    rows = _repos(connection, params)
    if found.repo is not None and params["repo"] not in {row[1] for row in rows}:
        raise HubError("not_found")
    lists = _lists_of(rows, connection.execute(LIST_COUNTS, params).fetchall())
    where: LiteralString = "AND e.branch = %(branch)s AND e.list = ANY(%(lists)s)"
    if found.repo is not None:
        where += " AND r.full_name = %(repo)s"
    order: LiteralString = "due_at, " + _SOONEST if found.state in ("ignored", "expiring", SKIPPED) else _WORST
    source: LiteralString = "judged"
    judged = JUDGED.replace("{where}", where)
    if skipped:
        order, source, judged = order + ", line", "skipped", judged + IGNORED_TESTS
    query: LiteralString = (
        "WITH "
        + LISTED
        + ", "
        + judged
        + ", picked AS MATERIALIZED (SELECT *, row_number() OVER (ORDER BY "
        + order
        + ") AS position FROM "
        + source
        + " WHERE "
        + _where(found)
        + "), page AS (SELECT * FROM picked WHERE position > %(after)s ORDER BY position"
        " LIMIT %(limit)s) SELECT " + _ENTRY + ", j.position FROM page j" + _TARGET + " ORDER BY j.position"
    )
    page = connection.execute(query, params).fetchall()
    readable = pull_overview.readable(connection, org, user)
    more = len(page) > PAGE
    names = LISTS if found.list is None else (found.list,)
    markers = _markers(connection, rows, params) if skipped else {}
    chosen = [row for row in rows if found.repo is None or row[1] == params["repo"]]
    total: int | None = None
    if skipped:  # the sum of the numbers already kept, as the table of the ignored shows it
        runs = [_list_cell(lists[row[0]][found.branch][TESTS], None, None) for row in chosen]
        total = _sum([cell["count"] for cell in (*runs, *(markers[row[1]] for row in chosen))])
    elif any(lists[row[0]][found.branch][name]["counts"] is not None for row in chosen for name in names):
        count: LiteralString = "WITH " + LISTED + ", " + judged + " SELECT count(*) FROM judged WHERE " + _where(found)
        counted = connection.execute(count, params).fetchone()
        total = None if counted is None else int(counted[0])
    return {
        "owner": owner,
        "now": format_time(now),
        "branch": found.branch,
        "repos": [
            {
                "repo": row[1],
                "read_at": _time(row[3]),
                "problem": _problem(row, now),
                "lists": {name: lists[row[0]][found.branch][name] for name in names},
                "markers": markers.get(row[1]),
            }
            for row in rows
        ],
        "total": total,
        "entries": [_entry(row, readable) for row in page[:PAGE]],
        "next": int(page[PAGE - 1][19]) if more else None,
    }
