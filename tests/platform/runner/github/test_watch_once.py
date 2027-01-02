"""U-RUN-github ADR-608 section 7 (one prompt per conflict): `agent_runner.github.watch` tells a resting session a
conflict once however often the base moves, tells a new head and a conflict that returns after a clean read again, keeps
that over a restart of the daemon, hands one reminder of the conflicts the hub names as standing still (step 4a), and
never tells a conflict the hub's order told, nor hands an order for a conflict the watch told (`claim_order`,
`agent_runner.github.autofix`).

Red on the old state: every new base tip wrote a row of its own and a notice of its own to an idle or suspended session,
nothing named a conflict that stood still without a new tip, and an order and a notice each told the same conflict.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import autofix, watch

from .conftest import REPO
from .run10_kit import R10, run10
from .test_autofix import FirstGuest, OrderHub, fixes, guest_of, order, with_orders
from .test_merge_base import APP, advance, repo, world
from .test_watch import NOTICE, Hub, also_assign, assign, checked_out, conflicting, rows, taken, with_hub
from .test_watch_hub_state import CoreHub, hub_pull
from .watch_kit import SIGNED, state


@pytest.fixture(autouse=True)
def _at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new conflict GitHub reports counts at once (`watch._confirmed` is `test_watch.py`'s)."""
    monkeypatch.setattr(watch, "_confirmed", lambda *_args: True)


def restarted(r: R10) -> None:
    """The daemon started anew: only what the store keeps is left."""
    context = r.ok.kit.session_env.context
    for name in (watch.ATTRIBUTE, watch.UNCONFIRMED_ATTRIBUTE, autofix.ATTRIBUTE):
        if hasattr(context, name):
            delattr(context, name)


def reminded(hub: Hub) -> list[bool]:
    """Whether each pull request of the last round (two of them) was reported `reminded`."""
    return [bool(entry.get("reminded")) for entry in hub.reports[-2:]]


def reminders(files: FirstGuest) -> list[str]:
    return [prompt[2] for prompt in files.prompts if prompt[2].startswith("These pull requests of this task")]


def head_of(github: Any, branch: str = "feature") -> str:
    return str(repo(github).refs[f"refs/heads/{branch}"])


