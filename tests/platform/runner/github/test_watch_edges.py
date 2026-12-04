"""U-RUN-github ADR-608: the edges of the central conflict watch (`agent_runner.github.watch`) - what a round leaves
alone, what it reports when it cannot read, and the refusals of the notice's crypto (`agent_runner.crypto.prnotice`);
against the GitHub double, the real guest file code and a hub that records what it is told."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto import aead, prnotice
from agent_runner.crypto.encoding import b64u_encode, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import keeper, ops, pulls, watch
from agent_runner.github.client import GitHubError
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.operations.extensions import CheckFailed
from agent_runner.prompts import speaker
from agent_runner.sync.http import HubRefusal

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, run10
from .test_keeper import SIGNED, guest, state
from .test_merge_base import APP, advance, world
from .test_watch import Hub, assign, checked_out, rows, wg_key, with_hub

KEY = "B" * 42 + "Q"
TAG = "T" * 42 + "E"


async def relay(r: R10, hub: Hub, sid: str, *, text: str = "Fix it.", **changes: Any) -> None:
    sealed = prnotice.seal_notice(
        prnotice.notice_key(await wg_key(r)),
        wg_id=WG,
        epoch=1,
        tag=TAG,
        task_id=TASK,
        actor=None,
        conflict=KEY,
        text=text,
    )
    hub.notices = [
        {
            "wg_id": WG,
            "epoch": 1,
            "tag": TAG,
            "task_id": TASK,
            "conflict_key": KEY,
            "sealed": sealed,
            "session_id": sid,
            **changes,
        }
    ]


def test_a_notice_waits_while_the_session_cannot_take_it(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session that is starting, whose deliverer lock is taken, whose guest refuses, that is unknown here or of
    another task, or an epoch whose key the device lacks: the relayed notice waits for a later round."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def refused(*_args: Any, **_kwargs: Any) -> None:
        raise GuestUnreachable("down")

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "requested")
        await relay(r, hub, sid)
        assert await watch.run_once(deliverer) == 0  # not up yet
        await state(r, sid, "idle")
        lock = deliverer.lock(sid)
        await lock.acquire()
        assert await watch.run_once(deliverer) == 0  # the deliverer hands something over now
        assert await watch._hand(deliverer, sid, watch.relayed_id(sid, TAG, KEY), "Fix it.", None) is False
        lock.release()
        register = speaker.register
        monkeypatch.setattr(speaker, "register", refused)
        assert await watch.run_once(deliverer) == 0
        assert any("watch notice_failed" in line for line in r.ok.lines)
        monkeypatch.setattr(speaker, "register", register)
        for changes in ({"session_id": "01930005-0000-7000-8000-0000000000cc"}, {"task_id": WG}, {"epoch": 7}):
            await relay(r, hub, sid, **changes)
            assert await watch.run_once(deliverer) == 0, changes
        assert files.prompts == []
        await relay(r, hub, sid)
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute("SELECT vm_id FROM runner.session WHERE id = %s", (sid,))
            vm = (await cur.fetchone() or (None,))[0]
            await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (sid,))
        assert await watch.run_once(deliverer) == 0  # no running VM: it waits
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET vm_id = %s WHERE id = %s", (vm, sid))
        assert await watch.run_once(deliverer) == 1
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_round_reads_nothing_it_may_not_or_cannot_read(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No person to act for, a repository outside the workgroup's list, a low quota, a closed pull request, no GitHub
    connection: nothing is read and nothing reported for the link; every failure of a round names only its link."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        [link] = (await watch.assignment(deliverer) or ([], []))[0]
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute("SELECT turn_actor FROM runner.session WHERE id = %s", (sid,))
            actor = (await cur.fetchone() or (None,))[0]
            await conn.execute("UPDATE runner.session SET turn_actor = NULL WHERE id = %s", (sid,))
        assert await watch._link_round(deliverer, link) is None  # nobody to act for
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_actor = %s WHERE id = %s", (actor, sid))
        other = watch.Link(**{**link.__dict__, "repo": "other-org/other"})
        assert await watch._link_round(deliverer, other) is None  # not in the workgroup's repository list
        monkeypatch.setattr(pulls, "read_pull", lambda *_a: _async({"state": "closed", "merged": False}))
        assert await watch._link_round(deliverer, link) is None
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
        assert await watch._link_round(deliverer, link) is None
        monkeypatch.setattr(ops, "identity_client", _raises(ops.NotConnected()))
        assert await watch._link_round(deliverer, link) is None
        for error, reason in (
            (keeper.Skip("identity"), "reason=identity"),
            (GitHubError("rate_limited"), "reason=github_rate_limited"),
            (CheckFailed("github_not_connected"), "reason=github_check"),
            (ValueError("x"), "error=ValueError"),
        ):
            monkeypatch.setattr(watch, "_link_round", _raises(error))
            assert await watch._one(deliverer, link) is None
            assert any(reason in line for line in r.ok.lines), reason
        assert hub.reports == []
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_what_the_merge_does_not_confirm_is_not_told(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub reports a conflict, but the keeper is merging, acted on this head already with another outcome, or its
    merge finds none: the state is `checking` and nobody is told until both agree."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        read = keeper.read
        monkeypatch.setattr(keeper, "read", lambda *_a: _async(None))
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], hub.reports[-1]["conflict_key"]) == ("checking", None)
        monkeypatch.setattr(keeper, "read", read)
        base = github_ref(github, "main")
        head = github_ref(github, "feature")
        for outcome in (keeper.MERGING, keeper.BEHIND):
            async with r.ok.env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.branch_keeper")
                await conn.execute(
                    "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome,"
                    " merge_sha, conflicts) VALUES (%s, %s, 1, %s, %s, %s, %s, '[]')",
                    (sid, REPO.lower(), base, head, outcome, "c" * 40 if outcome == keeper.MERGING else None),
                )
            await watch.run_once(deliverer)
            assert hub.reports[-1]["state"] == "checking", outcome
        assert files.prompts == []
        assert [row[0] for row in await rows(r)] == [keeper.BEHIND]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_reports_the_hub_does_not_take_are_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[str] = []
    deliverer = SimpleNamespace(env=SimpleNamespace(context=object(), log=lines.append))
    item = {"wg_id": WG, "epoch": 1, "tag": TAG, "state": "clean", "conflict_key": None}
    monkeypatch.setattr(watch, "runtime", lambda _c: None)
    assert asyncio.run(watch.report(deliverer, [item])) == []
    refusing = SimpleNamespace(request=_raises(HubRefusal(429, "rate_limited")))
    monkeypatch.setattr(watch, "runtime", lambda _c: SimpleNamespace(client=refusing))
    assert asyncio.run(watch.report(deliverer, [item])) == []
    assert lines == ["runner.github watch report_failed error=HubRefusal"]


def test_notices_that_are_not_of_the_sealed_form_are_refused() -> None:
    key = prnotice.notice_key(bytes(range(32)))
    aad = prnotice._aad(WG, 1, TAG, TASK)

    def sealed(body: bytes) -> str:
        return b64u_encode(aead.seal_blob(key, body + bytes(prnotice.NOTICE_BYTES - len(body)), aad))

    for body in (
        canonical({"actor": 5, "key": KEY, "text": "x"}),
        canonical({"actor": None, "key": KEY, "text": 5}),
        json.dumps({"actor": None, "key": KEY, "text": "x"}).encode(),  # not the canonical form
    ):
        with pytest.raises(CryptoError):
            prnotice.open_notice(key, wg_id=WG, epoch=1, tag=TAG, task_id=TASK, sealed=sealed(body))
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
