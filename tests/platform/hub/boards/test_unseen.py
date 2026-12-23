"""U-HUB-boards (ADR-906 section 3; section 12, invariant 2; work package WM-05): nothing a reader can fetch tells how
many tasks they cannot read were created between two of their tasks, or stood packed in the run of a spread.

The rank is hub-internal: no answer, audit detail, frame or cursor names one. Each case is built three times - k = 0, 1
and 50 unseen tasks, each time in a fresh organization - and everything the reader can fetch is taken: the reader's
task rows, the task list in every order page by page with its cursors, the answers of the moves, the board view of a
stored board with a swimlane and a WIP limit, every page of each column's cards and of the lanes,
the audit rows the reader reads (the organization's list, the list of each of the reader's tasks, the account's) and
the notifications. After the normalisation below the three are equal byte for byte (`_same`).

- **Unseen creates:** k tasks between the reader's second and third task, in a workgroup of the same organization the
  reader cannot read or in another organization, with the organization's source of ranks on the clock and 60 s ahead
  of it (its offset `rank_offset` then rises with the first create).
- **A spread:** readable L and H adjacent at the longest rank and B 1.19 shifts above H, k unseen tasks evenly between
  H and B; the reader moves a task right after L, which needs a spread. Internally B is shifted exactly when k >= 1
  (asserted: the run stops at the first task with room behind it, readable or not); nothing the reader fetches shows it.
- **The observers:** the mover (a writer of the workgroup), a reader of it, and for creates in another organization
  the organization's admin. An admin of the same organization is no observer of unseen tasks: every admin reads every
  workgroup of the organization (ADR-058; `test_every_admin_reads_every_workgroup`).

Normalised: IDs (and the random IDs of invites) by their first appearance (every case has its own organization),
times (and the microseconds of a
cursor), and the audit `seq` - the row's place in the hub's one chain, which every audit row of the hub moves. In the
same organization also `number` - a task's `#<number>`, the first exception of invariant 2 - and a column's WIP count
with its mark - the exception of a bound -, both asserted on their own: they are the decided exceptions.
"""

from __future__ import annotations

import difflib
import itertools
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

import psycopg
import pytest

from agent_hub.boards import rank
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.crypto.errors import CryptoError
from tests.platform.hub.boards.support import (
    board_of,
    capture,
    column,
    fields,
    in_topic,
    move,
    ok,
    order,
    rank_many,
    rank_of,
    second_wg,
    task_of,
    topic,
)
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.tasks.support import Desk

Json = dict[str, Any]
COUNTS = (0, 1, 50)
ORDERS = ("created", "activity", "urgency", "tokens", "value", "core_time", "memory_peak", "runtime", "equivalent")
RANK = "rank"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{22}")
"""The ID of an invite: 16 random bytes in base64url."""
TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z")
CURSORS = ("next_before", "next_cursor")
WIP = 3
"""The WIP limit of the stored board's first column: the reader's three tasks fill it."""


NUMBER = ("number",)
"""The first exception of invariant 2: a task's `#<number>`, which counts the creates of its organization."""
BOUND = ("wip_count", "over_limit")
"""The exception of a bound: a column's WIP count and its mark, over every task of the column."""


class Normal:
    """The normalisation of the module docstring; `exceptions` names the keys of the decided exceptions to normalise
    as well."""

    def __init__(self, exceptions: Sequence[str] = ()) -> None:
        self.ids: dict[str, str] = {}
        self.exceptions = tuple(exceptions)

    def __call__(self, value: Any, key: str | None = None) -> Any:
        if isinstance(value, dict):
            return {name: self(value[name], name) for name in sorted(value)}
        if isinstance(value, list):
            return [self(item, key) for item in value]
        if key == "seq" or (key == "at" and isinstance(value, int)) or key in self.exceptions:
            return f"<{key}>"
        if isinstance(value, str):
            return self._text(value, key)
        return value

    def _text(self, value: str, key: str | None) -> Any:
        if key in CURSORS:
            return {"cursor": self(json.loads(b64u_decode(value)))}
        if UUID_RE.fullmatch(value) or TOKEN_RE.fullmatch(value):
            return self.ids.setdefault(value, f"id{len(self.ids)}")
        return "<time>" if TIME_RE.fullmatch(value) else value


