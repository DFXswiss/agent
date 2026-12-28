"""U-RUN-model (ADR-538 as amended on 2026-12-27): a token file is released for nobody, so a session whose gateway still
holds one loses it at once - also on a restarted daemon that has no pool and whose desired state carries no list of
shared subscriptions, and for a subagent whose order waits."""

from __future__ import annotations

import time
from typing import Any, cast

import pytest

from agent_runner.model import gateways, operator, orders
from agent_runner.sessions.records import time_text

from ..credentials.kit import Env
from ..credentials.subscription_kit import SubscriptionHub
from .test_operator_shared import SID, WAITS, holding, renewing, run

FILE = "max-01"
SHARED = "sub-01930005-0000-7000-8000-0000000000a1"


@pytest.mark.parametrize("path", ["renewal", "waiting"])
@pytest.mark.parametrize("held", ["entry", "unknown"])
@pytest.mark.parametrize(
    ("name", "expected"), [(FILE, gateways.ENDED), (SHARED, gateways.KEEP)], ids=["file", "shared"]
)
def test_a_restarted_daemon_without_a_list_withdraws_a_held_token_file(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, path: str, held: str, name: str, expected: str
) -> None:
    """On a fresh daemon and the real store: the session's row holds the entry (`entry`), or its holder is not known
    and the store binds it to the entry (`unknown`); the desired state carries no list. A token file is taken away on
    both paths (`ENDED`), its name never logged; a shared subscription stays, since nothing says its release ended
    (`KEEP`). Red before: no pool could be made, so the token file was kept as well."""

    async def body(env: Env, _hub: SubscriptionHub) -> None:
        context = env.context
        given = {**WAITS, "wait": {"until": time_text(time.time() + 3600), "dfx_choice": False}}
        entry = {"session_id": SID, "access": given} if path == "waiting" else {"session_id": SID}
        senv = renewing(monkeypatch, context, [], entry)
        senv.desired = {"subscriptions": {"api": 6}, "sessions": [entry]}  # no list at all
        session = await holding(env, "entry:" + name if held == "entry" else None, depth=int(path == "waiting"))
        if held == "unknown":
            async with env.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.operator_binding (session_id, file_name) VALUES (%s, %s)", (SID, name)
                )
        assert operator.pool_for(context) is None  # restarted
        found: Any
        if path == "waiting":
            found = await gateways._without_access(cast(Any, senv), session, orders.parse(given))
        else:
            found = await gateways._subscription_target(cast(Any, senv), session, None)
        assert found == expected
        assert operator.pool_for(context) is None
        log = context.log.getvalue()
        assert (f"shared_release_ended session_id={SID} file=token_file" in log) == (name == FILE)
        assert FILE not in log

    run(store_dsn, body)
