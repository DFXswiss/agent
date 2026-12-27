"""The facts of a recorded head no task link names (`hubfacts._RECORDED`, docs/platform/pull-request-records.md):
the hub's pull request orchestration assesses every open pull request of a listed coordinated repository on the kept
facts of its head (`agent_hub.prflow.facts`), so a pull request whose current head has a review record is due for a
build also when no link of an open task, no coordinator task and no merge request names it - as DFXswiss/agent#2501,
opened by a person's push, whose assessment stayed `pending` for more than twenty minutes with both review records
kept.

Red on the old state: no build was due for such a pull request, ever."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.automerge import hubfacts, review_columns
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_decision import setting
from tests.platform.hub.automerge.test_hubfacts_lifecycle import HEAD, Scene, scene

__all__ = ["scene"]

EARLIER = "e" * 40
"""A head the pull request had before its current one (`HEAD`)."""
HEAD_INDEXES = ("pull_record_review", "pull_record_head")
"""The indexes of the records that lead with the pull request and its head (`repo_id`, `number`, `head_sha`): on the
few rows of a test the planner may take either for the probe; both read exactly the records of the head."""


def _due(scene: Scene) -> list[int]:
    with scene.desk.hub.pool.connection() as connection:
        return [pull.number for pull in hubfacts.due(connection, scene.desk.hub.clock())]


def _record(scene: Scene, head: str, run: int) -> None:
    """A review record of run `run` of `head` of the scene's pull request."""
    scene.desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, now(), %s, 1,"
        " ARRAY['model-lane'], 0, 0, 0)",
        uuid7(),
        scene.desk.org,
        scene.desk.wg,
        str(scene.repo.id),
        support.NUMBER,
        head,
        uuid7(),
        uuid7(),
        run,
    )


def test_a_review_record_of_the_current_head_makes_a_pull_request_no_link_names_due(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(review_columns, "_BOUND", [True])  # the switch `records_decide`
    assert _due(scene) == [support.NUMBER]  # the link is a candidate
    status, body = setting(scene.checkpoints, "off")
    assert status == 200, body
    assert _due(scene) == []  # set off: no candidate, no coordinator, no request, no record
    _record(scene, EARLIER, 1)
    assert _due(scene) == []  # a record of an earlier head makes nothing due
    _record(scene, HEAD, 1)
    assert _due(scene) == [support.NUMBER]
    _record(scene, HEAD, 2)
    assert _due(scene) == [support.NUMBER]  # one build for both records of the head
    monkeypatch.setattr(review_columns, "_BOUND", [False])
    assert _due(scene) == []  # with the switch off nothing reads the records (`test_record_readers`)


def test_the_record_s_probe_reads_its_unique_index(scene: Scene, owner: psycopg.Connection[Any]) -> None:
    """ADR-1191: `_RECORDED` probes the review records of exactly the current head by the unique index
    `pull_record_review` (or `pull_record_head`, `HEAD_INDEXES`) with the head as its index condition, never a scan or
    a hashed read of all records."""
    status, body = setting(scene.checkpoints, "off")
    assert status == 200, body
    _record(scene, HEAD, 1)
    # the records of 400 earlier heads of the same pull request, analysed: an index that leads with the pull request
    # alone (`pull_record_by_pull`) reads all of them, so only an index with the head is cheap. With one record per
    # pull request both cost the same, and the planner took either
    scene.desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) SELECT gen_random_uuid(), %s, %s, %s, %s, 'review',"
        " lpad(to_hex(n), 40, '0'), gen_random_uuid(), gen_random_uuid(), now(), 1, 1, ARRAY['model-lane'], 0, 0, 0"
        " FROM generate_series(101, 500) n",
        scene.desk.org,
        scene.desk.wg,
        str(scene.repo.id),
        support.NUMBER,
    )
    owner.execute("ANALYZE hub.pull_record")  # the hub's writer may not analyse a table
    query = hubfacts._DUE
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        plan = "\n".join(
            str(row[0])
            for row in connection.execute(
                f"EXPLAIN {query}", {**hubfacts._params(scene.desk.hub.clock()), "limit": hubfacts.PER_PASS}
            ).fetchall()
        )
    lines = plan.splitlines()
    probes = [at for at, line in enumerate(lines) if "on pull_record x" in line]
    assert len(probes) == 1, plan
    assert any(f"using {index} on pull_record x" in lines[probes[0]] for index in HEAD_INDEXES), plan
    # a probe of exactly the head of each pull request, never a hashed read of every review record
    assert "Index Cond" in lines[probes[0] + 1], plan
    assert "p.head_sha" in lines[probes[0] + 1], plan
    assert "Seq Scan on pull_record" not in plan, plan
