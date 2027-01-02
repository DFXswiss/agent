"""ADR-695, addendum of 2027-01-02 (the hub merges in the moment the last merge condition is met), on PostgreSQL: a
review record the hub stored itself leaves the kept facts of its head decidable without a read at GitHub
(`agent_hub.automerge.ownrecord`), and only where nothing but the record changed.

Before the change every test of a kept carry here is red: the record's review row moved `hub.core_pull.changed_at`
beyond `hub.core_pull_facts.source_read_at`, and only a build from GitHub's answers moved the facts after it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import ownrecord
from agent_hub.pulls import store as pulls
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.records.test_decide import ON, decide, facts_of
from tests.platform.hub.records.test_store import HEAD, NUMBER, OTHER, Scene, make_scene, review


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Scene:
    return make_scene(writer)


@pytest.fixture(autouse=True)
def _policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pulls, "review2_model", lambda repo, base: None)


def later(minutes: int = 60) -> datetime:
    """A time of a record after the facts of `facts_of`, which are built on the database's clock."""
    return datetime.now(UTC).replace(microsecond=123456) + timedelta(minutes=minutes)


def times(writer: psycopg.Connection[Any], scene: Scene) -> tuple[datetime, datetime]:
    """`(source_read_at of the facts, changed_at of the pull request)`."""
    row = writer.execute(
        "SELECT f.source_read_at, p.changed_at FROM hub.core_pull_facts f JOIN hub.core_pull p ON p.repo_id = f.repo_id"
        " AND p.number = f.number WHERE f.repo_id = %s AND f.number = %s",
        (scene.repo, NUMBER),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def carried(writer: psycopg.Connection[Any], scene: Scene, seen: ownrecord.Seen) -> bool:
    with writer.transaction():
        return ownrecord.carry(writer, scene.repo, NUMBER, seen)


def recorded(writer: psycopg.Connection[Any], scene: Scene, run: int, at: datetime) -> ownrecord.Seen:
    _stored, decided = decide(writer, review(scene, run=run, at=at), ON, now=at)
    assert decided.changed
    assert isinstance(decided.seen, ownrecord.Seen)
    return decided.seen


def test_the_facts_of_the_head_stay_decidable_across_a_review_record(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    facts_of(owner, scene)
    at = later()
    seen = recorded(writer, scene, 2, at)
    built, changed = times(writer, scene)
    assert changed == at > built  # the record's review row made the facts older than the newest change
    assert (seen.head, seen.before < built) == (HEAD, True)
    assert carried(writer, scene, seen) is True
    assert times(writer, scene) == (at, at)  # decidable: built after the newest change, no read at GitHub
    assert carried(writer, scene, seen) is False  # once


def test_review_1_and_then_review_2_are_each_carried(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    facts_of(owner, scene)
    first, second = later(), later(61)
    assert carried(writer, scene, recorded(writer, scene, 1, first)) is True
    assert carried(writer, scene, recorded(writer, scene, 2, second)) is True
    assert times(writer, scene) == (second, second)


def test_facts_that_waited_for_a_build_before_the_record_still_wait(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    facts_of(owner, scene)
    owner.execute(
        "UPDATE hub.core_pull SET changed_at = now() + interval '1 minute' WHERE repo_id = %s", (scene.repo,)
    )  # a change the facts do not know yet
    before = times(writer, scene)[0]
    assert carried(writer, scene, recorded(writer, scene, 2, later())) is False
    assert times(writer, scene)[0] == before


def test_a_second_record_before_the_first_is_carried_leaves_the_build_to_decide(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    facts_of(owner, scene)
    first = recorded(writer, scene, 1, later())
    second = recorded(writer, scene, 2, later(61))
    built = times(writer, scene)[0]
    assert carried(writer, scene, first) is False  # the newest change is no longer its review row
    assert carried(writer, scene, second) is False  # the facts never knew the change it saw before itself
    assert times(writer, scene)[0] == built


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.core_pull SET mergeable = 'conflict', mergeable_current = true WHERE repo_id = %s",
        "UPDATE hub.core_pull SET draft = true WHERE repo_id = %s",
        "UPDATE hub.core_pull SET ci = 'failure' WHERE repo_id = %s",
        "UPDATE hub.core_pull SET base = 'staging' WHERE repo_id = %s",
    ],
)
def test_a_change_of_the_pull_request_beside_the_record_is_never_carried_over(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, change: str
) -> None:
    """A writer that read its time before the record and committed after it moves no `changed_at` to a newer time, yet
    the digest of the record's transaction no longer holds: the build decides."""
    facts_of(owner, scene)
    seen = recorded(writer, scene, 2, later())
    owner.execute(change, (scene.repo,))
    built = times(writer, scene)[0]
    assert carried(writer, scene, seen) is False
    assert times(writer, scene)[0] == built


def test_another_head_a_closed_pull_request_and_one_the_hub_does_not_keep_carry_nothing(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    facts_of(owner, scene)
    seen = recorded(writer, scene, 2, later())
    assert carried(writer, scene, replace(seen, head=OTHER)) is False
    assert carried(writer, scene, replace(seen, record=uuid7())) is False
    with writer.transaction():
        assert ownrecord.carry(writer, scene.repo, NUMBER + 1, seen) is False
        assert ownrecord.seen(writer, scene.repo, NUMBER + 1, seen.record, HEAD) is None
    owner.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", (scene.repo,))
    assert carried(writer, scene, seen) is False


def test_what_the_record_saw_passes_a_signal_unchanged(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    facts_of(owner, scene)
    seen = recorded(writer, scene, 2, later())
    ids = seen.ids()
    assert ownrecord.of_ids({name: str(value) for name, value in ids.items()}) == seen
    assert ownrecord.of_ids({"repo_id": scene.repo, "number": NUMBER}) is None
    assert ownrecord.of_ids({**ids, "before_us": "soon"}) is None
    assert carried(writer, scene, ownrecord.of_ids(ids)) is True  # type: ignore[arg-type]