def _get(actor: Actor, path: str, **params: Any) -> Json:
    response = actor.browser.get(path, params=params or None)
    assert response.status_code == 200, (path, response.text)
    return dict(response.json())


def _pages(actor: Actor, path: str, cursor: str, following: str, **params: Any) -> list[Json]:
    """Every page of a list, each page as answered (with its cursor)."""
    pages: list[Json] = []
    at: str | None = None
    for _ in range(200):
        page = _get(actor, path, **params, **({cursor: at} if at is not None else {}))
        pages.append(page)
        at = page.get(following)
        if at is None:
            return pages
    raise AssertionError(f"{path}: more than 200 pages")


def _no_rank_in_cursors(pages: Sequence[Json], rows: str, following: str) -> None:
    """A cursor of the order by rank names the page's last task and nothing else - never a rank."""
    for page in pages:
        if page[following] is not None:
            assert json.loads(b64u_decode(page[following])) == {"id": page[rows][-1]["task_id"]}


def _board_part(actor: Actor, org: str, ref: str) -> Json:
    """The view of a board, every page of each live column's cards and every page of the lanes."""
    base = f"/v1/orgs/{org}/boards/{ref}"
    view = _get(actor, f"{base}/view")
    cards = []
    for entry in view["columns"]:
        pages = _pages(actor, f"{base}/columns/{entry['column_id']}/cards", "cursor", "next_cursor", limit=1)
        _no_rank_in_cursors(pages, "tasks", "next_cursor")
        cards.append({"column_id": entry["column_id"], "pages": pages})
    return {"view": view, "cards": cards, "lanes": _pages(actor, f"{base}/lanes", "cursor", "next_cursor", limit=1)}


def observe(desk: Desk, actor: Actor, tasks: Sequence[str], boards: Sequence[str]) -> Json:
    """Everything `actor` can fetch of the reader's workgroup, tasks and boards (module docstring)."""
    found: Json = {"rows": [_get(actor, f"/v1/tasks/{task}") for task in tasks]}
    path = f"/v1/workgroups/{desk.wg}/tasks"
    for name in ORDERS:
        found[name] = _pages(actor, path, "before", "next_before", order=name, limit=1)
    found[RANK] = _pages(actor, path, "before", "next_before", order=RANK, limit=1)
    _no_rank_in_cursors(found[RANK], "tasks", "next_before")
    found["boards"] = [_board_part(actor, desk.org, board) for board in boards]
    found["audit"] = _pages(actor, f"/v1/orgs/{desk.org}/audit", "before", "next_before", limit=200)
    found["history"] = [
        _pages(actor, f"/v1/orgs/{desk.org}/audit", "before", "next_before", task=task, limit=200) for task in tasks
    ]
    found["account"] = _pages(actor, "/v1/me/audit", "before", "next_before", limit=200)
    found["notifications"] = _get(actor, "/v1/notifications")
    return found


def _boards(desk: Desk, topic_id: str) -> list[str]:
    """A stored board of the topic with a WIP limit on its first column and the swimlane `urgency` (the computed
    default board answers like a stored one: `test_view.py`; a topic with a live stored board has none)."""
    board, _shown = board_of(
        desk,
        topic_id,
        column(new_id(), "todo", wip_max=WIP),
        column(new_id(), "inProgress"),
        column(new_id(), "completed"),
        swimlane="urgency",
    )
    return [board]


def _wip(seen: Json) -> tuple[int, bool]:
    """`(wip_count, over_limit)` of the stored board's first column, as the observer was answered."""
    first = seen["boards"][0]["view"]["columns"][0]
    return first["wip_count"], first["over_limit"]


def _same(found: Mapping[int, Json], exceptions: Sequence[str]) -> None:
    """The observations of the three k, normalised, are equal byte for byte."""
    texts = {k: json.dumps(Normal(exceptions)(seen), sort_keys=True, indent=1) for k, seen in found.items()}
    for k in COUNTS[1:]:
        if texts[k] != texts[COUNTS[0]]:
            lines = difflib.unified_diff(texts[COUNTS[0]].splitlines(), texts[k].splitlines(), lineterm="", n=8)
            raise AssertionError(f"k = {k} differs from k = {COUNTS[0]}:\n" + "\n".join(list(lines)[:80]))


