"""ADR-706 section 6: the status of the owner's bot, metadata only. `PUT /v1/device/telegram/{owner}` by the device of
the newest main session of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also
when closed), naming that session and the record version it checked, writes state, counters, `state_at` and the device
(audit `telegram.status` on every change, also of the counters alone, nothing on an unchanged report); with `ok`
the `bot_id` the device confirmed, which must be the row's. Another
device or session and an unknown, malformed or foreign owner are `403 device_not_assigned` alike (also an older main
session of the hosted orchestrator on the same device), the serving device
of an owner without a `telegram_bot` record `404`. `GET /v1/me/telegram` answers `{"telegram": null}` or the metadata,
with the read audit `read.me.telegram`."""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any, cast, get_args

import pytest

from agent_hub.audit.generic_routes import GENERIC
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.http.writelog import UNAUDITED
from agent_hub.telegram import routes, store
from agent_platform import telegrambot
from agent_runner.telegram import forms
from agent_runner.telegram import store as runner_store
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.agents.test_orchestrator import execute, insert_session, refused
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.telegram.support import BOT_ID, NO_CONTRACT, Bot


def audits(bot: Bot) -> list[tuple[object, ...]]:
    return bot.rows(
        "SELECT actor_kind, actor_id::text, device_id::text, target_kind, target_id, detail FROM hub.audit"
        " WHERE action = 'telegram.status' ORDER BY seq"
    )


def results(bot: Bot) -> list[object]:
    return [row[0] for row in bot.rows("SELECT result FROM hub.audit WHERE action = 'telegram.status' ORDER BY seq")]


def test_the_wait_of_a_group_lies_above_its_gap() -> None:
    """A message that comes after the device's wait cannot join a group handed over already (ADR-911 §2)."""
    assert 0 <= routes.FORWARDED_GROUP["gap_s"] < routes.FORWARDED_GROUP["wait_s"]


def test_the_device_reports_and_the_owner_reads(bot: Bot) -> None:
    assert bot.me() == {"telegram": None}
    record = bot.created()
    assert bot.me() == {
        "telegram": {"bot_id": BOT_ID, "state": "unchecked", "state_at": None, "refused": 0, "blocked": 0}
    }
    first = bot.hub.clock()
    response = bot.status("ok", 0, 0)
    # the hub's gap and wait of a group of forwarded messages go with every status it takes (ADR-911, E-76)
    assert (response.status_code, response.json()) == (200, {"forwarded_group": {"gap_s": 2, "wait_s": 3}})
    assert bot.stored() == [(record["header"]["id"], BOT_ID, "ok", 0, 0, first, bot.device.id)]
    detail = {"state": "ok", "refused": 0, "blocked": 0, "claimed": True}
    assert audits(bot) == [("device", bot.device.id, bot.device.id, "user", bot.user.id, detail)]
    # an unchanged report writes nothing, and is answered with the same group
    bot.hub.clock.advance(5)
    unchanged = bot.status("ok", 0, 0)
    assert (unchanged.status_code, unchanged.json()) == (200, response.json())
    assert len(audits(bot)) == 1
    assert bot.stored()[0][5] == first
    # new counters keep the time of the state and are audited with the ones they replaced; a new state moves it
    assert bot.status("ok", 4, 1).status_code == 200
    assert bot.stored()[0][2:6] == ("ok", 4, 1, first)
    replaced = {"previous_device_id": bot.device.id, "previous_refused": 0, "previous_blocked": 0}
    bot.hub.clock.advance(5)
    later = bot.hub.clock()
    assert bot.status("token_revoked", 4, 1).status_code == 200
    assert bot.me() == {
        "telegram": {
            "bot_id": BOT_ID,
            "state": "token_revoked",
            "state_at": format_time(later),
            "refused": 4,
            "blocked": 1,
        }
    }
    # the new state is audited without former counters: the report replaced none
    assert [row[5] for row in audits(bot)] == [
        detail,
        {"state": "ok", "refused": 4, "blocked": 1, "claimed": True, **replaced},
        {"state": "token_revoked", "refused": 4, "blocked": 1, "claimed": False},
    ]
    assert bot.rows("SELECT count(*) > 0 FROM hub.audit WHERE action = 'read.me.telegram'") == [(True,)]


