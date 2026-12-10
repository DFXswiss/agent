"""U-RUN-mail, end to end (KONZEPT E-72, ADR-636): a turn typed into a session's pane reads a released mailbox through
the real path - the guest's journal (`prompt_accepted` of a typed turn while bob's window is paired with `write`, then
`operation.request`), the pipeline's checks, the hub's registration and the real `mail.find` executor against the mail
double - like a prompt of the task, and the registration names bob."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

from agent_doubles.mail.double import MailDouble
from agent_runner.crypto.ids import uuid7
from agent_runner.mail.executors import EXECUTORS
from agent_runner.orgs.db import session as orgs_session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.terminal import attached
from tests.platform.runner.credentials.kit import BOB, ck, make_record

from ..operations.kit import setup
from ..operations.test_typed_turn import Typed
from ..reconcile.rig import Rig, standard_world
from ..sessions.kit import OWNER, WG
from .kit import PASSWORD, mailbox_body

SENDER = "Sign-in <no-reply@mail.example.com>"


def test_a_typed_turn_reads_a_released_mailbox_through_the_real_executor(
    store_dsn: str, mail: Callable[[], MailDouble]
) -> None:
    double = mail()
    double.add_account("turn@example.org", PASSWORD)
    double.deliver({"to": "turn@example.org", "from": SENDER, "subject": "Code", "text": "Code 654321"})
    record_id = uuid7()
    record = make_record(
        mailbox_body(double, "turn@example.org", name="turn", wgs=[WG]),
        owner=OWNER,
        kind="mailbox",
        record_id=record_id,
    )
    asked: list[str] = []

    async def main() -> None:
        async with Rig(store_dsn).env(standard_world()) as env:
            original = env.hub.route

            def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
                split = urlsplit(target)
                if method == "GET" and split.path == "/v1/device/mailboxes":
                    asked.append(parse_qs(split.query)["wg_id"][0])
                    item = {"id": record_id, "owner_id": OWNER, "primary": False, "record": record}
                    return 200, {"mailboxes": [item]}
                answer: tuple[int, dict[str, Any]] = original(method, target, body)
                return answer

            env.hub.route = route  # type: ignore[method-assign]
            kit = await setup(env, executors=EXECUTORS)
            async with orgs_session(env.pool) as conn:
                await store_scope_key(conn, env.sync.storage_key, ("cred", OWNER, 1), ck(), source="wrap")
            typed = Typed(kit, await kit.session(actor=None))
            with attached.writing(typed.sid, BOB):  # bob's window, paired with `write` by the hub
                await typed.typed()
                found = await typed.run("mail.find", {"mailbox": "turn", "body": True, "limit": 1})
            assert (found.state, found.actor_id) == ("succeeded", BOB), found.answer
            assert found.result is not None
            assert found.result["mailbox"] == {"id": record_id, "name": "turn", "email": "turn@example.org"}
            assert found.result["messages"][0]["text"] == "Code 654321"
            assert kit.hub.requests[-1]["triggered_by"] == BOB
            assert PASSWORD not in env.log()

    asyncio.run(main())
    assert asked == [WG]
