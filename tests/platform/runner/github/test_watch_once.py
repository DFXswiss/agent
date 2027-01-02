"""U-RUN-github ADR-608 section 7 (one prompt per conflict): `agent_runner.github.watch` tells a resting session a
conflict once however often the base moves, tells a new head and a conflict that returns after a clean read again, keeps
that over a restart of the daemon, hands the hub's one reminder of the conflicts it names as standing still (step 4a),
and never tells a conflict the hub's own prompt or order told, nor hands an order for a conflict the watch told
(`claim_order`, `agent_runner.github.autofix`).

Red on the old state: every new base tip wrote a row of its own and a notice of its own to an idle or suspended session,
nothing named a conflict that stood still without a new tip, and an order, a notice of the hub's guard and a notice of
the watch each told the same conflict.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto import prnotice
from agent_runner.github import autofix, watch
from agent_runner.sync.http import HubTransportError

from .conftest import REPO
from .run10_kit import R10, run10
from .test_autofix import FirstGuest, OrderHub, fixes, guest_of, order, with_orders
from .test_merge_base import APP, advance, repo, world
from .test_watch import NOTICE, Hub, also_assign, assign, checked_out, conflicting, rows, taken, wg_key, with_hub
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


FRAME = "These pull requests of this task still conflict: {pulls}. Fix each one."


class RemindHub(Hub):
    """The hub's two routes with the text of the reminders it orders (`remind_text`)."""

    frame: Any = FRAME

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        answer = await super().request(method, path, body)
        if method == "GET" and self.frame is not None:
            answer["remind_text"] = self.frame
        return answer


def reminders(files: FirstGuest) -> list[str]:
    return [prompt[2] for prompt in files.prompts if prompt[2].startswith("These pull requests of this task")]


def head_of(github: Any, branch: str = "feature") -> str:
    return str(repo(github).refs[f"refs/heads/{branch}"])


