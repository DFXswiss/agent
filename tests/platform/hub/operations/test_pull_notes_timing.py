"""E-87 / ADR-1191 for the notes of tasks about a pull request (ADR-2925): `POST /v1/device/operations` that writes a
note, repeats it, lists notes and refuses a plain comment, `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/notes` at
its first page, one from the middle and the ten of the card, each with its bounded count, and `GET /v1/device/notices`
and `POST /v1/device/notices/{id}` with the notes a task was not told yet, within the maximum, each single request and
each statement, at a volume beyond production's (where the table is new and empty).

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `ROWS` notes of the measured
repository, `OWN` of them about the measured pull request, told to its task and not delivered; the others about further
pull requests, half of them delivered. The figures go to the job summary and to the log (`test_task_todos_timing`).

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from functools import partial

import pytest

from agent_hub.http import timing
from agent_hub.notices import note as note_notice
from agent_hub.records import notes
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_task_todos import NUMBER, REPO, _ours, _repo
from tests.platform.hub.operations.test_task_todos_timing import BOUND_MS, REGISTER, V7, Clock
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

READ = "GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/notes"
NOTICES = "GET /v1/device/notices"
OUTCOME = "POST /v1/device/notices/{notice}"
RUNS = 15
ROWS = 50_000
OWN = 5_000
PULL = {"repo": REPO, "number": NUMBER}
_ROWS = (
    "INSERT INTO hub.pull_note (id, org_id, wg_id, repo_id, number, class, head_sha, session_id, task_id, at,"
    " told_task_id, delivered_at, delivered_by, delivered_session)"
    f" SELECT {V7}, %(org)s, %(wg)s, %(repo)s, CASE WHEN i <= %(own)s THEN %(number)s ELSE 1000 + i %% 2000 END,"
    " (ARRAY['merge_blocker','task_todo','hint','measurement'])[1 + i %% 4], lpad(to_hex(i), 40, '0'),"
    f" {V7}, {V7}, %(t0)s, CASE WHEN i <= %(own)s THEN %(task)s::uuid ELSE {V7} END,"
    " CASE WHEN i > %(own)s AND i %% 2 = 0 THEN %(t0)s::timestamptz END,"
    f" CASE WHEN i > %(own)s AND i %% 2 = 0 THEN {V7} END, CASE WHEN i > %(own)s AND i %% 2 = 0 THEN {V7} END"
    " FROM generate_series(1, %(count)s) i"
)


@pytest.fixture
def told(ops: Ops) -> str:
    """The idle main session of the task responsible for the measured pull request, beside the volume."""
    task, session = ops.session()
    values = {
        "org": ops.desk.org,
        "wg": ops.scene.wg,
        "task": task,
        "t0": ops.hub.clock(),
        "number": NUMBER,
        "own": OWN,
        "count": ROWS,
    }
    with statement_budget.fixture_setup("told"), ops.hub.pool.connection() as connection:
        values["repo"] = _ours(ops, _repo(ops), task)
        with connection.transaction():
            connection.execute(_ROWS, values)
            connection.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", (session,))
        connection.execute("ANALYZE hub.pull_note")
        counted = connection.execute(
            "SELECT count(*), count(*) FILTER (WHERE told_task_id = %s AND delivered_at IS NULL) FROM hub.pull_note",
            (task,),
        ).fetchone()
    assert counted == (ROWS, OWN)
    return session


@pytest.mark.timing
def test_the_notes_answer_within_the_maximum_at_volume(
    ops: Ops, told: str, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, asking = ops.session()
    middle = ops.desk.rows(
        "SELECT id::text FROM hub.pull_note WHERE number = %s ORDER BY id DESC OFFSET %s LIMIT 1", NUMBER, OWN // 2
    )[0][0]
    quiet(migrated_db, "hub.pull_note")  # the seed's checkpoints and autovacuum before the timed calls
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock = Clock()
    writer = ops.scene.writer.browser
    device = ops.fleet.client(ops.device)
    path = f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/{NUMBER}/notes"
    for _run in range(RUNS):
        write = ops.request(asking, notes.WRITE) | {"pull_note": PULL | {"class": "hint"}}
        first = ops.request(asking, notes.LIST) | {"pull_note": PULL}
        later = ops.request(asking, notes.LIST) | {"pull_note": PULL | {"before": middle}}
        plain = ops.request(asking, "github.comment") | {"plain_comment": PULL}
        for name, body, state in (
            ("pull.note", write, "accepted"),
            ("pull.note again", write, "accepted"),
            ("pull.note_list first", first, "accepted"),
            ("pull.note_list middle", later, "accepted"),
            ("github.comment refused", plain, "rejected"),
        ):
            assert clock(f"{REGISTER} {name}", partial(ops.register, body))["state"] == state, name
        for name, params, size in (
            ("first", {}, notes.PAGE),
            ("middle", {"before": middle}, notes.PAGE),
            ("card", {"limit": "10"}, 10),
        ):
            read = clock(f"{READ} {name}", partial(writer.get, path, params=params))
            assert (len(read["notes"]), read["total"]) == (size, None)  # more than the hub counts
        listed = clock(NOTICES, partial(device.get, "/v1/device/notices"))["notices"]
        [notice] = [item for item in listed if item["kind"] == note_notice.KIND]
        assert (notice["session_id"], len(notice["covers"])) == (told, note_notice.BATCH)
        answer = {"kind": note_notice.KIND, "session_id": told, "covers": notice["covers"]}
        target = f"/v1/device/notices/{notice['id']}"
        for outcome, state in (("held", "open"), ("delivered", "delivered"), ("delivered", "delivered")):
            sent = partial(device.post, target, json=answer | {"outcome": outcome})
            assert clock(f"{OUTCOME} {outcome}", sent) == {"state": state}
    snapshot = figures.snapshot().statements
    outcome_owner = {kept.owner for kept in snapshot if kept.owner.startswith("POST /v1/device/notices/")}
    owners = {REGISTER, READ, NOTICES} | outcome_owner
    statements = [kept for kept in snapshot if kept.owner in owners]
    assert outcome_owner
    assert {kept.owner for kept in statements} == owners
    lines = [
        f"E-87 {call}: {len(ms)} requests, slowest {max(ms):.1f} ms, median {sorted(ms)[len(ms) // 2]:.1f} ms"
        for call, ms in sorted(clock.ms.items())
    ]
    for owner in sorted(owners):
        longest = max((kept for kept in statements if kept.owner == owner), key=lambda kept: kept.largest)
        lines.append(f"E-87 {owner}: longest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    for line in lines:
        print(line)  # `pytest -s`
        job_summary(line)
    over = {call: max(ms) for call, ms in clock.ms.items() if max(ms) > BOUND_MS}
    assert not over, over
    slow = [kept for kept in statements if kept.largest * 1000 > BOUND_MS]
    assert not slow, slow
