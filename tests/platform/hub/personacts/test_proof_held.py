"""U-HUB-personacts (ADR-3819): the proof, the account and the right that decide a write are of one account. Whoever
decides holds the person's record and account to the end of the transaction, and every change of them waits; and the
proof an older hub counts (`proven_account`) ends with the commit that ends the proof, whichever hub writes.

Red on the old state: the proof was read without a lock, so another account named or proven meanwhile was judged in its
place, and `proven_account` stayed filled for good."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import b64u_decode
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.personacts import outside, rights, store
from agent_hub.workflowruns import store as runs
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.personacts.support import ACCOUNT, Acts
from tests.platform.hub.personacts.test_every_repository import Outside
from tests.platform.hub.personacts.test_release_own import Release

ANOTHER = 303
Change = Callable[[psycopg.Connection[Any], Any], object]


def _named(connection: psycopg.Connection[Any], acts: Any) -> None:
    rights.name(connection, UUID(acts.writer.id), ANOTHER, acts.hub.clock())


def _proved(connection: psycopg.Connection[Any], acts: Any) -> None:
    rights.prove(connection, UUID(acts.writer.id), ANOTHER, b64u_decode(acts.record["sig"]), acts.hub.clock())


def _confirmed(connection: psycopg.Connection[Any], acts: Any) -> None:
    rights.confirm(connection, UUID(acts.writer.id), ANOTHER, acts.hub.clock())


def _removed(connection: psycopg.Connection[Any], acts: Any) -> None:
    connection.execute("DELETE FROM hub.credential WHERE owner_id = %s", (acts.writer.id,))


CHANGES: tuple[tuple[Change, str], ...] = (
    (_named, rights.UNCONFIRMED),
    (_proved, store.ACCOUNT_CHANGED),
    (_confirmed, rights.UNCONFIRMED),
    (_removed, rights.UNCONFIRMED),
)


def _waits(connection: psycopg.Connection[Any], act: Callable[[], object]) -> bool:
    """Whether `act` waits for a lock another transaction holds; nothing of it stays."""
    try:
        with connection.transaction(force_rollback=True):
            connection.execute("SET LOCAL lock_timeout = '50ms'")
            act()
    except psycopg.errors.LockNotAvailable:
        return True
    return False


def _asks(acts: Outside, connection: psycopg.Connection[Any], request: str) -> dict[str, Any]:
    """The executor's question in the transaction of `connection`."""
    switches = runs.Switches(records=False, mirror=False)
    record = b64u_decode(acts.record["sig"])
    return store.ask(connection, UUID(request), ACCOUNT, record, switches, acts.hub.clock())


