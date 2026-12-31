"""U-HUB-usage, ADR-1892 section 6e (addition of 2026-12-27): a record whose login never completed is no subscription,
and one from before whose account nobody names is shown to nobody (`agent_hub.subscriptions.unfinished`). Both are out
of every list at once; the job `subscriptions.unfinished` removes the first, the second waits for its owner's login."""

from __future__ import annotations

import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from pydantic import ValidationError

from agent_hub.central import store as central_store
from agent_hub.models import candidate_rows
from agent_hub.outbox.bodies import QuotaBody, QuotaNeed
from agent_hub.subscriptions import jobs, need, outcomes
from agent_hub.subscriptions.jobs import name_unaddressed
from agent_hub.subscriptions.unfinished import LOGIN, remove
from tests.platform.hub import subscription_addresses as scenes
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.usage.test_subscription_need import elect_for_the_organization
from tests.platform.hub.usage.test_subscription_outcomes import (
    CLAUDE,
    PROGRAM,
    _listed,
    _pending,
    _record,
    copy_of,
)

INCOMPLETE = {"cause": outcomes.INCOMPLETE, "blocker": "manual", "version": 1}
UNKNOWN = {"cause": outcomes.ADDRESS_UNKNOWN, "blocker": "manual"}
EXPIRED = {"cause": "token_expired", "blocker": "manual"}


def _report(meter: Meter, wanted: dict[str, Any] | None, record: str | None, *, at: str, read: bool = False) -> None:
    """The report of the measuring device about a record of the writer (None: the own one)."""
    body: dict[str, Any] = {"owner_id": meter.scene.writer.id, "unavailable": True, "fetched_at": at}
    if read:
        body = meter.quota_body(meter.scene.writer.id, window("seven_day", 12), fetched=at)
    named = {} if record is None else {"subscription_id": record}
    wants = {} if wanted is None else {"need": wanted}
    assert meter.status("quota", {**body, **named, **wants}, meter.low) == ("ok", None)


def _told(meter: Meter) -> list[str]:
    found = meter.rows("SELECT ref FROM hub.notification WHERE kind = 'subscription.attention' ORDER BY ref")
    return [str(row[0]) for row in found]


def _aged(meter: Meter, record: str) -> None:
    """No login can fill the record any more: it was stored `LOGIN` ago by the hub's time."""
    at = meter.hub.clock() - LOGIN
    meter.execute("UPDATE hub.credential SET created_at = %s, updated_at = %s WHERE id = %s", at, at, record)


def _stored(meter: Meter, record: str) -> bool:
    return bool(meter.rows("SELECT 1 FROM hub.credential WHERE id = %s", record))


@pytest.mark.parametrize(("kind", "primary"), [(CLAUDE, True), (CLAUDE, False), (PROGRAM, True)])
def test_a_login_that_never_completed_is_in_no_list_and_is_removed(meter: Meter, kind: str, primary: bool) -> None:
    writer, context = meter.scene.writer, meter.hub.app.state.hub
    record, other = _record(meter, writer, kind, primary=primary), _record(meter, writer)
    _report(meter, None, other, at=meter.time(-4), read=True)
    _report(meter, INCOMPLETE, record, at=meter.time(1))
    assert _pending(meter, record, other) == {record}
    assert set(_listed(writer)) == {other}
    summary = writer.browser.get("/v1/me/subscriptions/summary")
    assert summary.status_code == 200, summary.text
    assert record not in summary.text
    assert _told(meter) == []  # nobody has to act on a record that goes
    # a client from before writes the record first, so its login may still run: the hub's own time decides
    assert (remove(context), _stored(meter, record)) == (0, True)
    _aged(meter, record)
    assert remove(context) == 1
    assert (_stored(meter, record), _stored(meter, other)) == (False, True)
    assert remove(context) == 0
    rows = meter.rows(
        "SELECT actor_kind, actor_id, detail ->> 'kind' FROM hub.audit WHERE action = 'credential.delete'"
        " AND target_id = %s",
        record,
    )
    assert rows == [("hub", None, kind)]


def test_a_login_stored_after_the_report_keeps_the_record(meter: Meter) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    _report(meter, INCOMPLETE, record, at=meter.time(1))
    _aged(meter, record)
    meter.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", record)
    assert remove(meter.hub.app.state.hub) == 0
    # listed again, and the need of the version before is not named
    [entry] = _listed(writer).values()
    assert (entry["id"], entry["need"] is None or entry["need"]["cause"] == "unreadable") == (record, True)
    with meter.hub.pool.connection() as connection:
        assert need.of_owner(connection, UUID(writer.id)) == {}


