"""U-RUN-github ADR-1088: the device's part of the hub's order "fix merge conflicts" as priority 1
(`agent_runner.github.autofix`, step 9 of `agent_runner.github.watch`) - the facts of a confirmed conflict, the
hand-over of the hub's order on the conflict key read right before (`outdated` otherwise), as priority 1 (`first` at the
guest, no yielding to a person's waiting prompt), its outcomes (`handed`, `taken`, `lost`, `refused`), no notice of the
keeper or the watch while an order is open, the sealed chat event, `again_s` and the hint `pr_watch_now`; against the
GitHub double, a guest double that records `first`, a hub double and a real PostgreSQL.

Red on the old state: the watch only told a conflict (ADR-608); an item's `auto_fix` was ignored, the notice yielded to
a person's prompt, and nothing ordered, handed or reported a fix.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.billing import pause
from agent_runner.crypto import prnotice
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.github import autofix, events, fix_instruction, hints, keeper, pulls, watch
from agent_runner.github.client import GitHubError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.sync import outbox

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, run10
from .test_keeper import SIGNED, PromptGuest, state
from .test_merge_base import advance, repo, world
from .test_watch import Hub, assign, checked_out, conflicting, taken, wg_key, with_hub

ORDER = "01a27394-0000-7000-8000-000000000001"


@dataclass
class FirstGuest(PromptGuest):
    """The run10 guest that takes prompts and records `first`; `refuse` makes it refuse a `first` prompt."""

    firsts: list[bool] = field(default_factory=list)
    refuse: list[Exception] = field(default_factory=list)

    async def register_prompt(
        self, sid: str, prompt_id: str, text: str, speaker: str | None = None, *, first: bool = False
    ) -> None:
        if first and self.refuse:
            raise self.refuse.pop(0)
        await super().register_prompt(sid, prompt_id, text, speaker)
        self.firsts.append(first)


@dataclass
class FixHub(Hub):
    """The watch's hub double whose report answers carry what `answer` names per tag (an order, `again_s`)."""

    answer: dict[str, dict[str, Any]] = field(default_factory=dict)

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        found = await super().request(method, path, body)
        if method == "POST":
            for item in found["items"]:
                item.update(self.answer.get(item["tag"], {}))
        return found


def fix_guest(tmp_path: Path) -> FirstGuest:
    return FirstGuest(root=tmp_path / "guest")


def plan(hub: Hub, order: dict[str, Any] | None = None, *, in_effect: bool = True) -> None:
    hub.items[0]["auto_fix"] = {"in_effect": in_effect, "responsible": "link_task", "order": order}


def order_of(key: str, ident: str = ORDER) -> dict[str, Any]:
    return {"id": ident, "conflict_key": key, "priority": 1, "state": "ordered"}


async def platform_rows(r: R10) -> list[tuple[Any, ...]]:
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT prompt_id::text, session_id::text, cause, priority, accepted_at IS NOT NULL"
            " FROM runner.platform_prompt ORDER BY created_at"
        )
        return list(await cur.fetchall())


async def chat_events(r: R10) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    since = datetime.now(UTC) - timedelta(hours=1)
    async with r.ok.env.pool.connection() as conn:
        async for draft in outbox.event_drafts(conn, r.ok.kit.session_env.storage_key, since):
            if draft["header"]["kind"] == autofix.EVENT:
                found.append(draft)
    return found


def outcome_of(
    outcome: str, session_id: str | None = None, *, code: str | None = None, ident: str = ORDER
) -> dict[str, Any]:
    """`auto_fix.outcome` as contracts/api/objects.json `auto_fix_outcome` names it."""
    return {"id": ident, "outcome": outcome, "session_id": session_id, "code": code}


def fix_item(hub: Hub) -> dict[str, Any]:
    item: dict[str, Any] = hub.reports[-1]["auto_fix"]
    return item


def handed_fix(files: FirstGuest, sid: str, before: int) -> str:
    """The one prompt handed since `before` is the order's, with `first`, the v2 text and its reason line; its ID."""
    fixes = [prompt for prompt in files.prompts if prompt[3] == autofix.LINE]
    assert len(fixes) == 1
    assert len(files.prompts) == before + 1
    to, prompt_id, text, _line = fixes[0]
    assert (to, prompt_id) == (sid, autofix.prompt_id(ORDER, sid))
    assert files.firsts[-1] is True
    assert text.startswith(f'Platform instruction "fix merge conflicts" (v2, priority 1) for pull request {REPO}#1:')
    assert text.splitlines()[-1].startswith("Sent by agent.dfx.swiss because the pull request no longer merges into")
    assert f"(order {ORDER})." in text
    return prompt_id


