"""U-RUN-telegram: a text to an orchestrator that waiting cannot connect is told at once what to do, and kept until
the orchestrator can take it (ADR-706 section 4, amendments of 2026-12-11 and 2026-12-24; 05-runner.md section 17.8).

The paths #985 left holding a text silently for `inbound.MAX_HOLDS` passes (about six minutes) before "not
delivered", although waiting could not help or the person could act:

1. a pairing that was never approved (`open` at the hub) or expired unapproved or unclaimed;
2. a live pairing at the hub without the matching `runner.orchestrator` row here (its cause, a registration whose
   answer was lost, is repaired in `orchestrator.work._register`, `tests/platform/runner/orchestrator/test_work.py`);
3. a main session waiting in its terminal (`prompt_delivering` without an open prompt, KONZEPT E-56);
4. after a VM switch, the row's pairing `active` at the hub with its claim measured `missing` (`pairing.claim`) while
   the new VM's guest has not claimed the orchestrator (`state_conflict` without a cause, or `not_found`):
   `texts.RECONNECTING` at once; without that measurement of the hub the text is kept and delivered later.

Where a real short transition runs (a confirmed pairing whose handover comes, a first prompt on its way) the text is
kept, with its reason in the log.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from agent_runner.guestlink.errors import GuestRefused
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.prompts.deliver import HOLD_S as PROMPT_HOLD_S
from agent_runner.sync.backoff import Backoff
from agent_runner.telegram import bridge, inbound, store, texts

from ..credentials.kit import ALICE
from .support import CHAT, EVENT, MAIN, ORG, TASK, WG, Rig, connection, guest, message, page, pairing_of, refusal, run

OTHER_PAIRING = "01a1ee56-5e00-7359-8ec3-2c90dd7ae999"
"""A pairing of the session at the hub that is not the one this device registered."""
WHEN = datetime(2026, 11, 25, tzinfo=UTC)


async def poll(rig: Rig) -> float:
    return await bridge.poll_once(rig.context, ALICE, Backoff(random=lambda: 0.5), {})


async def ready(rig: Rig, *, row: str | None = None, state: str = "idle") -> None:
    """The owner's record and the hosted orchestrator's session with its `runner.orchestrator` row in `row` (None:
    none; `registered`: its keys registered here, not handed over; `handed_over`)."""
    await rig.record()
    await rig.session(state=state, claimed=False)
    if row is not None:
        async with rig.env.pool.connection() as conn:
            await orchestrator_store.register(conn, MAIN, pairing_of(MAIN), WHEN)
            if row == "handed_over":
                await orchestrator_store.handed_over(conn, MAIN, WHEN)
    assert await bridge.targets(rig.context) == [ALICE]


async def held(rig: Rig) -> str:
    found = await rig.rows("SELECT state FROM runner.telegram_update WHERE update_id = 1")
    return str(found[0][0])


def parked(reason: str) -> str:
    return f"kept owner={ALICE} update_id=1 session_id={MAIN} reason={reason}"


def kept(reason: str, attempt: int = 1) -> str:
    return f"held owner={ALICE} update_id=1 session_id={MAIN} attempt={attempt} reason={reason}"


UNCLAIMED = GuestRefused("orchestrator", 409, "state_conflict")
"""The guest's answer to a text for a session whose orchestrator is not claimed in the VM (its keys drawn, no handover
taken, or a claim that failed)."""


# -- 1. a pairing that was never approved, or expired ---------------------------------------------------------------


@pytest.mark.parametrize("state", ["idle", "suspended"])
def test_a_pairing_that_waits_for_the_owners_approval_answers_at_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """The keys are registered here (`registered`) and the hub names their pairing still `open`: only the owner's
    browser approves it, so the text gets at once the text that the connection waits for that approval and what to
    do - no hand-over to a guest that is not claimed (which refused it `state_conflict` for `MAX_HOLDS` silent passes),
    no resume of a paused session -, logged with its reason; `/status` says the same."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="registered", state=state)
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [UNCLAIMED] * 3
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state="open")
        rig.bot.updates = [message(1, "are you there?"), message(2, "/status")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_APPROVED))] * 2
        assert delivery.env.handed == []
        assert delivery.resumed == []
        assert await held(rig) == store.HELD
        assert parked(inbound.OPEN) in rig.env.log()

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("state", ["idle", "working", "suspended"])
def test_a_pairing_that_expired_answers_at_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """The keys are registered here, but the hub names no live pairing and no request any more (the pairing expired
    unapproved after ten minutes): only the page "Orchestrator" asks for new keys, so the text gets "not connected" at
    once, without a hand-over or a resume, logged with the reason `pairing_expired`."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="registered", state=state)
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [UNCLAIMED] * 3
        rig.hub.orchestrator_views[MAIN] = connection()
        rig.bot.updates = [message(1, "are you there?"), message(2, "/status")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))] * 2
        assert delivery.env.handed == []
        assert delivery.resumed == []
        assert parked(inbound.EXPIRED) in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_confirmed_pairing_keeps_the_text_until_it_is_claimed(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner approved the pairing (`confirmed`) and its handover is on its way (claimed within the hub's
    `ORCHESTRATOR_CLAIM_SECONDS`): a real short transition, so the text is kept with the reason `pairing_confirmed` in
    the log - nothing answered - and handed over once the hub names the pairing `active`."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="registered")
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state="confirmed")
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.sent == []
        assert delivery.env.handed == []
        assert kept(inbound.CONFIRMED) in rig.env.log()
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state="active")
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "are you there?")]
        assert await held(rig) == store.ACCEPTED
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("view", "answer", "reason"),
    [
        (connection(), texts.NOT_CONNECTED, "pairing_expired"),
        (connection(pairing=OTHER_PAIRING, state="confirmed"), texts.NOT_CONNECTED, "pairing_mismatch"),
        (connection(pairing=pairing_of(MAIN), state="confirmed"), None, "pairing_confirmed"),
        (connection(requested=True), None, "orchestrator_connecting"),
    ],
)
def test_a_handed_over_orchestrator_that_is_not_claimed_asks_the_hub(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, view: dict[str, Any], answer: str | None, reason: str
) -> None:
    """The handover went into the VM (`handed_over`), but the guest refuses the text `state_conflict` without a cause:
    its orchestrator is not claimed. Once the hub names no live pairing (the claim failed and the pairing expired
    unclaimed) or another one, waiting cannot claim it: "not connected" at once after that one hand-over. While the
    claim may still come (the pairing `confirmed`, or new keys requested) the text is kept as before."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over")
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [UNCLAIMED]
        rig.hub.orchestrator_views[MAIN] = view
        rig.bot.updates = [message(1, "are you there?")]
        if answer is None:
            assert await poll(rig) == bridge.HOLD_S
            assert rig.bot.sent == []
            assert await held(rig) == store.HELD
            return
        assert await poll(rig) == bridge.IDLE_S
        assert delivery.env.handed == [(MAIN, "are you there?")]
        assert rig.bot.sent == [(CHAT, page(answer))]
        assert parked(reason) in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_voice_message_whose_orchestrator_is_not_claimed_any_more_gets_its_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same for a voice message after its download and hand-over: kept, neither downloaded nor handed over again
    before `VOICE_HOLD_S`; a text Telegram refuses for the bot's pause (`429`) goes at a later pass, once, and the
    message is handed over once the orchestrator is claimed."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over")
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [UNCLAIMED, UNCLAIMED]
        rig.hub.orchestrator_views[MAIN] = connection()
        rig.bot.files["voice-file"] = b"OggS audio"
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        voice = {"file_id": "voice-file", "file_unique_id": "v", "duration": 3, "file_size": 10}
        rig.bot.updates = [message(1, None, extra={"voice": voice})]
        assert await poll(rig) == bridge.IDLE_S
        assert await held(rig) == store.HELD
        assert rig.bot.sent == []
        rig.env.clock.now += inbound.VOICE_HOLD_S - 1
        assert await poll(rig) == bridge.IDLE_S
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == (1, 1)
        rig.env.clock.now += 1
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == 0.0
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == (3, 3)
        assert len(set(delivery.env.prompt_ids)) == 1
        assert await held(rig) == store.ACCEPTED
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]

    run(store_dsn, monkeypatch, body)


