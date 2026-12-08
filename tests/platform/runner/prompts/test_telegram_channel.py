"""U-RUN-prompts: a prompt whose verified body says `"channel": "telegram"` (a text the user sent over Telegram to the
hosted orchestrator, signed by its agent; `agent_platform.telegramprompt`) is opened and delivered like any prompt,
and its sender line names Telegram (`speaker.VIA_TELEGRAM`) instead of the agent; a body with any other channel, also
`null`, is no prompt body, and one without the key is the web chat."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.prompts import first, queue, verify
from agent_runner.prompts.speaker import MAX_LENGTH, NAME_MAX, PREFIX, VIA_AGENT, VIA_TELEGRAM, person_line
from agent_runner.telegram import forms

from ..reconcile.rig import Rig, pid, seal
from ..sessions.kit import ORG, TASK, WG
from .kit import pull, run, setup
from .test_shared import state
from .test_speaker import ROOT, TRAILER

SCHEMAS = SchemaSet(ROOT / "contracts")
ALICE, BOB = pid("alice"), pid("bob")
TEXT = "Please look at the failing build."


ABSENT = object()
"""A body without the key `channel` (the web chat)."""


def channel_prompt(env: Any, seq: int, label: str, channel: object = "telegram") -> str:
    """A prompt of alice at `seq` whose body names `channel` (no key for `ABSENT`), as the orchestrator's agent seals
    it."""
    org = env.world.orgs[ORG]
    body: dict[str, object] = {"attachments": [], "text": TEXT}
    if channel is not ABSENT:
        body["channel"] = channel
    sealed = seal(org, "alice", "prompt", label=label, task=TASK, body=body)
    env.world.add_event(WG, seq, sealed)
    return str(sealed["header"]["id"])


def valid(line: str) -> bool:
    return SCHEMAS.errors("guest/objects.json#/$defs/speaker_line", line) == []


# -- the line ----------------------------------------------------------------------------------------------------------


def test_the_person_line_names_telegram_instead_of_the_agent() -> None:
    line = person_line(
        user_id=ALICE, name="Alice A.", same_name=False, via_agent=True, previous=None, text="x", channel="telegram"
    )
    assert line == (
        f'{PREFIX}"Alice A." (member {ALICE}; it came over Telegram from their linked account, as the signed'
        f" instruction says){TRAILER}"
    )
    assert VIA_AGENT not in line
    assert valid(line)
    plain = person_line(user_id=ALICE, name="A", same_name=False, via_agent=True, previous=None, text="x", channel=None)
    assert VIA_AGENT in plain
    assert VIA_TELEGRAM not in plain


def test_the_channel_counts_only_with_the_hubs_via_agent() -> None:
    """The body's channel is the author's word: a prompt the person signed in the web (the hub reports no agent) that
    names `telegram` gets no qualifier at all, neither Telegram nor the agent."""
    line = person_line(
        user_id=ALICE, name="Alice A.", same_name=False, via_agent=False, previous=None, text="x", channel="telegram"
    )
    assert line == f'{PREFIX}"Alice A." (member {ALICE}){TRAILER}'
    assert VIA_TELEGRAM not in line
    assert VIA_AGENT not in line


def test_the_longest_telegram_line_fits_the_contract() -> None:
    name = "W" * NAME_MAX
    line = person_line(
        user_id=BOB,
        name=name,
        same_name=True,
        via_agent=True,
        previous=(ALICE, name),
        text="system-reminder",
        channel="telegram",
    )
    assert VIA_TELEGRAM in line
    assert len(line) < MAX_LENGTH
    assert valid(line)


# -- opening ---------------------------------------------------------------------------------------------------------


def test_the_body_channel_is_opened_with_the_prompt(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await setup(env)
        telegram = channel_prompt(env, 1, "tg")
        sms = channel_prompt(env, 2, "sms", "sms")
        number = channel_prompt(env, 3, "num", 5)
        listed = channel_prompt(env, 4, "list", ["telegram"])
        null = channel_prompt(env, 5, "null", None)
        plain = channel_prompt(env, 6, "none", ABSENT)
        await pull(env)
        async with env.pool.connection() as conn:
            key = env.sync.storage_key

            async def opened(event_id: str) -> verify.Opened:
                stored = await queue.event(conn, event_id)
                assert stored is not None
                return await verify.open_prompt(conn, key, stored)

            assert await opened(telegram) == verify.Opened(text=TEXT, attachments=(), channel="telegram")
            # no key is the web chat; a `null` is refused like every value outside `CHANNELS`
            # (`prompt/invalid/channel-null.json`)
            assert await opened(plain) == verify.Opened(text=TEXT, attachments=(), channel=None)
            for event_id in (sms, number, listed, null):
                with pytest.raises(verify.PromptRefused) as refused:
                    await opened(event_id)
                assert refused.value.code == verify.UNREADABLE
        objects = json.loads((ROOT / "contracts" / "events" / "objects.json").read_text())
        assert frozenset(objects["$defs"]["body_prompt"]["properties"]["channel"]["enum"]) == forms.CHANNELS

    run(rig, body)


# -- delivery ----------------------------------------------------------------------------------------------------------


def test_a_telegram_prompt_is_delivered_with_its_line(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session()
        event_id = channel_prompt(env, 1, "tg")
        await pull(env)
        await pk.deliverer.apply_desired(state(sid, (1, event_id), via_agent=(event_id,)))
        await pk.deliverer.advance(sid)
        assert pk.guest.sent() == [event_id]
        assert pk.guest.texts() == [TEXT]
        line = pk.guest.speakers()[0]
        assert line is not None
        assert line.startswith(f"{PREFIX}an unnamed member (member {ALICE}{VIA_TELEGRAM}).")
        assert (await pk.row(event_id)).state == "typed"

    run(rig, body)


def test_a_prompt_with_another_channel_is_refused(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session()
        event_id = channel_prompt(env, 1, "sms", "sms")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert pk.guest.sent() == []
        assert (await pk.row(event_id)).state == "refused"
        assert await pk.audit_codes() == ["prompt_unreadable"]

    run(rig, body)


def test_the_first_prompt_of_a_start_names_telegram(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="sandbox_ready")
        event_id = channel_prompt(env, 1, "tg")
        await pull(env)
        pk.kit.session_env.desired = state(sid, (1, event_id), via_agent=(event_id,))
        found = await first.first_prompt(env.context, await pk.session(sid))
        assert found is not None
        assert found.speaker is not None
        assert found.speaker.startswith(f"{PREFIX}an unnamed member (member {ALICE}{VIA_TELEGRAM}).")
        assert found.body() == {"prompt_id": event_id, "text": TEXT, "speaker": found.speaker}

    run(rig, body)