def test_a_late_report_about_the_version_before_removes_nothing_whatever_its_clock_says(meter: Meter) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    _aged(meter, record)
    meter.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", record)
    _report(meter, INCOMPLETE, record, at=meter.time(3))
    assert meter.rows("SELECT 1 FROM hub.subscription_need WHERE credential_id = %s", record) == []
    assert remove(meter.hub.app.state.hub) == 0
    assert _stored(meter, record)


OWN, SHARED, SECOND, ORGANIZATION = (CLAUDE, True), (CLAUDE, False), (PROGRAM, True), (PROGRAM, None)
EVERY = pytest.mark.parametrize("which", [OWN, SHARED, SECOND, ORGANIZATION])
"""The own subscription of both programs, a shared one of the first and an organization's record of the second, as
(kind, whether it is a person's primary record; None: the organization's)."""
SKEW = int(need.SKEW.total_seconds())


class Held:
    """A subscription record as its owner stores it, always under the same ID and as the first version."""

    def __init__(self, meter: Meter, which: tuple[str, bool | None]) -> None:
        self.meter, self.record = meter, new_id()
        self.kind, primary = which
        self.primary, self.kept_by = primary is not False, "org" if primary is None else "user"
        self.owner = elect_for_the_organization(meter) if primary is None else str(meter.scene.writer.id)
        self.store()

    def store(self) -> None:
        now = self.meter.hub.clock()
        self.meter.execute(
            "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig,"
            " updated_at, created_at, is_primary) VALUES (%s, %s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
            self.record, self.owner, self.kept_by, self.kind, secrets.token_bytes(32), secrets.token_bytes(64),
            now, now, self.primary,
        )  # fmt: skip

    def again(self) -> None:
        """Its owner removes it and stores a login under the same ID, one second later each."""
        self.meter.hub.clock.advance(1)
        self.meter.execute("DELETE FROM hub.credential WHERE id = %s", self.record)
        self.meter.hub.clock.advance(1)
        self.store()

    def report(self, at: str) -> None:
        """The measuring device opened the first version and found no login."""
        self.push({"unavailable": True, "fetched_at": at, "need": INCOMPLETE})

    def push(self, body: dict[str, Any]) -> None:
        """An item about the record, taken while the hub's clock stands (`pace`): its time is compared exactly."""
        body = {"owner_id": self.owner, "subscription_id": self.record, **body}
        found = self.meter.push("quota", body, self.meter.low, pace=False)
        assert found.status_code == 200, found.text
        assert found.json()["results"][0]["status"] == "ok"

    def read(self, at: str) -> None:
        """A reading that worked, where the hub keeps the one of this record."""
        meter, now = self.meter, self.meter.hub.clock()
        if self.kind == CLAUDE and self.primary:
            meter.execute(
                'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, fetched_at, device_id)'
                " VALUES (%s, 'seven_day', 12, %s, %s, %s)",
                self.owner, now, at, meter.low.id,
            )  # fmt: skip
        else:
            meter.execute(
                "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at,"
                " device_id) VALUES (%s, %s, '[]', false, %s, %s)",
                self.record, self.owner, at, meter.low.id,
            )  # fmt: skip

    def works(self, at: str, **extra: Any) -> None:
        """The item of a reading that worked, by the record's ID where the program's items name it."""
        family = {} if self.kind == CLAUDE else {"family": "openai"}
        body = {"owner_id": self.owner, "windows": [window("seven_day", 12)], "fetched_at": at, **family, **extra}
        if self.kind == PROGRAM or not self.primary:
            body = {"subscription_id": self.record, **body}
        assert self.meter.status("quota", body, self.meter.low) == ("ok", None)

    def kept(self, cause: str, at: datetime) -> None:
        """A need of the first version as an earlier hub kept it."""
        self.meter.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id,"
            " record_version) VALUES (%s, %s, %s, 'manual', %s, %s, %s, 1)",
            self.record, self.owner, cause, at, at, self.meter.low.id,
        )  # fmt: skip

    def unread(self) -> None:
        self.meter.execute("DELETE FROM hub.quota_snapshot")
        self.meter.execute("DELETE FROM hub.subscription_quota")

    def waited(self) -> None:
        """`LOGIN` passes: every time the hub keeps of the record lies that much further back."""
        self.meter.execute(
            "UPDATE hub.credential SET created_at = created_at - %s, updated_at = updated_at - %s WHERE id = %s",
            LOGIN, LOGIN, self.record,
        )  # fmt: skip
        self.meter.execute(
            "UPDATE hub.subscription_need SET since = since - %s, fetched_at = fetched_at - %s", LOGIN, LOGIN
        )

    def needs(self) -> int:
        return len(self.meter.rows("SELECT 1 FROM hub.subscription_need WHERE credential_id = %s", self.record))

    def removed(self) -> int:
        """What a pass of the job removes; the record is gone with it, else it stands."""
        found = remove(self.meter.hub.app.state.hub)
        assert _stored(self.meter, self.record) is (found == 0)
        return found