def test_a_refusal_with_a_cause_does_not_ask_the_hub(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A `state_conflict` with a cause (`orchestrator_starting`: the hub's phase is still starting) is the tool's own
    word, not an unclaimed orchestrator: the text is kept as before, even while the hub's device view names nothing."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over")
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [GuestRefused("orchestrator", 409, "state_conflict", cause="orchestrator_starting")]
        rig.hub.orchestrator_views[MAIN] = connection()
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.sent == []
        assert await held(rig) == store.HELD
        assert ("GET", f"/v1/device/sessions/{MAIN}/orchestrator") not in rig.hub.routed

    run(store_dsn, monkeypatch, body)


def test_a_not_claimed_text_after_an_unknown_hand_over_is_kept_with_its_event_id(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An update whose earlier hand-over had an unknown outcome is kept as well: its repeat carries the same event ID,
    so when the first one did arrive the hub refuses the second (`prompt_taken`) and nothing arrives twice."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over")
        delivery = guest(rig, monkeypatch)
        taken = GuestRefused("orchestrator", 409, "id_conflict", cause="prompt_taken")
        delivery.env.failures = [UNCLAIMED, taken]
        rig.hub.orchestrator_views[MAIN] = connection()
        async with rig.env.pool.connection() as conn:
            await store.mark(conn, ALICE, 1, store.DELIVERING, event_id=EVENT)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.IDLE_S
        assert await rig.rows("SELECT state, unknown FROM runner.telegram_update") == [(store.HELD, True)]
        assert await poll(rig) == 0.0
        assert delivery.env.prompt_ids == [EVENT, EVENT]
        assert await held(rig) == store.ACCEPTED
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]

    run(store_dsn, monkeypatch, body)


# -- 2. a live pairing without the matching row here ----------------------------------------------------------------


@pytest.mark.parametrize("live", ["open", "confirmed", "active"])
@pytest.mark.parametrize("state", ["idle", "suspended"])
def test_a_live_pairing_without_a_row_here_answers_at_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, live: str, state: str
) -> None:
    """The hub names a live pairing of the session, but this device has no `runner.orchestrator` row of it: it never
    hands that pairing over (`orchestrator.work.handover` refuses it `not_ours`) and relays nothing for it, so waiting
    cannot connect it. The text gets "not connected" at once - no hold, no resume -, logged `pairing_without_row`; the
    row is not restored from the hub's word."""

    async def body(rig: Rig) -> None:
        await ready(rig, state=state)
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state=live)
        rig.bot.updates = [message(1, "are you there?"), message(2, "/status")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))] * 2
        assert delivery.env.handed == []
        assert delivery.resumed == []
        assert parked(inbound.NO_ROW) in rig.env.log()
        assert await rig.rows("SELECT 1 FROM runner.orchestrator") == []

    run(store_dsn, monkeypatch, body)


