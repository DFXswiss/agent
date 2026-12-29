"""U-HUB-personacts (ADR-3819): the proof, the account and the right that decide a write are of one account. Whoever
decides holds the person's record and account to the end of the transaction, and every change of them waits. The proof
ends with every write of the person's primary record, and a hub from before stores and counts none (`proven_account`),
in whichever order two transactions commit (the table "When the proof ends" of ADR-3819).

Red on the old state: the proof was read without a lock, so another account named or proven meanwhile was judged in its
place; the proof of a record counted again once that record was primary again; and a proof an older hub was writing
while the record was removed counted for good."""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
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
from agent_hub.errors import HubError
from agent_hub.personacts import outside, rights, store
from agent_hub.workflowruns import store as runs
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.personacts.support import ACCOUNT, Acts, named
from tests.platform.hub.personacts.test_every_repository import Outside
from tests.platform.hub.personacts.test_release_own import Release

ANOTHER = 303
Connection = psycopg.Connection[Any]
Step = Callable[[Connection, Any], object]
"""What one transaction writes for the writer of the scene."""


def _named(connection: Connection, acts: Any) -> None:
    rights.name(connection, UUID(acts.writer.id), ANOTHER, acts.hub.clock())


def _proved(connection: Connection, acts: Any) -> None:
    rights.prove(connection, UUID(acts.writer.id), ANOTHER, b64u_decode(acts.record["sig"]), acts.hub.clock())


def _confirmed(connection: Connection, acts: Any) -> None:
    rights.confirm(connection, UUID(acts.writer.id), ANOTHER, acts.hub.clock())


def _removed(connection: Connection, acts: Any) -> None:
    connection.execute("DELETE FROM hub.credential WHERE owner_id = %s", (acts.writer.id,))


CHANGES: tuple[tuple[Step, str], ...] = (
    (_named, rights.UNCONFIRMED),
    (_proved, store.ACCOUNT_CHANGED),
    (_confirmed, rights.UNCONFIRMED),
    (_removed, rights.UNCONFIRMED),
)


def _waits(connection: Connection, act: Callable[[], object]) -> bool:
    """Whether `act` waits for a lock another transaction holds; nothing of it stays."""
    try:
        with connection.transaction(force_rollback=True):
            connection.execute("SET LOCAL lock_timeout = '50ms'")
            act()
    except psycopg.errors.LockNotAvailable:
        return True
    return False


def _asks(acts: Outside, connection: Connection, request: str) -> dict[str, Any]:
    """The executor's question in the transaction of `connection`."""
    switches = runs.Switches(records=False, mirror=False)
    record = b64u_decode(acts.record["sig"])
    return store.ask(connection, UUID(request), ACCOUNT, record, switches=switches, now=acts.hub.clock())