@EVERY
@pytest.mark.parametrize("ahead", [0, 60, SKEW])
def test_a_late_report_about_a_removed_record_never_removes_the_login_stored_again(
    meter: Meter, which: tuple[str, bool | None], ahead: int
) -> None:
    """The ID and the version are those of the record before; `ahead`: the seconds the device's clock runs ahead. Nor
    does any later report: a runner that started again may still judge its copy of the record before."""
    held = Held(meter, which)
    late = meter.time(ahead)
    held.again()
    held.report(late)
    held.waited()
    assert (held.needs(), held.removed()) == (0, 0)
    held.report(meter.time(ahead))
    assert (held.needs(), held.removed()) == (0, 0)


@EVERY
def test_a_measurement_from_before_a_record_was_stored_again_says_nothing_about_it(
    meter: Meter, which: tuple[str, bool | None]
) -> None:
    held = Held(meter, which)
    late = meter.time()
    held.again()
    for at, kept in ((late, []), (meter.time(), [("unreachable",)])):
        held.push({"failure": "unreachable", "fetched_at": at})
        assert meter.rows("SELECT cause FROM hub.subscription_failure") == kept


@EVERY
@pytest.mark.parametrize("renewed", [False, True])
def test_the_copy_a_device_read_decides_whose_measurement_it_is(
    meter: Meter, which: tuple[str, bool | None], renewed: bool
) -> None:
    """A login stored after a round began and read in it: the time of the item is from before the record. `renewed`:
    each of the two records got a second version after the device read its first."""
    held = Held(meter, which)
    failed, early = {"failure": "unreachable"}, meter.time()

    def read() -> dict[str, Any]:
        found = copy_of(meter, held.record)
        if renewed:
            meter.execute(
                "UPDATE hub.credential SET version = 2, sig = %s WHERE id = %s", secrets.token_bytes(64), held.record
            )
        return found

    former = read()
    held.again()
    stored = read()
    for at, copy, kept in ((meter.time(), former, []), (early, stored, ["unreachable"])):
        held.push({**failed, "fetched_at": at, **copy})
        assert [row[0] for row in meter.rows("SELECT cause FROM hub.subscription_failure")] == kept


def test_an_item_names_the_copy_of_no_other_record() -> None:
    body = {"owner_id": new_id(), "failure": "unreachable", "fetched_at": "2026-12-28T12:00:00.000Z"}
    copy = {"id": new_id(), "sig": "A" * 85 + "Q"}
    assert QuotaBody.model_validate({**body, "subscription_id": copy["id"], "read_copy": copy}).read_copy is not None
    long = {**copy, "sig": "A" * 86 + "Q"}
    refused: list[dict[str, Any]] = [{"subscription_id": new_id()}, {"read_copy": long}, {"read_copy": None}]
    for wrong in refused:
        with pytest.raises(ValidationError):
            QuotaBody.model_validate({**body, "read_copy": copy, **wrong})