async def chat_once(r: R10, sid: str) -> None:
    """The chat event: once, sealed through the outbox, with pull request, head and base."""
    [event] = await chat_events(r)
    assert (event["header"]["session"], event["header"]["task"]) == (sid, TASK)
    found = event["body"]
    assert (found["order_id"], found["repo"], found["number"], found["session_id"]) == (ORDER, REPO, 1, sid)
    assert (found["instruction_version"], found["priority"], found["base_ref"]) == (2, 1, "main")
    assert len(found["head_sha"]) == 40
    assert len(found["base_sha"]) == 40


@pytest.mark.parametrize("session_state", ["idle", "working", "suspended"])
def test_the_order_is_handed_as_priority_1_on_the_key_read_and_told_once_taken(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_state: str
) -> None:
    """Points 3, 4 and 8 of the order: a confirmed conflict is reported with its facts; the hub's order is handed on
    the same conflict key with `first` and the reason line - also while a person's prompt waits (priority 1 does not
    yield) and for a suspended session (resumed) -, its platform prompt carries priority 1, the chat event names it,
    the keeper hands no notice beside it, and the conflict counts as told once the agent took it."""
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, session_state)
        tag = await assign(r, hub, sid, state_name=session_state)
        plan(hub)
        await watch.run_once(deliverer)
        report = hub.reports[-1]
        assert report["state"] == "conflict"
        workgroup_key = await wg_key(r)
        head = repo(github).refs["refs/heads/feature"]
        facts = fix_item(hub)["facts"]
        assert facts["writable"] is True
        assert (facts["unwritable"], facts["sealed_step"]) == (None, None)
        mac = prnotice.fix_head_mac_key(workgroup_key)
        assert facts["head_key"] == prnotice.fix_head_key(mac, head_sha=head, tag=tag)
        assert fix_item(hub)["outcome"] is None
        key = report["conflict_key"]
        handed_before = len(files.prompts)
        # the hub orders the fix; a person's prompt waits for the session: priority 1 does not yield to it
        plan(hub, order_of(key))
        deliverer.wanted.add(sid)
        await watch.run_once(deliverer)
        prompt_id = handed_fix(files, sid, handed_before)
        assert fix_item(hub)["outcome"] == outcome_of("handed", sid)
        assert (hub.reports[-1]["told_session_id"], hub.reports[-1]["reason"]) == (None, "handed")
        assert await platform_rows(r) == [(prompt_id, sid, "conflict_fix", 1, False)]
        if session_state == "suspended":
            assert deliverer.resumed == [sid]
        # one prompt per conflict: neither the keeper nor the watch hands a notice while the order is open
        context = r.ok.kit.session_env.context
        local = [keeper.Candidate(sid, REPO, 1)]
        assert watch.extra(context, local) == []
        assert local == []
        await state(r, sid, "idle")
        await keeper.run_once(deliverer)
        await watch.run_once(deliverer)
        assert len(files.prompts) == handed_before + 1
        await chat_once(r, sid)
        # taken: the order's outcome and the conflict counts as told (ADR-608)
        await taken(r)
        await watch.run_once(deliverer)
        assert fix_item(hub)["outcome"] == outcome_of("taken", sid)
        assert hub.reports[-1]["told_session_id"] == sid
        assert "reason" not in hub.reports[-1]
        assert len(await chat_events(r)) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_an_order_on_another_key_or_a_resolved_pull_request_is_outdated(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Section 6: the order is handed only on the conflict key the device reads right before; another key, or a pull
    request read clean, is `outdated`, reported while the hub names the order and forgotten once it no longer does."""
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        plan(hub, order_of("A" * 43))
        await watch.run_once(deliverer)
        assert [prompt for prompt in files.prompts if prompt[3] == autofix.LINE] == []
        assert fix_item(hub)["outcome"] == outcome_of("outdated")
        assert fix_item(hub)["facts"]["writable"] is True
        await watch.run_once(deliverer)
        assert fix_item(hub)["outcome"] == outcome_of("outdated")
        context = r.ok.kit.session_env.context
        plan(hub)  # the hub took it: the order is named no more
        await watch.run_once(deliverer)
        assert autofix.memory(context).outcomes == {}
        # the pull request merges again while an order is open: `outdated`
        other = "01a27394-0000-7000-8000-000000000002"
        advance(github, "feature", {"src/app.py": "x = 3\n"})  # the branch takes the base's line: clean
        plan(hub, order_of("B" * 43, other))
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        assert fix_item(hub) == {"facts": None, "outcome": outcome_of("outdated", ident=other)}
        assert await platform_rows(r) == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_session_that_ends_before_taking_the_order_reports_it_lost(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Section 6: an ended session is handed nothing (the hub wakes the task); an order it was handed and did not take
    is `lost`. A session the guest withdrew it from (idle past `REHAND_S`) gets it again under the same prompt ID."""
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        plan(hub)
        await watch.run_once(deliverer)
        key = hub.reports[-1]["conflict_key"]
        plan(hub, order_of(key))
        await state(r, sid, "stopped")
        await watch.run_once(deliverer)
        assert fix_item(hub)["outcome"] is None  # never handed: nothing to report, the hub wakes the task
        assert await platform_rows(r) == []
        await state(r, sid, "idle")
        await watch.run_once(deliverer)
        assert fix_item(hub)["outcome"]["outcome"] == "handed"
        # the guest withdrew it: handed again after `REHAND_S` with the same prompt ID, no second chat event
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.platform_prompt SET created_at = now() - interval '1 hour'")
        fixes = len(files.prompts)
        await watch.run_once(deliverer)
        assert len(files.prompts) == fixes + 1
        assert files.prompts[-1][1] == files.prompts[-2][1]
        assert len(await chat_events(r)) == 1
        await state(r, sid, "failed")
        await watch.run_once(deliverer)
        assert fix_item(hub)["outcome"] == outcome_of("lost")
        assert len(files.prompts) == fixes + 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize(
    "case",
    [
        (GuestRefused("prompts", 400, "request_invalid"), "guest_unsupported"),
        (GuestRefused("prompts", 409, "state_conflict"), "state_conflict"),
    ],
)
def test_a_guest_that_refuses_the_order_fails_it_visibly(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: tuple[Exception, str]
) -> None:
    """An older guest without `first` refuses the field: the order is never handed without its priority, it is
    reported `refused` with `guest_unsupported` and logged, and its row holds no person's prompt. A guest that cannot
    be reached leaves it for the next round."""
    refusal, code = case
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    files.refuse = [GuestUnreachable("prompts"), refusal]
    conflicting(github)
    lines: list[str] = []

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        env = r.ok.kit.session_env
        monkeypatch.setattr(env, "log", lines.append)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        plan(hub)
        await watch.run_once(deliverer)
        plan(hub, order_of(hub.reports[-1]["conflict_key"]))
        await watch.run_once(deliverer)  # unreachable: nothing reported, tried again
        assert fix_item(hub)["outcome"]["outcome"] == "handed"  # its row is written before the guest is asked
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.platform_prompt SET created_at = now() - interval '1 hour'")
        await state(r, sid, "idle")
        await watch.run_once(deliverer)
        assert fix_item(hub)["outcome"] == outcome_of("refused", code=code)
        assert [row[3] for row in await platform_rows(r)] == [None]
        assert any(f"autofix refused session_id={sid}" in line and f"code={code}" in line for line in lines)
        assert [prompt for prompt in files.prompts if prompt[3] == autofix.LINE] == []
        await watch.run_once(deliverer)  # kept: never handed again while the hub names the order
        assert fix_item(hub)["outcome"]["outcome"] == "refused"
        assert files.refuse == []
        assert await chat_events(r) == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_an_order_of_the_report_answer_is_carried_out_at_once_and_again_s_reads_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Section 4 point 3 and section 2 point 2: the hub's answer carries a new order - handed right after the report on
    a fresh read of the conflict key -, and `again_s`, the hub's order to read the link once more that many seconds
    later, outside the tick (the device decides no time of its own; a newer order replaces a waiting read)."""
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        tag = await assign(r, hub, sid, state_name="working")
        plan(hub)
        await watch.run_once(deliverer)
        key = hub.reports[-1]["conflict_key"]
        hub.answer[tag] = {"auto_fix": {"order": order_of(key)}}
        await watch.run_once(deliverer)
        assert [prompt[0] for prompt in files.prompts if prompt[3] == autofix.LINE] == [sid]
        # an answer whose order names another key: outdated, nothing handed
        other = "01a27394-0000-7000-8000-000000000003"
        hub.answer[tag] = {"auto_fix": {"order": order_of("C" * 43, other)}}
        await watch.run_once(deliverer)
        assert autofix.memory(r.ok.kit.session_env.context).outcomes[other]["outcome"] == "outdated"
        # again_s: one more read 15 s later, reported alone
        slept: list[float] = []
        context = r.ok.kit.session_env.context

        async def sleep(seconds: float) -> None:
            slept.append(seconds)
            await asyncio.sleep(0)

        monkeypatch.setattr(context.host, "sleep", sleep)
        hub.answer[tag] = {"again_s": 15}
        before = len(hub.reports)
        await watch.run_once(deliverer)
        waiting = getattr(context, watch.AGAIN_ATTRIBUTE)
        hub.answer[tag] = {}
        await waiting[(WG, 1, tag)]
        assert slept[:1] == [15]
        assert len(hub.reports) == before + 2
        # a second order replaces a read that still waits
        hub.answer[tag] = {"auto_fix": {"again_s": 30}}
        gate = asyncio.Event()

        async def held(seconds: float) -> None:
            slept.append(seconds)
            await gate.wait()

        monkeypatch.setattr(context.host, "sleep", held)
        await watch.run_once(deliverer)
        first = waiting[(WG, 1, tag)]
        await watch.run_once(deliverer)
        await asyncio.sleep(0)
        assert first.cancelled()
        assert waiting[(WG, 1, tag)] is not first
        hub.answer[tag] = {}
        gate.set()
        await waiting[(WG, 1, tag)]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_in_effect_waits_one_answer_for_the_order_and_is_told_without_one(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One prompt per conflict: the first report of a conflict of a link with auto-fix in effect waits for the hub's
    answer before the watch tells it; an answer with an order hands only the fix - also the keeper's round of the same
    tick, for an idle session, hands no notice beside it -, and without an order the next round tells the conflict as
    ADR-608 says (a blocked conflict is still told)."""
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        plan(hub)
        await watch.run_once(deliverer)
        assert files.prompts == []
        assert hub.reports[-1]["reason"] == "waiting"
        await watch.run_once(deliverer)  # no order came: told as before
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, keeper.LINE)
        assert "Conflicting files (1): src/app.py" in text
        # an idle session of another link: the hub orders in its answer, the keeper of the same tick tells nothing
        other, idle = await checked_out(r, 2)
        tag = await assign(r, hub, other)
        plan(hub)
        hub.answer[tag] = {}
        await watch.run_once(idle)
        hub.answer[tag] = {"auto_fix": {"order": order_of(hub.reports[-1]["conflict_key"])}}
        plan(hub)
        await watch.run_once(idle)
        await keeper.run_once(idle)
        assert [(prompt[0], prompt[3]) for prompt in files.prompts[1:]] == [(other, autofix.LINE)]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


