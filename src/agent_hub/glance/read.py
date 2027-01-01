"""The answer of `GET /v1/tasks/{task}/glance` (contracts/changes/TASK-GLANCE.md), read from the database only.

The caller has checked that the user reads the task and reads everything in one `REPEATABLE READ` transaction: the task
row, its attention record and usage totals as `GET /v1/tasks/{task}` answers them, the newest operation, the operation a
waiting task waits on, the main session's model, and the pull requests of the core repositories (ADR-1137) the task is
responsible for with their stages and reverts - a few statements over indexes, no call to GitHub.

**The state word** (`state_word`): `done` for a closed task, `failed` for a failed one or one whose attention record
says `failed`, `unknown` for a resting one whose record says so (`blocked/pulls_unheard`: the computer of its agent
takes no notice of the hub; `attention.derive.UNPROVEN`: the hub cannot prove its end, ADR-4681), `working` while the
attention record's category is `working` (or, without a record, while
the task is working), `waiting` for every other open task. A client of before ADR-4759 refuses a word it does not know,
so `state` stays `waiting` for the states of that decision; `state_word` beside it is the same word, except `pending`
for a task that waits for something other than a person and `unknown` for one the hub cannot know about, and `wait`
names the cause and the beginning of either (`wait_of`): as the task row holds them, and for a task that has no place
yet or starts as its attention record does.

**The task's pull requests** (ADR-1137 section 6): a pull request of a core repository belongs to the task when its
responsible task (`agent_hub.pulls.tasks.responsible_join`, the rule the pull request reads answer) is this task: the
open task of its newest `created` row, else the newest open task with a row in a working role (a `read`, `commented`,
`reviewed`, `updated` or `merged` row alone never counts), else the closed task of its newest `created` row, else the
task of its newest title row, else the one task its stored title's prefix names. `link` is `title` when the title
rule named it, else `operation`. The candidates are the pull requests of the task's own rows (index
`core_pull_task_task`) and those whose title starts with the task's first eight hex digits and ` - ` while no other
task of the organization has those digits (index `core_pull_title_prefix`); the rule is applied to them only.

**Stages** of a merged pull request (`stages_of`): the flow of its repository from `core_repos.json` (read once per
process; the file is part of the hub's image). The base is reached by the merge (`via: merge`, at `merged_at`). A later
branch shows its row of `hub.core_pull_stage` (`agent_hub.glance.check`); without one it is `unknown` with the
repository's read error, `throttled` or `reader_not_configured` (the reader's state of `hub.core_repo`), else
`not_checked`. An outstanding stage names the open release pull request into the branch from the branch before it; a
reached one names the release pull request that carried it. A base outside the flow shows the base and every branch
of the flow `unknown` with `base_not_listed`.
**Revert**: the newest pull request of `hub.core_pull_revert` that reverted it and was not reverted itself.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention.derive import NEEDS_DECISION, PENDING, UNKNOWN
from agent_hub.attention.store import row_json as attention_row_json
from agent_hub.consumption.totals import usage_totals
from agent_hub.crypto.encoding import format_time
from agent_hub.glance import check
from agent_hub.pulls import review_source, tasks
from agent_hub.sessions import rows

Connection = psycopg.Connection[Any]
LIMIT = 100
WORKING_STATES = frozenset({"working"})
WAIT_WORDS = frozenset({PENDING, UNKNOWN})
"""The states of a task and the categories of its record that are no wait for a person (`wait_of`)."""
READ_ERRORS = frozenset({"alias_unmapped", "not_installed", "forbidden"})

flows = functools.cache(check.flows)
"""The flows of `core_repos.json` (read once per process: the file is part of the hub's image)."""


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def state_word(task: Mapping[str, Any], attention: Mapping[str, Any] | None) -> str:
    """The one state word (module docstring)."""
    if task["state"] == "closed":
        return "done"
    if task["state"] == "failed" or (attention is not None and attention.get("agent_state") == "failed"):
        return "failed"
    if attention is not None:
        if attention.get("agent_state") == "unknown" and attention["category"] != UNKNOWN:
            return "unknown"
        return "working" if attention["category"] == "working" else "waiting"
    return "working" if task["state"] in WORKING_STATES else "waiting"


def wait_of(
    word: str, task: Mapping[str, Any], attention: Mapping[str, Any] | None
) -> tuple[str, dict[str, Any] | None]:
    """`state_word` and `wait` (module docstring) from the rows the glance reads anyway. A record that asks a person
    keeps `waiting`: that is what the task waits for."""
    category = None if attention is None else attention["category"]
    if word != "waiting" or category == NEEDS_DECISION:
        return word, None
    if task["state"] in WAIT_WORDS:
        return task["state"], {"cause": task["state_reason"], "since": task["state_at"]}
    if attention is not None and category in WAIT_WORDS:
        return attention["category"], {"cause": attention["reason"], "since": attention["since"]}
    return word, None


def last_step(connection: Connection, task_id: UUID) -> dict[str, Any] | None:
    """The task's newest operation (`operation_task` index)."""
    row = connection.execute(
        "SELECT id, type, state, COALESCE(finished_at, started_at, decided_at, created_at) FROM hub.operation"
        " WHERE task_id = %s ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    if row is None:
        return None
    return {"operation_id": str(row[0]), "type": row[1], "state": row[2], "at": format_time(row[3])}


def waiting(connection: Connection, word: str, attention: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """What a waiting task waits for, from its attention record of the category `needs_decision`."""
    if word != "waiting" or attention is None or attention["category"] != NEEDS_DECISION:
        return None
    operation = None
    if attention.get("ref_kind") == "operation" and attention.get("ref_id") is not None:
        operation = connection.execute(
            "SELECT id, type, params_event_id FROM hub.operation WHERE id = %s", (attention["ref_id"],)
        ).fetchone()
    return {
        "reason": attention["reason"],
        "action": attention.get("next_action"),
        "operation_id": None if operation is None else str(operation[0]),
        "operation_type": None if operation is None else operation[1],
        "params_event_id": None if operation is None or operation[2] is None else str(operation[2]),
        "since": attention["since"],
    }


def model_of(connection: Connection, task: Mapping[str, Any]) -> str | None:
    """The model of the main session, else the task's chosen model."""
    main = task.get("main_session_id")
    if main is not None:
        found = connection.execute("SELECT model_id FROM hub.session WHERE id = %s", (main,)).fetchone()
        if found is not None and found[0] is not None:
            return str(found[0])
    chosen = task.get("model_id")
    return None if chosen is None else str(chosen)


def title_prefix(connection: Connection, task_id: UUID, org_id: UUID) -> str | None:
    """`<8 hex> - ` of the task when no other task of the organization has its first eight hex digits, else None."""
    head = str(task_id)[:8]
    found = connection.execute(
        "SELECT count(*) FROM (SELECT 1 FROM hub.task WHERE id BETWEEN %s AND %s AND org_id = %s LIMIT 2) t",
        (f"{head}-0000-0000-0000-000000000000", f"{head}-ffff-ffff-ffff-ffffffffffff", org_id),
    ).fetchone()
    return f"{head} - " if found is not None and found[0] == 1 else None


_SHOWN = review_source.SHOWN
_PULL_COLUMNS = (
    "p.repo_id, r.full_name, r.alias, r.read_error, r.reader, p.number, p.title, p.author, p.draft, p.state, p.base,"
    " p.head, p.head_sha, p.created_at, p.merged_at, p.closed_at, "
    + ", ".join(_SHOWN[f"review{run}_{name}"] for run in (1, 2) for name in ("count", "result", "head_sha", "on_head"))
    + ", p.ci, p.mergeable, p.mergeable_current, "
    + _SHOWN["merge_ready"]
    + ", "
    + _SHOWN["merge_hold"]
    + ", p.read_at, COALESCE(tk.via, CASE WHEN tm.n = 1 THEN 'title' END)"
)
"""The columns of a pull request of the task; the review columns, `merge_ready` and what holds the merge as a page shows
them (`review_source.SHOWN`, joined by `review_source.join`, the parameters of `review_source.params`)."""
_PULLS = (
    "WITH candidate AS (SELECT x.repo_id, x.number FROM hub.core_pull_task x"
    " WHERE x.task_id = %(task)s AND x.org_id = %(org)s"
    " UNION SELECT p.repo_id, p.number FROM hub.core_pull p"
    " WHERE %(prefix)s::text IS NOT NULL AND p.org_id = %(org)s AND left(p.title, 11) = %(prefix)s::text)"
    f" SELECT {_PULL_COLUMNS}, count(*) OVER () FROM candidate c"
    " JOIN hub.core_pull p ON p.repo_id = c.repo_id AND p.number = c.number AND p.org_id = %(org)s"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    + tasks.responsible_join(repo="p.repo_id", number="p.number", title="p.title")
    + review_source.join()
    + " WHERE t.id = %(task)s ORDER BY p.created_at DESC, p.number DESC LIMIT %(limit)s"
)
"""The task's pull requests (module docstring): the candidates - the pull requests of the task's own rows (index
`core_pull_task_task`) and those whose title has the task's prefix (index `core_pull_title_prefix`) - whose responsible
task (`agent_hub.pulls.tasks.responsible_join`) is this task, with the rule that named it (`via`)."""


def url_of(full_name: str, number: int) -> str:
    return f"https://github.com/{full_name}/pull/{number}"


def _review(count: int, result: str | None, head: str | None, on_head: bool) -> dict[str, Any]:
    return {
        "count": count,
        "result": result,
        "head_sha": head,
        "on_head": on_head,
        "done": on_head and result == "no_defect",
    }


def _pull_state(state: str, draft: bool) -> str:
    return "draft" if state == "open" and draft else state


def _release(row: tuple[Any, ...], full_name: str) -> dict[str, Any]:
    number, _base, _head, state, draft, merged_at = row
    return {
        "number": int(number),
        "url": url_of(full_name, int(number)),
        "state": _pull_state(state, draft),
        "merged_at": _time(merged_at),
    }


def _missing(read_error: str | None, reader: str) -> str:
    """The reason of a stage without a row (module docstring)."""
    if read_error in READ_ERRORS:
        return str(read_error)
    return {"throttled": "throttled", "not_configured": "reader_not_configured"}.get(reader, "not_checked")


def _stage(branch: str, state: str, **values: Any) -> dict[str, Any]:
    found = {"via": None, "at": None, "reason": None, "release_pull": None, "checked_at": None}
    return {"branch": branch, "state": state, **found, **values}


@functools.cache
def _keyed(full_name: str, alias: str | None) -> tuple[str, ...]:
    return flows().get(f"alias:{alias}" if alias is not None else full_name, ())


def stages_of(
    pull: Mapping[str, Any],
    stored: Mapping[str, tuple[Any, ...]],
    releases: Mapping[int, tuple[Any, ...]],
    open_releases: Sequence[tuple[Any, ...]],
) -> list[dict[str, Any]]:
    """The stages of one merged pull request (module docstring)."""
    flow, base, full_name = _keyed(pull["repo"], pull["alias"]), pull["base"], pull["repo"]
    merged = _stage(base, "reached", via="merge", at=pull["merged_at"])
    if base not in flow:
        return [merged, *(_stage(b, "unknown", reason="base_not_listed") for b in flow)][:8]
    found = [merged]
    prev = base
    for branch in flow[flow.index(base) + 1 :]:
        row = stored.get(branch)
        if row is None:
            found.append(_stage(branch, "unknown", reason=_missing(pull["read_error"], pull["reader"])))
        else:
            state, via, reached_at, reason, number, checked_at = row
            release = None
            if state == "outstanding":
                candidates = [r for r in open_releases if r[1] == branch and r[2] == prev]
                release = _release(candidates[0], full_name) if candidates else None
            elif number is not None and number in releases:
                release = _release(releases[number], full_name)
            found.append(
                _stage(
                    branch,
                    state,
                    via=via,
                    at=_time(reached_at),
                    reason=reason,
                    release_pull=release,
                    checked_at=_time(checked_at),
                )
            )
        prev = branch
    return found


def _wanted(pulls: Sequence[Mapping[str, Any]]) -> dict[str, list[Any]]:
    return {"repos": [p["repo_id"] for p in pulls], "numbers": [p["number"] for p in pulls]}


_WANTED = "w(repo_id, number) AS (SELECT * FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]))"


def _stored(connection: Connection, pulls: Sequence[Mapping[str, Any]]) -> dict[tuple[UUID, int], dict[str, Any]]:
    found: dict[tuple[UUID, int], dict[str, Any]] = {}
    for repo_id, number, branch, *rest in connection.execute(
        f"WITH {_WANTED} SELECT s.repo_id, s.number, s.branch, s.state, s.via, s.reached_at, s.reason,"
        " s.release_number, s.checked_at FROM w JOIN hub.core_pull_stage s ON s.repo_id = w.repo_id"
        " AND s.number = w.number",
        _wanted(pulls),
    ).fetchall():
        found.setdefault((repo_id, int(number)), {})[str(branch)] = tuple(rest)
    return found


def _releases(
    connection: Connection, pulls: Sequence[Mapping[str, Any]], stored: Mapping[tuple[UUID, int], dict[str, Any]]
) -> tuple[dict[tuple[UUID, int], tuple[Any, ...]], dict[UUID, list[tuple[Any, ...]]]]:
    """The release pull requests the stages name, and the open release pull requests of the repositories (newest
    first)."""
    named = sorted({(repo, row[4]) for (repo, _), rows_ in stored.items() for row in rows_.values() if row[4]})
    found: dict[tuple[UUID, int], tuple[Any, ...]] = {}
    if named:
        for repo_id, *rest in connection.execute(
            f"WITH {_WANTED} SELECT p.repo_id, p.number, p.base, p.head, p.state, p.draft, p.merged_at FROM w"
            " JOIN hub.core_pull p ON p.repo_id = w.repo_id AND p.number = w.number",
            {"repos": [r for r, _ in named], "numbers": [n for _, n in named]},
        ).fetchall():
            found[(repo_id, int(rest[0]))] = tuple(rest)
    opened: dict[UUID, list[tuple[Any, ...]]] = {}
    repos = sorted({p["repo_id"] for p in pulls if p["state"] == "merged"}, key=str)
    if repos:
        for repo_id, *rest in connection.execute(
            "SELECT repo_id, number, base, head, state, draft, merged_at FROM hub.core_pull"
            " WHERE repo_id = ANY(%s::uuid[]) AND state = 'open' AND release ORDER BY created_at DESC, number DESC",
            (repos,),
        ).fetchall():
            opened.setdefault(repo_id, []).append(tuple(rest))
    return found, opened


def _reverts(connection: Connection, pulls: Sequence[Mapping[str, Any]]) -> dict[tuple[UUID, int], dict[str, Any]]:
    found: dict[tuple[UUID, int], dict[str, Any]] = {}
    for repo_id, number, by_number, merged_at, full_name in connection.execute(
        f"WITH {_WANTED} SELECT v.repo_id, v.number, b.number, b.merged_at, r.full_name FROM w"
        " JOIN hub.core_pull_revert v ON v.repo_id = w.repo_id AND v.number = w.number"
        " JOIN hub.core_pull b ON b.repo_id = v.repo_id AND b.number = v.by_number"
        " JOIN hub.core_repo r ON r.id = v.repo_id"
        " WHERE NOT EXISTS (SELECT 1 FROM hub.core_pull_revert u WHERE u.repo_id = v.repo_id"
        " AND u.number = v.by_number) ORDER BY b.merged_at DESC, b.number DESC",
        _wanted(pulls),
    ).fetchall():
        url = url_of(str(full_name), int(by_number))
        found.setdefault(
            (repo_id, int(number)), {"number": int(by_number), "url": url, "merged_at": format_time(merged_at)}
        )
    return found


def _pull(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        repo_id,
        full_name,
        alias,
        read_error,
        reader,
        number,
        title,
        author,
        draft,
        state,
        base,
        head,
        head_sha,
        created_at,
        merged_at,
        closed_at,
        r1_count,
        r1_result,
        r1_head,
        r1_on,
        r2_count,
        r2_result,
        r2_head,
        r2_on,
        ci,
        mergeable,
        mergeable_current,
        merge_ready,
        merge_hold,
        read_at,
        via,
    ) = row
    return {
        "repo_id": repo_id,
        "read_error": read_error,
        "reader": reader,
        "repo": str(full_name),
        "alias": alias,
        "number": int(number),
        "title": title,
        "url": url_of(str(full_name), int(number)),
        "author": author,
        "state": _pull_state(state, draft),
        "base": base,
        "head": head,
        "head_sha": head_sha,
        "link": "title" if via == "title" else "operation",
        "created_at": format_time(created_at),
        "merged_at": _time(merged_at),
        "closed_at": _time(closed_at),
        "review1": _review(r1_count, r1_result, r1_head, r1_on),
        "review2": _review(r2_count, r2_result, r2_head, r2_on),
        "ci": ci,
        "mergeable": mergeable if mergeable is not None and mergeable_current else "unknown",
        "merge_ready": merge_ready,
        "merge_hold": merge_hold,
        "read_at": format_time(read_at),
    }


INTERNAL = ("repo_id", "read_error", "reader")
"""Fields of a pull request the answer does not carry (the reasons of its stages come from them)."""


def pulls_of(
    connection: Connection, task_id: UUID, org_id: UUID, *, now: datetime, records: bool = False
) -> tuple[list[dict[str, Any]], int]:
    """The task's pull requests with their stages and reverts (module docstring) as they stand at `now`, and how many
    there are; `records` is the switch `records_decide` (`review_source.params`)."""
    prefix = title_prefix(connection, task_id, org_id)
    params = {"task": task_id, "org": org_id, "prefix": prefix, "limit": LIMIT, **review_source.params(records, now)}
    found = connection.execute(_PULLS, params).fetchall()
    total = int(found[0][-1]) if found else 0
    pulls = [_pull(row[:-1]) for row in found]
    if not pulls:
        return [], total
    stored = _stored(connection, pulls)
    named, opened = _releases(connection, pulls, stored)
    reverted = _reverts(connection, pulls)
    answer = []
    for pull in pulls:
        key = (pull["repo_id"], pull["number"])
        releases = {number: row for (repo, number), row in named.items() if repo == pull["repo_id"]}
        merged = pull["state"] == "merged"
        stages = stages_of(pull, stored.get(key, {}), releases, opened.get(pull["repo_id"], [])) if merged else []
        shown = {name: value for name, value in pull.items() if name not in INTERNAL}
        answer.append({**shown, "reverted_by": reverted.get(key), "stages": stages})
    return answer, total


def glance(connection: Connection, task_id: UUID, *, now: datetime, records: bool = False) -> dict[str, Any]:
    """The glance of a task the caller reads at `now` (module docstring); `records` is the switch `records_decide`."""
    task = rows.task_json(connection, task_id)
    assert task is not None
    attention = attention_row_json(connection, task_id)
    word = state_word(task, attention)
    shown, wait = wait_of(word, task, attention)
    pulls, total = pulls_of(connection, task_id, UUID(str(task["org_id"])), now=now, records=records)
    return {
        "task": task,
        "attention": attention,
        "usage": usage_totals(connection, task_id),
        "state": word,
        "state_word": shown,
        "wait": wait,
        "state_since": attention["since"] if attention is not None else task["state_at"],
        "last_step": last_step(connection, task_id),
        "waiting": waiting(connection, word, attention),
        "model_id": model_of(connection, task),
        "subagents": {
            "active": 0 if attention is None else attention["subagents_active"],
            "total": 0 if attention is None else attention["subagents_total"],
        },
        "pulls": pulls,
        "pulls_total": total,
    }