@EVERY
@pytest.mark.parametrize("about", ["unfinished", "former"])
def test_no_record_is_removed_while_a_report_about_it_is_being_kept(
    meter: Meter, which: tuple[str, bool | None], about: str
) -> None:
    """Else the report would be kept for the login stored again in between (`need.COUNTS`, `outcomes.STORED`)."""
    held = Held(meter, which)
    owner, record, at = UUID(held.owner), UUID(held.record), meter.hub.clock() + timedelta(seconds=1)
    with meter.hub.pool.connection() as keeping, keeping.transaction():
        if about == "unfinished":
            assert need.counts(keeping, owner=owner, subscription=record, version=1, fetched_at=at, now=at)
        else:
            assert not outcomes.of_former(keeping, owner=owner, kind=held.kind, record=record, at=at)
        with meter.hub.pool.connection() as removing, removing.transaction(force_rollback=True):
            removing.execute("SET LOCAL lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                removing.execute("DELETE FROM hub.credential WHERE id = %s", (record,))


def _waits_on_a_lock(meter: Meter) -> None:
    """Wait until a statement about a credential record waits on a lock; each look is a transaction of its own, since
    the activity a transaction reads is a snapshot."""
    waiting = (
        "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        " AND query LIKE '%hub.credential%'"
    )
    deadline = time.monotonic() + 10
    while True:
        with meter.hub.pool.connection() as watch:
            if watch.execute(waiting).fetchone() is not None:
                return
        assert time.monotonic() < deadline, "the job never waited for the reading"
        time.sleep(0.01)


@pytest.mark.parametrize("which", [SHARED, SECOND, ORGANIZATION])
def test_the_job_waits_for_a_reading_that_is_being_stored(meter: Meter, which: tuple[str, bool | None]) -> None:
    """Without its own lock (`unfinished.LOCK`) it would judge without the reading and then remove the record."""
    held = Held(meter, which)
    held.waited()
    held.report(meter.time())
    held.unread()  # what the hub keeps of the refused reading itself
    with ThreadPoolExecutor(max_workers=1) as pool, meter.hub.pool.connection() as storing:
        with storing.transaction():
            storing.execute(
                "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at,"
                " device_id) VALUES (%s, %s, '[]', false, %s, %s)",
                (held.record, held.owner, meter.time(), meter.low.id),
            )
            job = pool.submit(remove, meter.hub.app.state.hub)
            _waits_on_a_lock(meter)
        assert job.result(timeout=30) == 0
    assert _stored(meter, held.record)


@EVERY
@pytest.mark.parametrize(
    ("after", "counts"), [(-1, False), (0, False), (0.001, True), (SKEW, True), (SKEW + 0.001, False)]
)
def test_a_report_counts_only_after_the_last_write_and_not_from_the_future(
    meter: Meter, which: tuple[str, bool | None], after: float, counts: bool
) -> None:
    """One that does not count changes nothing: the failure of the measurement before it stands as well."""
    held = Held(meter, which)
    # a report of the second program that carries a need ends no failure (`outcomes.ended`)
    held.push({"failure": "unreachable", "fetched_at": meter.time(-2)})
    held.report(meter.time(after))
    failures = meter.rows("SELECT cause FROM hub.subscription_failure WHERE credential_id = %s", held.record)
    assert held.needs() == int(counts)
    assert failures == ([] if counts and held.kind == CLAUDE else [("unreachable",)])
    assert meter.rows("SELECT 1 FROM hub.subscription_quota") == ([(1,)] if counts and which == SHARED else [])


@EVERY
@pytest.mark.parametrize("ahead", [3, 5, 6, SKEW])
def test_a_reading_that_worked_says_that_there_is_a_login_whatever_the_time_of_the_report(
    meter: Meter, which: tuple[str, bool | None], ahead: int
) -> None:
    """Both times are of a device, whose clock may have run ahead for the one and be right for the other."""
    held = Held(meter, which)
    held.read(meter.time(5))
    held.report(meter.time(ahead))
    assert held.needs() == 0


@EVERY
@pytest.mark.parametrize("ahead", [1, 60, SKEW])
def test_a_report_whose_clock_ran_ahead_never_removes_a_later_version(
    meter: Meter, which: tuple[str, bool | None], ahead: int
) -> None:
    """The record was never removed: the device judged its first version, the owner logged in, and the report arrives
    after that with a time later than the login."""
    held = Held(meter, which)
    late = meter.time(ahead)
    meter.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", held.record)
    held.report(late)
    held.waited()
    assert (held.needs(), held.removed()) == (0, 0)


@EVERY
def test_the_job_takes_a_reading_that_worked_for_a_login_although_the_report_names_a_later_time(
    meter: Meter, which: tuple[str, bool | None]
) -> None:
    held = Held(meter, which)
    held.waited()
    held.report(meter.time(60))
    held.unread()  # what the hub keeps of the refused reading itself
    held.read(meter.time(1))
    assert held.needs() == 1
    assert (held.removed(), held.needs()) == (0, 0)


@EVERY
def test_a_pass_ends_the_report_an_earlier_hub_kept_of_a_record_stored_again(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, which: tuple[str, bool | None]
) -> None:
    """It would keep the login out of every list: nothing removes the record, and no device ends the report. The record
    that is listed again is announced once, so what counts the waiting ones follows at once (ADR-4753)."""
    held = Held(meter, which)
    held.again()
    held.push({"failure": "unreachable", "fetched_at": meter.time()})
    held.kept(outcomes.INCOMPLETE, meter.hub.clock())
    assert _pending(meter, held.record) == {held.record}
    told: list[dict[str, Any]] = []
    monkeypatch.setattr(candidate_rows, "moved", lambda **ids: told.append(ids))
    assert (held.removed(), held.needs()) == (0, 0)
    assert _pending(meter, held.record) == set()
    assert (held.removed(), told) == (0, [{"record": UUID(held.record)}])


@EVERY
@pytest.mark.parametrize("cause", [outcomes.INCOMPLETE, "token_expired"])
def test_a_reading_that_worked_ends_the_report_of_a_missing_login_whatever_its_time(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, which: tuple[str, bool | None], cause: str
) -> None:
    """The clock ran ahead at the report and was set right before the reading: the record is listed at once. Every other
    need ends only with a report as new as it."""
    monkeypatch.setattr(central_store, "measuring", lambda _connection, _root: [UUID(meter.low.id)])
    held = Held(meter, which)
    held.kept(cause, meter.hub.clock() + timedelta(seconds=SKEW))
    assert _pending(meter, held.record) == {held.record}
    held.works(meter.time())
    assert held.needs() == int(cause != outcomes.INCOMPLETE)
    assert _pending(meter, held.record) == set()


@pytest.mark.parametrize("which", [OWN, SHARED])
def test_a_reading_that_worked_and_names_another_need_takes_the_place_of_the_missing_login(
    meter: Meter, which: tuple[str, bool | None]
) -> None:
    """Only the readings of the first program carry a need."""
    held = Held(meter, which)
    held.kept(outcomes.INCOMPLETE, meter.hub.clock() + timedelta(seconds=SKEW))
    held.works(meter.time(), need=UNKNOWN)
    assert meter.rows("SELECT cause FROM hub.subscription_need") == [(outcomes.ADDRESS_UNKNOWN,)]


def test_a_reading_of_an_older_runner_that_names_no_record_ends_the_report_too(
    meter: Meter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(central_store, "measuring", lambda _connection, _root: [UUID(meter.low.id)])
    held = Held(meter, SECOND)
    held.kept(outcomes.INCOMPLETE, meter.hub.clock() + timedelta(seconds=SKEW))
    assert meter.quota(held.owner, window("seven_day", 12), fetched=meter.time(), family="openai") == ("ok", None)
    assert held.needs() == 0


@EVERY
def test_the_job_checks_the_report_again(meter: Meter, which: tuple[str, bool | None]) -> None:
    """A reading that came beside the job, and a report from the hub's future, keep the record."""
    held = Held(meter, which)
    held.waited()
    held.report(meter.time())
    held.unread()  # what the hub keeps of the refused reading itself
    held.read(meter.time())
    assert (held.removed(), held.needs()) == (0, 0)  # the reading ended the report as well
    held.unread()
    held.report(meter.time())
    held.unread()

    def stamped(at: datetime) -> None:
        meter.execute("UPDATE hub.subscription_need SET since = %s, fetched_at = %s", at, at)

    stamped(meter.hub.clock() + need.SKEW + timedelta(seconds=1))
    assert held.removed() == 0
    [(stored,)] = meter.rows("SELECT updated_at FROM hub.credential WHERE id = %s", held.record)
    stamped(stored + need.SKEW)
    assert held.removed() == 0
    stamped(stored + need.SKEW + timedelta(milliseconds=1))
    assert held.removed() == 1


def test_a_report_without_the_id_of_the_record_removes_nothing(meter: Meter) -> None:
    """It may be about the record its owner replaced since, which had the same version."""
    record = _record(meter, meter.scene.writer, primary=True)
    _aged(meter, record)
    _report(meter, INCOMPLETE, None, at=meter.time())
    assert meter.rows("SELECT 1 FROM hub.subscription_need WHERE credential_id = %s", record) == []
    assert remove(meter.hub.app.state.hub) == 0
    assert _stored(meter, record)


@pytest.mark.parametrize("wanted", [{"cause": outcomes.INCOMPLETE, "blocker": "manual"}, {**EXPIRED, "version": 1}])
def test_the_version_belongs_to_the_removing_cause_alone(meter: Meter, wanted: dict[str, Any]) -> None:
    """The contract refuses it as well, and so does the hub without it."""
    record = _record(meter, meter.scene.writer)
    body = {"owner_id": meter.scene.writer.id, "subscription_id": record, "unavailable": True}
    body |= {"fetched_at": meter.time(), "need": wanted}
    found = meter.push("quota", body, meter.low, extensions={"contract": False})
    assert found.status_code != 200 or found.json()["results"][0]["status"] != "ok"
    assert _stored(meter, record)


def test_an_explicit_null_is_no_version() -> None:
    """The contract refuses it as well, so no request of the test client carries it."""
    known = {"cause": outcomes.INCOMPLETE, "blocker": "manual"}
    assert QuotaNeed.model_validate({**known, "version": 1}).version == 1
    for wanted in ({**known, "version": None}, {**EXPIRED, "version": None}):
        with pytest.raises(ValidationError):
            QuotaNeed.model_validate(wanted)


def test_a_record_from_before_without_an_address_that_needs_a_person_is_in_no_list(
    meter: Meter, owner: psycopg.Connection[Any]
) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer, primary=True)
    _report(meter, EXPIRED, None, at=meter.time())  # as an older runner reported it
    assert set(_listed(writer)) == {record}
    scenes.legacy(owner, record)
    assert _listed(writer) == {}
    assert remove(meter.hub.app.state.hub) == 0  # its body may name the address: only the device knows
    meter.execute("UPDATE hub.credential SET address = %s, address_epoch = 1 WHERE id = %s", scenes.SEALED, record)
    assert set(_listed(writer)) == {record}


def test_a_working_login_nobody_names_asks_its_owner_and_stays_stored(
    meter: Meter, owner: psycopg.Connection[Any]
) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    scenes.legacy(owner, record)
    _report(meter, UNKNOWN, record, at=meter.time(), read=True)
    assert _listed(writer) == {}
    assert _told(meter) == [f"manual:{record}:{outcomes.ADDRESS_UNKNOWN}"]
    assert remove(meter.hub.app.state.hub) == 0
    assert _stored(meter, record)


def test_the_owner_of_a_record_that_leaves_the_lists_is_told_once(meter: Meter, owner: psycopg.Connection[Any]) -> None:
    """Also when an older notification, long read, named the same blocker."""
    writer, context = meter.scene.writer, meter.hub.app.state.hub
    record, fine = _record(meter, writer), _record(meter, writer)
    _report(meter, EXPIRED, record, at=meter.time(-5))
    meter.execute("UPDATE hub.notification SET read_at = created_at")
    old = f"manual:{record}:token_expired"
    assert _told(meter) == [old]
    scenes.legacy(owner, record)
    scenes.legacy(owner, fine)  # needs nobody: its device stores the address
    _report(meter, EXPIRED, record, at=meter.time())
    assert _told(meter) == [old]
    assert name_unaddressed(context) == 2
    told = [f"manual:{record}:{outcomes.ADDRESS_UNKNOWN}", old]
    assert _told(meter) == told
    meter.execute("UPDATE hub.notification SET read_at = created_at")
    assert name_unaddressed(context) == 2
    assert _told(meter) == told


@pytest.mark.parametrize("page", [2, 5, 6])
def test_a_pass_names_every_record_without_an_address(
    meter: Meter, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, page: int
) -> None:
    """However many there are: `UNADDRESSED_NAMED` is the size of one transaction, not of the pass."""
    monkeypatch.setattr(jobs, "UNADDRESSED_NAMED", page)
    records = sorted(_record(meter, meter.scene.writer) for _ in range(5))
    for record in records:
        _report(meter, EXPIRED, record, at=meter.time())
        scenes.legacy(owner, record)
    before = _told(meter)
    assert name_unaddressed(meter.hub.app.state.hub) == 5
    told = [f"manual:{record}:{outcomes.ADDRESS_UNKNOWN}" for record in records]
    assert _told(meter) == sorted([*before, *told])