def test_every_change_of_the_counters_is_audited_with_the_values_it_replaced(bot: Bot) -> None:
    """E-66: the hub discards no counter value it received. Every report that changes the counters - also higher ones
    of the same device a second apart, with no window at the hub - is audited as `telegram.status` with the device and
    the counters it replaced (`previous_*`), and so are a change of the state and another reporting device's first
    report; an unchanged report writes nothing."""
    bot.created()
    assert bot.status("ok", 0, 0).status_code == 200
    for refused_count in range(1, 21):
        bot.hub.clock.advance(1)
        assert bot.status("ok", refused_count, 0).status_code == 200
    assert bot.stored()[0][2:5] == ("ok", 20, 0)
    counted = {"state": "ok", "blocked": 0, "claimed": True, "previous_device_id": bot.device.id, "previous_blocked": 0}
    assert [row[5] for row in audits(bot)] == [
        {"state": "ok", "refused": 0, "blocked": 0, "claimed": True},
        *({**counted, "refused": count, "previous_refused": count - 1} for count in range(1, 21)),
    ]
    bot.hub.clock.advance(1)
    assert bot.status("ok", 20, 0).status_code == 200  # unchanged: no row
    assert len(audits(bot)) == 21
    # a new state with new counters is audited with the counters it replaced, and so is another device's first report
    assert bot.status("unreachable", 21, 0).status_code == 200
    replaced = {"previous_device_id": bot.device.id, "previous_refused": 20, "previous_blocked": 0}
    assert audits(bot)[21][5] == {"state": "unreachable", "refused": 21, "blocked": 0, "claimed": True, **replaced}
    moved = bot.other_device()
    bot.hub.clock.advance(1)
    insert_session(bot.hub, bot.scene.draft, bot.user, moved, task=bot.scene.task)
    assert bot.status("unreachable", 21, 0, device=moved).status_code == 200
    handed = {"previous_device_id": bot.device.id, "previous_refused": 21, "previous_blocked": 0}
    assert audits(bot)[22][5] == {"state": "unreachable", "refused": 21, "blocked": 0, "claimed": True, **handed}
    assert results(bot) == ["ok"] * 23


def test_a_device_that_holds_its_counters_adds_one_row_per_window(bot: Bot) -> None:
    """ADR-706 section 6 with E-66: a stranger who writes to the bot for a long time raises `refused` every five
    seconds. The device reports before every poll but sends higher counters alone at most once per
    `forms.COUNTER_WINDOW_S` (300 s; the reports in between repeat the last reported ones and write nothing), so the
    hub audits one row per window, each with the value the counters had before - every value the hub received."""
    assert forms.COUNTER_WINDOW_S == 300
    bot.created()
    start = bot.hub.clock()
    assert bot.status("ok", 0, 0).status_code == 200
    sent = 0
    for count in range(1, 181):  # three windows of 60 passes each
        bot.hub.clock.advance(5)
        if count % 60 == 0:  # the window passed: the device sends the counters it held
            sent = count
        assert bot.status("ok", sent, 1 if sent else 0).status_code == 200
    assert bot.stored()[0][2:5] == ("ok", 180, 1)
    rows = bot.rows("SELECT at, detail FROM hub.audit WHERE action = 'telegram.status' ORDER BY seq")
    window = timedelta(seconds=forms.COUNTER_WINDOW_S)
    assert [row[0] for row in rows] == [start + window * index for index in range(4)]
    claimed = {"state": "ok", "blocked": 1, "claimed": True, "previous_device_id": bot.device.id}
    assert [row[1] for row in rows] == [
        {"state": "ok", "refused": 0, "blocked": 0, "claimed": True},
        {**claimed, "refused": 60, "previous_refused": 0, "previous_blocked": 0},
        {**claimed, "refused": 120, "previous_refused": 60, "previous_blocked": 1},
        {**claimed, "refused": 180, "previous_refused": 120, "previous_blocked": 1},
    ]
    assert results(bot) == ["ok"] * 4