@pytest.mark.parametrize(("change", "wanted"), CHANGES, ids=["named", "proved", "confirmed", "removed"])
def test_a_change_under_way_makes_the_write_wait_and_ends_it(
    checkpoints: Checkpoints, change: Change, wanted: str
) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    with acts.hub.pool.connection() as asking, acts.hub.pool.connection() as changing:
        with changing.transaction():
            change(changing, acts)
            assert _waits(asking, lambda: _asks(acts, asking, request))
        with asking.transaction():
            assert _asks(acts, asking, request)["reason"] == wanted
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_a_write_under_way_makes_every_change_wait(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    with acts.hub.pool.connection() as asking, acts.hub.pool.connection() as changing:
        with asking.transaction():
            assert _asks(acts, asking, request)["state"] == "write"
            waits = [_waits(changing, partial(change, changing, acts)) for change, _wanted in CHANGES]
        assert waits == [True] * len(CHANGES)
        assert not _waits(changing, lambda: _named(changing, acts))  # the decision is stored
    assert acts.desk.rows("SELECT account_id, written_at IS NOT NULL FROM hub.person_act") == [(ACCOUNT, True)]


def _watched(acts: Any, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether each change waits whenever the hub reads the right of the person."""
    waits: list[bool] = []
    read = rights.of

    def of(*args: Any) -> rights.Right:
        with acts.hub.pool.connection() as other:
            waits.extend(_waits(other, partial(change, other, acts)) for change, _wanted in CHANGES)
        return read(*args)

    monkeypatch.setattr(rights, "of", of)
    return waits


def test_an_order_is_judged_while_no_change_can_come_between(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    waits = _watched(acts, monkeypatch)
    assert acts.merge()[0] == 200
    assert waits == [True] * len(CHANGES)


@pytest.mark.parametrize("rollout", [False, True], ids=["merge", "rollout"])
def test_the_approval_of_a_release_is_too(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, rollout: bool
) -> None:
    release = Release(checkpoints)
    if rollout:
        release.merged_on_github()
    conditions = release.own()["conditions"]
    waits = _watched(release, monkeypatch)
    assert release.approve(*conditions, rollout=rollout)[0] == 200
    assert waits == [True] * len(CHANGES)


def test_the_right_of_another_account_than_the_proven_one_writes_nothing(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    judged = store.right_of
    monkeypatch.setattr(store, "right_of", lambda *args: replace(judged(*args), account=ANOTHER))
    assert acts.may(request)[1]["reason"] == store.ACCOUNT_CHANGED
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_a_read_made_for_another_account_gives_no_right(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    now = acts.hub.clock()
    with acts.hub.pool.connection() as connection:
        found = outside.of(connection, UUID(acts.writer.id), UUID(acts.org), "dfxswiss/example", 172)
    assert outside.right(found, rights.Right(ACCOUNT, True), now).role == "admin"
    other = outside.right(found, rights.Right(ANOTHER, True), now)
    assert (other.account, other.role, other.reason) == (ANOTHER, None, rights.UNREAD)


# --- the proof an older hub counts ------------------------------------------------------------------------------------

COUNTS = "SELECT proven_account IS NOT DISTINCT FROM account_id FROM hub.github_account WHERE user_id = %s"
"""The comparison of the hub from before the proof of a record."""


def _older_proof(acts: Acts) -> None:
    """A hub from before stored the proof of the present account."""
    acts.desk.execute("UPDATE hub.github_account SET proven_account = account_id WHERE user_id = %s", acts.writer.id)
    assert acts.desk.rows(COUNTS, acts.writer.id) == [(True,)]


def _connects_again(acts: Acts) -> None:
    acts.disconnect()
    _older_proof(acts)  # its late answer about the removed record
    acts.connect_again()


def _names_another_and_back(acts: Acts) -> None:
    for account in (ANOTHER, ACCOUNT):
        sent = acts.writer.browser.put("/v1/me/github-account", json={"account_id": account})
        assert sent.status_code == 200, sent.text


def _writes(statement: str) -> Callable[[Acts], object]:
    return lambda acts: acts.desk.execute(f"UPDATE hub.credential SET {statement} WHERE owner_id = %s", acts.writer.id)


@pytest.mark.parametrize(
    "change",
    [
        lambda acts: acts.disconnect(),
        _connects_again,
        lambda acts: acts.connect_again(version=2),
        _names_another_and_back,
        lambda acts: acts.prove(acts.check()),
        lambda acts: acts.may(acts.ordered("close"), older=True),
        _writes("sig = decode(repeat('00', 64), 'hex')"),
        _writes("is_primary = false"),
    ],
    ids=["removed", "connected again", "new version", "named", "proved", "older executor", "rotated", "not primary"],
)
def test_whatever_ends_the_proof_ends_the_one_an_older_hub_counts(
    checkpoints: Checkpoints, change: Callable[[Acts], object]
) -> None:
    acts = Acts(checkpoints)
    _older_proof(acts)
    change(acts)
    assert acts.desk.rows(COUNTS, acts.writer.id) == [(False,)]


def test_a_write_that_leaves_the_record_as_it_is_and_a_restore_keep_it(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    _older_proof(acts)
    _writes("updated_at = updated_at")(acts)
    with acts.hub.pool.connection() as restoring, restoring.transaction():
        restoring.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        restoring.execute("UPDATE hub.credential SET sig = %s WHERE owner_id = %s", (bytes(64), acts.writer.id))
    assert acts.desk.rows(COUNTS, acts.writer.id) == [(True,)]


STEM = "20261228231500_person_proof_record"
PERSON = "0190f0f0-0000-7000-8000-0000000000a1"


def test_the_migration_ends_every_proof_of_before(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    before = [path for path in Path(migrate.__file__).with_name("migrations").glob("*.sql") if path.stem < STEM]
    for path in before:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(before)}", 0)
    at = datetime(2026, 12, 28, 10, 0, tzinfo=UTC)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(
            "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at, proven_account)"
            " VALUES (%s, %s, %s, %s, %s)",
            (PERSON, ACCOUNT, at, at, ACCOUNT),
        )
        assert writer.execute(COUNTS, (PERSON,)).fetchall() == [(True,)]
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute(COUNTS, (PERSON,)).fetchall() == [(False,)]
        kept = "SELECT account_id, proof_account, proof_sig FROM hub.github_account"
        assert writer.execute(kept).fetchall() == [(ACCOUNT, None, None)]
