"""U-RUN-telegram-signin: the device request `telegram.signin` (ADR-4749 section 4, D15; ADR-904 stage S2b).

- phase one asks Telegram for the code on a client the device keeps connected; the code and, for an account with one,
  the two-step password arrive as follow-ups of the root's sender, and the signed-in account's fields come back with
  the tool's note;
- an agent with a session's access is answered `forbidden`; a follow-up of another sender is left unanswered; a hub
  that no longer serves the request ends the sign-in before Telegram is asked; a device without the client library
  says so;
- no phone number, code, password, app secret or session is in a journal line.

Against the handler with the flow of `signin_kit`, the MTProto double of `agent_doubles` and the real client
library."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Coroutine, Iterator
from typing import Any

import pytest
from telethon.crypto import rsa

from agent_doubles.mtproto.double import MtprotoDouble
from agent_runner.requests.service import RequestClosed
from agent_runner.vaultuse import requests, telegramform
from tests.platform.runner.mail.signin_kit import OTHER, SCHEMAS, Flow

KIND = "telegram.signin"
PHONE = "+99966000001"
CODE = "24680"
GUARDED = "+99966000002"
GUARDED_CODE = "13579"
PASSWORD = "PASSWORDCANARY horse battery"
NOTE = {"id": "0190f000-0000-7000-8000-0000000000c1"}
IDS = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
"""The IDs of a journal line, which may hold the digits of a code by chance."""


@pytest.fixture
def double(monkeypatch: pytest.MonkeyPatch) -> Iterator[MtprotoDouble]:
    with MtprotoDouble() as started:
        rsa.add_key(started.rsa_public_pem(), old=False)
        monkeypatch.setattr(requests, "DATA_CENTRE", (started.dc_id, started.host, started.port))
        started.add_account(user_id=4242, first_name="Alice", username="alice_example", phone=PHONE, code=CODE)
        started.add_account(user_id=4343, first_name="Carol", phone=GUARDED, code=GUARDED_CODE, password=PASSWORD)
        yield started


def root(double: MtprotoDouble, **fields: Any) -> dict[str, Any]:
    body = {"api_id": str(double.api_id), "api_hash": double.api_hash, "phone": PHONE, "item": dict(NOTE)}
    return {**body, **fields}


def run(body: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(body())


def quiet(flow: Flow, double: MtprotoDouble) -> None:
    """No value of the sign-in is in a journal line of the handler."""
    journal = IDS.sub("", flow.journal())
    for value in (double.api_hash, PHONE, GUARDED, CODE, GUARDED_CODE, PASSWORD, "11111"):
        assert value not in journal
    for answer, _final, _to in flow.answers:
        session = answer.get("fields", {}).get("session")
        assert session is None or session not in journal


async def asked(flow: Flow) -> asyncio.Task[None]:
    """The handler after phase one: Telegram sent the code and the device waits for it."""
    task = asyncio.create_task(requests.telegram_signin(flow))
    assert await flow.answered(1) == {"step": "code"}
    return task


def test_the_code_signs_the_account_in_and_the_journal_holds_no_value(double: MtprotoDouble) -> None:
    async def body() -> None:
        flow = Flow(KIND, root(double))
        assert SCHEMAS.errors("requests/telegram.signin.request.json", flow.body) == []
        task = await asked(flow)
        assert flow.confirmed == [None]  # the hub is asked once more before Telegram sends a code
        assert "auth.signIn" not in double.journal()
        follow = flow.follow({"code": CODE})
        await task
        done, final, to = flow.answers[1]
        assert (done["step"], final, to, len(flow.answers)) == ("done", True, follow, 2)
        assert (done["fields"]["api_id"], done["fields"]["api_hash"]) == (str(double.api_id), double.api_hash)
        assert telegramform.session_address(done["fields"]["session"]) == double.host
        assert done["item"] == NOTE
        assert flow.confirmed == [None, follow]
        assert flow.journal().splitlines() == [
            f"runner.telegram_signin code request_id={flow.id}",
            f"runner.telegram_signin done request_id={flow.id}",
        ]
        quiet(flow, double)
        assert all(name in double.journal() for name in ("auth.sendCode", "auth.signIn"))

    run(body)


def test_an_account_with_a_two_step_password_takes_a_third_phase(double: MtprotoDouble) -> None:
    async def body() -> None:
        flow = Flow(KIND, root(double, phone=GUARDED))
        task = await asked(flow)
        first = flow.follow({"code": GUARDED_CODE})
        assert await flow.answered(2) == {"step": "password"}
        assert flow.answers[1][1:] == (False, first)
        second = flow.follow({"password": PASSWORD})
        await task
        done, final, to = flow.answers[2]
        assert (done["step"], final, to) == ("done", True, second)
        assert telegramform.session_address(done["fields"]["session"]) == double.host
        assert flow.confirmed == [None, first, second]
        assert "auth.checkPassword" in double.journal()
        quiet(flow, double)

    run(body)


def test_a_code_or_password_telegram_refuses_ends_the_sign_in(double: MtprotoDouble) -> None:
    async def body() -> None:
        flow = Flow(KIND, root(double))
        task = await asked(flow)
        follow = flow.follow({"code": "11111"})
        await task
        assert flow.answers[1:] == [({"step": "failed", "code": "code_invalid", "reason": "code"}, True, follow)]
        quiet(flow, double)
        flow = Flow(KIND, root(double, phone=GUARDED))
        task = await asked(flow)
        flow.follow({"code": GUARDED_CODE})
        await flow.answered(2)
        second = flow.follow({"password": "wrong"})
        await task
        assert flow.answers[2:] == [({"step": "failed", "code": "code_invalid", "reason": "password"}, True, second)]
        assert f"runner.telegram_signin failed code=code_invalid reason=password request_id={flow.id}" in flow.journal()
        quiet(flow, double)

    run(body)


def test_telegrams_refusal_of_the_code_request_is_named(double: MtprotoDouble) -> None:
    async def body() -> None:
        cases: list[tuple[dict[str, Any], str]] = [
            ({"phone": "+99966000099"}, "phone"),
            ({"api_hash": "f" * 32}, "app"),
        ]
        for fields, reason in cases:
            flow = Flow(KIND, root(double, **fields))
            await requests.telegram_signin(flow)
            assert flow.answers == [({"step": "failed", "code": "upstream_error", "reason": reason}, True, None)]
            quiet(flow, double)
        double.fail("auth.sendCode", "FLOOD_WAIT_60", 420)
        flow = Flow(KIND, root(double))
        await requests.telegram_signin(flow)
        assert flow.answers == [({"step": "failed", "code": "upstream_error", "reason": "flood"}, True, None)]
        double.fail("auth.signIn", "PHONE_NUMBER_FLOOD", 400)
        flow = Flow(KIND, root(double))
        task = await asked(flow)
        follow = flow.follow({"code": CODE})
        await task
        assert flow.answers[1:] == [({"step": "failed", "code": "upstream_error", "reason": "refused"}, True, follow)]
        double.refuse_connections(True)
        flow = Flow(KIND, root(double))
        await requests.telegram_signin(flow)
        unreachable = {"step": "failed", "code": "upstream_unreachable", "reason": "unreachable"}
        assert flow.answers == [(unreachable, True, None)]
        quiet(flow, double)

    run(body)


def test_a_follow_up_out_of_form_or_out_of_turn_ends_the_sign_in(double: MtprotoDouble) -> None:
    async def body() -> None:
        for answer in ({"password": PASSWORD}, {"code": "12"}, {"code": CODE, "password": PASSWORD}, {"code": 24680}):
            flow = Flow(KIND, root(double))
            task = await asked(flow)
            follow = flow.follow(answer)
            await task
            failed = {"step": "failed", "code": "upstream_error", "reason": "request"}
            assert flow.answers[1:] == [(failed, True, follow)], answer
            assert flow.confirmed == [None]
            quiet(flow, double)
        assert "auth.signIn" not in double.journal()

    run(body)


def test_a_root_out_of_form_asks_telegram_nothing(double: MtprotoDouble) -> None:
    async def body() -> None:
        bodies = [
            root(double, phone="0041791234567"),
            root(double, api_id="x"),
            root(double, api_hash="short"),
            root(double, item="telegram"),
            root(double, code=CODE),
            {name: value for name, value in root(double).items() if name != "item"},
        ]
        for request_body in bodies:
            flow = Flow(KIND, request_body)
            await requests.telegram_signin(flow)
            assert flow.answers == [({"step": "failed", "code": "upstream_error", "reason": "request"}, True, None)]
            assert flow.confirmed == []
        assert double.journal() == []

    run(body)


def test_an_agent_with_a_sessions_access_is_served_nothing(double: MtprotoDouble) -> None:
    async def body() -> None:
        flow = Flow(KIND, root(double), session_agent=True)
        await requests.telegram_signin(flow)
        assert flow.answers == [({"step": "failed", "code": "forbidden"}, True, None)]
        assert flow.journal() == f"runner.telegram_signin refused reason=session_agent request_id={flow.id}\n"
        assert double.journal() == []

    run(body)


def test_only_the_sender_of_the_root_answers_telegram(double: MtprotoDouble) -> None:
    async def body() -> None:
        flow = Flow(KIND, root(double))
        task = await asked(flow)
        foreign = flow.follow({"code": "11111"}, sender=OTHER)
        follow = flow.follow({"code": CODE})
        await task
        assert [to for _body, _final, to in flow.answers] == [None, follow]
        assert flow.answers[-1][0]["step"] == "done"
        assert f"follow_ignored follow_id={foreign} request_id={flow.id}" in flow.journal()
        assert double.journal().count("auth.signIn") == 1

    run(body)


def test_a_request_the_hub_no_longer_serves_asks_telegram_nothing(double: MtprotoDouble) -> None:
    """The agent was revoked (ADR-4880): the hub's answer to `Flow.confirm` ends the sign-in before the code request,
    and before the sign-in when it came after the code was sent."""

    async def body() -> None:
        flow = Flow(KIND, root(double))
        flow.closed = True
        with pytest.raises(RequestClosed):
            await requests.telegram_signin(flow)
        assert (flow.answers, double.journal()) == ([], [])
        flow = Flow(KIND, root(double))
        task = await asked(flow)
        flow.closed = True
        flow.follow({"code": CODE})
        with pytest.raises(RequestClosed):
            await task
        assert len(flow.answers) == 1
        assert "auth.signIn" not in double.journal()

    run(body)


def test_nothing_in_time_ends_the_sign_in(double: MtprotoDouble) -> None:
    async def body() -> None:
        flow = Flow(KIND, root(double), lifetime=requests.MARGIN_S + 0.05)
        task = await asked(flow)
        await task
        assert flow.answers[1:] == [({"step": "failed", "code": "timeout", "reason": "timeout"}, True, None)]

    run(body)


def test_a_device_without_the_client_library_says_so(double: MtprotoDouble, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body() -> None:
        def missing() -> Any:
            raise requests.Unavailable

        monkeypatch.setattr(requests, "library", missing)
        flow = Flow(KIND, root(double))
        await requests.telegram_signin(flow)
        failed = {"step": "failed", "code": "flow_unavailable", "reason": "library_missing"}
        assert flow.answers == [(failed, True, None)]
        assert flow.confirmed == []
        assert double.journal() == []
        quiet(flow, double)

    run(body)


def test_the_library_is_loaded_only_when_a_sign_in_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """`library()` is `Unavailable` where the client library cannot be imported; the handler's module loads all the
    same."""
    import builtins  # noqa: PLC0415 - only this test replaces the import

    real = builtins.__import__

    def without(name: str, *args: Any, **more: Any) -> Any:
        if name == "telethon" or name.startswith("telethon."):
            raise ImportError(name)
        return real(name, *args, **more)

    monkeypatch.setattr(builtins, "__import__", without)
    with pytest.raises(requests.Unavailable):
        requests.library()
    assert list(requests.HANDLERS.items()) == [(KIND, requests.telegram_signin)]