def test_every_reported_state_is_accepted(bot: Bot) -> None:
    record = bot.created()
    assert set(store.STATES) == {"unchecked", *store.REPORTED}
    assert get_args(routes.StatusBody.model_fields["state"].annotation) == store.REPORTED
    for state in store.REPORTED:
        assert bot.status(state, 1, 2).status_code == 200, state
    assert bot.stored()[0][2] == store.REPORTED[-1]
    # `unchecked` is the hub's own state until a device reports: the hub refuses it, not only the contract; so are
    # counters out of range (`store.COUNTER_MAX`, the bound of the contract, of the runner's counters and of the tool's
    # check of the hub's answer)
    session, checked = bot.scene.session, {"record_id": record["header"]["id"], "record_version": 1}
    assert store.COUNTER_MAX == 2**31 - 1 == runner_store.COUNTER_MAX == telegrambot.COUNTER_MAX
    for body, pointer in (
        ({"session_id": session, "state": "unchecked", "refused": 0, "blocked": 0}, "/state"),
        ({"session_id": session, "state": "unknown", "refused": 0, "blocked": 0}, "/state"),
        ({"session_id": session, "state": "conflict", "refused": -1, "blocked": 0}, "/refused"),
        ({"session_id": session, "state": "conflict", "refused": 0, "blocked": store.COUNTER_MAX + 1}, "/blocked"),
        ({"state": "conflict", "refused": 0, "blocked": 0}, "/session_id"),
        ({"session_id": "x", "state": "conflict", "refused": 0, "blocked": 0}, "/session_id"),
    ):
        sent = {**body, **checked}
        response = bot.client().put(f"/v1/device/telegram/{bot.user.id}", json=sent, extensions=NO_CONTRACT)
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": [pointer]}), response.text
    highest = {"session_id": session, "state": "conflict", "refused": store.COUNTER_MAX, "blocked": 0, **checked}
    assert bot.client().put(f"/v1/device/telegram/{bot.user.id}", json=highest).status_code == 200
    assert bot.stored()[0][2:5] == ("conflict", store.COUNTER_MAX, 0)
    extra = {"session_id": session, "state": "conflict", "refused": 0, "blocked": 0, "token": "x", **checked}
    response = bot.client().put(f"/v1/device/telegram/{bot.user.id}", json=extra, extensions=NO_CONTRACT)
    assert response.status_code == 400, response.text
    # `session_id` and `record_id` are UUIDv7 text as the contract's `common.json#/$defs/uuid` (`auth.fields.Uuid7`):
    # another UUID version or upper case is refused with its pointer before anything is looked up
    other_version = f"{session[:14]}4{session[15:]}"  # the version digit of the same ID
    assert session[14] == "7"
    assert uuid.UUID(other_version).version == 4
    for field, value in (
        ("session_id", other_version),
        ("session_id", session.upper()),
        ("record_id", str(uuid.uuid4())),
        ("record_id", record["header"]["id"].upper()),
    ):
        sent = {**highest, field: value}
        response = bot.client().put(f"/v1/device/telegram/{bot.user.id}", json=sent, extensions=NO_CONTRACT)
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": [f"/{field}"]}), value
    assert bot.stored()[0][2:5] == ("conflict", store.COUNTER_MAX, 0)


def test_only_the_device_of_the_hosted_orchestrator_reports(world: World, fleet: Fleet, bot: Bot) -> None:
    bot.created()
    # another device, also one eligible for the owner, is refused
    refused(bot.status(device=bot.other_device()), 403, "device_not_assigned")
    refused(bot.status(device=bot.other_device(assigned=False)), 403, "device_not_assigned")
    # unknown and malformed owners, and an owner whose hosted orchestrator runs elsewhere: the same refusal, so the
    # route tells no device whether a user has a hosted orchestrator
    refused(bot.status(owner=uuid7()), 403, "device_not_assigned")
    refused(bot.status(owner="x", extensions=NO_CONTRACT), 403, "device_not_assigned")
    other = Bot.build(world, fleet)
    # one bot serves one user: the other owner has a bot of its own
    assert other.put(other.record(), 0, bot_id=BOT_ID + 1).status_code == 200
    refused(bot.status(owner=other.user.id), 403, "device_not_assigned")
    assert other.stored()[0][2] == "unchecked"
    # a newer main session moves the right to its device
    moved = bot.other_device()
    bot.hub.clock.advance(1)
    insert_session(bot.hub, bot.scene.draft, bot.user, moved, task=bot.scene.task)
    refused(bot.status(), 403, "device_not_assigned")
    assert bot.status(device=moved).status_code == 200
    # newer sessions without a device - waiting for one, or failed before they got one - move nothing: the device of the
    # one before keeps the bot
    serving = bot.serving_session()
    for state in ("failed", "requested"):
        bot.hub.clock.advance(1)
        insert_session(bot.hub, bot.scene.draft, bot.user, None, task=bot.scene.task, state=state)
        assert bot.serving_session() == serving
        assert bot.status(device=moved).status_code == 200
        refused(bot.status(), 403, "device_not_assigned")
    # no hosted orchestrator at all serves nobody
    bot.forget()
    refused(bot.status(device=moved), 403, "device_not_assigned")
    assert audits(bot) == [
        (
            "device",
            moved.id,
            moved.id,
            "user",
            bot.user.id,
            {"state": "ok", "refused": 0, "blocked": 0, "claimed": True},
        ),
    ]