async def named(r: R10) -> list[int]:
    """The pull requests whose conflict row keeps a reminder the hub did not acknowledge."""
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT number FROM runner.branch_keeper WHERE reminder_prompt_id IS NOT NULL ORDER BY number"
        )
        return [row[0] for row in await cur.fetchall()]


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
    time of the hub is another reminder. The prompt is the hub's text with the two names in its one place and nothing
    else of this device; without that text, or with one that has no such place or two, nothing is handed."""
    found = world()
    found["repositories"][0]["pulls"].append(
        {"title": "Topic", "head": "topic", "base": "main", "draft": False, "user": "octo-user"}
    )
    github = start_github(world=found)
    hub = RemindHub()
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
        for frame in (None, 7, "no place for a name", "{pulls} and {pulls}"):
            hub.frame = frame
            await watch.run_once(deliverer)
            assert (len(files.prompts), reminded(hub)) == (2, [False, False])
        hub.frame = FRAME
        await watch.run_once(deliverer)
        assert reminders(files) == [FRAME.format(pulls=f"{REPO}#1, {REPO}#2")]
        assert reminded(hub) == [False, False]  # handed, and not taken yet
        await taken(r)
        restarted(r)
        advance(github, "main", {"docs/b.md": "x\n"})
        await watch.run_once(deliverer)  # the store knows that the session took it
        assert (len(reminders(files)), reminded(hub)) == (1, [True, True])
        assert {entry["reminded"] for entry in hub.reports[-2:]} == {"2027-01-02T08:00:00.000Z"}  # the hub's own time
        await watch.run_once(deliverer)  # the hub still names the time: its report was lost
        assert (len(reminders(files)), reminded(hub)) == (1, [True, True])
        due("2027-01-02T09:00:00.000Z")
        await watch.run_once(deliverer)
        assert (len(reminders(files)), reminded(hub)) == (2, [False, False])
        await taken(r)
        await watch.run_once(deliverer)
        assert (len(reminders(files)), reminded(hub)) == (2, [True, True])
        assert len({prompt[1] for prompt in files.prompts}) == 4  # two notices and two reminders, each its own prompt

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_reminder_counts_once_its_session_took_it_and_no_second_one_waits_beside_it(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reminder the session did not take is reported of no round, and another time of the hub brings no second one
    beside it; after `REHAND_S` it is handed again. Taken while the session already works, when the hub names the
    conflict as due no more, it is reported in the next round, once. A reminder that fails ends only itself."""
    github = start_github(world=world())
    hub = RemindHub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await watch.run_once(deliverer)
        await taken(r)

        async def told_so() -> bool:
            await watch.run_once(deliverer)
            return bool(hub.reports[-1].get("reminded"))

        hub.items[0]["remind"] = "2027-01-02T08:00:00.000Z"
        assert (await told_so(), len(reminders(files))) == (False, 1)
        hub.items[0]["remind"] = "2027-01-02T08:30:00.000Z"
        assert (await told_so(), len(reminders(files))) == (False, 1)
        with monkeypatch.context() as patch:
            patch.setattr(watch, "REHAND_S", -1)
            assert (await told_so(), len(reminders(files))) == (False, 2)
        await taken(r)
        await state(r, sid, "working")
        del hub.items[0]["remind"]
        assert (await told_so(), len(reminders(files))) == (True, 2)
        assert (await told_so(), len(reminders(files))) == (False, 2)

        async def broken(*_args: Any) -> bool:
            raise RuntimeError("store gone")

        monkeypatch.setattr(watch, "_remind", broken)
        await state(r, sid, "idle")
        hub.items[0]["remind"] = "2027-01-02T09:30:00.000Z"
        assert await told_so() is False
        assert any(f"watch reminder_failed session_id={sid} error=RuntimeError" in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_session_that_begins_to_work_before_the_hand_over_gets_no_reminder(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The round read the session at rest and it works when its reminder is handed over: the reminder is dropped and
    counted by nobody, and the round that finds it at rest again hands it."""
    github = start_github(world=world())
    hub = RemindHub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await watch.run_once(deliverer)
        await taken(r)
        hub.items[0]["remind"] = "2027-01-02T08:00:00.000Z"
        ready = watch._ready

        async def then_works(one: Any, session_id: str) -> bool:
            found = await ready(one, session_id)
            await state(r, sid, "working")
            return found

        with monkeypatch.context() as patch:
            patch.setattr(watch, "_ready", then_works)
            await watch.run_once(deliverer)
        assert reminders(files) == []
        assert await named(r) == []
        await taken(r)
        await watch.run_once(deliverer)
        assert (reminders(files), hub.reports[-1].get("reminded")) == ([], None)
        await state(r, sid, "idle")
        await watch.run_once(deliverer)
        assert reminders(files) == [FRAME.format(pulls=f"{REPO}#1")]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


class LostReports(RemindHub):
    """A hub whose route takes no report while `lost`."""

    lost = False

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        if method == "POST" and self.lost:
            raise HubTransportError("unreachable")
        return await super().request(method, path, body)


def test_what_a_reminder_named_is_kept_until_the_hub_acknowledged_it(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session took the reminder of one conflict and the report of it got lost; the daemon starts anew and the hub,
    which knows nothing of the reminder, names a second conflict beside the first. The first is reported with the time
    of its reminder and nothing wakes the session again; once the hub answered, the second has a reminder of its own. A
    reminder of a head that was pushed away is reported of none.

    Red on the old state: only the daemon's memory knew what the reminder named, and forgot it before the report."""
    found = world()
    found["repositories"][0]["pulls"].append(
        {"title": "Topic", "head": "topic", "base": "main", "draft": False, "user": "octo-user"}
    )
    github = start_github(world=found)
    hub = LostReports()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)
    conflicting(github)
    advance(github, "topic", {APP: "x = 4\n"})

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await also_assign(r, hub, sid, 2)
        for _ in range(2):
            await watch.run_once(deliverer)
        await taken(r)
        hub.items[0]["remind"] = "2027-01-02T08:00:00.000Z"
        await watch.run_once(deliverer)
        assert reminders(files) == [FRAME.format(pulls=f"{REPO}#1")]
        await taken(r)
        hub.items[1]["remind"] = "2027-01-02T08:10:00.000Z"
        hub.lost = True
        for _ in range(2):
            await watch.run_once(deliverer)
            restarted(r)
        assert (len(reminders(files)), await named(r)) == (1, [1])
        hub.lost = False
        await watch.run_once(deliverer)
        assert [entry.get("reminded") for entry in hub.reports[-2:]] == ["2027-01-02T08:00:00.000Z", None]
        assert (len(reminders(files)), await named(r)) == (1, [])
        del hub.items[0]["remind"]
        await watch.run_once(deliverer)
        assert reminders(files)[1:] == [FRAME.format(pulls=f"{REPO}#2")]
        await taken(r)
        advance(github, "topic", {"docs/mine.md": "x\n"})
        await watch.run_once(deliverer)
        assert (reminded(hub), await named(r)) == ([False, False], [])

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_report_names_the_head_it_was_made_for(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report of a core pull request names the head of the state the round told (`pull.head_sha`), and only to a hub
    that says it takes one (`pull_heads`): an older hub refuses the field."""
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
        assert hub.reports[-1]["pull"] == {"repo": REPO.lower(), "number": 1}
        asked = hub.request

        async def newer(method: str, path: str, body: Any = None) -> Any:
            answer = await asked(method, path, body)
            return {**answer, "pull_heads": True} if method == "GET" else answer

        monkeypatch.setattr(hub, "request", newer)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["pull"] == {"repo": REPO.lower(), "number": 1, "head_sha": pull["head_sha"]}

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize("session_state", ["idle", "working"])
def test_a_new_head_of_a_conflict_another_session_was_told_of_is_told_at_once(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_state: str
) -> None:
    """The hub kept the conflict as told, so this device marked its row without a prompt of its own. The new head has
    its notice in the next round of a resting session, not after `REHAND_S`; in a turn it waits for its end."""
    github = start_github(world=world())
    hub = CoreHub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await assign(r, hub, sid)
        mac = prnotice.conflict_mac_key(await wg_key(r))
        pull = hub_pull(github, state="conflict", base_sha=head_of(github, "main"), text_due=False)
        told = prnotice.conflict_key(mac, head_sha=head_of(github), tag=tag)
        hub.items[0].update(core=True, pull=pull, told_key=told)
        await watch.run_once(deliverer)
        assert files.prompts == []
        advance(github, "feature", {"docs/mine.md": "x\n"})
        pull["head_sha"] = head_of(github)
        await state(r, sid, session_state)
        await watch.run_once(deliverer)
        if session_state == "working":
            assert files.prompts == []
            await state(r, sid, "idle")
            await watch.run_once(deliverer)
        [(to, _id, text, _line)] = files.prompts
        assert (to, text.startswith(NOTICE)) == (sid, True)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize("row_stands", [False, True])
def test_a_clean_read_of_an_older_assignment_keeps_the_order_handed_since(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, row_stands: bool
) -> None:
    """The hub's order is handed between the assignment of a round and its clean read: the read is older than the
    order, so the row stays told by it and the conflict the next round reads gets no second prompt - also when the
    order took the untold row of an earlier round, which is older than the read."""
    github = start_github(world=world())
    hub, orders = CoreHub(), OrderHub()
    with_hub(monkeypatch, hub)
    with_orders(monkeypatch, orders)
    files = guest_of(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        base = head_of(github, "main")
        if row_stands:
            pull = hub_pull(github, state="conflict", base_sha=base, text_due=False)
            hub.items[0].update(core=True, pull=pull, guarded=True)
            await watch.run_once(deliverer)
            assert [row[:3] for row in await rows(r)] == [("conflict", [], False)]
            del hub.items[0]["guarded"]
        hub.items[0].update(core=True, pull=hub_pull(github, text_due=False))
        found = order(sid)
        found["chat"] = {**found["chat"], "head_sha": head_of(github), "base_sha": base}
        orders.orders = [found]
        asked = watch.assignment

        async def then_ordered(one: Any) -> Any:
            answer = await asked(one)
            await autofix.run_once(deliverer)
            return answer

        monkeypatch.setattr(watch, "assignment", then_ordered)
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], len(fixes(files))) == ("clean", 1)
        await taken(r)
        monkeypatch.setattr(watch, "assignment", asked)
        orders.orders = []
        hub.items[0]["pull"] = hub_pull(github, state="conflict", base_sha=base, text_due=False)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        assert len(files.prompts) == 1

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


@pytest.mark.parametrize("session_state", ["idle", "working", "suspended", "failed"])
def test_a_conflict_the_hub_gave_a_prompt_of_gets_none_of_this_device(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_state: str
) -> None:
    """The item says that the hub's own prompt tells the conflict (`guarded`): nothing is handed, resumed or sealed,
    over a new base tip and a restart; the report says `handed`. Once the hub counts the conflict as told it stays so;
    once neither holds (its prompt was never taken), this device tells it."""
    github = start_github(world=world())
    hub = CoreHub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, session_state)
        await assign(r, hub, sid, state_name=session_state)
        pull = hub_pull(github, state="conflict", base_sha=head_of(github, "main"), text_due=False)
        hub.items[0].update(core=True, pull=pull, guarded=True)
        for tip in "de":
            await watch.run_once(deliverer)
            told = hub.reports[-1]
            assert (told["state"], told["told_session_id"], told["notice"], told["reason"]) == (
                "conflict",
                None,
                None,
                "handed",
            )
            pull["base_sha"] = tip * 40
            restarted(r)
        assert (files.prompts, deliverer.resumed) == ([], [])
        del hub.items[0]["guarded"]
        hub.items[0]["told_key"] = told["conflict_key"]  # as the hub keeps it from the first report on
        await watch.run_once(deliverer)
        restarted(r)
        await watch.run_once(deliverer)
        assert (files.prompts, hub.reports[-1]["notice"]) == ([], None)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_whose_prompt_of_the_hub_nobody_took_is_told_by_this_device(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub names `guarded` no more and keeps nothing as told: the watch's own notice follows, once."""
    github = start_github(world=world())
    hub = CoreHub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        pull = hub_pull(github, state="conflict", base_sha=head_of(github, "main"), text_due=False)
        hub.items[0].update(core=True, pull=pull, guarded=True)
        await watch.run_once(deliverer)
        assert files.prompts == []
        del hub.items[0]["guarded"]
        await watch.run_once(deliverer)
        await watch.run_once(deliverer)
        [(to, _id, text, _line)] = files.prompts
        assert (to, text.startswith(NOTICE)) == (sid, True)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_told_under_an_older_runners_key_is_not_told_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub keeps the conflict as told under the key that also bound the base tip: this device, whose store knows
    nothing of it, tells it no more and reports the session told under the present key, also once the base moved."""
    github = start_github(world=world())
    hub = CoreHub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await assign(r, hub, sid)
        mac, tip = prnotice.conflict_mac_key(await wg_key(r)), head_of(github, "main")
        former = prnotice.former_conflict_key(mac, base_sha=tip, head_sha=head_of(github), tag=tag)
        pull = hub_pull(github, state="conflict", base_sha=tip, text_due=False)
        hub.items[0].update(core=True, pull=pull, told_key=former)
        await watch.run_once(deliverer)
        present = prnotice.conflict_key(mac, head_sha=head_of(github), tag=tag)
        assert present != former
        assert (hub.reports[-1]["conflict_key"], hub.reports[-1]["told_session_id"]) == (present, sid)
        pull["base_sha"] = "d" * 40  # the hub did not keep the report: still the former key, on an older tip
        restarted(r)
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["conflict_key"], hub.reports[-1]["told_session_id"]) == (present, sid)
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_an_order_for_a_conflict_that_returned_is_handed_after_a_restart(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watch told the conflict, then only the hub read the pull request clean while the daemon was away. The daemon
    that starts reads the assignment and then the hub's order for the conflict that returned on the same head: the
    prompt of before the clean read does not hold it back. Without a clean read the order stays refused."""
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
        await taken(r)
        found = order(sid)
        found["chat"] = {**found["chat"], "head_sha": head_of(github), "base_sha": head_of(github, "main")}
        orders.orders = [found]
        hub.items[0]["auto_fix"] = {"open": True, "fixing": [f"{REPO}#1"]}
        for clean in (False, True):
            restarted(r)
            if clean:
                read = (datetime.now(UTC) + timedelta(seconds=1)).isoformat(timespec="milliseconds")
                hub.items[0].update(state="clean", checked_at=read.replace("+00:00", "Z"))
            await watch.run_once(deliverer)
            await autofix.run_once(deliverer)
            assert len(fixes(files)) == int(clean)
        assert len(files.prompts) == 2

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
