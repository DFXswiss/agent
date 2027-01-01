"""ADR-1191 (violation V9 of `docs/platform/hub-call-inventory.md`): a page of `POST /v1/device/pr-outcomes` costs the
same statements and waits for the database whatever the number of its items, and answers and writes what its items
answered and wrote with a read and a write each.

`by_item` is that former way, kept here as the reference: the session of a platform device, the core repository, the
carried runs, the obligation of a core pull request, each new obligation and step, each fix pull request and the credit
of each task by a statement of its own. Both run on the same random scenes (`outcomes_scene.Scene`)."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import acceptance, review2_fallback
from agent_hub.audit.chain import append_audits
from agent_hub.audit.recorder import unchanged
from agent_hub.automerge.rules import policy
from agent_hub.billing import credit
from agent_hub.central import store as central
from agent_hub.contexts.store import mark_frames
from agent_hub.contexts.watch import HUB_OUTCOME
from agent_hub.device.access import DeviceView
from agent_hub.http import timing
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import LINKS_SIGNAL, lock_tasks_sent
from agent_hub.tasks import completion, obligations
from agent_hub.tasks.completion import Item
from agent_hub.tasks.obligations import Facts, Obligation
from agent_hub.urgency import rule
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.outcomes_scene import NOW, Plain, Scene

Connection = psycopg.Connection[Any]
Scope = tuple[UUID, UUID, UUID]
SCENES, PER_DATABASE = 80, 10
WRITTEN = (
    "audit",
    "merge_obligation",
    "merge_obligation_step",
    "merge_review",
    "notification",
    "pr_link",
    "pr_link_outcome_report_day",
    "session",
    "session_transition",
    "task",
    "task_attention",
    "task_transition",
)
"""Every table a report writes; a notification without its own random ID."""


def link_by_item(connection: Connection, view: DeviceView, device: UUID, item: Item, *, executor: bool) -> Scope | None:
    """The link of one item: a session of the calling device, else, for a central executor, one of a platform device."""
    row = connection.execute(
        "SELECT s.org_id, s.wg_id, s.device_id, d.kind FROM hub.session s JOIN hub.device d ON d.id = s.device_id"
        " WHERE s.id = %s",
        (item.session_id,),
    ).fetchone()
    if row is None or not view.reads_wg(row[1]) or not (row[2] == device or (executor and row[3] == "platform")):
        return None
    found = connection.execute(
        "SELECT task_id FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s AND session_id = %s",
        (row[1], item.epoch, item.tag, item.session_id),
    ).fetchone()
    return None if found is None else (row[0], row[1], cast(UUID, found[0]))


def fix_by_item(connection: Connection, owed: Obligation) -> dict[str, Any] | None:
    """The fix pull request of one obligation in the state `fix`: a link of its task, else a core pull request."""
    epoch, tag = owed.link or (0, "")
    found = connection.execute(
        "SELECT l.epoch, l.tag FROM hub.pr_link l WHERE l.task_id = %s AND l.session_id IS NOT NULL"
        " AND l.outcome = 'merged' AND l.outcome_at > %s AND NOT (l.wg_id = %s AND l.epoch = %s AND l.tag = %s)"
        f" AND NOT ({obligations._UNREAD}) AND NOT ({HUB_OUTCOME}) ORDER BY l.outcome_at, l.epoch, l.tag LIMIT 1",
        (owed.task_id, owed.defect_at, owed.wg_id, epoch, tag),
    ).fetchone()
    if found is not None:
        return {"epoch": int(found[0]), "tag": str(found[1])}
    if owed.pull is None:
        return None
    core = connection.execute(
        "SELECT p.number FROM hub.core_pull p JOIN hub.core_pull o ON o.repo_id = p.repo_id AND o.number = %s"
        " WHERE p.repo_id = %s AND p.number <> o.number AND p.state = 'merged' AND p.base = o.base"
        " AND p.merged_at > %s AND EXISTS (SELECT 1 FROM hub.core_pull_task l WHERE l.repo_id = p.repo_id"
        " AND l.number = p.number AND l.task_id = %s) ORDER BY p.merged_at, p.number LIMIT 1",
        (owed.pull[1], owed.pull[0], owed.defect_at, owed.task_id),
    ).fetchone()
    return None if core is None else {"number": int(core[0])}


def settled_by_item(connection: Connection, tasks: Sequence[UUID], now: datetime) -> dict[UUID, list[Obligation]]:
    settled: dict[UUID, list[Obligation]] = {}
    for task_id, each in obligations.of_tasks(connection, tasks).items():
        settled[task_id] = []
        for owed in each:
            current = owed
            if not current.met and current.state == obligations.FIX:
                fix = fix_by_item(connection, current)
                if fix is not None:
                    current = obligations._step(connection, current, now, "fixed", **fix)
            if not current.met and current.state == obligations.MET:
                current = obligations._step(connection, current, now, "met")
            settled[task_id].append(current)
    return settled


def steps(connection: Connection) -> set[tuple[UUID, UUID, int]]:
    """Every kept step a list of the links shows something of: `(task, obligation, number)`, none that only says that an
    instruction was handed."""
    rows = connection.execute(
        "SELECT o.task_id, o.id, s.seq FROM hub.merge_obligation_step s JOIN hub.merge_obligation o"
        " ON o.id = s.obligation_id WHERE s.kind <> 'instructed'"
    )
    return {(row[0], row[1], row[2]) for row in rows}


def by_item(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    items: Sequence[Item],
    *,
    now: datetime,
    effects: Effects,
    root_key: bytes | None,
    booking: bool,
) -> dict[str, Any]:
    """The report with a statement per item (module docstring), its parts for the whole page as the hub runs them."""
    executor = root_key is not None and central.is_executor(connection, device, root_key)
    scopes = [link_by_item(connection, view, device, item, executor=executor) for item in items]
    tasks = sorted({scope[2] for scope in scopes if scope is not None})
    found = [(item, scope) for item, scope in zip(items, scopes, strict=True) if scope is not None]
    ordered = [(item, scope) for task_id in tasks for item, scope in found if scope[2] == task_id]
    locked = lock_tasks_sent(connection, tasks)()
    stepped = steps(connection)
    kept = obligations.known(connection, [(scope[1], item.epoch, item.tag) for item, scope in found])
    stored, booked = completion._outcomes_sent(connection, ordered, booking=booking)()
    changed = completion._record(connection, device, ordered, now, stored, booked=booked)
    moved = {cast(UUID, row.task_id) for row in changed}

    def named(item: Item, scope: Scope) -> obligations.Pull | None:
        repo = None if item.pull is None else obligations.core_repo(connection, scope[0], item.pull[0])
        return None if repo is None or item.pull is None else (repo, item.pull[1])

    for item, scope in ordered:
        link = obligations.Link(*scope, item.epoch, item.tag)
        key = (scope[1], item.epoch, item.tag)
        before = kept.obligations.get(key)
        if item.outcome == stored[key][0] == "merged":
            obligations.confirmed(link, item.reviews, now, kept)
        if item.outcome == "merged":
            obligations.observe(connection, link, item.reviews, now, named(item, scope), kept=kept)
        if item.instructed is not None:
            obligations.instructed(connection, link, item.instructed, now, kept)
        if before is None and kept.obligations.get(key) is not None:
            moved.add(scope[2])
    obligations.save_reviews(connection, kept)
    append_audits(connection, changed)
    settled = settled_by_item(connection, tasks, now)
    current = {owed.id: owed for each in settled.values() for owed in each}
    kept.obligations.update({key: current.get(owed.id, owed) for key, owed in kept.obligations.items()})
    held = obligations.holds_all(connection, settled)
    for task_id in sorted({step[0] for step in steps(connection) - stepped}):
        effects.signal(LINKS_SIGNAL, task_id=task_id)
    verdicts = completion.complete_all(
        connection, tasks, now, effects, held=held, locked=locked, close_at_most=completion.CLOSE_IN_REQUEST
    )
    closed = {task_id for task_id, verdict in verdicts.items() if verdict.state == completion.COMPLETED}
    mark_frames(connection, effects, sorted(moved - closed))
    if not closed:
        unchanged()
    orgs = {UUID(org.org_id) for org in view.orgs} | {scope[0] for _item, scope in found}
    sessions = obligations.main_sessions(connection, tasks, device)
    answers = [
        completion._answer(connection, device, item, scope, verdicts=verdicts, kept=kept, sessions=sessions)
        for item, scope in zip(items, scopes, strict=True)
    ]
    for index in completion._facts_asked(kept, items, scopes):
        item, scope = items[index], cast(Scope, scopes[index])
        answers[index]["read_reviews"] = True
        pull = named(item, scope)
        if pull is not None:
            model = review2_fallback.models_of_pulls(connection, [pull]).get(pull)
        else:
            model = review2_fallback.models_of_tasks(connection, [scope[2]]).get(str(scope[2]))
        if model is not None:
            answers[index]["review2_fallback"] = model
    core = obligations.core_repos(connection, orgs)
    return {"items": answers, **({"core_repos": core} if core else {})}


def rows(connection: Connection) -> dict[str, list[str]]:
    """Every row of the written tables."""
    found: dict[str, list[str]] = {}
    for table in WRITTEN:
        row = "to_jsonb(t) - 'id'" if table == "notification" else "to_jsonb(t)"
        found[table] = [line[0] for line in connection.execute(f"SELECT ({row})::text FROM hub.{table} t ORDER BY 1")]
    return found


@contextmanager
def seeding(database: HubDatabase) -> Iterator[tuple[Connection, Callable[[], None]]]:
    """A superuser's transaction that is rolled back; the returned function makes it the hub's role with the triggers
    of the tables on, as a request runs."""
    params: dict[str, Any] = {**database.admin_params, "dbname": database.name, "options": "-c TimeZone=UTC"}
    with (
        timing.TimedConnection.connect(**params, cursor_factory=timing.TimedCursor) as connection,
        connection.transaction(force_rollback=True),
    ):

        def ready() -> None:
            connection.execute("SET LOCAL session_replication_role = origin")
            connection.execute(f'SET LOCAL ROLE "{database.writer_role}"')
            connection.execute("SET LOCAL search_path = pg_catalog, hub, pg_temp")

        yield connection, ready


def numbered(monkeypatch: pytest.MonkeyPatch) -> None:
    """The IDs of new obligations from 1 on, so two runs name the same rows."""
    count = itertools.count(1)
    monkeypatch.setattr(
        obligations, "uuid7", lambda _ms=None: str(UUID(int=(0x01A2 << 112) | (7 << 76) | (2 << 62) | next(count)))
    )


Reported = tuple[dict[str, Any], str, dict[str, list[str]]]
"""What one report answered, the frames and signals it left for after its commit, and every row after it."""


@pytest.mark.parametrize("first", range(0, SCENES, PER_DATABASE))
def test_a_page_answers_and_writes_what_its_items_did_one_by_one(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, first: int
) -> None:
    """Four reports in a row on each scene: a page, the same page again (the repeated request), another page, and the
    first one in reverse order."""
    for seed in range(first, first + PER_DATABASE):
        expected, found = both(migrated_db, monkeypatch, seed)
        for index, (before, after) in enumerate(zip(expected, found, strict=True)):
            assert after == before, f"scene {seed}, report {index}"


def both(database: HubDatabase, monkeypatch: pytest.MonkeyPatch, seed: int) -> tuple[list[Reported], list[Reported]]:
    """The four reports of a scene with a statement per item (`by_item`) and as the hub runs them, each from the same
    rows in one transaction."""
    with seeding(database) as (connection, ready):
        scene = Scene(connection, seed)
        pick = scene.pick
        monkeypatch.setitem(completion._bound, "todos", pick.random() < 0.5)
        held, effective, executor = pick.random() < 0.5, pick.random() < 0.6, pick.random() < 0.35
        monkeypatch.setattr(rule, "enabled", lambda: held)
        monkeypatch.setattr(credit, "active", lambda _connection, _now: True)
        monkeypatch.setattr(acceptance, "accepted", lambda program: effective and program == "codex-app-server")
        monkeypatch.setattr(policy, "gates_take_decision", lambda: effective)
        monkeypatch.setattr(central, "is_executor", lambda _connection, device, _key: device == scene.executor)
        device = scene.executor if executor else scene.own
        view, booking = scene.view(), pick.random() < 0.4
        root_key = b"key" if pick.random() < 0.9 else None
        first = scene.page()
        pages = [first, first, scene.page(), first[::-1]]
        ready()
        all_at_once = credit.exhausted_orgs

        def one_by_one(of: Connection, orgs: Sequence[str], now: datetime) -> Mapping[str, bool]:
            return {org: all_at_once(of, [org], now)[org] for org in orgs}

        def run(report: Callable[..., dict[str, Any]]) -> list[Reported]:
            numbered(monkeypatch)
            found: list[Reported] = []
            with connection.transaction(force_rollback=True):
                for index, items in enumerate(pages):
                    effects, now = Effects(), NOW + timedelta(minutes=5 * index)
                    body = report(
                        connection, view, device, items, now=now, effects=effects, root_key=root_key, booking=booking
                    )
                    found.append((body, repr(sorted(vars(effects).items())), rows(connection)))
            return found

        with monkeypatch.context() as patch:
            patch.setattr(credit, "exhausted_orgs", one_by_one)
            expected = run(by_item)
        return expected, run(completion.report)


CLEAN, MISSING, DEFECTS = Facts("ok", "clean"), Facts("ok", "missing"), Facts("ok", "defects")


@pytest.mark.parametrize(
    ("facts", "platform", "waiting"),
    [
        pytest.param(CLEAN, False, False, id="clean"),
        pytest.param(MISSING, False, False, id="missing"),
        pytest.param(DEFECTS, False, False, id="defects"),
        pytest.param(CLEAN, True, False, id="central"),
        pytest.param(CLEAN, False, True, id="quota"),
    ],
)
def test_a_page_costs_the_same_statements_and_waits_whatever_its_size(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, facts: Facts, platform: bool, waiting: bool
) -> None:
    """The first report of a page and its repetition, with 1, 10 and `MAX_ITEMS` items: clean merges, merges that open
    an obligation without and with a defect, sessions of platform devices and tasks that wait for model quota."""
    counted: list[bool] = []
    original = timing.statement_done

    def done(query: Any, seconds: float, *, command: bool = False, **shape: Any) -> None:
        counted.append(bool(shape))  # a wait of the pipeline is counted under a fixed shape
        original(query, seconds, command=command, **shape)

    monkeypatch.setattr(credit, "active", lambda _connection, _now: True)
    with seeding(migrated_db) as (connection, ready):
        plain = Plain(connection)
        monkeypatch.setattr(central, "is_executor", lambda _connection, device, _key: device == plain.executor)
        device, owner = (plain.executor, plain.platform) if platform else (plain.own, plain.own)
        pages = [plain.page(count, facts, device=owner, waiting=waiting) for count in (1, 10, completion.MAX_ITEMS)]
        ready()
        costs: list[list[tuple[int, int]]] = []
        monkeypatch.setattr(timing, "statement_done", done)
        for items in pages:
            costs.append([])
            for minute in (0, 5):
                counted.clear()
                now, effects = NOW + timedelta(minutes=minute), Effects()
                body = completion.report(
                    connection, plain.view(), device, items, now=now, effects=effects, root_key=b"key"
                )
                assert all(item["found"] for item in body["items"])
                costs[-1].append((len(counted) - sum(counted), sum(counted)))
    print("statements and waits of the first report and its repetition, by page size:", costs)
    assert costs[1] == costs[0]
    assert costs[2] == costs[0]
