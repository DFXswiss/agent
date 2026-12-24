"""U-HUB-records on PostgreSQL (docs/platform/pull-request-records.md, "Closing and notice records"; migration
`20261223201000_pull_record_codes`): the closing and notice records of `agent_hub.records.hub_records` - the three
levels of each kind's switches, the catalog of codes and logins, the closing once per head, the notices of the hub and
of a session, the checks of the database beside the storage, and the plans of both writes (ADR-1191)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.features import Switches
from agent_hub.records import hub_records, kinds, lists
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.records.test_store import HEAD, NOW, NUMBER, OTHER, Scene, make_scene

ALL = frozenset(features.FEATURES)


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Scene:
    return make_scene(writer)


def kept(writer: psycopg.Connection[Any]) -> list[tuple[Any, ...]]:
    return writer.execute(
        "SELECT kind, head_sha, session_id IS NOT NULL, codes, login FROM hub.pull_record ORDER BY at, id"
    ).fetchall()


@pytest.mark.parametrize("kind", ["closing", "notice"])
@pytest.mark.parametrize(
    ("off", "level"),
    [
        (None, kinds.OFF),
        ({features.PULL_RECORDS, features.RECORDS_DECIDE}, kinds.OFF),
        # `records_decide` alone stores nothing: a record that alone counts must be stored
        ({features.PULL_RECORDS}, kinds.OFF),
        # the kind's own switch off: nothing of the kind, whatever the others say
        ({"kind"}, kinds.OFF),
        ({features.RECORDS_DECIDE}, kinds.STORE),
        (set(), kinds.DECIDE),
    ],
)
def test_the_three_levels_of_each_kind(kind: str, off: set[str] | None, level: str) -> None:
    switches = None
    if off is not None:
        named = {kinds.KIND_SWITCHES[kind] if name == "kind" else name for name in off}
        switches = Switches("dev", ALL - named)
    assert kinds.level(switches, kind) == level
    # the switch of the other kind changes nothing of this one
    if switches is not None:
        other = "notice" if kind == "closing" else "closing"
        alone = Switches("dev", switches.on - {kinds.KIND_SWITCHES[other]})
        assert kinds.level(alone, kind) == level


@pytest.mark.parametrize(
    ("kind", "session", "codes", "login", "reason"),
    [
        ("closing", False, ("finished",), None, None),
        ("closing", False, ("finished", "review1_carried", "review2_carried"), None, None),
        ("closing", False, ("review1_carried",), None, "codes"),  # a closing starts with `finished`
        ("closing", False, ("finished", "finished"), None, "codes"),
        ("closing", True, ("finished",), None, "giver"),
        ("notice", False, ("told", "review2_model"), None, None),
        ("notice", False, ("waits_for_person",), "dev-one", None),
        ("notice", False, ("waits_for_person",), None, None),  # a label whose login the hub could not read
        ("notice", False, ("closed",), None, "codes"),  # a session's code from the hub
        ("notice", False, (), None, "codes"),
        ("notice", False, ("told", "started", "gave_up", "review2_model"), None, "codes"),
        ("notice", True, ("closed",), None, None),
        ("notice", True, ("closed", "waits_for"), "dev-one", None),
        ("notice", True, ("waits_for",), None, "login"),
        ("notice", True, ("waits_for",), "not a login", "login"),
        ("notice", True, ("closed",), "dev-one", "login"),  # a login beside no person-wait
        ("notice", True, ("told",), None, "codes"),
        ("review", True, ("finished",), None, "kind"),
    ],
)
def test_the_catalog_of_codes_and_logins(
    kind: str, session: bool, codes: tuple[str, ...], login: str | None, reason: str | None
) -> None:
    assert hub_records.check(kind, session=session, codes=codes, login=login) == reason


def test_the_closing_is_recorded_once_per_head(writer: psycopg.Connection[Any], scene: Scene) -> None:
    first = hub_records.closing(
        writer, task=scene.task, repo="DFXswiss/agent", number=NUMBER, head=HEAD, carried=(None, OTHER), at=NOW
    )
    assert first is not None
    again = NOW + timedelta(minutes=1)
    assert (
        hub_records.closing(
            writer, task=scene.task, repo="dfxswiss/agent", number=NUMBER, head=HEAD, carried=(None, None), at=again
        )
        is None
    )
    assert (
        hub_records.closing(
            writer, task=scene.task, repo="dfxswiss/agent", number=NUMBER, head=OTHER, carried=(None, None), at=again
        )
        is not None
    )
    assert kept(writer) == [
        ("closing", HEAD, False, ["finished", "review2_carried"], None),
        ("closing", OTHER, False, ["finished"], None),
    ]
    # a pull request the hub does not keep, or a repository the task's organization does not list, gets none
    assert (
        hub_records.closing(
            writer, task=scene.task, repo="dfxswiss/agent", number=NUMBER + 1, head=HEAD, carried=(None, None), at=again
        )
        is None
    )
    assert (
        hub_records.closing(
            writer, task=scene.task, repo="dfxswiss/other", number=NUMBER, head=HEAD, carried=(None, None), at=again
        )
        is None
    )
    # a listed repository the hub reads only for the overview is not coordinated: no closing record (ADR-1516)
    writer.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", (scene.repo,))
    third = "d" * 40
    assert (
        hub_records.closing(
            writer, task=scene.task, repo="dfxswiss/agent", number=NUMBER, head=third, carried=(None, None), at=again
        )
        is None
    )
    assert len(kept(writer)) == 2


def notice_of(
    writer: psycopg.Connection[Any],
    scene: Scene,
    codes: tuple[str, ...],
    *,
    at: datetime,
    task: UUID | None = None,
    session: UUID | None = None,
    login: str | None = None,
) -> UUID | None:
    """`hub_records.notice` of the scene's pull request at `HEAD`, by the scene's task unless `task` names another."""
    return hub_records.notice(
        writer,
        task=scene.task if task is None else task,
        repo=scene.repo,
        number=NUMBER,
        head=HEAD,
        codes=codes,
        at=at,
        session=session,
        login=login,
    )


def test_the_notices_of_the_hub_and_of_a_session(writer: psycopg.Connection[Any], scene: Scene) -> None:
    assert notice_of(writer, scene, ("told", "review2_model"), at=NOW) is not None
    # one record per order: the same codes at the same head again are a new notice
    assert notice_of(writer, scene, ("told",), at=NOW + timedelta(seconds=1)) is not None
    later = NOW + timedelta(seconds=2)
    assert notice_of(writer, scene, ("waits_for_person",), login="dev-one", at=later) is not None
    notice = hub_records.SessionNotice(
        task=scene.task,
        repo=scene.repo,
        number=NUMBER,
        head=HEAD,
        session=scene.session,
        codes=("closed", "waits_for"),
        login="dev-two",
        at=NOW + timedelta(seconds=3),
    )
    assert notice.store(writer) is not None
    assert kept(writer) == [
        ("notice", HEAD, False, ["told", "review2_model"], None),
        ("notice", HEAD, False, ["told"], None),
        ("notice", HEAD, False, ["waits_for_person"], "dev-one"),
        ("notice", HEAD, True, ["closed", "waits_for"], "dev-two"),
    ]
    with pytest.raises(ValueError, match="codes"):
        notice_of(writer, scene, ("closed",), at=NOW)
    with pytest.raises(ValueError, match="login"):
        notice_of(writer, scene, ("waits_for",), session=scene.session, at=NOW)
    stranger = make_scene(writer)
    assert notice_of(writer, scene, ("told",), task=stranger.task, at=NOW) is None
    assert len(kept(writer)) == 4


@pytest.mark.parametrize(
    "case",
    [
        ("notice", False, ["unknown"], None),
        ("notice", False, ["closed"], None),  # a session's code without a session
        ("notice", True, ["told"], None),  # a hub's code with a session
        ("notice", True, ["waits_for"], None),  # the person-wait names its login
        ("notice", False, ["told"], "dev-one"),  # a login beside no person-wait
        ("notice", False, ["told", "started", "gave_up", "review2_model"], None),
        ("notice", False, [], None),
        ("closing", True, ["finished"], None),
        ("local_ci", True, ["finished"], None),  # codes belong to a closing or a notice
    ],
)
def test_the_database_refuses_codes_out_of_the_catalog(
    writer: psycopg.Connection[Any], scene: Scene, case: tuple[str, bool, list[str], str | None]
) -> None:
    kind, session, codes, login = case
    with pytest.raises(psycopg.errors.CheckViolation), writer.transaction():
        writer.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
            " codes, login) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                uuid7(),
                scene.org,
                scene.wg,
                scene.repo,
                NUMBER,
                kind,
                HEAD,
                scene.session if session else None,
                scene.task,
                NOW,
                codes,
                login,
            ),
        )


def test_the_codes_are_the_closed_lists() -> None:
    combined = (*lists.CLOSING_CODES, *lists.HUB_NOTICE_CODES, *lists.SESSION_NOTICE_CODES)
    assert combined == lists.RECORD_CODES
    assert len(set(lists.RECORD_CODES)) == len(lists.RECORD_CODES)
    assert set(lists.HUB_KINDS) == {"closing", "notice"}


def test_both_writes_find_their_rows_by_keys(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """ADR-1191: with scans off both writes find the pull request by its key and the task by its primary key (the
    closing the repository by its listed name) - no sequential scan, no sort; EXPLAIN plans without running."""
    params = {
        "id": uuid7(),
        "kind": "notice",
        "head": HEAD,
        "session": None,
        "at": NOW,
        "codes": ["told"],
        "login": None,
        "task": scene.task,
        "repo": scene.repo,
        "number": NUMBER,
    }
    by_name = {**params, "repo": "dfxswiss/agent", "codes": ["finished"]}
    with writer.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            writer.execute(f"SET LOCAL {setting} = off")
        for statement, values, indexes in (
            (hub_records.INSERT, params, ("core_pull_repo_id_number_key", "task_pkey")),
            (
                hub_records.INSERT_BY_NAME,
                by_name,
                ("core_pull_repo_id_number_key", "task_pkey", "core_repo_listed_name"),
            ),
        ):
            plan = "\n".join(row[0] for row in writer.execute("EXPLAIN " + statement, values).fetchall())
            assert "Seq Scan" not in plan, plan
            assert "Sort" not in plan, plan
            for index in indexes:
                assert index in plan, plan
    assert kept(writer) == []