async def fresh_reads(deliverer: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The read right before an answer's order: none while GitHub has not computed the merge state (the current
    `read_pull`) or for a session this device does not hold; no conflict key for a pull request that ended or merges."""
    links, _notices, _unopened = await watch.assignment(deliverer) or ([], [], [])
    assert await watch._fresh(deliverer, links[0]) is None
    for answer in ({"state": "closed", "merged": False}, {"state": "open", "mergeable": True}):
        monkeypatch.setattr(pulls, "read_pull", lambda *_args, answer=answer: _async(answer))
        assert await watch._fresh(deliverer, links[0]) == autofix.Read(None)
    stranger = watch.Link(**{**links[0].__dict__, "session_id": "01930005-0000-7000-8000-0000000000ee"})
    assert await watch._fresh(deliverer, stranger) is None


async def switched_off(r: R10, hub: FixHub, deliverer: Any, files: FirstGuest, sid: str) -> str:
    """A link not in effect reports no `auto_fix`; one switched off after the hand-over carries the order out no more
    and still reports its outcome. The conflict key."""
    plan(hub, in_effect=False)
    await watch.run_once(deliverer)
    assert "auto_fix" not in hub.reports[-1]
    plan(hub)
    await watch.run_once(deliverer)
    key: str = hub.reports[-1]["conflict_key"]
    plan(hub, order_of(key))
    await watch.run_once(deliverer)
    handed = len(files.prompts)
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.platform_prompt SET created_at = now() - interval '1 hour'")
    await state(r, sid, "idle")
    plan(hub, order_of(key), in_effect=False)
    await watch.run_once(deliverer)
    assert len(files.prompts) == handed
    assert fix_item(hub) == {"facts": None, "outcome": outcome_of("handed", sid)}
    return key


def test_a_link_switched_off_or_unread_carries_nothing_out_and_failures_stay_with_the_link(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link whose auto-fix is not in effect reports no `auto_fix` (or only the outcome of an order handed before);
    a round that cannot read the link carries nothing out; a failure of the order's records ends only that link's
    order, and an order of the answer is carried out only on a fresh read that names a conflict."""
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    conflicting(github)
    lines: list[str] = []

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        env = r.ok.kit.session_env
        monkeypatch.setattr(env, "log", lines.append)
        await state(r, sid, "working")
        tag = await assign(r, hub, sid, state_name="working")
        key = await switched_off(r, hub, deliverer, files, sid)
        # an answer's order for a link not in effect is not carried out
        other = "01a27394-0000-7000-8000-000000000004"
        hub.answer[tag] = {"auto_fix": {"order": order_of(key, other)}}
        await watch.run_once(deliverer)
        assert other not in autofix.memory(env.context).outcomes
        hub.answer[tag] = {}
        # GitHub has not computed the merge state: nothing is carried out, the outcome is reported
        plan(hub, order_of(key))
        real = pulls.read_pull

        async def unknown(client: Any, repo_name: str, number: int) -> dict[str, Any]:
            found = dict(await real(client, repo_name, number))
            return {**found, "mergeable": None}

        monkeypatch.setattr(pulls, "read_pull", unknown)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "checking"
        assert fix_item(hub)["outcome"]["outcome"] == "handed"
        await fresh_reads(deliverer, monkeypatch)
        monkeypatch.setattr(pulls, "read_pull", real)
        # an answer's order whose fresh read names no conflict now is left for the next assignment
        monkeypatch.setattr(watch, "_fresh", lambda *_args: _async(None))
        hub.answer[tag] = {"auto_fix": {"order": order_of(key, other)}}
        await watch.run_once(deliverer)
        assert other not in autofix.memory(env.context).outcomes

        # a failure ends only the link's order, in the round and after the report
        async def broken(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("store gone")

        monkeypatch.setattr(watch, "_fresh", broken)
        monkeypatch.setattr(autofix, "carry_out", broken)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "conflict"
        assert fix_item(hub)["outcome"] is None
        assert sum("auto_fix_failed" in line for line in lines) == 2

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


async def _async(value: Any) -> Any:
    return value


def test_a_read_again_of_a_local_link_or_a_failing_one_reports_nothing(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    lines: list[str] = []

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        env = r.ok.kit.session_env
        monkeypatch.setattr(env, "log", lines.append)
        monkeypatch.setattr(env.context.host, "sleep", lambda _seconds: _async(None))
        await assign(r, hub, sid)
        links, _notices, _unopened = await watch.assignment(deliverer) or ([], [], [])
        local = watch.Link(**{**links[0].__dict__, "local_only": True})
        await watch._reread(deliverer, local, 5)
        assert hub.reports == []

        async def broken(*_args: Any) -> None:
            raise RuntimeError("hub gone")

        monkeypatch.setattr(watch, "_one", broken)
        await watch._reread(deliverer, links[0], 5)
        assert any("again_failed" in line for line in lines)
        # an answer without a usable key or for an unknown link orders no read
        watch.again(deliverer, links, [{"again_s": 5}, {"wg_id": WG, "epoch": 1, "tag": "other", "again_s": 5}])
        assert getattr(env.context, watch.AGAIN_ATTRIBUTE) == {}

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_base_ref_github_should_never_answer_is_refused() -> None:
    link: Any = SimpleNamespace(repo=REPO, mac=bytes(32), tag=TAG)
    pull = {"head": {"ref": "feature", "sha": "a" * 40}, "base": {"ref": "bad..ref"}}
    with pytest.raises(GitHubError):
        asyncio.run(watch._commits(SimpleNamespace(), link, pull, watch.Found(watch.CONFLICT)))  # type: ignore[arg-type]


@pytest.mark.parametrize("session_state", ["idle", "working", "stopped"])
def test_a_link_assigned_for_reading_only_is_read_and_reported_and_told_to_nobody(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_state: str
) -> None:
    """ADR-1088 decision 2: a closed task's link without an open responsible task is assigned for reading only - its
    confirmed conflict is reported (the hub's `no_task` report rests on it), and the device tells nothing (no notice of
    the watch or the keeper), seals nothing for a start and hands nothing."""
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, session_state)
        await assign(r, hub, sid, state_name=session_state)
        hub.items[0]["auto_fix"] = {"in_effect": False, "read_only": True, "responsible": "none", "order": None}
        for _round in range(2):
            await watch.run_once(deliverer)
            await keeper.run_once(deliverer)
        report = hub.reports[-1]
        assert (report["state"], report["notice"], report["told_session_id"]) == ("conflict", None, None)
        assert report["conflict_key"] is not None
        assert "auto_fix" not in report
        assert files.prompts == []
        assert await platform_rows(r) == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_again_s_and_the_hint_are_only_what_the_hub_sends() -> None:
    assert watch._again_s({"again_s": 15}) == 15
    assert watch._again_s({"auto_fix": {"again_s": 60}}) == 60
    for value in (None, 0, -1, True, "15", 1.5):
        assert watch._again_s({"again_s": value}) is None
    assert hints.HANDLERS["pr_watch_now"] is watch.hint
    context = SimpleNamespace()
    asyncio.run(watch.hint(context, {}))
    assert events.feed_for(context).keeper.is_set()


def test_an_order_waits_for_a_pause_and_for_a_session_not_started_yet(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A credit or model pause holds the hand-over as it holds a person's prompt; a session in a start state before the
    agent came up is handed nothing yet; a suspended session that cannot be resumed now waits."""
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        plan(hub)
        await watch.run_once(deliverer)
        plan(hub, order_of(hub.reports[-1]["conflict_key"]))
        monkeypatch.setattr(pause, "deferred", lambda _env, _session: True)
        await watch.run_once(deliverer)
        monkeypatch.undo()
        with_hub(monkeypatch, hub)
        for waiting in ("vm_ready", "suspended"):
            deliverer.answer = "retry"
            await state(r, sid, waiting)
            await watch.run_once(deliverer)
        assert await platform_rows(r) == []
        assert fix_item(hub)["outcome"] is None
        deliverer.answer = "resumed"

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_session_that_ended_or_lost_its_vm_while_waiting_for_the_lock_is_handed_nothing(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hand-over reads the session again under the deliverer's lock: one that ended meanwhile, or whose VM does
    not run, gets nothing and writes no platform prompt (the next round tries again)."""
    github = start_github(world=world())
    files = fix_guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        order = autofix.Order(ORDER, "K" * 43)
        read = autofix.Read("K" * 43, "a" * 40, "main", "b" * 40)
        target = Target(session_id=sid)
        await state(r, sid, "stopping")
        assert await autofix._hand(deliverer, target, order, "Fix.", actor=None, first_time=True, read=read) is None
        await state(r, sid, "idle")
        monkeypatch.setattr(autofix, "vm_running", lambda _env, _session: _async(None))
        assert await autofix._hand(deliverer, target, order, "Fix.", actor=None, first_time=True, read=read) is None
        assert await platform_rows(r) == []
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


# -- the parts without a round ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    wg_id: str = WG
    task_id: str = TASK
    session_id: str = "01930005-0000-7000-8000-000000000001"
    repo: str = "Octo-Org/Hello"
    number: int = 7


WK = bytes(range(32))
TAG = "oY7j9scDsEUp5G9EQQcI74Weoiin_mxQx7l_bCXr8ZA"


def test_the_facts_say_why_a_branch_is_not_writable_with_the_sealed_step() -> None:
    """Section 5: writable as the pre-checks of `github.merge_base` and `github.push` read it - identity, repository
    list, a fork that is not the task's own (the platform App's install link for the fork's owner), protected branch;
    the step is sealed for the link and task."""

    def reason(**changes: Any) -> str | None:
        found: dict[str, Any] = {
            "identity": True,
            "allowed": True,
            "fork": "",
            "own_fork": "",
            "head_ref": "feature",
            "protected_branches": [],
        }
        return autofix.unwritable(**{**found, **changes})

    assert reason() is None
    assert reason(fork="mine/Hello", own_fork="Mine/hello") is None  # the task's own fork
    assert reason(fork="other/Hello") == "fork_unwritable"
    assert reason(fork="other/Hello", own_fork="mine/Hello") == "fork_unwritable"
    assert reason(head_ref="release", protected_branches=["release"]) == "branch_protected"
    assert reason(allowed=False, fork="other/Hello") == "repo_not_allowed"
    assert reason(identity=False, allowed=False) == "identity"
    keys = autofix.keys_of(WK)
    head = "a" * 40
    facts = autofix.facts(
        keys,
        Target(),
        epoch=3,
        tag=TAG,
        head_sha=head,
        reason="fork_unwritable",
        web_url="https://github.com",
        fork="other/Hello",
    )
    assert facts["head_key"] == prnotice.fix_head_key(prnotice.fix_head_mac_key(WK), head_sha=head, tag=TAG)
    assert (facts["writable"], facts["unwritable"]) == (False, "fork_unwritable")
    step = prnotice.open_step(keys.step, wg_id=WG, epoch=3, tag=TAG, task_id=TASK, sealed=facts["sealed_step"])
    assert step == {
        "reason": "fork_unwritable",
        "url": f"https://github.com/apps/{autofix.PLATFORM_APP}/installations/new",
        "owner": "other",
    }
    protected = autofix.facts(
        keys,
        Target(),
        epoch=3,
        tag=TAG,
        head_sha=head,
        reason="branch_protected",
        web_url="https://github.com",
        fork="",
    )
    opened = prnotice.open_step(keys.step, wg_id=WG, epoch=3, tag=TAG, task_id=TASK, sealed=protected["sealed_step"])
    assert opened == {"reason": "branch_protected", "url": "", "owner": "Octo-Org"}
    writable = autofix.facts(keys, Target(), epoch=3, tag=TAG, head_sha=head, reason=None, web_url="", fork="")
    assert writable == {"head_key": facts["head_key"], "writable": True, "unwritable": None, "sealed_step": None}


def test_a_fork_the_task_does_not_write_is_reported_unwritable_in_the_round(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The round's facts of a conflict of a pull request from another account's fork: `fork_unwritable` with the
    platform App's install link for the fork's owner, sealed; a link without keys reports no facts."""
    github = start_github(world=world())
    hub = FixHub()
    with_hub(monkeypatch, hub)
    files = fix_guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await assign(r, hub, sid)
        plan(hub)
        found = watch.Found(watch.CONFLICT, conflict_key="k", fork="someone/fork", head_sha="b" * 40, head_ref="x")
        links, _notices, _unopened = await watch.assignment(deliverer) or ([], [], [])
        [link] = links
        settings = SimpleNamespace(allows=lambda _repo: True, protected_branches=[])
        client = SimpleNamespace(web_url="https://github.com")
        facts = watch._facts(link, found, client, identity=True, settings=settings, own_fork="")  # type: ignore[arg-type]
        assert facts is not None
        assert facts["unwritable"] == "fork_unwritable"
        step = prnotice.open_step(
            prnotice.fix_step_key(await wg_key(r)),
            wg_id=WG,
            epoch=1,
            tag=tag,
            task_id=TASK,
            sealed=facts["sealed_step"],
        )
        assert step["owner"] == "someone"
        assert step["url"].endswith("/apps/dfx-agent/installations/new")
        bare = watch.Link(**{**link.__dict__, "fix_keys": None})
        assert watch._facts(bare, found, client, identity=True, settings=settings, own_fork="") is None  # type: ignore[arg-type]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_plan_and_the_order_are_read_strictly() -> None:
    key = "K" * 43
    assert autofix.plan_of({}) is None
    assert autofix.plan_of({"auto_fix": None}) is None
    assert autofix.plan_of({"auto_fix": {"in_effect": False, "order": order_of(key)}}) == autofix.Plan(
        False, autofix.Order(ORDER, key, 1)
    )
    assert autofix.plan_of({"auto_fix": {"in_effect": "yes"}}) == autofix.Plan(False, None)
    read_only = {"in_effect": True, "read_only": True, "responsible": "none", "order": order_of(key)}
    assert autofix.plan_of({"auto_fix": read_only}) == autofix.Plan(False, None, read_only=True)
    assert autofix.plan_of({"auto_fix": {"in_effect": True, "order": order_of(key)}}) == autofix.Plan(
        True, autofix.Order(ORDER, key, 1)
    )
    broken: object
    for broken in (
        None,
        [],
        {**order_of(key), "id": "not-a-uuid"},
        {**order_of(key), "id": 7},
        {**order_of(key), "conflict_key": "short"},
        {**order_of(key), "conflict_key": None},
        {**order_of(key), "priority": 2},
        {**order_of(key), "priority": True},
        {"id": ORDER, "conflict_key": key},
    ):
        assert autofix.order_of(broken) is None
    sid = "01930005-0000-7000-8000-000000000001"
    assert autofix.prompt_id(ORDER, sid) == autofix.prompt_id(ORDER, sid)
    assert autofix.prompt_id(ORDER, sid) != autofix.prompt_id(ORDER, "01930005-0000-7000-8000-000000000002")
    assert autofix.prompt_id(ORDER, sid)[:13] == uuid7(int(ORDER.replace("-", "")[:12], 16), b"\0" * 10)[:13]


def test_the_instruction_v2_and_its_reason_line() -> None:
    text = fix_instruction.instruction("Octo-Org/Hello", 7)
    lines = text.splitlines()
    assert lines[0] == 'Platform instruction "fix merge conflicts" (v2, priority 1) for pull request Octo-Org/Hello#7:'
    assert lines[2] == '1. Call github.merge_base with {"repo": "Octo-Org/Hello", "number": 7}.'
    assert [line.split(".", 1)[0] for line in lines[1:]] == [str(n) for n in range(10)]
    assert "{" not in text.replace('{"repo"', "")
    ordered = fix_instruction.ordered(
        "Octo-Org/Hello", 7, base_ref="develop", base_sha="d" * 40, head_sha="e" * 64, order_id=ORDER
    )
    assert ordered == text + (
        "\nSent by agent.dfx.swiss because the pull request no longer merges into develop at dddddddddddd on head"
        f" eeeeeeeeeeee (order {ORDER})."
    )
    assert fix_instruction.INSTRUCTION_VERSION == 2


def test_the_fix_keys_and_the_sealed_step_bind_the_link_and_refuse_other_forms() -> None:
    key = prnotice.fix_step_key(WK)
    assert key != prnotice.notice_key(WK)
    assert key != prnotice.fix_head_mac_key(WK)
    assert prnotice.fix_head_mac_key(WK) != prnotice.head_mac_key(WK)  # not the auto-merge head key
    one = prnotice.fix_head_key(prnotice.fix_head_mac_key(WK), head_sha="a" * 40, tag=TAG)
    assert one != prnotice.fix_head_key(prnotice.fix_head_mac_key(WK), head_sha="b" * 40, tag=TAG)
    with pytest.raises(CryptoError):
        prnotice.fix_head_key(prnotice.fix_head_mac_key(WK), head_sha="nope", tag=TAG)
    sealed = prnotice.seal_step(
        key, wg_id=WG, epoch=3, tag=TAG, task_id=TASK, reason="identity", url="", owner="o", nonce=bytes(12)
    )
    assert len(sealed) == len(
        prnotice.seal_step(key, wg_id=WG, epoch=3, tag=TAG, task_id=TASK, reason="identity", url="x" * 300, owner="o")
    )  # the length tells nothing
    assert prnotice.open_step(key, wg_id=WG, epoch=3, tag=TAG, task_id=TASK, sealed=sealed)["reason"] == "identity"
    other = "01930005-0000-7000-8000-0000000000ff"
    for changes, code in (
        ({"task_id": other}, "decrypt_failed"),
        ({"epoch": 4}, "decrypt_failed"),
        ({"tag": "R00XUJtbW53KFU6bt3QG-J5L0vL35aT74i35fZccr7Y"}, "decrypt_failed"),
        ({"sealed": sealed[:-4]}, "header_invalid"),
    ):
        args: dict[str, Any] = {"wg_id": WG, "epoch": 3, "tag": TAG, "task_id": TASK, "sealed": sealed, **changes}
        with pytest.raises(CryptoError) as refused:
            prnotice.open_step(key, **args)
        assert refused.value.code == code
    for bad in ({"reason": "other"}, {"url": "x" * 2000}, {"owner": 5}):
        step: dict[str, Any] = {"reason": "identity", "url": "", "owner": "o", **bad}
        with pytest.raises(CryptoError):
            prnotice.seal_step(key, wg_id=WG, epoch=3, tag=TAG, task_id=TASK, **step)
    # a body that opens but is not exactly the sealed form
    from agent_runner.crypto import aead  # noqa: PLC0415
    from agent_runner.crypto.encoding import b64u_encode  # noqa: PLC0415

    aad = prnotice._aad(WG, 3, TAG, TASK, prnotice.STEP_LABEL)
    loose = b'{"owner": "o", "reason": "identity", "url": ""}'
    forged = b64u_encode(aead.seal_blob(key, loose + bytes(prnotice.STEP_BYTES - len(loose)), aad, bytes(12)))
    with pytest.raises(CryptoError) as refused:
        prnotice.open_step(key, wg_id=WG, epoch=3, tag=TAG, task_id=TASK, sealed=forged)
    assert refused.value.code == "header_invalid"