def test_ok_names_the_bot_the_device_confirmed(world: World, fleet: Fleet, bot: Bot) -> None:
    """ADR-706 section 6: with `ok` the device names the `bot_id` its `getMe` confirmed. Without it the report is
    `400 request_invalid` `/bot_id`. A user who stored a record whose sealed token is its own bot A with the plaintext
    `bot_id` V of another person's bot gets `ok` with A from its device: refused, stored as the state `mismatch` with
    the row's claim on V released (so V stays free for its owner), `state_at` moved and the counters kept."""
    record = bot.created()
    checked = {"record_id": record["header"]["id"], "record_version": 1}
    response = bot.client().put(
        f"/v1/device/telegram/{bot.user.id}",
        json={"session_id": bot.scene.session, "state": "ok", "refused": 0, "blocked": 0, **checked},
        extensions=NO_CONTRACT,
    )
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/bot_id"]}},
    )
    # `bot_id` belongs to `ok` only
    sent = {"session_id": bot.scene.session, "state": "unreachable", "refused": 0, "blocked": 0, "bot_id": BOT_ID}
    other_state = bot.client().put(
        f"/v1/device/telegram/{bot.user.id}",
        json={**sent, **checked},
        extensions=NO_CONTRACT,  # the contract refuses it as well (`invalid/bot-id-with-unreachable.json`)
    )
    assert (other_state.status_code, other_state.json()["detail"]) == (400, {"pointers": ["/bot_id"]})
    assert bot.stored()[0][2] == "unchecked"  # neither refusal wrote anything
    assert bot.status("ok").status_code == 200
    assert bot.claimed()
    mismatch = bot.status("ok", 3, 0, bot_id=BOT_ID + 1)
    assert (mismatch.status_code, mismatch.json()["detail"]) == (400, {"pointers": ["/bot_id"]})
    assert not bot.claimed()
    assert bot.stored() == [(record["header"]["id"], BOT_ID, "mismatch", 0, 0, bot.hub.clock(), bot.device.id)]
    # the stored mismatch is audited (result `rejected`), with the counters as they stay and the ones it reported
    released = {"state": "mismatch", "refused": 0, "blocked": 0, "claimed": False}
    released |= {"reported_refused": 3, "reported_blocked": 0}
    assert [row[5] for row in audits(bot)][1:] == [released]
    assert results(bot) == ["ok", "rejected"]
    # a correct `ok` after the mismatch claims again
    bot.hub.clock.advance(1)
    assert bot.status("ok").status_code == 200
    assert bot.claimed()
    assert bot.stored()[0][2] == "ok"
    assert results(bot) == ["ok", "rejected", "ok"]
    # a further mismatch releases it once more; the owner of V stores and claims it now
    assert bot.status("ok", bot_id=BOT_ID + 1).status_code == 400
    assert not bot.claimed()
    owner_of_v = Bot.build(world, fleet)
    assert owner_of_v.put(owner_of_v.record(), 0).status_code == 200
    assert owner_of_v.status("ok").status_code == 200
    assert owner_of_v.claimed()


def test_the_store_itself_refuses_ok_without_a_bot() -> None:
    """`store.report` refuses an `ok` without the confirmed `bot_id` before it reads anything, whoever calls it (the
    route checks it too)."""
    found = store.Report("ok", 0, 0, (uuid.uuid4(), 1))
    with pytest.raises(HubError) as refused:
        store.report(cast(Any, None), uuid.uuid4(), uuid.uuid4(), found, datetime.now(UTC))
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/bot_id"]})


def test_the_device_of_an_ended_orchestrator_claims_no_bot(bot: Bot) -> None:
    """The newest main session ended (`stopped`, `failed`): its device still reports (it answers the chat "not
    running"), but an `ok` takes or renews no claim; once a running main session reports `ok`, the bot is claimed."""
    bot.created()
    bot.rows("UPDATE hub.session SET state = 'stopped' WHERE id = %s RETURNING 1", bot.scene.session)
    assert bot.status("ok").status_code == 200
    assert bot.stored()[0][2] == "ok"
    assert not bot.claimed()
    bot.rows("UPDATE hub.session SET state = 'idle' WHERE id = %s RETURNING 1", bot.scene.session)
    bot.hub.clock.advance(1)
    assert bot.status("ok", 1, 0).status_code == 200
    assert bot.claimed()


def test_a_first_report_naming_another_bot(bot: Bot) -> None:
    """ADR-706 section 6: the very first report of a new record is an `ok` that names another bot. It is
    stored as `mismatch` (from `unchecked`: `state_at` set, nothing claimed, the row's counters kept and with them its
    device - none yet, no device counted them) and audited once with result `rejected` and the counters it reported
    (E-66: the hub discards no value it received); the same mismatch again changes nothing and is neither written nor
    audited, and is refused again."""
    record = bot.created()
    first = bot.hub.clock()
    response = bot.status("ok", 2, 1, bot_id=BOT_ID + 1)
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/bot_id"]})
    assert bot.stored() == [(record["header"]["id"], BOT_ID, "mismatch", 0, 0, first, None)]
    assert not bot.claimed()
    mismatch = {"state": "mismatch", "refused": 0, "blocked": 0, "claimed": False}
    assert [row[5] for row in audits(bot)] == [{**mismatch, "reported_refused": 2, "reported_blocked": 1}]
    assert results(bot) == ["rejected"]
    assert bot.me()["telegram"]["state"] == "mismatch"
    bot.hub.clock.advance(5)
    again = bot.status("ok", 2, 1, bot_id=BOT_ID + 1)
    assert (again.status_code, again.json()["detail"]) == (400, {"pointers": ["/bot_id"]})
    assert bot.stored()[0][5] == first
    assert results(bot) == ["rejected"]


