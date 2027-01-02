"""The device request `kas.call`: one call of the mail provider's KAS API for a sender whose computer reaches the hub
alone (ADR-5505; `contracts/requests/kas.call.request.json`, `kas.call.response.json`).

`subscriptions mailbox --from-kas` of the agent tool calls the provider from the computer it runs on. Inside a session
that computer is the guest, which reaches the hub alone, so the tool seals each call to the device that checks the
mailboxes of the same command (`mailbox.check`) and this handler makes it:

- `mail_accounts`: `get_mailaccounts`; the answer names every mail account with its login, its addresses and its
  `webmail_autologin`, and nothing else of the provider's answer;
- `set_password`: `update_mailaccount` with the mail account's login, the new password and its `webmail_autologin` as
  the sender read it, so no other setting changes.

The client of the provider's API is the tool's own (`agent_platform.kas`): one client, so the person's computer and
the device send the same calls. The device carries the call out and nothing else: who may send the request the hub
decided when it stored it (`agent_hub.requests.store`), and directly before the call the device asks the hub once more
whether it still serves the request (`Flow.confirm`), so a request of an agent revoked meanwhile changes nothing at the
provider. A hub that gives no answer to that question refused nobody: nothing is sent to the provider either, and the
answer is the failure `upstream_unreachable`.

The KAS login, its password and the new mailbox password come sealed in the request and exist here only in memory for
the one call: they are never stored, never written to a log and never part of an answer. A refusal of the provider and
a provider that cannot be reached are the answer `fault` with the client's code (`unreachable` for the latter), never a
failure of the request; `delay` is the time the provider asks to wait before the next call of the same login, which
the sender keeps, since every request is a call of its own here.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from agent_platform import kas
from agent_runner.requests.service import UNREACHABLE, Flow, RequestClosed

KIND = "kas.call"
ACCOUNTS, SET = "mail_accounts", "set_password"
LOGIN_RE = re.compile(r"[a-z0-9]{1,32}")
MAIL_PASSWORD_RE = re.compile(r"[A-Za-z0-9]{10,30}")
MAX_ACCOUNTS = 2000
MAX_ADDRESSES = 200
"""The bounds of the answer's lists (`kas.call.response.json`): a longer list does not fit one sealed response."""
FIELDS = {
    ACCOUNTS: frozenset({"action", "login", "password"}),
    SET: frozenset({"action", "login", "password", "mail_login", "mail_password", "autologin"}),
}


def _text(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def formed(body: dict[str, Any]) -> bool:
    """Whether `body` is a request of the contract: a known action with exactly its fields, each of its form."""
    fields = FIELDS.get(str(body.get("action")))
    password = body.get("password")
    if fields is None or set(body) != fields or not _text(body["login"], LOGIN_RE):
        return False
    if not isinstance(password, str) or not 1 <= len(password) <= 1024:
        return False
    if body["action"] == ACCOUNTS:
        return True
    return (
        _text(body["mail_login"], LOGIN_RE)
        and _text(body["mail_password"], MAIL_PASSWORD_RE)
        and body["autologin"] in kas.AUTOLOGIN
    )


def _pause(account: kas.Kas) -> float:
    """The seconds the provider asks to wait before the next call of the login, as the client kept them."""
    return round(min(max(account.next_at - kas.monotonic(), 0.0), kas.MAX_DELAY_S), 3)


def _listed(item: kas.MailAccount) -> dict[str, object]:
    """A mail account as the answer names it: its login, its addresses and its `webmail_autologin`."""
    return {"login": item.login, "addresses": list(item.addresses), "autologin": item.autologin}


def call(body: dict[str, Any]) -> dict[str, object]:
    """The one call of `body` at the provider and its answer (module docstring); it blocks, so the handler runs it in
    a thread. `body` is emptied when the call ended."""
    account = kas.Kas(body["login"], body["password"])
    answer: dict[str, object]
    try:
        if body["action"] == ACCOUNTS:
            listed = account.mail_accounts()
            if len(listed) > MAX_ACCOUNTS or any(len(item.addresses) > MAX_ADDRESSES for item in listed):
                raise kas.KasError("response_invalid")
            answer = {"step": "done", "accounts": [_listed(item) for item in listed]}
        else:
            mail = kas.MailAccount(body["mail_login"], (), body["autologin"])
            account.set_password(mail, body["mail_password"])
            answer = {"step": "done"}
    except kas.KasError as error:
        answer = {"step": "fault", "code": error.code}
    finally:
        account.password = ""
        account.token = None
        body.clear()
    answer["delay"] = _pause(account)
    return answer


async def kas_call(flow: Flow) -> None:
    """The handler of `kas.call` (module docstring)."""
    body = flow.body
    try:
        if not formed(body):
            flow.service.line(f"kas_call request_id={flow.id} refused=format")
            await flow.respond({"step": "failed", "code": "upstream_error"}, final=True)
            return
        # the hub still serves the request: its sender was not revoked since the device fetched it
        try:
            await flow.confirm()
        except RequestClosed as closed:
            if closed.code != UNREACHABLE:
                raise  # the hub serves the request no more and takes no answer to it
            # a hub that gave no answer refused nobody: nothing is sent to the provider, and the sender learns why
            flow.service.line(f"kas_call request_id={flow.id} refused=hub_unanswered")
            await flow.respond({"step": "failed", "code": "upstream_unreachable"}, final=True)
            return
        # a copy, which the call empties itself: also when this task ended before the thread did
        answer = await asyncio.to_thread(call, dict(body))
    finally:
        body.clear()
    flow.service.line(f"kas_call request_id={flow.id} step={answer['step']}")
    await flow.respond(answer, final=True)
