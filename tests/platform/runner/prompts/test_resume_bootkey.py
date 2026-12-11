"""U-RUN-prompts: the boot key of a resumed session (ADR-538 sections 3 and 4, step P3;
`agent_runner.sessions.bootkey`).

A resume is a new start of the session in its guest, whose control process may have started again meanwhile: the key
the former start reported is dropped before the request goes out, and `runner.session.boot_key` holds what this
resume's answer names - nothing for a guest without a boot key, and nothing when the answer was lost.
"""

from __future__ import annotations

import base64
from typing import Any

from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.prompts.resume import RESUMED, Resumer
from agent_runner.sessions import bootkey

from ..reconcile.rig import Rig
from .kit import PKit, run, setup

KEY = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode("ascii")
OTHER = base64.urlsafe_b64encode(bytes(range(32, 64))).rstrip(b"=").decode("ascii")


async def suspended(env: Any, key: str | None) -> tuple[PKit, str]:
    """A suspended session whose former start reported `key`."""
    pk = await setup(env)
    sid = await pk.add_session(state="suspended")
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET boot_key = %s WHERE id = %s", (key, sid))
    assert (await pk.session(sid)).boot_key == key
    return pk, sid


def test_a_resume_keeps_the_key_its_answer_names(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk, sid = await suspended(env, KEY)
        pk.guest.create_answer = {"state": "sandbox_ready", "boot_key": OTHER}
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == RESUMED
        assert (await pk.session(sid)).boot_key == OTHER

    run(rig, body)


def test_a_resume_on_a_guest_without_a_key_drops_the_former_one(rig: Rig) -> None:
    """ADR-538 section 4: the guest reports no boot key, so the session keeps the former path - also when an earlier
    start of it ran on a guest that had one."""

    async def body(env: Any) -> None:
        pk, sid = await suspended(env, KEY)
        assert pk.guest.create_answer == {"state": "sandbox_ready"}
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == RESUMED
        assert (await pk.session(sid)).boot_key is None
        assert "put_credential" in pk.guest.names()

    run(rig, body)


def test_a_resume_whose_request_never_reached_the_guest_knows_no_key(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk, sid = await suspended(env, KEY)
        pk.guest.fail["create_session"] = GuestUnreachable("sessions")
        await Resumer(pk.kit.session_env).resume(await pk.session(sid))
        session = await pk.session(sid)
        assert (session.state, session.boot_key) == ("resuming", None)

    run(rig, body)


def test_a_resume_whose_first_answer_was_lost_knows_no_key(rig: Rig) -> None:
    """The guest took the request of an earlier attempt and answers `id_conflict` now: the session resumes, and
    since nothing names its guest's key, it is treated as a guest without one."""

    async def body(env: Any) -> None:
        pk, sid = await suspended(env, KEY)
        resumer = Resumer(pk.kit.session_env)
        pk.guest.fail["create_session"] = GuestUnreachable("sessions")
        await resumer.resume(await pk.session(sid))
        pk.guest.fail["create_session"] = GuestRefused("sessions", 409, "id_conflict")
        pk.guest.create_answer = {"state": "sandbox_ready", "boot_key": OTHER}
        env.clock.now += 60
        assert await resumer.resume(await pk.session(sid)) == RESUMED
        assert (await pk.session(sid)).boot_key is None

    run(rig, body)


def test_a_resume_whose_answer_names_an_unreadable_key_fails(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk, sid = await suspended(env, KEY)
        pk.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY + "="}
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == "sandbox_failed"
        session = await pk.session(sid)
        assert (session.state, session.boot_key) == ("failed", None)
        details = bootkey.DETAILS
        line = f"resume_failed session_id={sid} reason=sandbox_failed step={details['step']}"
        assert any(line in text and "guest_error=boot_key_invalid" in text for text in pk.kit.lines), pk.kit.lines
        assert "put_credential" not in pk.guest.names()
        assert ("control", (sid, "stop")) in pk.guest.calls

    run(rig, body)
