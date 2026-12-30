"""The facts of the pull request a measuring run wrote (`hubfacts._MEASURED`, ADR-2852): no task links it, nobody
orders a review for it and no merge request names it, but the hub starts its light checks on the kept facts alone
(`agent_hub.prflow.start`).

Red on the old state: no build was due for DFXswiss/wallet-api#398, so none of its light checks ever started."""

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


@pytest.fixture
def alone(scene: Scene) -> Scene:
    """The scene's pull request with nothing that makes it due: its link is set off."""
    status, body = setting(scene.checkpoints, "off")
    assert status == 200, body
    assert _due(scene) == []
    return scene


def _due(scene: Scene) -> list[int]:
    with scene.desk.hub.pool.connection() as connection:
        return [pull.number for pull in hubfacts.due(connection, scene.desk.hub.clock())]


def _run(scene: Scene, *, number: int = support.NUMBER, commit: str = HEAD) -> None:
    """A finished measuring run that ended with this pull request at this commit."""
    scene.desk.execute(
        "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, started_by, state, commit_sha, number, created_at,"
        " ended_at) VALUES (%s, %s, %s, %s, %s, 'done', %s, %s, now(), now())",
        uuid7(),
        scene.desk.org,
        str(scene.repo.id),
        "d" * 40,
        uuid7(),
        commit,
        number,
    )


@pytest.mark.parametrize("records", [False, True], ids=["records-off", "records-on"])
@pytest.mark.parametrize("commit", [HEAD, "e" * 40], ids=["its-head", "an-update-of-the-branch"])
def test_the_pull_request_of_a_measuring_run_is_due_without_a_task(
    alone: Scene, monkeypatch: pytest.MonkeyPatch, commit: str, *, records: bool
) -> None:
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    _run(alone, commit=commit)
    assert _due(alone) == [support.NUMBER]


def test_no_other_pull_request_becomes_due(alone: Scene) -> None:
    _run(alone, number=support.NUMBER + 1)
    assert _due(alone) == []


def test_the_probe_reads_the_index_of_the_pull_request(alone: Scene, owner: psycopg.Connection[Any]) -> None:
    """ADR-1191: never a scan of all runs, however many there are."""
    _run(alone)
    alone.desk.execute(
        "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, started_by, state, commit_sha, number, created_at,"
        " ended_at) SELECT gen_random_uuid(), %s, %s, %s, gen_random_uuid(), 'done', %s, n, now(), now()"
        " FROM generate_series(1001, 1400) n",
        alone.desk.org,
        str(alone.repo.id),
        "d" * 40,
        HEAD,
    )
    owner.execute("ANALYZE hub.measuring_run")  # the hub's writer may not analyse a table
    with alone.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        asked = {**hubfacts._params(alone.desk.hub.clock()), "limit": hubfacts.PER_PASS}
        lines = [str(row[0]) for row in connection.execute(f"EXPLAIN {hubfacts._DUE}", asked).fetchall()]
    probes = [at for at, line in enumerate(lines) if "on measuring_run mr" in line]
    assert probes, lines
    for at in probes:
        assert "measuring_run_pull" in lines[at], lines
        assert "Index Cond" in lines[at + 1], lines
        assert "p.number" in lines[at + 1], lines
