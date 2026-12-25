"""U-RUN-queries-refetch (ADR-776 section 4): the reads of a task this device wiped. The wipe deletes the task's kept
read events and its `task.meta`/`task.agent_name` and leaves a mark per workgroup scope (`queries.refetch.mark`, by a
digest of the task ID); a later read of the task - by a session of another task, or of the task once it is reopened -
asks the hub for the marked range again, keeps only the task's verified events, only in memory, and answers as before
the wipe (`get_task_messages`, `get_whiteboard` level `task`, the titles of `list_tasks`/`get_task`/`get_context`, the
agent name of `get_context`). A task without a mark costs no request; a hub that cannot be reached refuses the read
`unavailable`. Real inbox, real verified log, real store; the hub is the rig's.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg import sql

from agent_runner.inbox.pull import _Item
from agent_runner.orgs.book import book_for
from agent_runner.queries import device_api, projection, refetch
from agent_runner.queries.rights import ReadRefused
from agent_runner.sync.http import HubTransportError

from ..reconcile.rig import Rig
from .kit import ORG, TASK, TASK_B, WG, WG_ONE, RKit, run, session_row, task_row

E4 = "01930006-0000-7000-8000-000000000004"
OTHER_ORG = "01930007-0000-7000-8000-000000000001"


async def wipe_reads(k: RKit, task: str) -> int:
    """What the wipe does with the task's read and profile events: mark their scopes, then delete them (and the
    withdrawals of its prompts)."""
    async with k.env.pool.connection() as conn, conn.transaction():
        marks = await refetch.mark(conn, task)
        await conn.execute(
            "DELETE FROM runner.prompt_withdrawal w USING runner.read_event e"
            " WHERE e.event_id = w.event_id AND e.task_id = %s",
            (task,),
        )
        await conn.execute("DELETE FROM runner.read_event WHERE task_id = %s", (task,))
        await conn.execute("DELETE FROM runner.profile_event WHERE object_id = %s", (task,))
    return marks


async def rows_of(k: RKit, task: str) -> dict[str, int]:
    found: dict[str, int] = {}
    async with k.env.pool.connection() as conn:
        for table, column in (("read_event", "task_id"), ("profile_event", "object_id")):
            query = sql.SQL("SELECT count(*) FROM runner.{} WHERE {} = %s").format(
                sql.Identifier(table), sql.Identifier(column)
            )
            cursor = await conn.execute(query, (task,))
            row = await cursor.fetchone()
            assert row is not None
            found[table] = int(row[0])
    return found


def refetches(k: RKit) -> list[str]:
    # without the begin of a scope (`heads=true`, ADR-538 section 6a), which reads the state kinds, not the task's
    return [t for t in k.env.hub.targets("/v1/device/pull") if "kinds=" in t and "heads=true" not in t]


def test_an_event_of_the_task_that_fails_its_checks_is_left_out(rig: Rig) -> None:
    """The hub narrows the read to the task (`task`, ADR-538 section 6a); an event of the task it answers that fails
    the checks (here the signature of another event) is left out of the read, never kept."""

    async def body(k: RKit) -> None:
        k.events.prompt(TASK, "one")  # 1
        k.events.prompt(TASK, "two")  # 2
        await k.pull()
        await wipe_reads(k, TASK)
        events = k.env.world.events[WG]
        donor = next(sealed for seq, sealed in events if seq == 1)
        forged = next(i for i, (seq, _sealed) in enumerate(events) if seq == 2)
        events[forged] = (2, {**events[forged][1], "sig": donor["sig"]})
        kinds = projection.MESSAGE_KINDS
        found = await refetch.fetch(k.env.context, org_id=ORG, scope_id=WG, task_id=TASK, kinds=kinds)
        assert [row.scope_seq for row in found] == [1]
        assert len(refetches(k)) == 1

    run(rig, body)


def test_the_reads_of_a_wiped_task_ask_the_hub_again_and_keep_nothing(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        reader = await k.session(1, task=TASK_B)
        k.hub.tasks = [{**task_row(TASK, state="closed"), "number": 7}, task_row(TASK_B, n=1)]
        k.events.title(TASK, "Fix the login")  # 1
        k.events.add("alice", "task.agent_name", {"name": "Login doctor"}, task=TASK)  # 2
        k.events.prompt(TASK, "Please fix the login.")  # 3
        k.events.prompt(TASK_B, "Another task.")  # 4
        k.events.board("whiteboard.entry", E4, {"level": "task", "text": "Task notes"}, level="task", task=TASK)  # 5
        k.events.output(TASK, "Done.", session=reader)  # 6
        k.events.board("whiteboard.edit", E4, {"text": "Task notes v2", "base_event_id": E4}, level="task", task=TASK)
        await k.pull()
        messages = await k.ok(reader, "get_task_messages", {"task_id": TASK})
        board = await k.ok(reader, "get_whiteboard", {"level": "task", "task_id": TASK})
        task = await k.ok(reader, "get_task", {"task_id": TASK})
        listed = await k.ok(reader, "list_tasks")
        assert [m["text"] for m in messages["messages"]] == ["Please fix the login.", "Done."]
        assert [e["text"] for e in board["entries"]] == ["Task notes v2"]
        assert task["title"] == "Fix the login"
        assert refetches(k) == []  # nothing wiped: no request

        assert await wipe_reads(k, TASK) == 1
        assert await rows_of(k, TASK) == {"read_event": 0, "profile_event": 0}
        async with k.env.pool.connection() as conn:
            assert await refetch.marked(conn, WG, TASK) == refetch.Mark(2, 7, title_seq=1, agent_name_seq=2)
            cursor = await conn.execute("SELECT t::text FROM runner.read_refetch t")
            assert not any(TASK in str(row[0]) for row in await cursor.fetchall())  # the mark never names the task

        # a session of another task reads the wiped task: the same answers, from the hub again
        assert await k.ok(reader, "get_task_messages", {"task_id": TASK}) == messages
        assert await k.ok(reader, "get_whiteboard", {"level": "task", "task_id": TASK}) == board
        assert await k.ok(reader, "get_task", {"task_id": TASK}) == task
        assert await k.ok(reader, "list_tasks") == listed
        page = await k.ok(reader, "get_task_messages", {"task_id": TASK, "after": 3})
        assert [m["seq"] for m in page["messages"]] == [6]
        assert refetches(k)
        assert all(f"cursor={WG}:" in target for target in refetches(k))
        assert any("kinds=prompt,session.output" in target for target in refetches(k))
        assert await rows_of(k, TASK) == {"read_event": 0, "profile_event": 0}  # only in memory

        # the task is reopened: a new prompt comes by the inbox, the old ones from the hub
        k.events.prompt(TASK, "One more thing.")  # 8
        await k.pull()
        again = await k.ok(reader, "get_task_messages", {"task_id": TASK})
        assert [m["text"] for m in again["messages"]] == ["Please fix the login.", "Done.", "One more thing."]
        own = await k.session(2, task=TASK)
        k.hub.sessions[TASK] = [{**session_row(own, TASK), "agent_path": None}]
        context = await k.ok(own, "get_context")
        assert context["task"]["title"] == "Fix the login"
        assert (context["agent"]["name"], context["agent"]["name_source"]) == ("Login doctor", "given")

        # a task that was never wiped costs no request
        before = len(refetches(k))
        await k.ok(reader, "get_task_messages", {"task_id": TASK_B})
        await k.ok(reader, "get_whiteboard", {"level": "task", "task_id": TASK_B})
        assert len(refetches(k)) == before

    run(rig, body)


def test_a_name_kept_after_the_wipe_wins_also_when_it_names_none(rig: Rig) -> None:
    """The hub is asked for a wiped task's agent name or title only while the device keeps none of it since the wipe:
    a reset to the automatic name kept after the wipe, or a kept `task.meta` that does not open, never brings back the
    older one (`profiles.kept`, ADR-095 section 2)."""

    async def body(k: RKit) -> None:
        reader = await k.session(1, task=TASK_B)
        k.hub.tasks = [{**task_row(TASK), "number": 7}, task_row(TASK_B, n=1)]
        k.events.title(TASK, "Fix the login")  # 1
        k.events.add("alice", "task.agent_name", {"name": "Login doctor"}, task=TASK)  # 2
        await k.pull()
        await wipe_reads(k, TASK)
        own = await k.session(2, task=TASK)
        k.hub.sessions[TASK] = [{**session_row(own, TASK), "agent_path": None}]
        context = await k.ok(own, "get_context")
        assert (context["task"]["title"], context["agent"]["name"], context["agent"]["name_source"]) == (
            "Fix the login",
            "Login doctor",
            "given",
        )
        # after the wipe the name is reset to automatic: the kept reset is the newest, the older name stays away
        k.events.add("alice", "task.agent_name", {"name": None}, task=TASK)  # 3
        await k.pull()
        before = len(refetches(k))
        context = await k.ok(own, "get_context")
        assert context["agent"]["name_source"] == "automatic"
        assert not any("kinds=task.agent_name" in target for target in refetches(k)[before:])
        # a kept task.meta that does not open: no title, and the hub is not asked for the older one
        async with k.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.profile_event (kind, org_id, scope_id, object_id, event_id, ts, author_sig, sealed)"
                " VALUES ('task.meta', %s, %s, %s, %s, '2026-11-21T12:00:00.000Z', 'x', '{}')",
                (ORG, WG, TASK, E4),
            )
        before = len(refetches(k))
        listed = await k.ok(reader, "list_tasks")
        assert [row["title"] for row in listed["tasks"] if row["id"] == TASK] == [""]
        assert not any("kinds=task.meta" in target for target in refetches(k)[before:])

    run(rig, body)


def test_a_withdrawn_prompt_stays_out_of_the_chat_after_the_wipe(rig: Rig) -> None:
    """The wipe deletes the task's `prompt_withdrawal` rows; the digest of each withdrawn event ID it keeps with the
    mark (never the ID) keeps the prompt out of the refetched chat, and so does a withdrawal made after the wipe."""

    async def body(k: RKit) -> None:
        reader = await k.session(1, task=TASK_B)
        k.hub.tasks = [task_row(TASK, state="closed"), task_row(TASK_B, n=1)]
        k.events.prompt(TASK, "kept")  # 1
        withdrawn = k.events.prompt(TASK, "withdrawn before the wipe")  # 2
        later = k.events.prompt(TASK, "withdrawn after the wipe")  # 3
        other = k.events.prompt(TASK_B, "another task's withdrawn prompt")  # 4
        await k.pull()
        async with k.env.pool.connection() as conn, conn.transaction():
            for event_id in (withdrawn, other):
                await conn.execute("INSERT INTO runner.prompt_withdrawal (event_id) VALUES (%s)", (event_id,))
        before = await k.ok(reader, "get_task_messages", {"task_id": TASK})
        assert [m["text"] for m in before["messages"]] == ["kept", "withdrawn after the wipe"]

        await wipe_reads(k, TASK)
        async with k.env.pool.connection() as conn:
            cursor = await conn.execute("SELECT event_tag FROM runner.read_refetch_withdrawn")
            tags = [bytes(row[0]) for row in await cursor.fetchall()]
            cursor = await conn.execute("SELECT event_id::text FROM runner.prompt_withdrawal")
            assert [str(row[0]) for row in await cursor.fetchall()] == [other]  # the other task's stays
        assert tags == [projection.withdrawn_tag(withdrawn)]  # only the wiped task's, by digest
        assert len(tags[0]) == 32
        assert withdrawn.encode() not in tags[0]

        after = await k.ok(reader, "get_task_messages", {"task_id": TASK})
        assert after == before
        assert refetches(k)
        # a withdrawal after the wipe (`prompt_withdrawal` names the refetched prompt) keeps it out as well
        async with k.env.pool.connection() as conn, conn.transaction():
            await conn.execute("INSERT INTO runner.prompt_withdrawal (event_id) VALUES (%s)", (later,))
        again = await k.ok(reader, "get_task_messages", {"task_id": TASK})
        assert [m["text"] for m in again["messages"]] == ["kept"]

    run(rig, body)


def test_a_hub_that_cannot_be_reached_refuses_the_read_of_a_wiped_task(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        reader = await k.session(1, task=TASK_B)
        k.hub.tasks = [task_row(TASK, state="closed"), task_row(TASK_B, n=1)]
        k.events.prompt(TASK, "Please fix the login.")
        await k.pull()
        await wipe_reads(k, TASK)
        client = k.env.sync.client
        send = client.request

        async def request(method: str, target: str, body: object | None = None) -> dict[str, object]:
            if "kinds=" in target:
                raise HubTransportError("hub_unreachable")
            return await send(method, target, body)

        client.request = request  # type: ignore[method-assign]
        assert await k.error(reader, "get_task_messages", {"task_id": TASK}) == "unavailable"
        assert f"runner.queries refetch_failed scope={WG} error=HubTransportError\n" in k.env.log()

    run(rig, body)


def test_the_hub_is_asked_page_by_page_up_to_the_mark(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pages until the mark; a later event of the task (it reaches the device by the inbox) and another task's events
    and kinds are left out; an answer that does not move ends the read; at most `PAGES_MAX` pages."""

    async def body(k: RKit) -> None:
        k.events.prompt(TASK, "one")  # 1
        k.events.prompt(TASK_B, "other task")  # 2
        k.events.title(TASK, "a title, not a chat item")  # 3
        k.events.prompt(TASK, "two")  # 4
        await k.pull()
        await wipe_reads(k, TASK)
        k.events.prompt(TASK, "after the wipe")  # 5: beyond the mark
        context = k.env.context
        kinds = projection.MESSAGE_KINDS
        found = await refetch.fetch(context, org_id=ORG, scope_id=WG, task_id=TASK, kinds=kinds)
        assert [row.scope_seq for row in found] == [1, 4]
        assert len(refetches(k)) == 1  # one page; the event beyond the mark ends it
        assert await refetch.fetch(context, org_id=ORG, scope_id=WG, task_id=TASK, kinds=kinds, after=4) == []
        assert len(refetches(k)) == 1  # nothing left before the mark: no request
        k.env.world.pull_page = 1
        found = await refetch.fetch(context, org_id=ORG, scope_id=WG, task_id=TASK, kinds=kinds)
        assert [row.scope_seq for row in found] == [1, 4]
        # one event a page, up to the mark (the hub leaves out other tasks, `task`, and other kinds)
        assert len(refetches(k)) == 3
        # the hub still has more after `PAGES_MAX` pages: the read is refused, never answered with a part of the chat
        monkeypatch.setattr(refetch, "PAGES_MAX", 1)
        with pytest.raises(ReadRefused) as refused:
            await refetch.fetch(context, org_id=ORG, scope_id=WG, task_id=TASK, kinds=kinds)
        assert refused.value is device_api.HUB_UNAVAILABLE
        assert len(refetches(k)) == 4
        assert f"runner.queries refetch_cut scope={WG} pages=1\n" in k.env.log()
        monkeypatch.setattr(refetch, "PAGES_MAX", 4000)
        # a hub that answers only what was not asked (another scope, an old position) ends the read
        client = k.env.sync.client
        send = client.request
        stale = {
            "events": [
                {"scope_id": WG_ONE, "scope_seq": 9, "received_at": "2026-11-21T12:00:00.000Z", "event": {}},
                {"scope_id": WG, "scope_seq": 0 + 1, "received_at": "2026-11-21T12:00:00.000Z", "event": {}},
            ],
            "more": True,
        }

        async def request(method: str, target: str, body: object | None = None) -> dict[str, object]:
            if "kinds=" in target:
                return stale
            return await send(method, target, body)

        client.request = request  # type: ignore[method-assign]
        assert await refetch.fetch(context, org_id=ORG, scope_id=WG, task_id=TASK, kinds=kinds, after=1) == []

    run(rig, body)