def test_a_live_pairing_that_is_not_the_rows_answers_at_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The row names the keys this device registered last, the hub another live pairing of the session: that one is
    never handed over here, so "not connected" at once, logged `pairing_mismatch`; the row stays as it is."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="registered")
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection(pairing=OTHER_PAIRING, state="open")
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]
        assert delivery.env.handed == []
        assert parked(inbound.OTHER_PAIRING) in rig.env.log()
        assert await rig.rows("SELECT pairing_id::text, state FROM runner.orchestrator") == [
            (pairing_of(MAIN), "registered")
        ]

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(("live", "answer"), [("open", texts.NOT_APPROVED), ("active", None)])
def test_a_row_written_while_the_hub_was_asked_is_read_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, live: str, answer: str | None
) -> None:
    """A registration whose answer comes while the hub is asked writes the row only then: the row is read again once
    the hub names a pairing that is not the one read before, so the text is judged with it - "waits for approval" for
    its `open` pairing, the hand-over for its `active` one - never "not connected" for a pairing without a row."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state=live)
        original = inbound._connection

        async def registering(context: Any, session_id: str) -> tuple[str, str | None]:
            answer = await original(context, session_id)
            async with rig.env.pool.connection() as conn:
                await orchestrator_store.register(conn, MAIN, pairing_of(MAIN), WHEN)
            return answer

        monkeypatch.setattr(inbound, "_connection", registering)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == (0.0 if answer is None else bridge.IDLE_S)
        if answer is None:
            assert delivery.env.handed == [(MAIN, "are you there?")]
            assert rig.bot.sent == []
        else:
            assert rig.bot.sent == [(CHAT, page(answer))]
            assert delivery.env.handed == []
        assert "pairing_without_row" not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_newer_registration_written_while_the_hub_was_asked_is_read_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row names an older registration and the hub the newer one that was written while it was asked: the row is
    read again, so the newer pairing `open` is "waits for approval", never "another pairing than the row's"."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="registered")
        guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection(pairing=OTHER_PAIRING, state="open")
        original = inbound._connection

        async def registering(context: Any, session_id: str) -> tuple[str, str | None]:
            answer = await original(context, session_id)
            async with rig.env.pool.connection() as conn:
                await orchestrator_store.register(conn, MAIN, OTHER_PAIRING, WHEN)
            return answer

        monkeypatch.setattr(inbound, "_connection", registering)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_APPROVED))]
        assert "pairing_mismatch" not in rig.env.log()

    run(store_dsn, monkeypatch, body)


NOT_FOUND = GuestRefused("orchestrator", 404, "not_found")
"""The guest's answer to a text for a session that is not its claimed orchestrator: after a VM switch the new VM has
claimed none yet."""


@pytest.mark.parametrize("refused", [UNCLAIMED, NOT_FOUND], ids=["state_conflict", "not_found"])
def test_a_guest_that_does_not_know_the_session_asks_the_hub(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, refused: GuestRefused
) -> None:
    """`not_found` (the session is not, or not yet, this VM's orchestrator) asks the hub like a `state_conflict`
    without a cause: once the hub names no live pairing, "not connected" at once after that one hand-over."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over")
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [refused]
        rig.hub.orchestrator_views[MAIN] = connection()
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.IDLE_S
        assert delivery.env.handed == [(MAIN, "are you there?")]
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]
        assert ("GET", f"/v1/device/sessions/{MAIN}/orchestrator") in rig.hub.routed
        assert parked(inbound.EXPIRED) in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_not_found_the_hub_cannot_judge_keeps_the_text(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`not_found` while the hub gives no word on the connection (here its own `404`): kept as before, nothing
    answered - only the hub's word settles a text (ADR-820)."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over")
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [NOT_FOUND]
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.env.handed == [(MAIN, "are you there?")]
        assert rig.bot.sent == []
        assert await held(rig) == store.HELD

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("refused", [UNCLAIMED, NOT_FOUND], ids=["state_conflict", "not_found"])
def test_an_active_pairing_whose_claim_the_hub_measured_missing_answers_at_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, refused: GuestRefused
) -> None:
    """After a VM switch the hub names the row's pairing `active` and stores its claim in the session's VM as `missing`
    (the device's measurement it restores, `pairing.claim`), and the guest of the new VM has no claimed orchestrator
    (`state_conflict` without a cause, or `not_found`): the text gets `texts.RECONNECTING` at once after that one
    hand-over, once, and is kept with the reason `pairing_claim_missing`: handed over again by itself, and taken once
    the claim is restored."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over")
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [refused, refused]
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state="active", claim="missing")
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.IDLE_S
        assert delivery.env.handed == [(MAIN, "are you there?")]
        assert rig.bot.sent == [(CHAT, texts.RECONNECTING)]
        assert await held(rig) == store.HELD
        assert parked(inbound.CLAIM_MISSING) in rig.env.log()
        assert await poll(rig) == bridge.IDLE_S
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "are you there?")] * 3
        assert len(set(delivery.env.prompt_ids)) == 1
        assert await held(rig) == store.ACCEPTED
        assert rig.bot.sent == [(CHAT, texts.RECONNECTING)]

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("refused", [UNCLAIMED, NOT_FOUND], ids=["state_conflict", "not_found"])
@pytest.mark.parametrize(
    "view",
    [
        connection(pairing=pairing_of(MAIN), state="active"),
        connection(pairing=pairing_of(MAIN), state="active", claim="claimed"),
        connection(pairing=pairing_of(MAIN), state="active", legacy=True),
    ],
    ids=["not_reported", "claimed", "hub_without_claim"],
)
def test_an_active_pairing_without_a_missing_claim_keeps_the_text_and_delivers_it_later(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, refused: GuestRefused, view: dict[str, Any]
) -> None:
    """The hub names the row's pairing `active` but does not store its claim as missing in the VM - nothing reported yet
    (the first connection: the guest saves its claim only after `pair --session --handover`), `claimed` (a claim that
    is still on its way or failed in the guest), or a hub before the field: the device does not decide that the VM was
    switched (ADR-820). The text is kept as before, nothing answered, and handed over again once the guest has
    claimed the orchestrator."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over")
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [refused]
        rig.hub.orchestrator_views[MAIN] = view
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.sent == []
        assert await held(rig) == store.HELD
        assert parked(inbound.CLAIM_MISSING) not in rig.env.log()
        assert ("GET", f"/v1/device/sessions/{MAIN}/orchestrator") in rig.hub.routed
        await poll(rig)
        assert delivery.env.handed == [(MAIN, "are you there?"), (MAIN, "are you there?")]
        assert await held(rig) == store.ACCEPTED
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_a_registered_row_whose_pairing_is_active_with_a_missing_claim_goes_on_to_the_hand_over(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row whose keys are only `registered` while the hub names its pairing `active` with the claim `missing`: the
    hand-over goes on as for any `active` pairing (the guest is the judge), the text is not kept for it."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="registered")
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state="active", claim="missing")
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "are you there?")]
        assert await held(rig) == store.ACCEPTED
        assert kept(inbound.CLAIM_MISSING) not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_an_active_pairing_with_a_claimed_guest_delivers_the_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same `active` pairing with the guest's orchestrator claimed: the text is handed over and accepted as before,
    nothing answered and the hub not asked about the claim."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over")
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state="active")
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "are you there?")]
        assert await held(rig) == store.ACCEPTED
        assert rig.bot.sent == []
        assert parked(inbound.CLAIM_MISSING) not in rig.env.log()

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    "pairing",
    [
        {"state": "open"},
        {"pairing_id": 7, "state": "open"},
        {"state": ["open"]},
        {"state": "closed"},
        {"pairing_id": OTHER_PAIRING, "state": "closed"},
        "open",
    ],
)
def test_a_live_pairing_the_runner_cannot_read_keeps_the_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, pairing: Any
) -> None:
    """A pairing in the hub's view without its ID, with another state or of another form is no word on this session's
    connection (ADR-820: no default of the device where the hub's value is missing): kept with `hub_response_invalid`,
    never answered."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        view = {**connection(), "pairing": pairing}
        rig.hub.view_refusals = [(200, view)]
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.sent == []
        assert kept("hub_response_invalid") in rig.env.log()

    run(store_dsn, monkeypatch, body)


# -- 3. a main session waiting in its terminal ------------------------------------------------------------------------


def test_a_session_waiting_in_its_terminal_answers_at_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The orchestrator's main session started without a prompt and waits in its terminal (`prompt_delivering` without
    an open prompt): its orchestrator cannot be connected before it runs, and only a prompt of the web client makes it
    run. The text gets at once the text that it waits for its first message in the web client and what to do - no hold
    of `MAX_HOLDS` silent passes -, logged `waiting_in_terminal`; `/status` says the same. The hub is not asked."""

    async def body(rig: Rig) -> None:
        await ready(rig, state=inbound.TERMINAL)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "are you there?"), message(2, "/status")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.FIRST_MESSAGE))] * 2
        assert delivery.env.handed == []
        assert delivery.resumed == []
        assert parked(inbound.NO_PROMPT) in rig.env.log()
        assert ("GET", f"/v1/device/sessions/{MAIN}/orchestrator") not in rig.hub.routed

    run(store_dsn, monkeypatch, body)