def test_a_mismatch_of_another_device_keeps_every_counter_with_its_device(bot: Bot) -> None:
    """E-66: a mismatch of another device than the row's last one keeps the row's counters and the device that counted
    them. Its `telegram.status` row (actor and `device_id`: the reporting device) carries the counters the mismatched
    report sent (`reported_*`) and replaces nothing; the next report of that device replaces the counters and names the
    device that counted them (`previous_*`), never the device of the mismatch: no value the hub received is lost or
    given to another device."""
    bot.created()
    assert bot.status("ok", 4, 0).status_code == 200
    moved = bot.other_device()
    bot.hub.clock.advance(1)
    insert_session(bot.hub, bot.scene.draft, bot.user, moved, task=bot.scene.task)
    response = bot.status("ok", 1, 2, device=moved, bot_id=BOT_ID + 1)
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/bot_id"]})
    assert bot.stored()[0][2:5] == ("mismatch", 4, 0)
    assert bot.stored()[0][6] == bot.device.id  # the counters' device, not the mismatch's
    reported = {"reported_refused": 1, "reported_blocked": 2}
    mismatch = {"state": "mismatch", "refused": 4, "blocked": 0, "claimed": False, **reported}
    assert audits(bot)[1:] == [("device", moved.id, moved.id, "user", bot.user.id, mismatch)]
    assert results(bot) == ["ok", "rejected"]
    # the moved device's next report replaces the counters the first device counted, and its audit row says so
    bot.hub.clock.advance(1)
    assert bot.status("ok", 1, 2, device=moved).status_code == 200
    assert bot.stored()[0][2:7] == ("ok", 1, 2, bot.hub.clock(), moved.id)
    previous = {"previous_device_id": bot.device.id, "previous_refused": 4, "previous_blocked": 0}
    taken = {"state": "ok", "refused": 1, "blocked": 2, "claimed": True, **previous}
    assert audits(bot)[2:] == [("device", moved.id, moved.id, "user", bot.user.id, taken)]
    assert results(bot) == ["ok", "rejected", "ok"]


def test_an_unchanged_report_is_declared_not_generic(bot: Bot) -> None:
    """ADR-063 section 1: `PUT /v1/device/telegram/{owner}` is no generic write - every change writes `telegram.status`
    - so an unchanged report declares itself (`recorder.unchanged`): it gets the pipeline's windowed `request.write`
    and is no defect (`writelog.UNAUDITED` unchanged; the hub conftest fails a test that leaves one). The same
    mismatch again is refused and gets the pipeline's `request.refused`."""
    route = "/v1/device/telegram/{owner}"
    assert ("PUT", route) not in GENERIC
    before = Counter(UNAUDITED)
    pipeline = (
        "SELECT action, result, detail->>'status' FROM hub.audit"
        " WHERE action IN ('request.write', 'request.refused') AND detail->>'route' = %s ORDER BY seq"
    )
    bot.created()
    assert bot.status("ok", 1, 0).status_code == 200
    assert bot.rows(pipeline, route) == []  # its own `telegram.status` row is its audit
    bot.hub.clock.advance(1)
    assert bot.status("ok", 1, 0).status_code == 200
    assert bot.rows(pipeline, route) == [("request.write", "ok", "200")]
    assert len(audits(bot)) == 1
    assert bot.status("ok", 1, 0, bot_id=BOT_ID + 1).status_code == 400  # a stored mismatch: its own row
    bot.hub.clock.advance(1)
    assert bot.status("ok", 1, 0, bot_id=BOT_ID + 1).status_code == 400  # the same again: unchanged, refused
    assert bot.rows(pipeline, route) == [("request.write", "ok", "200"), ("request.refused", "rejected", "400")]
    assert results(bot) == ["ok", "rejected"]
    assert before == UNAUDITED


def test_a_report_that_changes_nothing_waits_for_no_lock(bot: Bot) -> None:
    """ADR-1191 section 4: a repeated report - also a repeated mismatch - is judged from one read without a lock, so it
    is answered while another transaction holds the owner's row, and it writes nothing. A report that changes something
    is none of `store.standing`'s: `store.report` decides it under its locks."""
    bot.created()
    assert bot.status("ok", 1, 0).status_code == 200
    owner, device = uuid.UUID(bot.user.id), uuid.UUID(bot.device.id)
    record = bot.stored()[0][0]
    held = "SELECT 1 FROM hub.telegram_bot_use WHERE owner_id = %s FOR UPDATE"

    def standing(refused_count: int, *, version: int = 1, bot_id: int = BOT_ID) -> store.Outcome | None:
        sent = store.Report("ok", refused_count, 0, (uuid.UUID(record), version), bot_id)
        with bot.hub.pool.connection() as connection:
            return store.standing(connection, owner, device, sent, may_claim=True)

    with bot.hub.pool.connection() as connection, connection.transaction():
        connection.execute(held, (owner,))
        assert bot.status("ok", 1, 0).status_code == 200
    assert standing(1) == store.Outcome(changed=False)
    assert standing(2) is None  # other counters
    assert standing(1, version=2) is None  # another version of the record
    assert standing(1, bot_id=BOT_ID + 1) is None  # a mismatch the row does not hold yet
    assert bot.status("ok", 1, 0, bot_id=BOT_ID + 1).status_code == 400
    with bot.hub.pool.connection() as connection, connection.transaction():
        connection.execute(held, (owner,))
        assert bot.status("ok", 1, 0, bot_id=BOT_ID + 1).status_code == 400
    assert standing(1, bot_id=BOT_ID + 1) == store.Outcome(changed=False, mismatch=True)
    assert results(bot) == ["ok", "rejected"]
    execute(bot.hub, "UPDATE hub.telegram_bot_use SET removed_at = now() WHERE owner_id = %s", bot.user.id)
    assert standing(1) is None  # no row


