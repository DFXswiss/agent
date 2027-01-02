"""U-RUN-github ADR-608: the edges of the central conflict watch (`agent_runner.github.watch`) - what a round leaves
alone, what it reports when it cannot read, and the refusals of the notice's crypto (`agent_runner.crypto.prnotice`);
against the GitHub double, the real guest file code and a hub that records what it is told. A conflict GitHub reports
is taken at once here (`watch._confirmed` answers yes): its confirmation by a second report is `test_watch.py`'s."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.billing import pause
from agent_runner.credentials import acting
from agent_runner.crypto import aead, prnotice
from agent_runner.crypto.encoding import b64u_encode, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.github import ops, pulls, stand_in, watch
from agent_runner.github.client import GitHubError
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.operations.extensions import CheckFailed
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.resume import RESUMED
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, run10
from .test_merge_base import APP, advance, world
from .test_watch import NOTICE, Hub, assign, checked_out, rows, taken, wg_key, with_hub
from .watch_kit import SIGNED, guest, state

KEY = "B" * 42 + "Q"
TAG = "T" * 42 + "E"


@pytest.fixture(autouse=True)
def _at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new conflict GitHub reports counts at once (module docstring)."""
    monkeypatch.setattr(watch, "_confirmed", lambda *_args: True)


async def conflict_row(r: R10, sid: str, base_sha: str) -> None:
    """The row of a conflict of pull request #1 on `base_sha` (what the round writes before a relayed notice)."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, conflicts)"
            " VALUES (%s, %s, 1, %s, %s, 'conflict', '[]')",
            (sid, REPO.lower(), base_sha, "d" * 40),
        )


def sealed_notice(link: watch.Link, *, conflict: str = KEY, text: str = "Fix it.", **changes: Any) -> dict[str, Any]:
    sealed = prnotice.seal_notice(
        link.key,
        wg_id=link.wg_id,
        epoch=link.epoch,
        tag=link.tag,
        task_id=link.task_id,
        actor=None,
        conflict=conflict,
        text=text,
    )
    return {
        "wg_id": link.wg_id,
        "epoch": link.epoch,
        "tag": link.tag,
        "task_id": link.task_id,
        "conflict_key": conflict,
        "sealed": sealed,
        "session_id": link.session_id,
        **changes,
    }


def test_a_notice_waits_while_the_session_cannot_take_it(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session that is starting, whose refused turn the platform still continues, whose deliverer lock is taken,
    whose guest refuses or without a running VM: a notice waits for a later round; a relayed notice for another
    session, task, state or conflict is never handed over, nor one that does not open or names another conflict
    inside."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def refused(*_args: Any, **_kwargs: Any) -> None:
        raise GuestUnreachable("down")

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        prompt = uuid7()
        await state(r, sid, "requested")
        assert await watch._hand(deliverer, sid, prompt, "Fix it.", None) is False  # not up yet
        await state(r, sid, "idle")
        async with r.ok.env.pool.connection() as conn:  # the platform still continues its refused turn (`model.retry`)
            await conn.execute(
                "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at)"
                " VALUES (%s, 'rate_limit', now(), now())",
                (sid,),
            )
        assert await watch._hand(deliverer, sid, prompt, "Fix it.", None) is False
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.turn_retry")
        lock = deliverer.lock(sid)
        await lock.acquire()
        assert await watch._hand(deliverer, sid, prompt, "Fix it.", None) is False  # the deliverer hands over now
        lock.release()
        register = speaker.register
        monkeypatch.setattr(speaker, "register", refused)
        assert await watch._hand(deliverer, sid, prompt, "Fix it.", None) is False
        assert any("watch notice_failed" in line for line in r.ok.lines)
        monkeypatch.setattr(speaker, "register", register)
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute("SELECT vm_id FROM runner.session WHERE id = %s", (sid,))
            vm = (await cur.fetchone() or (None,))[0]
            await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (sid,))
        assert await watch._hand(deliverer, sid, prompt, "Fix it.", None) is False  # no running VM: it waits
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET vm_id = %s WHERE id = %s", (vm, sid))
        assert files.prompts == []
        # relayed notices: only for the link's session and task, the round's current conflict, readable and its own key
        await assign(r, hub, sid)
        [link] = (await watch.assignment(deliverer) or ([], []))[0]
        current = watch.Found(watch.CONFLICT, conflict_key=KEY, base_sha="c" * 40)
        # the notice carries the prompt ID of the conflict's row: none without that row
        assert await watch.relayed(deliverer, link, sealed_notice(link), current) is False
        await conflict_row(r, sid, current.base_sha)
        for notice, found in (
            (sealed_notice(link), watch.Found(watch.CLEAN)),
            (sealed_notice(link), watch.Found(watch.CONFLICT, conflict_key=KEY, told=True)),
            (sealed_notice(link, conflict="C" * 42 + "g"), current),
            (sealed_notice(link, session_id="01930005-0000-7000-8000-0000000000cc"), current),
            (sealed_notice(link, task_id=WG), current),
            ({**sealed_notice(link), "sealed": "A" * 40}, current),
            ({**sealed_notice(link, conflict="C" * 42 + "g"), "conflict_key": KEY}, current),
        ):
            assert await watch.relayed(deliverer, link, notice, found) is False
        assert sum("relayed_unreadable" in line for line in r.ok.lines) == 2
        assert files.prompts == []
        # the person of a relayed notice counts only for the link's session and task and from a notice that opens
        for notice in (
            sealed_notice(link, session_id="01930005-0000-7000-8000-0000000000cc"),
            sealed_notice(link, task_id=WG),
            {**sealed_notice(link), "sealed": "A" * 40},
        ):
            assert watch._sealed_actor(link, notice) is None
        assert await watch.relayed(deliverer, link, sealed_notice(link), current) is True
        assert (current.handed, current.told, [p[2] for p in files.prompts]) == (True, False, ["Fix it."])
        assert await watch.relayed(deliverer, link, sealed_notice(link), current) is False  # handed: never again

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_notices_of_one_moment_all_reach_the_guest_marked_to_share_a_turn(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-5761: the watch reads its links side by side, so several have a notice for one session at once. Red before:
    the first took the session's lock, and each of the others was left to a later round and a turn of its own. A guest
    that does not know the mark gets none; one that does not answer is asked once, not once per notice."""
    files = guest(tmp_path)

    async def golden(r: R10, *changes: str) -> None:
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_changes = %s", (list(changes),))

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)

        async def at_once() -> tuple[list[str], list[bool]]:
            ids = [uuid7() for _ in range(3)]
            told = await asyncio.gather(*(watch._hand(deliverer, sid, one, f"Notice {one}.", None) for one in ids))
            return ids, list(told)

        await golden(r, guest_features.SHARED_TURN.name)
        ids, told = await at_once()
        assert told == [True] * 3
        assert sorted(prompt[1] for prompt in files.prompts) == sorted(ids)
        assert sorted(files.shared) == sorted(ids)
        await golden(r)
        older, told = await at_once()
        assert told == [True] * 3
        assert sorted(prompt[1] for prompt in files.prompts) == sorted([*ids, *older])
        assert sorted(files.shared) == sorted(ids)
        asked: list[str] = []

        async def down(*_args: Any, **kwargs: Any) -> None:
            asked.append(kwargs["prompt_id"])
            await asyncio.sleep(0.2)  # the others queue behind it meanwhile
            raise GuestUnreachable("down")

        monkeypatch.setattr(speaker, "register", down)
        _ids, told = await at_once()
        assert (told, len(asked)) == ([False] * 3, 1)

    run10(store_dsn, start_github(world=world()), tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize("begins", ["pause", "refused turn"])
def test_a_notice_behind_another_waits_for_a_pause_or_a_refused_turn_that_began_meanwhile(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, begins: str
) -> None:
    """Review 2 of #5761 at caa99f0d, finding 3: red before, a notice that waited behind another hand-over of its
    session was handed although a credit or model pause, or the continuation of a refused turn, had begun since."""
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        register = speaker.register

        async def then_it_begins(*args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(0.2)  # the other notice queues behind this one meanwhile
            if begins == "pause":
                monkeypatch.setattr(pause, "deferred", lambda *_args: True)
            else:
                async with r.ok.env.pool.connection() as conn:
                    await conn.execute(
                        "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at)"
                        " VALUES (%s, 'rate_limit', now(), now())",
                        (sid,),
                    )
            return await register(*args, **kwargs)

        monkeypatch.setattr(speaker, "register", then_it_begins)
        first, second = uuid7(), uuid7()
        told = await asyncio.gather(*(watch._hand(deliverer, sid, one, "Fix it.", None) for one in (first, second)))
        assert (told, [prompt[1] for prompt in files.prompts]) == ([True, False], [first])

    run10(store_dsn, start_github(world=world()), tmp_path, body, guest=files, extra=SIGNED)


def test_the_person_acted_for_is_checked_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 2 of review 1 (and conformity 3/5), as ADR-636 changed it: the read acts for the task owner while the
    owner writes in the workgroup, whoever started the last turn (KONZEPT E-72); a person who no longer writes there is
    named by nobody - the notice still arrives -; once the owner no longer writes (`owner_gone`) or is not known
    (`no_owner`), nothing is read."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    real = acting.still_acting

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        [link] = (await watch.assignment(deliverer) or ([], []))[0]
        acted: list[str | None] = []
        continuation = acting.continuation

        async def recorded(conn: Any, **kwargs: Any) -> None:
            acted.append(kwargs["actor_id"])
            await continuation(conn, **kwargs)

        monkeypatch.setattr(acting, "continuation", recorded)

        async def nobody(*_args: Any) -> None:
            return None

        # the person of the last turn no longer writes: the read still acts for the task owner
        monkeypatch.setattr(watch, "_actor", nobody)
        await watch._link_round(deliverer, link)
        monkeypatch.setattr(acting, "still_acting", nobody)
        assert await watch._hand(deliverer, sid, uuid7(), "x", "01930005-0000-7000-8000-00000000000a")
        assert acted[-1] is None  # the notice arrives, its audit names nobody
        monkeypatch.setattr(acting, "still_acting", real)

        # the task owner, whose identities the read uses (ADR-628), no longer writes in the workgroup: no read
        monkeypatch.setattr(acting, "writing_owner", nobody)
        with pytest.raises(stand_in.Skip, match="owner_gone"):
            await watch._link_round(deliverer, link)
        monkeypatch.setattr(acting, "task_owner", lambda _session: None)
        with pytest.raises(stand_in.Skip, match="no_owner"):
            await watch._link_round(deliverer, link)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_session_without_a_person_of_its_own_is_told_once(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defects 1 and 2 of review 1 round 3, as ADR-636 changed them: an idle session whose last turn has no person who
    still writes in the workgroup is told by the watch like any other (it acts for the task owner), once; when the hub
    relays a notice for the session (one it started) whose conflict changed since, the
    round's own notice is attributed to the person sealed into it, re-checked."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        env = r.ok.kit.session_env
        person = await watch._actor(env, sid)
        assert person is not None
        # a typed turn's person is the attached writer, a guess: no notice of the watch names it (ADR-636 point 5)
        async with env.transaction() as conn:
            await conn.execute("UPDATE runner.session SET turn_typed = true WHERE id = %s", (sid,))
        assert await watch._actor(env, sid) is None
        async with env.transaction() as conn:
            await conn.execute("UPDATE runner.session SET turn_typed = false WHERE id = %s", (sid,))
        tag = await assign(r, hub, sid, state_name="idle")
        acted: list[str | None] = []
        continuation = acting.continuation

        async def recorded(conn: Any, **kwargs: Any) -> None:
            acted.append(kwargs["actor_id"])
            await continuation(conn, **kwargs)

        async def nobody(*_args: Any) -> None:
            return None

        monkeypatch.setattr(acting, "continuation", recorded)
        monkeypatch.setattr(watch, "_actor", nobody)  # the person of the last turn no longer writes
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1  # an idle session is told, whoever started its last turn
        await taken(r)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1  # told once
        acted.clear()
        # a new conflict state (a new base tip); the hub relays a notice of the older state with the person sealed in
        advance(github, "main", {"docs/later.md": "later\n"})
        [link] = (await watch.assignment(deliverer) or ([], []))[0]
        hub.notices = [sealed_notice(link, conflict=KEY, text="Old.")]
        hub.notices[0]["sealed"] = prnotice.seal_notice(
            link.key, wg_id=WG, epoch=1, tag=tag, task_id=TASK, actor=person, conflict=KEY, text="Old."
        )
        await watch.run_once(deliverer)
        assert [prompt[2] for prompt in files.prompts if prompt[2] == "Old."] == []
        assert (len(files.prompts), acted) == (2, [person])

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_notice_its_agent_never_took_goes_to_the_hub_when_the_session_ends(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1 of review 1 round 5: a notice handed to a working session waits in the guest for the turn's end; it is
    not told before the agent took it, and when the session fails first (the hold goes with it) the conflict is untold
    again and goes sealed to the hub, which starts the next session for it."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        tag = await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        assert (hub.reports[-1]["told_session_id"], hub.reports[-1]["notice"]) == (None, None)
        await state(r, sid, "failed")  # before the turn ended: the agent never took the notice
        await watch.run_once(deliverer)
        report = hub.reports[-1]
        assert report["told_session_id"] is None
        _actor, conflict, text = prnotice.open_notice(
            prnotice.notice_key(await wg_key(r)), wg_id=WG, epoch=1, tag=tag, task_id=TASK, sealed=report["notice"]
        )
        assert (conflict, text) == (report["conflict_key"], files.prompts[0][2])
        assert [row[2] for row in await rows(r)] == [False]  # untold again
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_working_session_gets_no_second_notice_of_the_same_files_for_a_new_tip(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1 of review 1 round 7: each notice asks a working session to end its turn; a new base tip with the same
    conflicting files while it holds (or took) the notice of them hands no second one - it may be fixing them -, and
    the new tip's conflict is told once the session is idle."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        advance(github, "main", {"docs/later.md": "later\n"})  # a new tip, the same conflicting file
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        assert [row[2] for row in await rows(r)] == [True, False]  # the new tip's row is untold
        await state(r, sid, "idle")
        await watch.run_once(deliverer)  # idle: the new tip's conflict is told
        assert len(files.prompts) == 2
        # the notices it knows were of another head (it acted since - say it fixed them and they came back): a new tip
        # with the same files in a turn is told at once (defect 2 of review 1 round 8)
        await state(r, sid, "working")
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.branch_keeper SET head_sha = %s", ("f" * 40,))
        advance(github, "main", {"docs/latest.md": "latest\n"})
        await watch.run_once(deliverer)
        assert len(files.prompts) == 3
        # a row marked done without a notice (an older runner's keeper dropped an untold conflict of an older tip) is no
        # notice the session knows: the next tip with the same files in a turn is told (defect 3 of review 1 round 10)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.platform_prompt WHERE session_id = %s", (sid,))
        advance(github, "main", {"docs/newest.md": "newest\n"})
        await watch.run_once(deliverer)
        assert len(files.prompts) == 4

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_notice_the_guest_withdrew_is_handed_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 2 of review 1 round 6: a notice held for a working session that the guest withdrew (a pause suspended
    the session) is never taken; once the session is idle or suspended and the notice stayed untaken for `REHAND_S`,
    the conflict is untold again and handed once more, with the same text under the same prompt ID - before that it
    waits."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        await state(r, sid, "idle")  # the turn ended without the notice: the guest withdrew it
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1  # within `REHAND_S` it may still come
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.branch_keeper SET notified_at = now() - make_interval(secs => %s)",
                (watch.REHAND_S + 1,),
            )
        await watch.run_once(deliverer)  # untold again, and handed again to the idle session at once
        assert [row[2] for row in await rows(r)] == [True]
        assert [prompt[1:3] for prompt in files.prompts] == [files.prompts[0][1:3]] * 2

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_notice_taken_just_after_it_was_made_untold_is_told(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1 of review 1 round 13: a notice held through a turn longer than `REHAND_S` is made untold by the round
    that reads the session idle a moment before the guest types it; the agent then takes it - it is told (reported
    `told_session_id`, the row marked) and never handed again."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        await state(r, sid, "idle")  # the long turn ended; the guest is about to type the held notice
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.branch_keeper SET notified_at = now() - make_interval(secs => %s)",
                (watch.REHAND_S + 1,),
            )
        deliverer.wanted.add(sid)  # a person's prompt comes first: the round cannot hand it again now
        await watch.run_once(deliverer)
        deliverer.wanted.clear()
        assert [row[2] for row in await rows(r)] == [False]  # untold again: the round could not know
        await taken(r)  # the guest typed it a moment later: the agent took it
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        assert [row[2] for row in await rows(r)] == [True]
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1  # never handed again
        assert hub.reports[-1]["told_session_id"] == sid

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_an_idle_session_on_a_protected_head_branch_is_told_by_the_watch(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 2 of review 1 round 5: the branch keeper left a pull request whose head branch is protected in the
    workgroup alone; the watch tells the idle session itself, once."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await r.ok.settings([REPO], protected=["feature"])
        await assign(r, hub, sid, state_name="idle")
        await watch.run_once(deliverer)
        [(to, _id, text, _line)] = files.prompts
        assert to == sid
        assert text.startswith(NOTICE)
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_prompt_of_a_person_comes_first_also_when_it_arrives_during_the_resume(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 3 of review 1 round 4: a person who writes while the watch resumes a session for its notice, a prompt
    stored for the task and not routed yet, a prompt routed to the session, and one that reaches the session just
    before the lock is taken each come first - the notice waits for a later round."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        prompt = uuid7()
        await state(r, sid, "suspended")

        async def resume_while_a_person_writes(session: Any, *, reason: str) -> str:
            deliverer.resumed.append(session.id)
            deliverer.wanted.add(session.id)
            return RESUMED

        monkeypatch.setattr(deliverer, "wake", resume_while_a_person_writes)
        assert await watch._hand(deliverer, sid, prompt, "Fix it.", None) is False
        assert (deliverer.resumed, files.prompts) == ([sid], [])
        deliverer.wanted.clear()
        await state(r, sid, "idle")
        unrouted = queue.unrouted_recent

        async def stored_for_the_task(*_args: Any) -> bool:
            return True

        monkeypatch.setattr(queue, "unrouted_recent", stored_for_the_task)
        assert await watch._hand(deliverer, sid, prompt, "Fix it.", None) is False
        monkeypatch.setattr(queue, "unrouted_recent", unrouted)
        open_rows = queue.open_rows

        async def routed_to_the_session(*_args: Any) -> list[Any]:
            return [object()]

        monkeypatch.setattr(queue, "open_rows", routed_to_the_session)
        assert await watch._hand(deliverer, sid, prompt, "Fix it.", None) is False
        monkeypatch.setattr(queue, "open_rows", open_rows)
        waits = iter([False, False, True])  # `_ready`, before the lock, inside the lock

        async def arrives_at_the_lock(*_args: Any) -> bool:
            return next(waits)

        monkeypatch.setattr(watch, "_waits", arrives_at_the_lock)
        assert await watch._hand(deliverer, sid, prompt, "Fix it.", None) is False
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_relayed_notice_acts_for_the_person_of_the_sessions_last_turn(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1 of review 1 round 4: a person wrote in the task after the notice was sealed for another one; the
    relayed notice acts for the person of the session's last turn, who drives it now - the sealed person only for a
    session without one."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    other = "01930005-0000-7000-8000-0000000000aa"

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        person = await watch._actor(r.ok.kit.session_env, sid)
        assert person not in (None, other)
        await assign(r, hub, sid)
        [link] = (await watch.assignment(deliverer) or ([], []))[0]
        acted: list[str | None] = []
        continuation = acting.continuation

        async def recorded(conn: Any, **kwargs: Any) -> None:
            acted.append(kwargs["actor_id"])
            await continuation(conn, **kwargs)

        async def everybody_writes(_context: Any, _conn: Any, _sid: str, who: str | None) -> str | None:
            return who

        monkeypatch.setattr(acting, "continuation", recorded)
        monkeypatch.setattr(acting, "still_acting", everybody_writes)
        notice = sealed_notice(link)
        notice["sealed"] = prnotice.seal_notice(
            link.key, wg_id=WG, epoch=1, tag=link.tag, task_id=TASK, actor=other, conflict=KEY, text="Fix it."
        )
        found = watch.Found(watch.CONFLICT, conflict_key=KEY, base_sha="c" * 40)
        await conflict_row(r, sid, found.base_sha)
        assert await watch.relayed(deliverer, link, notice, found) is True
        assert acted == [person]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_watch_reads_with_a_token_for_the_repository_only(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1 of review 1: the client is opened for exactly the link's repository with `contents: read` and
    `pull_requests: read` (`ops.READ_CONTENTS`), so a company App identity gets a token that may read the pull request
    and its trees (ADR-681)."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    opened: list[Any] = []
    real = ops.identity_client

    def recording(context: Any, operation: Any, data: Any) -> Any:
        opened.append(operation)
        return real(context, operation, data)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        monkeypatch.setattr(ops, "identity_client", recording)
        await watch.run_once(deliverer)
        assert [(type(op).__name__, op.params, op.type) for op in opened] == [
            ("OnRepo", {"repo": REPO}, ops.READ_CONTENTS)
        ]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_row_an_older_runners_keeper_wrote_is_replaced_by_the_conflict(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows of `runner.branch_keeper` an older runner's keeper wrote on this tip - a merge note not handed yet, a
    `behind` told already, a merge in progress it left behind - wait for no keeper any more (ADR-1316 P9a): GitHub's
    conflict replaces such a row and is told, also to an idle session; the row's `findings` stay."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid, state_name="idle")
        base, head = github_ref(github, "main"), github_ref(github, "feature")
        for count, (outcome, merge_sha, told) in enumerate(
            (("merged", "e" * 40, False), ("behind", None, True), ("merging", "c" * 40, False)), start=1
        ):
            async with r.ok.env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.branch_keeper")
                await conn.execute(
                    "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome,"
                    " merge_sha, conflicts, findings, notified_at) VALUES (%s, %s, 1, %s, %s, %s, %s, '[\"a.sql\"]',"
                    " 'the note', CASE WHEN %s THEN now() END)",
                    (sid, REPO.lower(), base, head, outcome, merge_sha, told),
                )
            await watch.run_once(deliverer)
            assert hub.reports[-1]["state"] == "conflict", outcome
            assert [row[:3] for row in await rows(r)] == [("conflict", [], True)]
            async with r.ok.env.pool.connection() as conn:
                cur = await conn.execute("SELECT findings, merge_sha FROM runner.branch_keeper")
                assert await cur.fetchall() == [("the note", None)]
            assert len(files.prompts) == count

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_pull_request_the_task_only_continues_is_told_to_its_live_session(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 7 of review 1: a task that continues a pull request whose link belongs to another task (or to none) has
    no link; the pull request it brought its base into with `github.merge_base` is watched for its live session and
    told to it, never reported to the hub and never sealed for it."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        merged = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert merged.state == "succeeded", merged.answer
        advance(github, "main", {APP: "x = 3\n"})
        await state(r, sid, "working")
        assert await watch.run_once(deliverer) == 0  # nothing to report: no link
        assert hub.reports == []
        [(to, _id, text, _line)] = files.prompts
        assert to == sid
        assert text.startswith(NOTICE)
        # a failed session of such a task: nothing is sealed (the hub keeps no notice without a link)
        advance(github, "feature", {"docs/other.md": "x\n"})
        advance(github, "main", {"docs/other.md": "y\n"})
        await state(r, sid, "failed")
        assert await watch.run_once(deliverer) == 0
        assert hub.reports == []
        assert await watch.local_links(r.ok.kit.session_env, []) == []  # an ended session is no longer watched

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_continued_pull_request_reaches_an_idle_session(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 3 of review 1 round 2: the watch hands the conflict of a pull request the task only continues to an idle
    session itself."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        merged = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert merged.state == "succeeded", merged.answer
        advance(github, "main", {APP: "x = 3\n"})
        await state(r, sid, "idle")
        assert await watch.run_once(deliverer) == 0
        [(to, _id, text, _line)] = files.prompts
        assert to == sid
        assert text.startswith(NOTICE)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_sealed_notice_of_an_ended_session_is_built_once(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 round 24: while the hub starts no session for an ended session's conflict, the device reports its
    sealed notice every tick - the same one, sealed once; a new conflict state seals a new one, and the kept notice goes
    with its link."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n"})
    built: list[str] = []
    seal = prnotice.seal_notice

    def counted(*args: Any, **kwargs: Any) -> str:
        built.append(kwargs["conflict"])
        return seal(*args, **kwargs)

    monkeypatch.setattr(prnotice, "seal_notice", counted)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "failed")
        await assign(r, hub, sid, state_name="failed")
        for _ in range(3):
            await watch.run_once(deliverer)
        assert len(built) == 1
        first = hub.reports[0]["notice"]
        assert first is not None
        assert [report["notice"] for report in hub.reports] == [first] * 3
        advance(github, "feature", {"docs/b.md": "b\n"})  # a new head: another conflict state, another notice
        await watch.run_once(deliverer)
        assert len(built) == 2
        assert hub.reports[-1]["notice"] not in (None, first)
        kept = watch.memory(r.ok.kit.session_env.context)
        assert len(kept.sealed) == 1
        hub.items = []
        await watch.run_once(deliverer)
        assert kept.sealed == {}
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_links_of_a_round_run_at_the_same_time_within_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect 5 of review 1 round 2: the links' rounds run at the same time, at most `PARALLEL` at once, and the report
    keeps their order."""
    count = watch.PARALLEL * 2 + 3
    links = [
        watch.Link(WG, 1, f"{i:042d}Q", TASK, TASK, REPO, i, None, b"k" * 32, b"m" * 32) for i in range(1, count + 1)
    ]
    running, peak, reported = [0], [0], []

    async def assignment(_deliverer: Any) -> tuple[list[watch.Link], list[dict[str, Any]], list[dict[str, Any]]]:
        return list(links), [], []

    async def local_links(_env: Any, _assigned: list[watch.Link]) -> list[watch.Link]:
        return []

    async def own_forks(_env: Any) -> dict[tuple[str, str, int], str]:
        return {}

    async def one(_deliverer: Any, link: watch.Link, _notice: Any = None) -> dict[str, Any] | None:
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        await asyncio.sleep(0.01 * (count - link.number))  # later links end first
        running[0] -= 1
        return None if link.number == 1 else {"number": link.number}

    async def report(_deliverer: Any, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        reported.extend(items)
        return []

    async def settled(_deliverer: Any) -> None:
        return None  # step 8 asks the hub like `report`; this test has no hub

    patched = (("assignment", assignment), ("local_links", local_links), ("own_forks", own_forks), ("_one", one))
    for name, value in (*patched, ("report", report), ("settled", settled)):
        monkeypatch.setattr(watch, name, value)
    # a device not enrolled (`identity` None): the round's step 8 (`settled`) asks no hub
    env = SimpleNamespace(context=SimpleNamespace(identity=None), log=lambda _l: None, wall=lambda: 1_000_000.0)
    deliverer = SimpleNamespace(env=env)
    assert asyncio.run(watch.run_once(deliverer)) == count - 1
    assert peak[0] == watch.PARALLEL
    assert [item["number"] for item in reported] == list(range(2, count + 1))


def test_a_round_reads_nothing_it_may_not_or_cannot_read(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unknown session, a repository outside the workgroup's list, a low quota, no GitHub connection: nothing is
    read; every failure of a round names only its link, whose report is `checking` (it keeps the stored state and
    moves the link behind the others in the hub's order, defect 4 of review 1 round 3) - with the reason it was not
    read (ADR-608 amendment 2026-12-12: before, every such report was a bare `checking`, and the hub could show nobody
    why a link stayed unread)."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        [link] = (await watch.assignment(deliverer) or ([], []))[0]
        gone = watch.Link(**{**link.__dict__, "session_id": "01930005-0000-7000-8000-0000000000dd"})
        # a session this device does not hold
        assert await watch._link_round(deliverer, gone) == watch.Found(watch.CHECKING, reason="unopened")
        other = watch.Link(**{**link.__dict__, "repo": "other-org/other"})
        with pytest.raises(stand_in.Skip, match="repo_not_allowed"):  # not in the workgroup's repository list
            await watch._link_round(deliverer, other)
        assert (await watch._one(deliverer, other) or {}).get("reason") == "repo_not_allowed"
        monkeypatch.setattr(pulls, "read_pull", lambda *_a: _async({"state": "closed", "merged": False}))
        assert (await watch._link_round(deliverer, link) or watch.Found("")).state == watch.CLOSED
        # a conflicting pull request whose base ref no branch can have is refused
        head = {"ref": "feature", "sha": "a" * 40, "repo": {"full_name": REPO}}
        bad = {"state": "open", "mergeable": False, "head": head, "base": {"ref": "bad..ref"}}
        monkeypatch.setattr(pulls, "read_pull", lambda *_a: _async(bad))
        with pytest.raises(GitHubError, match="invalid_response"):
            await watch._link_round(deliverer, link)
        monkeypatch.undo()
        with_hub(monkeypatch, hub)

        class Low:
            def low(self) -> bool:
                return True

            async def __aenter__(self) -> Low:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

        monkeypatch.setattr(ops, "identity_client", lambda *_a: Low())
        assert await watch._link_round(deliverer, link) == watch.Found(watch.CHECKING, reason="quota")
        monkeypatch.setattr(ops, "identity_client", _raises(ops.NotConnected()))
        assert await watch._link_round(deliverer, link) == watch.Found(watch.CHECKING, reason="not_connected")
        for error, line_reason, reported in (
            (stand_in.Skip("identity"), "reason=identity", "identity"),
            (stand_in.Skip("owner_gone"), "reason=owner_gone", "owner_gone"),
            (stand_in.Skip("vendor_names"), "reason=vendor_names", "failed"),
            (GitHubError("rate_limited"), "reason=github_rate_limited", "github"),
            (CheckFailed("github_not_connected"), "reason=github_check", "github"),
            (ValueError("x"), "error=ValueError", "failed"),
        ):
            monkeypatch.setattr(watch, "_link_round", _raises(error))
            found = await watch._one(deliverer, link) or {}
            assert (found.get("state"), found.get("reason")) == (watch.CHECKING, reported)
            assert any(line_reason in line for line in r.ok.lines), line_reason
        # nothing read and nothing to say why (an older form of a round): no reason
        monkeypatch.setattr(watch, "_link_round", lambda *_a, **_k: _async(watch.Found(watch.CHECKING)))
        assert "reason" not in (await watch._one(deliverer, link) or {"reason": "x"})
        assert await watch._one(deliverer, watch.Link(**{**link.__dict__, "local_only": True})) is None
        assert hub.reports == []
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


async def merged_into(r: R10, sid: str, repo_name: str, number: int, *, task: str = TASK) -> None:
    """A succeeded `github.merge_base` of the session's task (what `watch.LOCAL` looks for)."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, 'github.merge_base', 'succeeded', %s, '{}')",
            (uuid7(), sid, task, WG, json.dumps({"repo": repo_name, "number": number})),
        )


async def opened_by(r: R10, sid: str, number: int) -> None:
    """A succeeded `github.create_pull_request` of the session's task."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, 'github.create_pull_request', 'succeeded', %s, %s)",
            (uuid7(), sid, TASK, WG, json.dumps({"repo": REPO}), json.dumps({"number": number})),
        )


def test_local_links_skip_what_they_cannot_name(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pull request the hub assigns already is not added twice; a name that makes no tag and a workgroup without a
    key are left out; a local link whose session ended meanwhile seals nothing; a relayed notice without its link's
    names is ignored."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await merged_into(r, sid, REPO, 1)
        await merged_into(r, sid, "not a repository", 2)
        await assign(r, hub, sid, state_name="working")
        hub.notices = [{"tag": TAG}]
        await watch.run_once(deliverer)
        found = (await watch.assignment(deliverer) or ([], []))[0]
        # assigned once, the bad name left out
        assert [(link.number, link.local_only) for link in found] == [(1, False)]
        assert await watch.local_links(r.ok.kit.session_env, found) == []
        hub.items = []
        workgroup_key = watch._workgroup_key

        async def keyless(*_args: Any) -> None:
            return None

        monkeypatch.setattr(watch, "_workgroup_key", keyless)
        assert await watch.local_links(r.ok.kit.session_env, []) == []
        monkeypatch.setattr(watch, "_workgroup_key", workgroup_key)
        [local] = await watch.local_links(r.ok.kit.session_env, [])
        # the query leaves the assigned #1 out before its bound counts: the two rows it keeps are the bad name and #3
        # (review 2 of d1fe34d: the assigned pairs used up the bound before they were dropped)
        await merged_into(r, sid, REPO, 3)
        monkeypatch.setattr(watch, "LOCAL_MAX", 2)
        assert [link.number for link in await watch.local_links(r.ok.kit.session_env, found)] == [3]
        # a pull request the task opened itself is its link's, never a local link beside it, also
        # when the hub does not assign it this time (review 1 round 19)
        await opened_by(r, sid, 3)
        assert await watch.local_links(r.ok.kit.session_env, found) == []
        # the newest session first: another task's newer session keeps its pull request within the bound, which the
        # older session's rows would use up (review 1 round 19)
        other = await r.session(2)
        other_task = "01930005-0000-7000-8000-00000000ab02"
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET task_id = %s WHERE id = %s", (other_task, other))
        await merged_into(r, other, REPO, 4, task=other_task)
        monkeypatch.setattr(watch, "LOCAL_MAX", 1)
        assert [link.number for link in await watch.local_links(r.ok.kit.session_env, found)] == [4]
        advance(github, "main", {APP: "x = 3\n"})
        await state(r, sid, "failed")  # the session ended after the assignment was read
        found_now = await watch._link_round(deliverer, local)
        assert found_now is not None
        assert (found_now.state, found_now.notice) == (watch.CONFLICT, None)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_report_without_a_hub_or_refused_by_it_is_dropped_and_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[str] = []
    deliverer = SimpleNamespace(env=SimpleNamespace(context=object(), log=lines.append))
    item = {"wg_id": WG, "epoch": 1, "tag": TAG, "state": "clean", "conflict_key": None}
    monkeypatch.setattr(watch, "runtime", lambda _c: None)
    assert asyncio.run(watch.report(deliverer, [item])) == []
    refusing = SimpleNamespace(request=_raises(HubRefusal(429, "rate_limited")))
    monkeypatch.setattr(watch, "runtime", lambda _c: SimpleNamespace(client=refusing))
    assert asyncio.run(watch.report(deliverer, [item])) == []
    assert lines == ["runner.github watch report_failed error=HubRefusal"]
    # a refused page never holds back the next ones (defect 1 of review 1 round 6)
    pages: list[int] = []

    async def first_refused(_method: str, _path: str, body: Any) -> Any:
        pages.append(len(body["items"]))
        if len(pages) == 1:
            raise HubRefusal(413, "size_exceeded")
        return {"items": [{"found": True}] * len(body["items"])}

    monkeypatch.setattr(watch, "runtime", lambda _c: SimpleNamespace(client=SimpleNamespace(request=first_refused)))
    answers = asyncio.run(watch.report(deliverer, [item] * (watch.PAGE + 3)))
    assert (pages, len(answers)) == ([watch.PAGE, 3], 3)


def test_notices_that_are_not_of_the_sealed_form_are_refused() -> None:
    key = prnotice.notice_key(bytes(range(32)))
    aad = prnotice._aad(WG, 1, TAG, TASK)

    def sealed(body: bytes) -> str:
        return b64u_encode(aead.seal_blob(key, body + bytes(prnotice.NOTICE_BYTES - len(body)), aad))

    for body in (
        canonical({"actor": 5, "key": KEY, "text": "x"}),
        canonical({"actor": None, "key": KEY, "text": 5}),
        json.dumps({"actor": None, "key": KEY, "text": "x"}).encode(),  # not the body JSON form
    ):
        with pytest.raises(CryptoError):
            prnotice.open_notice(key, wg_id=WG, epoch=1, tag=TAG, task_id=TASK, sealed=sealed(body))
    # a path or branch of any character and the text's line breaks are sealed as they are (round 5: canonical JSON,
    # printable ASCII only, refused them, so such a conflict was never sealed)
    text = "Conflicting files (1): docs/Übersicht.md.\n\nThe migrations paragraph ✓"
    found = prnotice.seal_notice(key, wg_id=WG, epoch=1, tag=TAG, task_id=TASK, actor=None, conflict=KEY, text=text)
    assert prnotice.open_notice(key, wg_id=WG, epoch=1, tag=TAG, task_id=TASK, sealed=found) == (None, KEY, text)
    with pytest.raises(CryptoError):  # escaped, the text no longer fits the padded body
        prnotice.seal_notice(key, wg_id=WG, epoch=1, tag=TAG, task_id=TASK, actor=None, conflict=KEY, text='"' * 9000)


def github_ref(github: Any, branch: str) -> str:
    from .test_merge_base import repo  # noqa: PLC0415

    return str(repo(github).refs[f"refs/heads/{branch}"])


async def _async(value: Any) -> Any:
    return value


def _raises(error: Exception) -> Any:
    def call(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    return call