async def stored_prompt(rig: Rig, *, seconds_ago: int) -> None:
    """A prompt of the orchestrator's task stored `seconds_ago` without a delivery row (its routing on its way)."""
    await rig.rows(
        "INSERT INTO runner.prompt_event (event_id, org_id, wg_id, task_id, scope_seq, author_sig, sealed, received_at)"
        " VALUES (%s, %s, %s, %s, 1, 'sig', '{}'::jsonb, now() - make_interval(secs => %s)) RETURNING 1",
        EVENT,
        ORG,
        WG,
        TASK,
        seconds_ago,
    )


def test_a_first_prompt_stored_long_ago_and_never_routed_is_no_prompt_on_its_way(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prompt of the task stored longer than `deliver.HOLD_S` ago without a routing is no prompt on its way (the
    platform's notices and a wake stop giving way to it after that time as well): the text gets the first-message
    text at once."""

    async def body(rig: Rig) -> None:
        await ready(rig, state=inbound.TERMINAL)
        await stored_prompt(rig, seconds_ago=int(PROMPT_HOLD_S) + 60)
        guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.FIRST_MESSAGE))]

    run(store_dsn, monkeypatch, body)


def test_a_waiting_session_with_an_orchestrator_row_is_not_told_to_write_first(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session in `prompt_delivering` that has a `runner.orchestrator` row is not one waiting in its terminal for its
    first message (an orchestrator is only ever connected to a running session): it is kept as a start, never answered
    with the first-message text."""

    async def body(rig: Rig) -> None:
        await ready(rig, row="handed_over", state=inbound.TERMINAL)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.sent == []
        assert delivery.env.handed == []

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("way", ["open", "unrouted"])
def test_a_session_whose_first_prompt_is_on_its_way_keeps_the_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """A session in `prompt_delivering` whose first prompt is on its way - open in the runner's queue (being
    delivered), or stored for its task within `deliver.HOLD_S` and not routed yet (its hint or the next reconcile
    routes it): a short step of its start, so the text is kept with the reason `first_prompt_delivering` in the log,
    and `/status` says it is starting."""

    async def body(rig: Rig) -> None:
        await ready(rig, state=inbound.TERMINAL)
        if way == "open":
            await rig.rows(
                "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, 'registered')"
                " RETURNING 1",
                EVENT,
                MAIN,
            )
        else:
            await stored_prompt(rig, seconds_ago=1)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "/status")]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.STATUS_STARTING)]
        rig.bot.updates = [message(2, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.env.handed == []
        assert rig.bot.sent == [(CHAT, texts.STATUS_STARTING)]
        line = f"held owner={ALICE} update_id=2 session_id={MAIN} attempt=1 reason={inbound.FIRST_PROMPT}"
        assert line in rig.env.log()

    run(store_dsn, monkeypatch, body)