def test_a_report_judged_again_under_the_lock_changes_nothing(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same report was stored between the read without a lock and the lock: the transaction finds nothing to
    change, writes no second row and answers as the repeated report does, the mismatch refused as well."""
    bot.created()
    assert bot.status("ok", 1, 0).status_code == 200
    monkeypatch.setattr(store, "standing", lambda *_args, **_options: None)
    assert bot.status("ok", 1, 0).status_code == 200
    assert bot.status("ok", 1, 0, bot_id=BOT_ID + 1).status_code == 400
    assert bot.status("ok", 1, 0, bot_id=BOT_ID + 1).status_code == 400
    assert results(bot) == ["ok", "rejected"]


def test_an_owner_without_a_record_has_no_status(bot: Bot) -> None:
    refused(bot.status(), 404, "not_found")
    assert bot.me() == {"telegram": None}
    with bot.hub.pool.connection() as connection:
        sent = store.Report("ok", 0, 0, (uuid.UUID(uuid7()), 1), BOT_ID)
        found = store.report(connection, uuid.UUID(bot.user.id), uuid.UUID(bot.device.id), sent, bot.hub.clock())
    assert found is None
    assert audits(bot) == []


def test_no_device_and_no_other_user_reads_the_status(world: World, fleet: Fleet, bot: Bot) -> None:
    bot.created()
    assert bot.status("ok", 1, 1).status_code == 200
    other = Bot.build(world, fleet)
    assert other.me() == {"telegram": None}
    # a device has no browser route
    refused(bot.client().get("/v1/me/telegram", extensions=NO_CONTRACT), 403, "forbidden")
    # every agent of the owner reads it as the owner does (reads stay open, ADR-320 section 3); none writes the status
    agent = stored_agent(bot.hub, uuid.UUID(bot.user.id)).client(bot.hub)
    assert bot.me(agent) == bot.me()
    sent = {"state": "ok", "refused": 0, "blocked": 0, "bot_id": BOT_ID, "record_id": uuid7(), "record_version": 1}
    refused(agent.put(f"/v1/device/telegram/{bot.user.id}", json=sent, extensions=NO_CONTRACT), 403, "forbidden")


def test_only_the_session_the_hub_names_reports(bot: Bot) -> None:
    """ADR-706 sections 4 and 10: the status names its session. Only the newest main session of the user's one hosted
    orchestrator (ADR-763) reports; an older main session of it on the same device is refused, also after its task
    closed, which the hub still names (a prompt reopens it)."""
    bot.created()
    first = bot.scene.session
    assert bot.status(session=first).status_code == 200
    # a newer main session of the same task on the same device takes the channel over
    bot.hub.clock.advance(1)
    _task, newer = insert_session(bot.hub, bot.scene.draft, bot.user, bot.device, task=bot.scene.task)
    assert bot.serving_session() == newer
    refused(bot.status("unreachable", session=first), 403, "device_not_assigned")
    assert bot.status("unreachable", session=newer).status_code == 200
    # the newest main session ends while its task is open: still the one the hub names, and it reports (the device that
    # remembered it answers the chat with the fixed "not running" text); the same status again writes nothing
    execute(bot.hub, "UPDATE hub.session SET state = 'stopped' WHERE id = %s", newer)
    assert bot.serving_session() == newer
    refused(bot.status("unreachable", session=first), 403, "device_not_assigned")
    assert bot.status("unreachable", session=newer).status_code == 200
    # the user's only task closes: the hub still names it, and its newest main session reports
    execute(bot.hub, "UPDATE hub.task SET state = 'closed', closed_at = state_at WHERE id = %s", bot.scene.task)
    assert bot.serving_session() == newer
    refused(bot.status("conflict", session=first), 403, "device_not_assigned")
    assert bot.status("conflict", session=newer).status_code == 200
    assert [row[5] for row in audits(bot)] == [
        {"state": state, "refused": 0, "blocked": 0, "claimed": True} for state in ("ok", "unreachable", "conflict")
    ]


def test_another_device_keeps_the_former_counters_in_the_audit(bot: Bot) -> None:
    """E-66: a new reporting device counts afresh, so its report overwrites the former device's counters. The
    `telegram.status` row of that change keeps the former device and its counters (`previous_*`); the row's first
    report has no former device and carries none, and every counter-only report of one device carries the counters it
    replaced."""
    bot.created()
    assert bot.status("ok", 0, 0).status_code == 200
    for count in (3, 17):  # counters alone on the same device: each audited with the former ones
        bot.hub.clock.advance(1)
        assert bot.status("ok", count, 2).status_code == 200
    first = {"state": "ok", "refused": 0, "blocked": 0, "claimed": True}
    own = {"state": "ok", "blocked": 2, "claimed": True, "previous_device_id": bot.device.id}
    assert [row[5] for row in audits(bot)] == [
        first,
        {**own, "refused": 3, "previous_refused": 0, "previous_blocked": 0},
        {**own, "refused": 17, "previous_refused": 3, "previous_blocked": 2},
    ]
    moved = bot.other_device()
    bot.hub.clock.advance(1)
    insert_session(bot.hub, bot.scene.draft, bot.user, moved, task=bot.scene.task)
    assert bot.status("ok", 0, 0, device=moved).status_code == 200
    assert bot.stored()[0][3:5] == (0, 0)
    handed = {**first, "previous_device_id": bot.device.id, "previous_refused": 17, "previous_blocked": 2}
    assert audits(bot)[3:] == [("device", moved.id, moved.id, "user", bot.user.id, handed)]
    # the new device's own counters alone: audited with the ones they replaced
    bot.hub.clock.advance(1)
    assert bot.status("ok", 1, 0, device=moved).status_code == 200
    counted = {"previous_device_id": moved.id, "previous_refused": 0, "previous_blocked": 0}
    assert audits(bot)[4][5] == {"state": "ok", "refused": 1, "blocked": 0, "claimed": True, **counted}
    # and a state change on the same device that keeps the counters carries no former device
    assert bot.status("unreachable", 1, 0, device=moved).status_code == 200
    assert audits(bot)[5][5] == {"state": "unreachable", "refused": 1, "blocked": 0, "claimed": True}


def test_a_reset_of_the_devices_counters_keeps_the_former_ones_in_the_audit(bot: Bot) -> None:
    """E-66: a lower `refused` or `blocked` of the same device (a reset of its local store) replaces counts it does not
    contain: its `telegram.status` row keeps that device and the counters the row held (`previous_*`), as a higher
    count's row does."""
    bot.created()
    assert bot.status("ok", 0, 0).status_code == 200
    first = {"state": "ok", "refused": 0, "blocked": 0, "claimed": True}
    bot.hub.clock.advance(1)
    assert bot.status("ok", 5, 2).status_code == 200  # higher
    raised = {"state": "ok", "refused": 5, "blocked": 2, "claimed": True}
    before = {"previous_device_id": bot.device.id, "previous_refused": 0, "previous_blocked": 0}
    assert [row[5] for row in audits(bot)] == [first, {**raised, **before}]
    bot.hub.clock.advance(1)
    assert bot.status("ok", 1, 2).status_code == 200  # `refused` went down
    assert bot.stored()[0][3:5] == (1, 2)
    reset = {"state": "ok", "refused": 1, "blocked": 2, "claimed": True}
    previous = {"previous_device_id": bot.device.id, "previous_refused": 5, "previous_blocked": 2}
    assert audits(bot)[2:] == [("device", bot.device.id, bot.device.id, "user", bot.user.id, {**reset, **previous})]
    bot.hub.clock.advance(1)
    assert bot.status("ok", 3, 2).status_code == 200  # higher again
    again = {"previous_device_id": bot.device.id, "previous_refused": 1, "previous_blocked": 2}
    assert audits(bot)[3][5] == {"state": "ok", "refused": 3, "blocked": 2, "claimed": True, **again}
    bot.hub.clock.advance(1)
    assert bot.status("ok", 3, 0).status_code == 200  # `blocked` went down
    lowered = {"state": "ok", "refused": 3, "blocked": 0, "claimed": True}
    kept = {"previous_device_id": bot.device.id, "previous_refused": 3, "previous_blocked": 2}
    assert audits(bot)[4][5] == {**lowered, **kept}
    assert results(bot) == ["ok"] * 5


def test_every_report_names_the_record_version_it_checked(bot: Bot) -> None:
    """ADR-706 section 6: every report names the record and version the device checked. Another version than the
    stored one - an older one, and a newer one too (a device learns versions only from the hub, so a higher one is a
    former record under an ID written again) - or another record is `409 version_conflict` with reason
    `record_outdated` and the stored version as `expected`, and writes nothing; only the stored version is taken.
    `record_id` and `record_version` come with every state (`400 request_invalid` with their pointers)."""
    record = bot.created()
    record_id = record["header"]["id"]
    assert bot.put(bot.record(version=2, record_id=record_id), 1).status_code == 200
    assert bot.stored_version() == 2
    before = bot.stored()
    outdated = {"error": "version_conflict", "detail": {"expected": 2, "reason": "record_outdated"}}
    stale = bot.status("ok", 4, 0, record_version=1)
    assert (stale.status_code, stale.json()) == (409, outdated)
    other = bot.status("ok", 4, 0, record_id=uuid7(), record_version=2)
    assert (other.status_code, other.json()) == (409, outdated)
    newer = bot.status("unreachable", 4, 0, record_version=3)
    assert (newer.status_code, newer.json()) == (409, outdated)
    assert bot.stored() == before
    assert not bot.claimed()
    assert audits(bot) == []  # the record's second version set nothing back: the state was `unchecked` already
    # the stored version claims the bot
    assert bot.status("ok", 4, 0, record_version=2).status_code == 200
    assert bot.claimed()
    assert bot.stored()[0][2:5] == ("ok", 4, 0)
    # a `CK` rotation writes the next version: the device's `ok` of the former one is refused until it checked it
    assert bot.rotate(bot.record(version=2, record_id=record_id)).status_code == 200
    assert bot.stored_version() == 3
    refused(bot.status("ok", 5, 0, record_version=2), 409, "version_conflict")
    assert bot.status("ok", 5, 0, record_version=3).status_code == 200
    assert bot.stored()[0][2:5] == ("ok", 5, 0)
    # every state needs both fields
    session = bot.scene.session
    for extra, pointers in (
        ({"record_version": 3}, ["/record_id"]),
        ({"record_id": record_id}, ["/record_version"]),
        ({}, ["/record_id", "/record_version"]),
    ):
        sent = {"session_id": session, "state": "unreachable", "refused": 0, "blocked": 0, **extra}
        response = bot.client().put(f"/v1/device/telegram/{bot.user.id}", json=sent, extensions=NO_CONTRACT)
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": pointers})
    assert bot.stored()[0][2] == "ok"
    missing = {
        "session_id": session,
        "state": "ok",
        "refused": 0,
        "blocked": 0,
        "bot_id": BOT_ID,
        "record_id": record_id,
    }
    response = bot.client().put(f"/v1/device/telegram/{bot.user.id}", json=missing, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/record_version"]})
    zero = {**missing, "record_version": 0}
    response = bot.client().put(f"/v1/device/telegram/{bot.user.id}", json=zero, extensions=NO_CONTRACT)
    assert response.status_code == 400


def test_a_stale_report_of_any_state_never_overwrites_a_newer_record(bot: Bot) -> None:
    """ADR-706 section 6: the record check holds for every state. The owner connects a new token of the same bot (the
    record's next version sets the row `unchecked`); the device's `token_revoked` of the former token, and any other
    state it checked with the former version or another record, is `409 version_conflict` `record_outdated` and leaves
    the `unchecked` of the new token, its time and the claim as they are; the report of the new version is taken."""
    record = bot.created()
    record_id = record["header"]["id"]
    assert bot.status("ok", 2, 0).status_code == 200
    bot.hub.clock.advance(5)
    assert bot.put(bot.record(version=2, record_id=record_id), 1).status_code == 200
    unchecked = bot.stored()
    assert unchecked[0][2:6] == ("unchecked", 2, 0, bot.hub.clock())
    rows = len(audits(bot))
    outdated = {"error": "version_conflict", "detail": {"expected": 2, "reason": "record_outdated"}}
    bot.hub.clock.advance(5)
    for state in ("token_revoked", "conflict", "unreachable", "mismatch"):
        stale = bot.status(state, 3, 1, record_version=1)
        assert (stale.status_code, stale.json()) == (409, outdated), state
        foreign = bot.status(state, 3, 1, record_id=uuid7(), record_version=2)
        assert (foreign.status_code, foreign.json()) == (409, outdated), state
    assert bot.stored() == unchecked
    assert bot.claimed()
    assert len(audits(bot)) == rows
    # the device checked the new version: its `token_revoked` is taken and releases the claim
    assert bot.status("token_revoked", 3, 1, record_version=2).status_code == 200
    assert bot.stored()[0][2:6] == ("token_revoked", 3, 1, bot.hub.clock())
    assert not bot.claimed()


def test_a_hosted_orchestrator_without_a_main_session_serves_nobody(bot: Bot) -> None:
    """`hosted.channel` is None when the user's one hosted orchestrator row names a task that has no main session
    yet (ADR-763: the row replaces the former one here, which a user never has twice)."""
    bot.created()
    bot.hub.clock.advance(1)
    task = uuid7()
    now = bot.hub.clock()
    execute(
        bot.hub,
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        task,
        bot.scene.draft.id,
        bot.scene.draft.default_wg,
        bot.user.id,
        now,
        now,
        now,
    )
    bot.forget()
    bot.hosted(task, 1)
    assert bot.serving_session() is None
    refused(bot.status(session=bot.scene.session), 403, "device_not_assigned")