def _clock(desk: Desk) -> int:
    ((found,),) = desk.rows("SELECT floor(extract(epoch FROM clock_timestamp()) * 1000000)::bigint")
    return int(found)


def _hidden(desk: Desk, wg: str, topic_id: str) -> str:
    """A task of the topic in `wg`, created by the admin: one the reader cannot read."""
    task = capture(desk, actor=desk.scene.admin, wg=wg)
    assert fields(desk, task, {"topic_id": topic_id}, actor=desk.scene.admin).status_code == 200
    return task


def _creates(world: World, owner: psycopg.Connection[Any], k: int, *, place: str, ahead: bool) -> dict[str, Json]:
    """One case of unseen creates (module docstring): the observations of each observer."""
    desk = Desk.build(world)
    hidden_wg = second_wg(desk) if place == "workgroup" else None
    other = Desk.build(world) if place == "organization" else None
    topic_id = topic(desk)
    boards = _boards(desk, topic_id)
    (first,) = in_topic(desk, topic_id, 1)
    if ahead:
        owner.execute(
            "UPDATE hub.task_counter SET rank_last = %s WHERE org_id = %s", (_clock(desk) + 60_000_000, desk.org)
        )
    (second,) = in_topic(desk, topic_id, 1)
    for _ in range(k):
        if other is not None:
            capture(other)
        else:
            _hidden(desk, str(hidden_wg), topic_id)
    (third,) = in_topic(desk, topic_id, 1)
    ((offset,),) = desk.rows("SELECT rank_offset FROM hub.task_counter WHERE org_id = %s", desk.org)
    assert (offset > 0) == ahead  # ahead: the first create raised the offset, the next ones follow the clock plus it
    assert fields(desk, second, {"urgency": "high"}).status_code == 200
    tasks = [first, second, third]
    moves = [ok(move(desk, third, before=second)), ok(rank_many(desk, [first], after=third))]
    assert order(desk, tasks) == [third, first, second]
    observers = {"writer": desk.scene.writer, "reader": desk.scene.reader}
    if place == "organization":
        observers["admin"] = desk.scene.admin
    found = {name: observe(desk, actor, tasks, boards) for name, actor in observers.items()}
    found["writer"]["moves"] = moves
    return found


@pytest.mark.parametrize("ahead", [False, True], ids=["clock", "ahead"])
@pytest.mark.parametrize("place", ["workgroup", "organization"])
def test_unseen_creates_change_nothing_a_reader_fetches(
    world: World, owner: psycopg.Connection[Any], place: str, ahead: bool
) -> None:
    found = {k: _creates(world, owner, k, place=place, ahead=ahead) for k in COUNTS}
    same_org = place == "workgroup"
    for name in found[0]:
        _same({k: found[k][name] for k in COUNTS}, (*NUMBER, *BOUND) if same_org else ())
    # the decided exception, on its own: the WIP count is the hub's over every task of the column - in the same
    # organization the k unseen tasks of the topic count, in another one nothing does
    for k in COUNTS:
        for name in found[k]:
            load = WIP + (k if same_org else 0)
            assert _wip(found[k][name]) == (load, load > WIP)
            # and the numbering, the first exception: `#<number>` counts the creates of the organization
            numbers = [row["task"]["number"] for row in found[k][name]["rows"]]
            assert numbers[2] - numbers[1] == (k + 1 if same_org else 1)