@pytest.mark.parametrize("session_state", ["idle", "suspended"])
def test_many_base_tips_give_a_resting_session_one_notice(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_state: str
) -> None:
    """Many tips of the base with an unchanged head, a restart of the daemon among them: one notice, one row, one
    wake-up and one key at the hub; a new head that still conflicts is told once more."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, session_state)
        await assign(r, hub, sid, state_name=session_state)
        await watch.run_once(deliverer)
        await taken(r)
        for count in range(6):
            advance(github, "main", {f"docs/{count}.md": "x\n"})
            if count == 3:
                restarted(r)
            await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        assert deliverer.resumed == ([sid] if session_state == "suspended" else [])
        assert len(await rows(r)) == 1
        assert len({report["conflict_key"] for report in hub.reports}) == 1
        assert hub.reports[-1]["told_session_id"] == sid
        advance(github, "feature", {"docs/mine.md": "x\n"})
        await watch.run_once(deliverer)
        await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        assert files.prompts[1][2].startswith(NOTICE)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_that_returns_after_a_clean_read_is_told_again_also_over_a_restart(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clean read ends the conflict in the store: a daemon that started since tells the conflict that returns on the
    same head, although the hub names no state of the link."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await watch.run_once(deliverer)
        await taken(r)
        advance(github, "main", {APP: "x = 1\n"})
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        assert [row[0] for row in await rows(r)] == ["stale"]
        restarted(r)
        conflicting(github)
        await watch.run_once(deliverer)
        await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        assert files.prompts[1][1] != files.prompts[0][1]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_conflicts_the_hub_names_as_standing_still_give_one_reminder(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two conflicts told and not fixed: no reminder without the hub's `remind`, whatever the base does; with it one
    prompt that names both, also over a restart and a report the hub did not keep; none while the session works; another
    time of the hub is another reminder. A reminder that fails ends only itself."""
    found = world()
    found["repositories"][0]["pulls"].append(
        {"title": "Topic", "head": "topic", "base": "main", "draft": False, "user": "octo-user"}
    )
    github = start_github(world=found)
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)
    conflicting(github)
    advance(github, "topic", {APP: "x = 4\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await also_assign(r, hub, sid, 2)
        await watch.run_once(deliverer)
        await watch.run_once(deliverer)  # a session takes one prompt at a time: the second notice may need a round more
        assert len(files.prompts) == 2
        await taken(r)
        advance(github, "main", {"docs/a.md": "x\n"})
        await watch.run_once(deliverer)
        assert (reminders(files), reminded(hub)) == ([], [False, False])

        def due(at: str) -> None:
            for entry in hub.items:
                entry["remind"] = at

        due("2027-01-02T08:00:00.000Z")
        await state(r, sid, "working")  # it began to work since the hub read it
        await watch.run_once(deliverer)
        assert (reminders(files), reminded(hub)) == ([], [False, False])
        await state(r, sid, "idle")
        await watch.run_once(deliverer)
        [text] = reminders(files)
        assert f"{REPO}#1 (branch feature into main), {REPO}#2 (branch topic into main)" in text
        assert reminded(hub) == [True, True]
        await taken(r)
        restarted(r)
        advance(github, "main", {"docs/b.md": "x\n"})
        await watch.run_once(deliverer)  # the hub still names the time: its report was lost
        assert (len(reminders(files)), reminded(hub)) == (1, [True, True])
        due("2027-01-02T09:00:00.000Z")
        await watch.run_once(deliverer)
        assert (len(reminders(files)), reminded(hub)) == (2, [True, True])
        assert len({prompt[1] for prompt in files.prompts}) == 4  # two notices and two reminders, each its own prompt

        async def broken(*_args: Any) -> bool:
            raise RuntimeError("store gone")

        monkeypatch.setattr(watch, "_remind", broken)
        await watch.run_once(deliverer)
        assert reminded(hub) == [False, False]
        assert any(f"watch reminder_failed session_id={sid} error=RuntimeError" in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_many_base_tips_of_the_hubs_reader_give_one_notice(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state the hub's reader names carries each new base tip: a pull request of a core repository is told once
    too."""
    github = start_github(world=world())
    hub = CoreHub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        pull = hub_pull(github, state="conflict", base_sha=head_of(github, "main"), text_due=False)
        hub.items[0].update(core=True, pull=pull)
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        await taken(r)
        for tip in "def":
            pull["base_sha"] = tip * 40
            await watch.run_once(deliverer)
            assert (len(files.prompts), hub.reports[-1]["told_session_id"]) == (1, sid)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_the_order_told_is_never_told_by_the_watch(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order takes the conflict's row before its hand-over: the watch reports the conflict told once the session
    took the order, and tells it no more after the order ended, over new base tips and a restart."""
    github = start_github(world=world())
    hub, orders = Hub(), OrderHub()
    with_hub(monkeypatch, hub)
    with_orders(monkeypatch, orders)
    files = guest_of(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        hub.items[0]["auto_fix"] = {"open": True, "fixing": [f"{REPO}#1"]}
        found = order(sid)
        found["chat"] = {**found["chat"], "head_sha": head_of(github), "base_sha": head_of(github, "main")}
        orders.orders = [found]
        await autofix.run_once(deliverer)
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["reason"], hub.reports[-1]["told_session_id"]) == ("handed", None)
        await taken(r)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        orders.orders = []
        hub.items[0]["auto_fix"] = {"open": False, "fixing": []}
        for count in range(3):
            advance(github, "main", {f"docs/{count}.md": "x\n"})
            restarted(r)
            await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        assert files.prompts == fixes(files)
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_an_order_for_a_conflict_the_watch_told_is_not_handed(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The notice came first: the order is not handed and nothing is reported of it, while the watch reports the session
    told although the order is open, so the hub drops it. An order for a new head is handed."""
    github = start_github(world=world())
    hub, orders = Hub(), OrderHub()
    with_hub(monkeypatch, hub)
    with_orders(monkeypatch, orders)
    files = guest_of(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await watch.run_once(deliverer)
        found = order(sid)
        found["chat"] = {**found["chat"], "head_sha": head_of(github), "base_sha": "c" * 40}  # a later tip
        orders.orders = [found]
        hub.items[0]["auto_fix"] = {"open": True, "fixing": [f"{REPO}#1"]}
        await autofix.run_once(deliverer)  # the notice waits for the agent
        await taken(r)
        await autofix.run_once(deliverer)  # the agent took it
        await watch.run_once(deliverer)
        assert (fixes(files), orders.told, len(files.prompts)) == ([], [], 1)
        assert hub.reports[-1]["told_session_id"] == sid
        advance(github, "feature", {"docs/mine.md": "x\n"})
        found["chat"]["head_sha"] = head_of(github)
        await autofix.run_once(deliverer)
        assert len(fixes(files)) == 1
        assert [outcome["outcome"] for _id, outcome in orders.told] == ["handed"]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)
