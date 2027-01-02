"""U-RUN-model (ADR-818 section 5, ADR-1882 amendment of 2026-12-23): a child whose request named one model while the
hub decided its access for another - the Review 2 fallback, which puts the base's `review2_model` in place of a
preferred model it cannot use - starts on the hub's model, over real credential records and the session start of
RUN-04 (`Starter`).

The request names `gpt-6.3-astra`, the registration answer names `child_model` `claude-fable-5-2` and orders the
owner's Claude subscription. The child is built the way `Subagents.start_child` builds it (`child_desired`) and
started by the real start: it runs `claude-fable-5-2` on the subscription, and the runner's own check refuses nothing.
Before the fix the request's model won, the subscription's catalog does not serve it, and every order of the
fallback was refused `model_not_served` - which is what still happens to a child of an older hub, whose answer has no
`child_model`. An answer that names no model starts the child on its program's default (rule E-76, ADR-1027 amendment of
2026-12-29).
"""

from __future__ import annotations

from typing import Any

from agent_runner.model import orders
from agent_runner.model.orders import Order
from agent_runner.sessions.start import Starter
from agent_runner.subagents.controller import child_desired

from ..sessions.kit import WG, named_for, session_id
from .kit import Env, Kit, credentials, model_kit, store_record, subscription_body
from .test_access import run, start

OWN = Order(1, "subscription", "own")
PREFERRED = "gpt-6.3-astra"
"""The preferred Review 2 model the request asks for (the second program's)."""
BASE = "claude-fable-5-2"
"""The base's `review2_model` the hub falls back to (`child_model` of the registration answer)."""


def creates(found: Kit) -> list[dict[str, Any]]:
    return [value for name, value in found.guest.calls if name == "create_session"]


async def parent_of(found: Kit) -> Any:
    """A main session running on the owner's Claude subscription: the parent of the reviewer."""
    assert (await start(found, 1, access=OWN, model_id_pref="claude-opus-5-5")).started
    return await found.stored(session_id(1))


def test_a_child_starts_on_the_model_the_hub_decided_not_on_the_requested_one(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        store_record(env, "claude_subscription", subscription_body())
        found = await model_kit(env)
        parent = await parent_of(found)
        decided = orders.ChildModel(BASE, True)
        child = child_desired(parent, session_id(2), PREFERRED, OWN, decided, vm=named_for(WG))
        assert (child.model_id_pref, child.model_required) == (BASE, True)
        report = await Starter(found.session_env).start(child)
        assert report.started, found.lines
        created = creates(found)[-1]
        assert created["session_id"] == session_id(2)
        assert created["model"]["model_id"] == BASE
        (_parent, (sid, credential)) = credentials(found)
        assert (sid, credential["access"]) == (session_id(2), "subscription")
        stored = await found.stored(session_id(2))
        assert (stored.model_access, stored.model_id, stored.state) == ("subscription", BASE, "agent_starting")
        # the runner's own check refused no order: no `runner_refused` limit on the healthy subscription
        assert await found.of_kind("access_refused") == []
        assert "order_refused" not in "\n".join(found.lines)

    run(store_dsn, body)


def test_only_an_older_hubs_answer_leaves_the_requested_model_to_count(store_dsn: str) -> None:
    """An answer without `child_model` (an older hub, which decides no model) leaves the request's model to count as a
    required model: the subscription does not serve `gpt-6.3-astra`, so the order is refused `model_not_served`. One
    whose `child_model` names no model is the hub's decision (rule E-76, ADR-1027 amendment of 2026-12-29): the
    child starts on its program's default, neither on the requested model nor on its parent's."""

    async def body(env: Env) -> None:
        store_record(env, "claude_subscription", subscription_body())
        found = await model_kit(env)
        parent = await parent_of(found)
        older = child_desired(parent, session_id(2), PREFERRED, OWN, None, vm=named_for(WG))
        assert (older.model_id_pref, older.model_required) == (PREFERRED, True)
        report = await Starter(found.session_env).start(older)
        assert (report.started, report.reason) == (False, "model_access_unavailable")
        refused = [{"session_id": session_id(2), "seq": 1, "reason": "model_not_served"}]
        assert await found.of_kind("access_refused") == refused
        for n, asked in ((3, PREFERRED), (4, None)):
            child = child_desired(parent, session_id(n), asked, OWN, orders.ChildModel(None, False), vm=named_for(WG))
            assert (child.model_id_pref, child.model_required) == (None, False)
            assert (await Starter(found.session_env).start(child)).started, found.lines
        assert await found.of_kind("access_refused") == refused
        assert [c["model"]["model_id"] for c in creates(found)][1:] == [None, None]

    run(store_dsn, body)


def test_a_request_equal_to_the_decided_model_and_one_without_a_model_start_as_before(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        store_record(env, "claude_subscription", subscription_body())
        found = await model_kit(env)
        parent = await parent_of(found)
        same = child_desired(parent, session_id(2), BASE, OWN, orders.ChildModel(BASE, True), vm=named_for(WG))
        assert (same.model_id_pref, same.model_required) == (BASE, True)
        # no model of its own: the model the hub decided (here the task's, required), as before
        plain = child_desired(parent, session_id(3), None, OWN, orders.ChildModel(BASE, True), vm=named_for(WG))
        assert (plain.model_id_pref, plain.model_required) == (BASE, True)
        # neither a request nor a decided model: the parent's model as a preference, as before
        bare = child_desired(parent, session_id(4), None, OWN, None, vm=named_for(WG))
        assert (bare.model_id_pref, bare.model_required) == (parent.model_id, False)
        for child in (same, plain):
            assert (await Starter(found.session_env).start(child)).started, found.lines
        assert [c["model"]["model_id"] for c in creates(found)][1:] == [BASE, BASE]
        assert await found.of_kind("access_refused") == []

    run(store_dsn, body)