def test_only_verified_events_of_the_task_are_kept(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        k.events.prompt(TASK, "verified")
        await k.pull()
        book = book_for(k.env.context)
        [(seq, sealed)] = k.env.world.events[WG]
        item = _Item(WG, seq, "2026-11-21T12:00:00.000Z", sealed)
        header = sealed["header"]
        kinds = projection.MESSAGE_KINDS

        def check(event: object, *, org_id: str = ORG, received_at: str = item.received_at) -> projection.Stored | None:
            found = _Item(WG, seq, received_at, event)
            return refetch.verified(book, found, org_id=org_id, scope_id=WG, task_id=TASK, kinds=kinds)

        kept = check(sealed)
        assert isinstance(kept, projection.Stored)
        assert (kept.event_id, kept.kind, kept.task_id, kept.ref, kept.received_at) == (
            header["id"],
            "prompt",
            TASK,
            None,
            "2026-11-21T12:00:00.000Z",
        )
        late = check(sealed, received_at="not a time")
        assert late is not None
        assert late.received_at == header["ts"]
        assert check({"header": "no header"}) is None
        assert check({**sealed, "header": {**header, "scope_id": WG_ONE}}) is None  # another scope
        assert check({**sealed, "header": {**header, "task": TASK_B}}) is None  # another task
        assert refetch.verified(book, item, org_id=ORG, scope_id=WG, task_id=TASK, kinds=("task.meta",)) is None
        assert check({**sealed, "header": {**header, "lh": 10**6}}) is None  # beyond the verified log
        assert check({**sealed, "header": {**header, "ts": "2026-11-21T13:00:00.000Z"}}) is None  # signature broken
        assert check({**sealed, "header": {**header, "org": OTHER_ORG}}, org_id=OTHER_ORG) is None  # no log
        assert item.event is sealed

    run(rig, body)


def test_the_marks_of_a_wipe(rig: Rig) -> None:
    """One mark per workgroup scope with read or profile events of the task; a scope with only a title is asked from
    the start for the title only; a second wipe widens the mark; a task without events leaves none."""

    async def body(k: RKit) -> None:
        k.events.prompt(TASK, "chat")  # WG 1
        k.events.title(TASK, "title only", wg=WG_ONE)  # WG_ONE 1
        k.events.prompt(TASK_B, "later")  # WG 2
        await k.pull()
        async with k.env.pool.connection() as conn, conn.transaction():
            assert await refetch.mark(conn, "01930004-0000-7000-8000-000000000099") == 0
            assert await refetch.mark(conn, TASK) == 2
            assert await refetch.marked(conn, WG, TASK) == refetch.Mark(0, 2)
            assert await refetch.marked(conn, WG_ONE, TASK) == refetch.Mark(1, 1, title_seq=1)
            await conn.execute("UPDATE runner.read_refetch SET from_seq = 1, upto_seq = 1 WHERE scope_id = %s", (WG,))
            assert await refetch.mark(conn, TASK) == 2
            assert await refetch.marked(conn, WG, TASK) == refetch.Mark(0, 2)
            assert await refetch.marked(conn, WG, TASK_B) is None
        assert refetch.tag(TASK) != refetch.tag(TASK_B)
        assert len(refetch.tag(TASK)) == 32
        # a title of a marked scope without a task.meta at the hub: none
        title = await refetch.latest_name(k.env.context, org_id=ORG, wg_id=WG, task_id=TASK, kind=refetch.TITLE)
        assert title is None
        assert await refetch.latest_name(k.env.context, org_id=ORG, wg_id=WG_ONE, task_id=TASK, kind=refetch.TITLE) == (
            "title only"
        )
        # a task without a mark: none, no request
        assert (
            await refetch.latest_name(k.env.context, org_id=ORG, wg_id=WG, task_id=TASK_B, kind=refetch.TITLE) is None
        )
        assert len(refetches(k)) == 1

    run(rig, body)


def test_a_name_of_a_wiped_task_costs_one_request(rig: Rig) -> None:
    """The mark keeps the position of the task's kept title and agent name: a read asks the hub for exactly that event,
    one request per name, never the scope from its start; a name kept without a position is chosen from the whole
    scope; a name the device never kept costs no request."""

    async def body(k: RKit) -> None:
        k.events.prompt(TASK, "chat")  # 1
        k.events.title(TASK, "Fix the login")  # 2
        k.events.prompt(TASK_B, "another task")  # 3
        k.events.add("alice", "task.agent_name", {"name": "Login doctor"}, task=TASK)  # 4
        k.events.prompt(TASK_B, "later")  # 5
        await k.pull()
        await wipe_reads(k, TASK)
        async with k.env.pool.connection() as conn:
            assert await refetch.marked(conn, WG, TASK) == refetch.Mark(0, 5, title_seq=2, agent_name_seq=4)
        context = k.env.context

        async def name(kind: str) -> str | None:
            return await refetch.latest_name(context, org_id=ORG, wg_id=WG, task_id=TASK, kind=kind)

        assert await name(refetch.TITLE) == "Fix the login"
        assert len(refetches(k)) == 1
        assert refetches(k)[-1].endswith(f"cursor={WG}:1&kinds=task.meta&limit=1&task={TASK}")
        assert await name(refetch.AGENT_NAME) == "Login doctor"
        assert len(refetches(k)) == 2
        assert refetches(k)[-1].endswith(f"cursor={WG}:3&kinds=task.agent_name&limit=1&task={TASK}")
        # a title kept without its position: the whole scope up to the mark
        async with k.env.pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE runner.read_refetch SET title_seq = 0, agent_name_seq = NULL")
        assert await name(refetch.TITLE) == "Fix the login"
        assert refetches(k)[-1].endswith(f"cursor={WG}:0&kinds=task.meta&limit={refetch.PAGE_LIMIT}&task={TASK}")
        # an agent name the device never kept: none, no request
        before = len(refetches(k))
        assert await name(refetch.AGENT_NAME) is None
        assert len(refetches(k)) == before
        # the hub no longer answers the kept event: none
        async with k.env.pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE runner.read_refetch SET title_seq = 3")
        assert await name(refetch.TITLE) is None
        assert len(refetches(k)) == before + 1

    run(rig, body)


def test_a_device_that_is_not_enrolled_asks_nothing() -> None:
    async def main() -> tuple[list[Any], str | None]:
        context = SimpleNamespace(identity=None)
        found = await refetch.fetch(context, org_id=ORG, scope_id=WG, task_id=TASK, kinds=projection.MESSAGE_KINDS)
        name = await refetch.latest_name(context, org_id=ORG, wg_id=WG, task_id=TASK, kind=refetch.TITLE)
        return found, name

    assert asyncio.run(main()) == ([], None)


def test_the_refusals_are_those_of_the_device_reads() -> None:
    """A refetch refuses with the device reads' own refusals (`device_api`), no text of its own."""
    assert not hasattr(refetch, "UNAVAILABLE")
    assert device_api.HUB_UNAVAILABLE.error == device_api.HUB_INVALID.error == "unavailable"