def test_unseen_tasks_in_a_spread_change_nothing_a_reader_fetches(world: World) -> None:
    found: dict[int, dict[str, Json]] = {}
    for k in COUNTS:
        desk = Desk.build(world)
        hidden_wg = second_wg(desk)
        topic_id = topic(desk)
        boards = _boards(desk, topic_id)
        low, high, top, mover = in_topic(desk, topic_id, 4)
        hidden = [_hidden(desk, hidden_wg, topic_id) for _ in range(k)]
        prefix = rank_of(desk, low) + "1" * 28  # in the band above the head of `low`, 39 characters
        at = rank.value(prefix + "2")
        apart = rank.SHIFT * 119 // 100
        placed = {low: prefix + "1", high: prefix + "2", top: rank.text(at + apart)}
        placed.update({task: rank.text(at + (index + 1) * apart // (k + 1)) for index, task in enumerate(hidden)})
        for task, value in placed.items():
            desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", value, task)
        answer = ok(move(desk, mover, after=low))
        # the request wrote its row `task.fields` and then its one spread row - whatever the spread shifted (H for
        # k = 0; H, the unseen ones and B for k >= 1) - and no row of a neighbour
        ((own,),) = desk.rows("SELECT max(seq) FROM hub.audit WHERE action = 'task.fields' AND task_id = %s", mover)
        spread = desk.rows(
            "SELECT seq, task_id::text, detail FROM hub.audit WHERE action = 'task.rank' AND org_id = %s", desk.org
        )
        assert spread == [(int(own) + 1, mover, {"cause": "spread", "shifted": 1 if k == 0 else k + 2})]
        # inside the hub the run tells: H always moved by the shift, B exactly when unseen tasks stood packed before it
        assert rank.value(rank_of(desk, high)) - at == rank.SHIFT
        assert (rank_of(desk, top) != placed[top]) == (k >= 1)
        assert [rank_of(desk, task) for task in (low, mover, high)] == sorted(
            rank_of(desk, task) for task in (low, mover, high)
        )
        tasks = [low, high, top, mover]
        observers = {"writer": desk.scene.writer, "reader": desk.scene.reader}
        found[k] = {name: observe(desk, actor, tasks, boards) for name, actor in observers.items()}
        found[k]["writer"]["moves"] = [answer]
    for name in ("writer", "reader"):
        _same({k: found[k][name] for k in COUNTS}, BOUND)
        for k in COUNTS:
            _seq_counts_every_row(world, found[k][name])
    for k in COUNTS:
        for name in ("writer", "reader"):
            load = 4 + k
            assert _wip(found[k][name]) == (load, load > WIP)


def _seq_counts_every_row(world: World, seen: Json) -> None:
    """The only thing the audit pages tell beyond the normalised comparison: two `seq` a reader sees lie as far apart
    as the hub's chain holds rows between them - whichever organization, workgroup or cause wrote them. The pages carry
    no total, and their cursors name a `seq`."""
    rows = [row for page in seen["audit"] for row in page["rows"]]
    for newer, older in itertools.pairwise(rows):
        ((between,),) = world.rows(
            "SELECT count(*) FROM hub.audit WHERE seq > %s AND seq < %s", older["seq"], newer["seq"]
        )
        assert newer["seq"] - older["seq"] == between + 1
    for page in seen["audit"]:
        assert set(page) <= {"rows", "next_before", "actors"}
        if page["next_before"] is not None:
            assert json.loads(b64u_decode(page["next_before"])) == {"seq": page["rows"][-1]["seq"]}


PROBE_COUNTS = (0, 1, 2, 7, 50)


def _probe(world: World, k: int, *, spread: bool, story: bool) -> tuple[tuple[str, ...], tuple[int, ...], int]:
    """The reviewers' probe of the chain: the spread setup with k unseen tasks between H and B; the writer moves a
    task right after L - a story with a sub-task together with a new topic (the sub-task follows its parent: a second
    row the reader sees in the same request), or a plain task alone. `spread` False leaves L and H apart, so no spread
    is needed. `(actions the reader sees of the request, the seq differences between them, the request's rows)`; the
    request's rows are counted in the chain between two reads around it - one transaction's rows stand together, as
    the audit lock is held to its commit."""
    desk = Desk.build(world)
    hidden_wg = second_wg(desk)
    first_topic, other_topic = topic(desk), topic(desk)
    low, high, top = in_topic(desk, first_topic, 3)
    if story:
        mover = task_of(desk, "story")
        assert fields(desk, mover, {"topic_id": first_topic}).status_code == 200
        task_of(desk, "subtask", mover)
        body: Json = {"rank": {"after_task_id": low}, "topic_id": other_topic}
    else:
        (mover,) = in_topic(desk, first_topic, 1)
        body = {"rank": {"after_task_id": low}}
    hidden = [_hidden(desk, hidden_wg, first_topic) for _ in range(k)]
    prefix = rank_of(desk, low) + "1" * 28
    at = rank.value(prefix + ("2" if spread else "9"))
    apart = rank.SHIFT * 119 // 100
    placed = {low: prefix + "1", high: rank.text(at), top: rank.text(at + apart)}
    placed.update({task: rank.text(at + (index + 1) * apart // (k + 1)) for index, task in enumerate(hidden)})
    for task, value in placed.items():
        desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", value, task)
    ((before,),) = desk.rows("SELECT max(seq) FROM hub.audit")
    ok(fields(desk, mover, body))
    ((after,),) = desk.rows("SELECT max(seq) FROM hub.audit")
    ((written,),) = desk.rows(
        "SELECT count(*) FROM hub.audit WHERE seq > %s AND seq <= %s AND actor_id = %s",
        before,
        after,
        desk.scene.writer.id,
    )
    ((shifted,),) = desk.rows(
        "SELECT detail ->> 'shifted' FROM hub.audit WHERE action = 'task.rank' AND seq > %s", before
    )
    assert (int(shifted) > 0) == spread
    seen = _pages(desk.scene.reader, f"/v1/orgs/{desk.org}/audit", "before", "next_before", limit=200)
    rows = sorted(
        (
            row
            for page in seen
            for row in page["rows"]
            if before < row["seq"] <= after and not row["action"].startswith("read.")
        ),
        key=lambda row: row["seq"],
    )
    actions = tuple(row["action"] for row in rows)
    return actions, tuple(b["seq"] - a["seq"] for a, b in itertools.pairwise(rows)), int(written)


@pytest.mark.parametrize("story", [True, False], ids=["story_with_subtask_and_topic", "plain"])
def test_the_rows_a_move_writes_tell_nothing_of_unseen_tasks(world: World, story: bool) -> None:
    """Every `seq` difference between rows a reader sees of one move request, and the number of the chain's rows the
    request writes, are the same for k = 0, 1, 2, 7 and 50 unseen tasks in the spread's run and with and without a
    spread: no row per shifted neighbour, and the one spread row of the request stands after all its other rows."""
    found = {
        (k, spread): _probe(world, k, spread=spread, story=story) for k in PROBE_COUNTS for spread in (True, False)
    }
    assert len(set(found.values())) == 1, found
    actions, differences, written = next(iter(found.values()))
    # the story's row, then the hidden spread row; a story's sub-task follows its topic after the request (the job
    # `workitems.follow`, inventory V39), with its own row there: the request writes the same rows with or without one
    del story
    assert (actions, differences, written) == (("task.fields",), (), 2)


def test_every_admin_reads_every_workgroup(world: World) -> None:
    """ADR-058: a second admin of the organization reads a workgroup that was neither made for nor granted to them, so
    an admin of the same organization never stands before unseen tasks of it."""
    desk = Desk.build(world)
    hidden_wg = second_wg(desk)
    other_admin = world.user()
    world.join(desk.scene.draft, other_admin, role="admin")
    task = capture(desk, actor=desk.scene.admin, wg=hidden_wg)
    assert other_admin.browser.get(f"/v1/tasks/{task}").status_code == 200
    assert desk.scene.reader.browser.get(f"/v1/tasks/{task}").status_code == 404


def test_the_normalisation_keeps_what_it_does_not_name() -> None:
    """The normalisation leaves every other value as it is: a difference there fails the comparison."""
    normal = Normal()
    first, second = new_id(), new_id()
    assert normal({"b": [first, second, first], "a": 1}) == {"a": 1, "b": ["id0", "id1", "id0"]}
    assert normal({"seq": 4, "at": 5, "number": 7, "wip_count": 9}) == {
        "at": "<at>",
        "number": 7,
        "seq": "<seq>",
        "wip_count": 9,
    }
    assert Normal(BOUND)({"number": 7, "over_limit": True}) == {"number": 7, "over_limit": "<over_limit>"}
    assert normal({"created_at": "2026-12-14T10:00:00.000Z", "rank": "0000100i"}) == {
        "created_at": "<time>",
        "rank": "0000100i",
    }
    with pytest.raises((CryptoError, ValueError)):
        normal({"next_before": "%%"})