@pytest.mark.parametrize(("change", "wanted"), CHANGES, ids=["named", "proved", "confirmed", "removed"])
def test_a_change_under_way_makes_the_write_wait_and_ends_it(
    checkpoints: Checkpoints, change: Step, wanted: str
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


# --- when the proof ends ----------------------------------------------------------------------------------------------

STORED = "SELECT proof_account, proof_record, proof_sig FROM hub.github_account WHERE user_id = %s"
LIVE = f"SELECT {rights.LIVE} FROM hub.github_account a WHERE a.user_id = %s"
KEPT_PROOFS = (
    "SELECT count(*) FROM hub.github_account WHERE num_nonnulls(proof_account, proof_record, proof_sig, proven_account)"
    " > 0"
)
OLDER_NAME = (
    "INSERT INTO hub.github_account (user_id, account_id, named_at) VALUES (%(user)s, %(account)s, %(now)s)"
    " ON CONFLICT (user_id) DO UPDATE SET account_id = EXCLUDED.account_id, named_at = EXCLUDED.named_at,"
    " confirmed_at = NULL, proven_account = NULL WHERE hub.github_account.account_id <> EXCLUDED.account_id"
    " RETURNING account_id"
)
OLDER_CONFIRM = (
    "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at) VALUES (%(user)s, %(account)s,"
    " %(now)s, %(now)s) ON CONFLICT (user_id) DO UPDATE SET account_id = EXCLUDED.account_id, named_at ="
    " CASE WHEN hub.github_account.account_id = EXCLUDED.account_id THEN hub.github_account.named_at"
    " ELSE EXCLUDED.named_at END, confirmed_at = EXCLUDED.confirmed_at, proven_account ="
    " CASE WHEN hub.github_account.account_id = EXCLUDED.account_id THEN hub.github_account.proven_account END"
)
OLDER_PROVE = (
    "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at, proven_account) VALUES (%(user)s,"
    " %(account)s, %(now)s, %(now)s, %(account)s) ON CONFLICT (user_id) DO UPDATE SET account_id ="
    " EXCLUDED.account_id, named_at = CASE WHEN hub.github_account.account_id = EXCLUDED.account_id THEN"
    " hub.github_account.named_at ELSE EXCLUDED.named_at END, confirmed_at = EXCLUDED.confirmed_at,"
    " proven_account = EXCLUDED.proven_account"
)
"""The three statements of the hub from before the proof of a record that write an account, word for word."""
COUNTS = "SELECT a.proven_account IS NOT DISTINCT FROM a.account_id FROM hub.github_account a WHERE a.user_id = %s"
READS_FOR = "SELECT a.account_id FROM hub.github_account a WHERE a.user_id = %s AND a.proven_account = a.account_id"
"""How that hub judges a person's right, and for whom it reads pull requests."""


def _older(statement: str, account: int = ACCOUNT) -> Step:
    """A hub from before writes the account."""

    def write(connection: Connection, acts: Any) -> None:
        connection.execute(statement, {"user": acts.writer.id, "account": account, "now": acts.hub.clock()})

    return write


def _proof(connection: Connection, acts: Any, account: int = ACCOUNT) -> None:
    """GitHub named the account for the record the writer connected first."""
    rights.prove(connection, UUID(acts.writer.id), account, b64u_decode(acts.record["sig"]), acts.hub.clock())


def _another_proof(connection: Connection, acts: Any) -> None:
    _proof(connection, acts, ANOTHER)


PRIMARY = "owner_id = %s AND kind = 'github' AND is_primary"
COPIED = (
    "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
    " created_at, is_primary) SELECT %s::uuid, owner_id, kind, 1, epoch, header_text, ct, %s, updated_at, owner_kind,"
    f" created_at, %s FROM hub.credential WHERE {PRIMARY}"
)


def _second(connection: Connection, acts: Any) -> None:
    """A further record of the writer, not primary."""
    connection.execute(COPIED, (new_id(), b"\x02" * 64, False, acts.writer.id))


def _new_version(connection: Connection, acts: Any) -> None:
    connection.execute(
        f"UPDATE hub.credential SET version = version + 1, sig = %s WHERE {PRIMARY}", (b"\x03" * 64, acts.writer.id)
    )


def _promoted(connection: Connection, acts: Any) -> None:
    """The writer's other record becomes the primary one, with the statements of `records.make_primary`."""
    row = connection.execute(
        f"UPDATE hub.credential SET is_primary = false WHERE {PRIMARY} RETURNING id", (acts.writer.id,)
    ).fetchone()
    assert row is not None
    connection.execute(
        "UPDATE hub.credential SET is_primary = true WHERE owner_id = %s AND kind = 'github' AND id <> %s",
        (acts.writer.id, row[0]),
    )


def _there_and_back(connection: Connection, acts: Any) -> None:
    _promoted(connection, acts)
    _promoted(connection, acts)


ENDS: tuple[Step, ...] = (_removed, _new_version, _promoted)
EVENTS = ["removal", "replacement", "promotion"]


def _person(checkpoints: Checkpoints, *, row: bool) -> Acts:
    """The writer with two records, the first one primary, and a named account no proof is stored for (`row`), else
    without any account row."""
    acts = Acts(checkpoints, role=None)
    if row:
        named(checkpoints, acts.writer.id)
    with acts.hub.pool.connection() as connection, connection.transaction():
        _second(connection, acts)
    return acts


def _blocked(acts: Any, pid: int, running: Future[Any]) -> bool:
    """The backend `pid` waits for a lock another backend holds; False once its work is done without it."""
    end = time.monotonic() + 10
    while time.monotonic() < end and not running.done():
        if acts.desk.rows("SELECT cardinality(pg_catalog.pg_blocking_pids(%s)) > 0", pid) == [(True,)]:
            return True
        time.sleep(0.01)
    return False


def _in_order(acts: Any, first: Step, second: Step, *, waits: bool = True) -> Any:
    """`second` runs on a connection of its own while the transaction of `first` is open: it waits for the commit of
    `first` and goes on after it, or, without `waits`, is committed before it. The detail of its refusal, else None."""

    def run(connection: Connection) -> Any:
        try:
            with connection.transaction():
                second(connection, acts)
        except HubError as refused:
            return refused.detail
        return None

    with (
        acts.hub.pool.connection() as one,
        acts.hub.pool.connection() as two,
        ThreadPoolExecutor(max_workers=1) as threads,
    ):
        pid = two.info.backend_pid
        with one.transaction():
            first(one, acts)
            running = threads.submit(run, two)
            if waits:
                assert _blocked(acts, pid, running)
            else:
                running.result(10)
        return running.result(10)


@pytest.mark.parametrize("row", [True, False], ids=["named", "no account row"])
@pytest.mark.parametrize("proof_first", [True, False], ids=["proof first", "change first"])
@pytest.mark.parametrize("change", ENDS, ids=EVENTS)
def test_a_proof_and_a_change_of_the_record_at_once_leave_no_proof(
    checkpoints: Checkpoints, change: Step, proof_first: bool, row: bool
) -> None:
    acts = _person(checkpoints, row=row)
    if proof_first:
        assert _in_order(acts, _proof, change) is None
    else:
        assert _in_order(acts, change, _proof) == {"reason": rights.RECORD_CHANGED}
    assert acts.desk.rows(KEPT_PROOFS) == [(0,)]
    assert acts.desk.rows(LIVE, acts.writer.id) == ([(False,)] if row or proof_first else [])


@pytest.mark.parametrize("row", [True, False], ids=["named", "no account row"])
@pytest.mark.parametrize("proof_first", [True, False], ids=["proof first", "change first"])
@pytest.mark.parametrize("change", ENDS, ids=EVENTS)
def test_the_proof_of_an_older_hub_beside_a_change_of_the_record_never_counts(
    checkpoints: Checkpoints, change: Step, proof_first: bool, row: bool
) -> None:
    """Red before: the change read the proof as null and did not wait for the older hub, which counted it for good."""
    acts, older = _person(checkpoints, row=row), _older(OLDER_PROVE)
    steps = (older, change) if proof_first else (change, older)
    assert _in_order(acts, *steps, waits=row) is None  # nobody sees a row that is stored for the first time
    assert acts.desk.rows(COUNTS, acts.writer.id) == [(False,)]
    assert acts.desk.rows(READS_FOR, acts.writer.id) == []
    assert acts.desk.rows(KEPT_PROOFS) == [(0,)]


@pytest.mark.parametrize("proof_first", [True, False], ids=["proof first", "change first"])
def test_a_record_that_is_primary_again_counts_only_with_a_proof_after_it(
    checkpoints: Checkpoints, proof_first: bool
) -> None:
    """The proof that comes after is about the very record that is primary then, so it is true."""
    acts = _person(checkpoints, row=True)
    steps: tuple[Step, Step] = (_proof, _there_and_back) if proof_first else (_there_and_back, _proof)
    assert _in_order(acts, *steps) is None
    assert acts.desk.rows(LIVE, acts.writer.id) == [(not proof_first,)]
    assert acts.desk.rows(KEPT_PROOFS) == [(0 if proof_first else 1,)]


@pytest.mark.parametrize("row", [True, False], ids=["named", "no account row"])
def test_of_two_proofs_at_once_the_later_one_stands(checkpoints: Checkpoints, row: bool) -> None:
    acts = _person(checkpoints, row=row)
    assert _in_order(acts, _proof, _another_proof) is None
    [(account, record, signature)] = acts.desk.rows(STORED, acts.writer.id)
    assert (account, str(record), signature) == (ANOTHER, acts.record["header"]["id"], b64u_decode(acts.record["sig"]))
    assert acts.desk.rows(LIVE, acts.writer.id) == [(True,)]


def test_a_proof_waits_for_a_decision_also_while_there_is_no_account(checkpoints: Checkpoints) -> None:
    acts = _person(checkpoints, row=False)
    with acts.hub.pool.connection() as deciding, acts.hub.pool.connection() as proving:
        with deciding.transaction():
            rights.hold(deciding, UUID(acts.writer.id))
            assert _waits(proving, lambda: _proof(proving, acts))
        assert not _waits(proving, lambda: _proof(proving, acts))


@pytest.mark.parametrize("row", [True, False], ids=["named", "no account row"])
def test_naming_an_account_waits_for_a_decision_also_while_there_is_none(checkpoints: Checkpoints, row: bool) -> None:
    """Red before without an account row: nothing was locked, so a person who named one account and then another one
    between what a decision reads had it judge two of them."""
    acts = _person(checkpoints, row=row)
    writer = UUID(acts.writer.id)
    seen: list[Any] = []

    def account(connection: Connection) -> int | None:
        return rights.of(connection, writer, UUID(acts.org), "dfxswiss/example", acts.hub.clock()).account

    def puts() -> list[int]:
        sent = [acts.writer.browser.put("/v1/me/github-account", json={"account_id": i}) for i in (404, ANOTHER)]
        return [answer.status_code for answer in sent]

    with acts.hub.pool.connection() as deciding, ThreadPoolExecutor(max_workers=1) as threads:
        with deciding.transaction():
            store.hold(deciding, writer, acts.hub.clock())
            seen.append(account(deciding))
            naming = threads.submit(puts)
            held = "SELECT count(*) FROM pg_stat_activity WHERE %s::int = ANY(pg_catalog.pg_blocking_pids(pid))"
            end = time.monotonic() + 10
            while acts.desk.rows(held, deciding.info.backend_pid) == [(0,)]:
                assert time.monotonic() < end
                assert not naming.done()
                time.sleep(0.01)
            seen.append(account(deciding))
        assert naming.result(10) == [200, 200]
        assert seen == [ACCOUNT if row else None] * 2
        assert account(deciding) == ANOTHER


def test_the_first_record_primary_again_is_not_proven_by_its_old_proof(checkpoints: Checkpoints) -> None:
    """Red before: record A proven, B made primary, A made primary again: A has its old signature, and the old proof
    counted again, so an act was written that GitHub was not asked about."""
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    other = acts.sealer.record(acts.writer)
    path = "/v1/github-identities/{}"
    body = {"owner_id": acts.writer.id, "record": other, "expected_version": 0}
    assert acts.writer.browser.put(path.format(other["header"]["id"]), json=body).status_code == 200
    assert acts.desk.rows(LIVE, acts.writer.id) == [(True,)]  # a further record changes nothing
    for record in (other, acts.record):
        sent = acts.writer.browser.put(f"{path.format(record['header']['id'])}/primary", json={})
        assert sent.status_code == 200, sent.text
        assert acts.desk.rows(STORED, acts.writer.id) == [(None, None, None)]
        assert acts.page(repo="DFXswiss/example", number=172)[1]["right"]["reason"] == rights.UNCONFIRMED
    present = acts.desk.rows(f"SELECT sig FROM hub.credential WHERE {PRIMARY}", acts.writer.id)
    assert present == [(b64u_decode(acts.record["sig"]),)]  # the very bytes of the proof before
    assert acts.may(request)[1]["reason"] == rights.UNCONFIRMED
    assert acts.prove(request) == (200, {})
    assert acts.may(request)[1]["state"] == "write"


def _writes(statement: str) -> Callable[[Acts], object]:
    return lambda acts: acts.desk.execute(f"UPDATE hub.credential SET {statement} WHERE owner_id = %s", acts.writer.id)


def _runs(step: Step) -> Callable[[Acts], object]:
    def run(acts: Acts) -> None:
        with acts.hub.pool.connection() as connection, connection.transaction():
            step(connection, acts)

    return run


def _forged(before: Callable[[Acts], object], after: Callable[[Acts], object]) -> Callable[[Acts], object]:
    """A proof that is there while the person has no primary record, which no code of a hub stores."""

    def run(acts: Acts) -> None:
        proof = acts.desk.rows(STORED, acts.writer.id)[0]
        before(acts)
        query = "UPDATE hub.github_account SET proof_account = %s, proof_record = %s, proof_sig = %s WHERE user_id = %s"
        acts.desk.execute(query, *proof, acts.writer.id)
        after(acts)

    return run


@pytest.mark.parametrize(
    "change",
    [
        lambda acts: acts.disconnect(),
        lambda acts: acts.connect_again(version=2),
        _writes("sig = decode(repeat('00', 64), 'hex')"),
        _writes("updated_at = updated_at"),
        _writes("is_primary = false"),
        _forged(_writes("is_primary = false"), _writes("is_primary = true")),
        _forged(lambda acts: acts.disconnect(), lambda acts: acts.connect_again()),
        _runs(_named),
        _runs(_confirmed),
        _runs(_older(OLDER_NAME, ANOTHER)),
        _runs(_older(OLDER_CONFIRM, ANOTHER)),
        _runs(_older(OLDER_PROVE, ANOTHER)),
    ],
    ids=[
        "removed",
        "new version",
        "rotated",
        "written unchanged",
        "not primary",
        "made primary",
        "stored",
        "another name",
        "another number",
        "another name at an older hub",
        "another number at an older hub",
        "another proof at an older hub",
    ],
)
def test_every_write_of_the_record_and_another_account_end_the_proof(
    checkpoints: Checkpoints, change: Callable[[Acts], object]
) -> None:
    acts = Acts(checkpoints)
    assert acts.desk.rows(LIVE, acts.writer.id) == [(True,)]
    change(acts)
    assert acts.desk.rows(STORED, acts.writer.id) == [(None, None, None)]


@pytest.mark.parametrize("statement", [OLDER_NAME, OLDER_CONFIRM, OLDER_PROVE], ids=["name", "confirm", "prove"])
def test_an_older_hub_stores_no_proof_and_leaves_the_one_of_the_same_account(
    checkpoints: Checkpoints, statement: str
) -> None:
    acts = Acts(checkpoints)
    _runs(_older(statement))(acts)
    assert acts.desk.rows(COUNTS, acts.writer.id) == [(False,)]
    assert acts.desk.rows(READS_FOR, acts.writer.id) == []
    assert acts.desk.rows(LIVE, acts.writer.id) == [(True,)]


@pytest.mark.parametrize("column", ["proof_record = gen_random_uuid()", "proof_sig = decode(repeat('00', 64), 'hex')"])
def test_a_proof_counts_only_with_the_id_and_the_signature_of_the_record(checkpoints: Checkpoints, column: str) -> None:
    acts = Acts(checkpoints)
    acts.desk.execute(f"UPDATE hub.github_account SET {column} WHERE user_id = %s", acts.writer.id)
    assert acts.desk.rows(LIVE, acts.writer.id) == [(False,)]


def test_a_restore_keeps_the_proof_of_the_file_and_never_the_one_of_before(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    proof = acts.desk.rows(STORED, acts.writer.id)
    with acts.hub.pool.connection() as restoring, restoring.transaction():
        restoring.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        restoring.execute("UPDATE hub.credential SET updated_at = updated_at WHERE owner_id = %s", (acts.writer.id,))
        restoring.execute("UPDATE hub.github_account SET proven_account = account_id")
    assert acts.desk.rows(STORED, acts.writer.id) == proof
    assert acts.desk.rows(COUNTS, acts.writer.id) == [(False,)]


STEM = "20261228231500_person_proof_record"
PERSON = "0190f0f0-0000-7000-8000-0000000000a1"


def _migrated_before(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The database of the hub from before the proof of a record."""
    previous = tmp_path / "previous"
    previous.mkdir()
    before = [path for path in Path(migrate.__file__).with_name("migrations").glob("*.sql") if path.stem < STEM]
    for path in before:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(before)}", 0)


TABLES = ["person_pull", "github_account"]


@pytest.mark.parametrize("tables", [TABLES, TABLES[::-1]], ids=["as the job", "as a page"])
def test_the_migration_ends_in_no_deadlock_with_a_running_hub(
    hub_db: HubDatabase, tmp_path: Path, tables: list[str]
) -> None:
    """A hub from before reads the tables in either order. Red before with the first one: the migration held the
    account's table and waited for the pull requests, which that hub held."""
    _migrated_before(hub_db, tmp_path)
    waiting = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND (wait_event = 'PgSleep' OR cardinality(pg_catalog.pg_blocking_pids(pid)) > 0)"
    )
    with (
        hub_db.admin() as admin,
        hub_db.connect(hub_db.writer_role) as reader,
        ThreadPoolExecutor(max_workers=1) as threads,
    ):
        with reader.transaction():
            reader.execute(f"SELECT count(*) FROM hub.{tables[0]}")
            running = threads.submit(run_migrate, hub_db.migrate_env())
            end = time.monotonic() + 30
            while admin.execute(waiting).fetchone() == (0,):
                assert time.monotonic() < end
                assert not running.done()
                time.sleep(0.01)
            reader.execute(f"SELECT count(*) FROM hub.{tables[1]}")
        assert running.result(60) == (f"applied {len(load_migrations())}", 0)


def test_the_migration_ends_every_proof_of_before(hub_db: HubDatabase, tmp_path: Path) -> None:
    _migrated_before(hub_db, tmp_path)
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
        assert writer.execute(STORED, (PERSON,)).fetchall() == [(None, None, None)]
        # the hub from before writes on, and stores no proof any more
        writer.execute(OLDER_PROVE, {"user": PERSON, "account": ACCOUNT, "now": at})
        assert writer.execute(COUNTS, (PERSON,)).fetchall() == [(False,)]
