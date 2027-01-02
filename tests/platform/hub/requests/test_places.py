"""U-HUB-requests (rule E-76, 05-runner.md section 11.3): the hub decides which automatic sign-ins of a device run. The
device reports every one it holds with its free memory to `POST /v1/device/sign-in-places`; the others wait in order
with a place a person sees, and no wait counts against the 15 minutes of a request. Only a runner of a release before
rule E-110 still reports; the hub serves it until the change that removes the login container.

Against the real PostgreSQL of the hub harness.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import PROGRAM_PERSONAL
from agent_hub.requests import jobs, places, store
from agent_hub.stream.publish import MemoryPublisher
from agent_runner.crypto.ids import uuid7
from tests.platform.hub.core.test_read_log_wait import audit_lock_held, waiting_rows
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.credentials.test_device import program_device
from tests.platform.hub.orgs.support import Actor

PATH = "/v1/device/sign-in-places"
FIFTEEN_MINUTES = 15 * 60
NONE, PLENTY = 0, 1_000_000


@pytest.fixture(params=("claude.login", "program.login"))
def login(request: pytest.FixtureRequest, desk: Desk) -> str:
    """The login request kind of either program; the device runs both, also for a subscription the request names."""
    device = desk.scene.device
    program_device(desk, device)
    desk.world.rows(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s RETURNING id",
        PROGRAM_PERSONAL,
        device.id,
    )
    return str(request.param)


def _asked(desk: Desk, kind: str, of: str | None = None, **options: Any) -> str:
    """A login the writer asks for: of the subscription `of`, else of one of its own, so it replaces no other."""
    envelope = desk.request(desk.scene.writer, desk.scene.device, kind, **options)
    slot = {} if options.get("follows") else {"slot": of or uuid7()}
    answer = desk.scene.writer.browser.post("/v1/device-requests", json={"envelope": envelope, **slot})
    assert answer.status_code == 200, answer.text
    return str(envelope["header"]["id"])


def _request(name: str, *, running: bool = False) -> Json:
    return {"id": name, "kind": "request", "running": running}


def _renewal(name: str, *, running: bool = False) -> Json:
    return {"id": name, "kind": "renewal", "running": running}


def _report(
    desk: Desk, *sign_ins: Json, mib: int | None = PLENTY, device: Actor | None = None, **part: Any
) -> dict[str, Json]:
    body = {"memory_available_mib": mib, "sign_ins": list(sign_ins), **part}
    answer = desk.client(device or desk.scene.device).post(PATH, json=body)
    assert answer.status_code == 200, answer.text
    return {item["id"]: item for item in answer.json()["places"]}


def _places(answer: dict[str, Json]) -> dict[str, int | None]:
    """The place of each waiting sign-in, None for one that runs."""
    assert all(item["admitted"] is (item["place"] is None) for item in answer.values())
    return {name: item["place"] for name, item in answer.items()}


def _waits(desk: Desk, request_id: str) -> Any:
    return desk.scene.writer.browser.get(f"/v1/device-requests/{request_id}").json()["waits"]


def _expires(desk: Desk, request_id: str) -> Any:
    return desk.world.rows("SELECT expires_at FROM hub.device_request WHERE id = %s", request_id)[0][0]


def _later(desk: Desk) -> Any:
    return desk.hub.clock() + timedelta(seconds=FIFTEEN_MINUTES)


def _names(desk: Desk) -> set[str]:
    return {row[0] for row in desk.world.rows("SELECT id::text FROM hub.sign_in_place")}


@pytest.mark.parametrize(
    ("available", "running", "young", "waiting", "expected"),
    [
        (1023, 0, 0, 5, 0),
        (1024, 0, 0, 5, 1),  # the first one needs only its own memory
        (4095, 0, 0, 5, 1),
        (4096, 0, 0, 5, 2),  # every further one leaves the reserve
        (5120, 0, 0, 5, 3),
        (PLENTY, 0, 0, 5, 5),
        (PLENTY, 0, 0, 0, 0),
        (3071, 1, 0, 5, 0),
        (3072, 1, 0, 5, 1),
        (4095, 1, 1, 5, 0),  # the measurement does not show the young one yet
        (4096, 1, 1, 5, 1),
        (0, 3, 3, 5, 0),
        (None, 0, 0, 5, 1),  # a device that cannot measure runs one at a time
        (None, 1, 0, 5, 0),
        (None, 0, 0, 0, 0),
    ],
)
def test_as_many_run_as_the_memory_allows(
    available: int | None, running: int, young: int, waiting: int, expected: int
) -> None:
    assert places.admissions(available, running=running, young=young, waiting=waiting) == expected


def test_a_login_a_person_asked_for_comes_before_a_renewal_and_the_older_one_first(desk: Desk, login: str) -> None:
    renewal, second_renewal = uuid7(), uuid7()
    assert _places(_report(desk, _renewal(renewal), mib=NONE)) == {renewal: 1}
    desk.hub.clock.advance(1)
    first = _asked(desk, login)
    desk.hub.clock.advance(1)
    second = _asked(desk, login)
    held = [_renewal(second_renewal), _request(second), _renewal(renewal), _request(first)]
    waiting = {first: 1, second: 2, renewal: 3, second_renewal: 4}
    assert _places(_report(desk, *held, mib=NONE)) == waiting
    assert _places(_report(desk, *held, mib=NONE)) == waiting  # the same report again changes nothing
    # memory for two: the two a person waits for, and the renewals move up
    expected = {first: None, second: None, renewal: 1, second_renewal: 2}
    assert _places(_report(desk, *held, mib=4096)) == expected


def test_any_number_waits_and_every_end_lets_the_next_one_run(desk: Desk) -> None:
    names = [uuid7() for _ in range(50)]
    done: list[str] = []
    running: list[str] = []
    while len(done) < len(names):
        held = [_renewal(name, running=name in running) for name in names if name not in done]
        answer = _report(desk, *held, mib=4096 if not running else 2048)
        running = [name for name, place in _places(answer).items() if place is None]
        assert 1 <= len(running) <= 2
        waiting = sorted(item["place"] for item in answer.values() if item["place"] is not None)
        assert waiting == list(range(1, len(waiting) + 1))
        done.append(running.pop(0))
        desk.hub.clock.advance(61)
    assert sorted(done) == sorted(names)
    _report(desk)
    assert _names(desk) == set()


def test_one_just_admitted_counts_with_its_whole_memory_until_the_measurement_shows_it(desk: Desk) -> None:
    first, second = uuid7(), uuid7()
    assert _places(_report(desk, _renewal(first), mib=3072)) == {first: None}
    held = (_renewal(first, running=True), _renewal(second))
    assert _places(_report(desk, *held, mib=3072)) == {first: None, second: 1}
    desk.hub.clock.advance(61)
    assert _places(_report(desk, *held, mib=3072)) == {first: None, second: None}


def test_no_wait_counts_against_the_deadline_of_a_login(desk: Desk, login: str) -> None:
    root = _asked(desk, login)
    follow = _asked(desk, login, follows=root)
    for _ in range(4):  # an hour in the queue
        answer = _report(desk, _request(root), mib=NONE)[root]
        assert answer == {"id": root, "admitted": False, "place": 1, "expires_at": format_time(_later(desk))}
        assert _expires(desk, root) == _expires(desk, follow) == _later(desk)
        desk.hub.clock.advance(14 * 60)
        assert jobs.expire(desk.hub.app.state.hub) == 0
    before = _expires(desk, root)
    desk.hub.clock.advance(30)
    # its 15 minutes begin with its place, also when they moved less than a step before
    answer = _report(desk, _request(root))[root]
    begun = _later(desk)
    assert answer == {"id": root, "admitted": True, "place": None, "expires_at": format_time(begun)}
    assert _expires(desk, root) == begun > before
    desk.hub.clock.advance(61)
    # the answer was lost and the device asks again: it did not start, so its 15 minutes begin now
    assert _report(desk, _request(root))[root]["admitted"] is True
    begun = _later(desk)
    assert _expires(desk, root) == _expires(desk, follow) == begun
    desk.hub.clock.advance(61)
    assert _report(desk, _request(root, running=True))[root]["admitted"] is True
    assert _expires(desk, root) == begun  # it runs: nothing moves any more
    desk.hub.clock.advance(FIFTEEN_MINUTES)
    jobs.expire(desk.hub.app.state.hub)
    assert desk.state(root) == desk.state(follow) == "expired"


def test_the_expiry_moves_in_steps_while_a_login_waits(desk: Desk, login: str) -> None:
    root = _asked(desk, login)
    made = _expires(desk, root)
    for seconds, moved in ((30, False), (30, True), (15, False)):
        desk.hub.clock.advance(seconds)
        answer = _report(desk, _request(root), mib=NONE)[root]
        made = _later(desk) if moved else made
        assert (answer["expires_at"], _expires(desk, root)) == (format_time(made), made)


def test_the_oldest_due_login_is_closed_first_also_when_its_expiry_moved_behind_a_younger_one(
    desk: Desk, login: str
) -> None:
    """The lock order of a report and of the expiry is the same: by creation, not by the expiry a report moves."""
    older = _asked(desk, login)
    desk.hub.clock.advance(1)
    younger = _asked(desk, login)
    desk.hub.clock.advance(61)
    _report(desk, _request(older), mib=NONE)
    assert _expires(desk, older) > _expires(desk, younger)
    desk.hub.clock.advance(FIFTEEN_MINUTES)
    for expected in (("expired", "pending"), ("expired", "expired")):
        with desk.hub.pool.connection() as connection, connection.transaction():
            assert store.expire_next(connection, desk.hub.clock()) == 1
        assert (desk.state(older), desk.state(younger)) == expected


def test_lost_answers_admit_no_more_than_the_memory_allows(desk: Desk) -> None:
    held = [_renewal(uuid7()) for _ in range(4)]
    for _ in range(3):  # the device never hears that two may run
        assert sorted(place or 0 for place in _places(_report(desk, *held, mib=4096)).values()) == [0, 0, 1, 2]
        desk.hub.clock.advance(61)
    # a login a person asked for comes meanwhile: none of them started, so it is the first
    first = _asked(desk, "claude.login")
    assert _places(_report(desk, _request(first), *held, mib=1024))[first] is None


def _blocked(desk: Desk, count: int) -> None:
    """Wait until `count` connections wait for a lock."""
    deadline = time.monotonic() + 10
    waiting = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    while desk.world.rows(waiting)[0][0] < count:
        assert time.monotonic() < deadline, f"{count} connections should wait for a lock"
        time.sleep(0.02)


def test_a_login_that_replaces_an_older_one_and_a_report_of_both_lock_in_one_order(desk: Desk, login: str) -> None:
    """The report holds the older login, whose expiry moved, and asks for the younger one; the new login finds the
    younger one due and replaces the older one."""
    subscription = uuid7()
    older = _asked(desk, login, subscription)
    desk.hub.clock.advance(1)
    younger = _asked(desk, login)
    desk.hub.clock.advance(61)
    _report(desk, _request(older), mib=NONE)
    desk.hub.clock.advance(FIFTEEN_MINUTES - 62)  # the younger one has a second left
    with ThreadPoolExecutor(max_workers=2) as worker:
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SELECT 1 FROM hub.device_request WHERE id = %s FOR UPDATE", (older,))
            report = worker.submit(_report, desk, _request(older), _request(younger), mib=NONE)
            _blocked(desk, 1)
            desk.hub.clock.advance(2)
            asked = worker.submit(_asked, desk, login, subscription)
            _blocked(desk, 2)
        assert set(report.result(timeout=10)) == {older, younger}
        newest = asked.result(timeout=10)
    # the report came first and kept the younger one waiting, so only the older one ended
    assert [desk.state(name) for name in (older, younger, newest)] == ["failed", "pending", "pending"]


def test_a_list_in_several_reports_is_counted_as_one(desk: Desk, login: str) -> None:
    """A part is the whole list of its own range; what it does not cover keeps its place and its memory."""
    renewals = sorted(uuid7() for _ in range(4))
    low, high = renewals[:2], renewals[2:]
    after = {"kind": "renewal", "id": low[-1]}

    def first(*more: Json, mib: int = NONE) -> dict[str, int | None]:
        return _places(_report(desk, *more, *map(_renewal, low), mib=mib, more=True))

    def second(*names: Json, mib: int = NONE) -> dict[str, int | None]:
        return _places(_report(desk, *names, mib=mib, after=after))

    assert first() == {low[0]: 1, low[1]: 2}
    desk.hub.clock.advance(1)
    assert second(*map(_renewal, high)) == {high[0]: 3, high[1]: 4}
    assert _names(desk) == set(renewals)
    # the place a person's login takes before all others is seen in every part
    asked = _asked(desk, login)
    assert first(_request(asked)) == {asked: 1, low[0]: 2, low[1]: 3}
    assert second(*map(_renewal, high)) == {high[0]: 4, high[1]: 5}
    # memory for one: a later part does not take it from the first of the queue
    assert second(*map(_renewal, high), mib=1024) == {high[0]: 3, high[1]: 4}
    assert first(_request(asked), mib=1024) == {asked: None, low[0]: 1, low[1]: 2}
    # not confirmed yet, its memory counts in the other part also after a minute
    desk.hub.clock.advance(61)
    assert second(*map(_renewal, high), mib=3072) == {high[0]: 3, high[1]: 4}
    assert first(_request(asked, running=True)) == {asked: None, low[0]: 1, low[1]: 2}
    # one that ended goes with the report of its own range only, and an empty last part ends the list
    assert second(_renewal(high[1])) == {high[1]: 3}
    assert _names(desk) == {asked, *low, high[1]}
    assert second() == {}
    assert _names(desk) == {asked, *low}
    assert _report(desk, mib=NONE, more=True) == {}  # a part without a sign-in and with more to come covers nothing
    assert _names(desk) == {asked, *low}
    assert _report(desk) == {}
    assert _names(desk) == set()


def test_a_report_does_not_wait_while_the_audit_lock_is_held(desk: Desk) -> None:
    """Its first row of the write log waits for its place in the chain instead (`readwait.SIGN_IN_PLACES_ROUTE`)."""
    name = uuid7()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(desk.hub.pool):
        answer = worker.submit(_report, desk, _renewal(name)).result(timeout=10)  # a regression waits here
        assert [(row[1], row[2]) for row in waiting_rows(desk.hub.pool)] == [("request.write", None)]
    assert _places(answer) == {name: None}


def test_a_login_whose_device_asks_for_no_place_waits_nowhere_and_keeps_its_time(desk: Desk, login: str) -> None:
    """Every runner since rule E-110: no report, so no row, no wait to show and no expiry that moves."""
    root = _asked(desk, login)
    made = _expires(desk, root)
    assert desk.client(desk.scene.device).get(f"/v1/device/requests/{root}").status_code == 200
    desk.hub.clock.advance(FIFTEEN_MINUTES - 60)
    assert jobs.expire(desk.hub.app.state.hub) == 0
    assert (_waits(desk, root), _names(desk), _expires(desk, root)) == (None, set(), made)
    desk.hub.clock.advance(61)
    assert jobs.expire(desk.hub.app.state.hub) == 1
    assert (desk.state(root), _waits(desk, root)) == ("expired", None)


def test_a_waiting_login_of_a_device_that_reports_no_more_still_expires(desk: Desk, login: str) -> None:
    root = _asked(desk, login)
    _report(desk, _request(root), mib=NONE)
    desk.hub.clock.advance(FIFTEEN_MINUTES)
    assert _waits(desk, root) is None
    assert jobs.expire(desk.hub.app.state.hub) == 1
    assert (desk.state(root), _names(desk)) == ("expired", set())


def test_the_person_sees_since_when_a_login_waits_and_its_place(
    desk: Desk, login: str, published: MemoryPublisher
) -> None:
    def told() -> list[tuple[str, str, Json]]:
        found = [(str(item.audience.kind), str(item.audience.id), dict(item.data)) for item in published.items()]
        published.clear()
        return found

    writer = desk.scene.writer
    first = _asked(desk, login)
    since = format_time(desk.hub.clock())
    desk.hub.clock.advance(1)
    second = _asked(desk, login)
    assert _waits(desk, first) is None  # the device did not report it yet
    published.clear()
    _report(desk, _request(first), _request(second), mib=NONE)
    assert told() == [
        ("user", writer.id, {"request_id": first, "seq": 0, "place": 1}),
        ("user", writer.id, {"request_id": second, "seq": 0, "place": 2}),
    ]
    assert (_waits(desk, first), _waits(desk, second)["place"]) == ({"since": since, "place": 1}, 2)
    _report(desk, _request(first), _request(second), mib=NONE)
    assert told() == []  # nobody moved
    envelope = desk.response(
        desk.scene.device, writer, second, login, body={"step": "progress", "stage": "browser_started"}
    )
    answer = desk.client(desk.scene.device).post(f"/v1/device/requests/{second}/responses", json={"envelope": envelope})
    assert answer.status_code == 200, answer.text
    published.clear()
    _report(desk, _request(first), _request(second), mib=1024)
    assert told() == [
        ("user", writer.id, {"request_id": first, "seq": 0, "place": 0}),
        ("user", writer.id, {"request_id": second, "seq": 1, "place": 1}),
    ]
    assert (_waits(desk, first), _waits(desk, second)["place"]) == (None, 1)


def test_a_request_of_another_kind_never_waits(desk: Desk) -> None:
    other = _asked_other(desk)
    assert _report(desk, _request(other), mib=NONE) == {}
    assert _waits(desk, other) is None


def _asked_other(desk: Desk) -> str:
    envelope = desk.request(desk.scene.writer, desk.scene.device)
    assert desk.send(desk.scene.writer, envelope).status_code == 200
    return str(envelope["header"]["id"])


def test_a_login_the_hub_does_not_know_as_active_or_for_this_device_gets_no_place(desk: Desk, login: str) -> None:
    root, follow = _asked(desk, login), ""
    follow = _asked(desk, login, follows=root)
    assert set(_report(desk, _request(root), _request(follow), _request(uuid7()))) == {root}
    other = desk.scene.other_device
    assert _report(desk, _request(root), device=other) == {}
    assert _names(desk) == {root}  # and the other device's report left this one's rows alone
    desk.hub.clock.advance(FIFTEEN_MINUTES)
    assert _report(desk, _request(root)) == {}


def test_lost_rows_come_back_with_the_next_report(desk: Desk, login: str) -> None:
    running = _asked(desk, login)
    _report(desk, _request(running))
    desk.hub.clock.advance(1)
    first = _asked(desk, login)
    desk.hub.clock.advance(1)
    second = _asked(desk, login)
    held = [_request(second), _request(running, running=True), _request(first)]
    before = _places(_report(desk, *held, mib=NONE))
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("DELETE FROM hub.sign_in_place")
    assert _places(_report(desk, *held, mib=NONE)) == before == {running: None, first: 1, second: 2}


def test_an_admitted_login_keeps_its_place_until_a_report_names_it_no_more(desk: Desk) -> None:
    first, second = uuid7(), uuid7()
    assert _places(_report(desk, _renewal(first), _renewal(second), mib=1024)) in (
        {first: None, second: 1},
        {second: None, first: 1},
    )
    assert _places(_report(desk, _renewal(second), mib=1024)) == {second: None}
    assert _names(desk) == {second}


def test_the_rows_of_a_device_that_reports_no_more_go(desk: Desk) -> None:
    name = uuid7()
    _report(desk, _renewal(name))
    desk.hub.clock.advance(FIFTEEN_MINUTES - 1)
    jobs.expire(desk.hub.app.state.hub)
    assert _names(desk) == {name}
    desk.hub.clock.advance(1)
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert places.drop_unseen(connection, desk.hub.clock()) == 1
        assert places.drop_unseen(connection, desk.hub.clock()) == 0
    assert _names(desk) == set()


def test_a_device_that_cannot_measure_its_memory_runs_one_at_a_time(desk: Desk) -> None:
    names = [uuid7() for _ in range(3)]
    found = _places(_report(desk, *(_renewal(name) for name in names), mib=None))
    assert sorted(found.values(), key=lambda place: place or 0) == [None, 1, 2]


@pytest.mark.parametrize(
    "change",
    [
        {"memory_available_mib": -1},
        {"memory_available_mib": True},
        {"memory_available_mib": "1"},
        {"sign_ins": [{"id": "x", "kind": "renewal", "running": False}]},
        {"sign_ins": [{"id": "01930000-0000-7000-8000-000000000001", "kind": "other", "running": False}]},
        {"sign_ins": [{"id": "01930000-0000-7000-8000-000000000001", "kind": "renewal", "running": 1}]},
        {"more": 1},
        {"after": {"kind": "renewal"}},
        {"after": {"kind": "other", "id": "01930000-0000-7000-8000-000000000001"}},
        {"other": 1},
    ],
)
def test_a_malformed_report_is_refused(desk: Desk, change: Json) -> None:
    body = {"memory_available_mib": 1, "sign_ins": [], **change}
    answer = desk.client(desk.scene.device).post(PATH, json=body, extensions={"contract": False})
    assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")
