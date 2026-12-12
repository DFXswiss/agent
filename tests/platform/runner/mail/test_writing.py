"""U-RUN-mail writing (ADR-904 stage S2a): `mail.draft`, `mail.send` and `mail.label` on a mailbox released to the
session's workgroup - the hub's decision on every use (rule E-76) with the held send of decision 8, the IMAP and SMTP
mechanics against the mail double over TLS, the failures with their codes and sentences, and the audit row
`mail.write` without content."""

from __future__ import annotations

import asyncio
import imaplib
import json
import smtplib
import ssl
import time
from collections.abc import Awaitable, Callable
from email import message_from_bytes
from typing import Any

import pytest

from agent_doubles.mail.double import MailDouble
from agent_runner.credentials import cache as credential_cache
from agent_runner.mail import executors, mailboxes, reader, rules, writer
from agent_runner.operations.extensions import CheckFailed, OperationFailed
from agent_runner.sync.http import HubTransportError
from tests.platform.runner.credentials.kit import BOB, Env, kit_env

from .kit import PASSWORD, WG, MailboxHub, OpEnv, mailbox_body, operation_context

Body = Callable[[Env, MailboxHub, OpEnv], Awaitable[None]]
OWNER = "office@example.org"
TO, CC, BCC = "alice@example.org", "bob@example.org", "carol@example.org"
MESSAGE = {"to": [TO], "cc": [CC], "bcc": [BCC], "subject": "Notes of the day", "body": "Hello,\nthe notes.\n"}


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck()
            await env.add_ck(BOB)
            await body(env, MailboxHub(env.hub).install(), OpEnv(env))

    asyncio.run(main())


def _double(mail: Callable[[], MailDouble], *, special: bool = True) -> MailDouble:
    double = mail()
    double.add_account(OWNER, PASSWORD, special_folders=special)
    for user in (TO, CC, BCC):
        double.add_account(user, PASSWORD)
    return double


async def _call(
    executor: Callable[..., Awaitable[dict[str, Any]]], env: Env, op_env: OpEnv, params: dict[str, Any]
) -> dict[str, Any]:
    return await executor(operation_context(env, op_env, params))


async def _fails(
    executor: Callable[..., Awaitable[dict[str, Any]]], env: Env, op_env: OpEnv, params: dict[str, Any]
) -> OperationFailed:
    with pytest.raises(OperationFailed) as failed:
        await _call(executor, env, op_env, params)
    return failed.value


def _audit(op_env: OpEnv) -> list[tuple[str, str, int, str]]:
    rows = [row for row in op_env.audits() if row["action"] == "mail.write"]
    return [
        (row["result"], row["detail"]["action"], row["detail"]["recipients"], row["detail"]["result"]) for row in rows
    ]


def _stored(double: MailDouble, user: str, folder: str) -> list[Any]:
    return [
        message_from_bytes(item.raw)
        for account in double.store.accounts()
        if account.user == user
        for item in account.folders[folder].messages
    ]


def test_a_draft_is_stored_in_the_drafts_folder_with_its_bcc(store_dsn: str, mail: Callable[[], MailDouble]) -> None:
    double = _double(mail)

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        record = hub.add(mailbox_body(double, OWNER, name="office", wgs=[WG]))
        found = await _call(executors.draft, env, op_env, {"mailbox": "office", **MESSAGE})
        env.hub.check("ops/mail.draft.result.json", found)
        assert found["mailbox"] == {"id": record, "name": "office", "email": OWNER}
        assert found["drafted"] is True
        [draft] = _stored(double, OWNER, "Drafts")
        assert (draft["From"], draft["To"], draft["Cc"], draft["Bcc"]) == (OWNER, TO, CC, BCC)
        assert draft["Message-ID"] == found["message_id"]
        assert found["message_id"].endswith("@example.org>")
        assert double.store.summary(OWNER, "Drafts")[0]["flags"] == ["\\Draft", "\\Seen"]
        assert next((record_id, use["operation_id"]) for record_id, use in hub.write_uses)[0] == record
        assert _audit(op_env) == [("ok", "draft", 3, "ok")]
        detail = op_env.audits()[0]
        env.hub.check("audit/mail.write.json", detail["detail"])
        text = json.dumps(op_env.audits()) + env.log()
        assert all(secret not in text for secret in (PASSWORD, TO, "Notes of the day", "the notes"))

    run(store_dsn, body)


def test_a_mail_is_sent_without_bcc_and_kept_in_the_sent_folder(store_dsn: str, mail: Callable[[], MailDouble]) -> None:
    double = _double(mail)

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(mailbox_body(double, OWNER, name="office", wgs=[WG], smtp=True))
        params = {"mailbox": "office", **MESSAGE, "cc": [CC, "nobody@example.org"]}
        found = await _call(executors.send, env, op_env, params)
        env.hub.check("ops/mail.send.result.json", found)
        assert (found["recipients"], found["refused"], found["sent_copy"]) == (3, 1, True)
        for user in (TO, CC, BCC):
            [delivered] = _stored(double, user, "INBOX")
            assert delivered["Bcc"] is None
            assert delivered["Subject"] == "Notes of the day"
        [copy] = _stored(double, OWNER, "Sent")
        assert copy["Bcc"] == BCC
        assert copy["Message-ID"] == found["message_id"]
        assert _audit(op_env) == [("ok", "send", 4, "ok")]

    run(store_dsn, body)


def test_a_server_that_keeps_sent_mail_gets_no_copy_and_a_lost_copy_is_named(
    store_dsn: str, mail: Callable[[], MailDouble], monkeypatch: pytest.MonkeyPatch
) -> None:
    double = _double(mail, special=False)

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(mailbox_body(double, OWNER, name="keeps", wgs=[WG], smtp=True, saves_sent=True))
        hub.add(mailbox_body(double, OWNER, name="plain", wgs=[WG], smtp=True))
        params = {"to": [TO], "subject": "", "body": ""}
        assert (await _call(executors.send, env, op_env, {"mailbox": "keeps", **params}))["sent_copy"] is True
        # no sent folder on this account: the mail is sent, its copy is not stored
        assert (await _call(executors.send, env, op_env, {"mailbox": "plain", **params}))["sent_copy"] is False

        def unreachable(*_args: Any, **_kwargs: Any) -> Any:
            raise ConnectionRefusedError

        # the mailbox's IMAP server out of reach after the send: sent, its copy not stored
        monkeypatch.setattr(executors, "imap_factory", unreachable)
        assert (await _call(executors.send, env, op_env, {"mailbox": "plain", **params}))["sent_copy"] is False
        assert len(_stored(double, TO, "INBOX")) == 3

    run(store_dsn, body)


@pytest.mark.parametrize("greeting", ["bye", "close"])
def test_a_server_that_refuses_the_imap_session_changed_nothing(
    store_dsn: str, mail: Callable[[], MailDouble], greeting: str
) -> None:
    """Review 2 of #967: an IMAP server that answers its greeting with `BYE` or closes before it (imaplib's `error` /
    `abort` from the connection) was reached by nothing - a draft fails retryable with the not-reached sentence (nothing
    stored), and a mail the SMTP server accepted is sent, only its copy is not stored (`sent_copy: false`)."""
    double = _double(mail)

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(mailbox_body(double, OWNER, name="office", wgs=[WG], smtp=True))
        double.store.imap_greeting = greeting
        failed = await _fails(executors.draft, env, op_env, {"mailbox": "office", **MESSAGE})
        assert (failed.code, failed.retryable, failed.message) == ("timeout", True, executors.NOT_REACHED)
        found = await _call(executors.send, env, op_env, {"mailbox": "office", **MESSAGE})
        assert (found["sent_copy"], found["refused"]) == (False, 0)
        assert len(_stored(double, TO, "INBOX")) == 1
        assert _stored(double, OWNER, "Drafts") == _stored(double, OWNER, "Sent") == []
        assert [row[3] for row in _audit(op_env)] == ["timeout", "ok"]

    run(store_dsn, body)


def test_a_header_is_built_from_the_addresses_never_parsed_from_text() -> None:
    """Review 2 of #967: `compose` builds `From`, `To`, `Cc` and `Bcc` from `Address` objects of each addr-spec, so an
    RFC 2047 encoded word in an address (the formal checks refuse it first) is never decoded into another address; an
    addr-spec a header refuses raises `ValueError` (`params_invalid` before anything is asked)."""
    asked = writer.Draft(to=("a=?b@example.com",), cc=(CC,), bcc=(BCC,), subject="x", body="y")
    mail = writer.compose(OWNER, asked, 0.0, bcc=True)
    assert [address.addr_spec for address in mail["To"].addresses] == ["a=?b@example.com"]
    assert (str(mail["Cc"]), str(mail["Bcc"]), str(mail["From"])) == (CC, BCC, OWNER)
    assert b"To: a=?b@example.com\n" in mail.as_bytes()
    for probe in ("=?utf-8?q?evil=40attacker.org=2C_?=@example.com", "a..b@example.com"):
        with pytest.raises(ValueError, match=r"encoded-word|local-part"):
            writer.compose(OWNER, writer.Draft(to=(probe,)), 0.0, bcc=False)


@pytest.mark.parametrize("email", ["(a@example.com", ":a@example.com", "<a@example.com"])
def test_a_mailbox_address_a_header_cannot_parse_is_refused_before_anything_is_asked(
    store_dsn: str, mail: Callable[[], MailDouble], email: str
) -> None:
    """Review 2 of #967 (D5): the record's own address may start with a special (`(`, `:`, `<`) the record contract
    allows but `Address` cannot parse (`email.errors.HeaderParseError`, no `ValueError`): the draft and the send end
    `params_invalid` with `NOT_COMPOSED` and their `mail.write` audit, before the hub is asked and nothing is sent."""
    double = _double(mail)

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add({**mailbox_body(double, OWNER, name="odd", wgs=[WG], smtp=True), "email": email})
        for executor in (executors.draft, executors.send):
            failed = await _fails(executor, env, op_env, {"mailbox": "odd", **MESSAGE})
            assert (failed.code, failed.message, failed.retryable) == ("params_invalid", executors.NOT_COMPOSED, False)
        assert [row[3] for row in _audit(op_env)] == ["params_invalid", "params_invalid"]
        assert hub.write_uses == []
        assert _stored(double, TO, "INBOX") == _stored(double, OWNER, "Drafts") == []

    run(store_dsn, body)


def test_a_send_that_fails_is_never_retried_and_says_what_to_check(
    store_dsn: str, mail: Callable[[], MailDouble], monkeypatch: pytest.MonkeyPatch
) -> None:
    double = _double(mail)

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(mailbox_body(double, OWNER, name="nosmtp", wgs=[WG]))
        hub.add(mailbox_body(double, OWNER, name="office", wgs=[WG], smtp=True))
        wrong = mailbox_body(double, OWNER, name="wrong", wgs=[WG], smtp=True)
        hub.add({**wrong, "imap_password": "not-the-password"})
        params = {"to": ["nobody@example.org"], "subject": "x", "body": "y"}
        failed = await _fails(executors.send, env, op_env, {"mailbox": "nosmtp", **params})
        assert (failed.code, failed.message) == ("upstream_error", executors.NO_SMTP)
        assert hub.write_uses == []  # every local precondition before the hub is asked (and may hold the send)
        # a subject or body a mail cannot hold - a line break in a header, text UTF-8 cannot encode (the formal checks
        # refuse both first; here past them): nothing is asked or sent
        for field, broken in (
            ("subject", "a\u2028b"),
            ("subject", "a\u0085b"),
            ("subject", "a\u2029b"),
            ("subject", "\ud800"),
            ("body", "text \udc00 more"),
        ):
            failed = await _fails(executors.send, env, op_env, {"mailbox": "office", **params, field: broken})
            assert (failed.code, failed.message, failed.retryable) == ("params_invalid", executors.NOT_COMPOSED, False)
            failed = await _fails(executors.draft, env, op_env, {"mailbox": "office", field: broken})
            assert failed.code == "params_invalid"
        assert "UTF-8" in executors.NOT_COMPOSED
        assert "line break" not in executors.NOT_COMPOSED
        assert hub.write_uses == []
        failed = await _fails(executors.send, env, op_env, {"mailbox": "office", **params})
        assert (failed.code, failed.message, failed.retryable) == ("upstream_error", executors.SEND_REFUSED, False)
        failed = await _fails(executors.send, env, op_env, {"mailbox": "wrong", **params})
        assert (failed.code, failed.message) == ("upstream_error", executors.SIGN_IN_REFUSED)
        assert executors.SIGN_IN_REFUSED.endswith("Nothing was sent or stored.")
        audits = [row[3] for row in _audit(op_env)]
        assert audits == ["upstream_error"] + ["params_invalid"] * 10 + ["upstream_error"] * 2
        op_env.outbox.items.clear()

        def unreachable(*_args: Any, **_kwargs: Any) -> Any:
            raise ConnectionRefusedError

        def untrusted(*_args: Any, **_kwargs: Any) -> Any:
            raise ssl.SSLError

        for factory, message, retryable in (
            (unreachable, executors.NOT_REACHED, True),
            (untrusted, executors.TLS, False),
        ):
            monkeypatch.setattr(executors, "smtp_factory", factory)
            failed = await _fails(executors.send, env, op_env, {"mailbox": "office", **params})
            assert (failed.message, failed.retryable) == (message, retryable)
            monkeypatch.setattr(executors, "smtp_factory", None)
            monkeypatch.setattr(executors, "imap_factory", factory)
            failed = await _fails(executors.draft, env, op_env, {"mailbox": "office"})
            assert (failed.message, failed.retryable) == (message, retryable)
            monkeypatch.setattr(executors, "imap_factory", None)
        assert executors.NOT_REACHED.endswith("nothing was sent or stored. Try again later.")
        op_env.outbox.items.clear()

        class NoAuth:
            def __call__(self, *_args: Any, **_kwargs: Any) -> NoAuth:
                return self

            def login(self, *_args: Any) -> None:
                raise smtplib.SMTPNotSupportedError("SMTP AUTH extension not supported by server.")

            def quit(self) -> None:
                pass

        monkeypatch.setattr(executors, "smtp_factory", NoAuth())
        failed = await _fails(executors.send, env, op_env, {"mailbox": "office", **params})
        assert (failed.code, failed.message) == ("upstream_error", executors.SIGN_IN_REFUSED)
        op_env.outbox.items.clear()

        class Broken:
            def __init__(self, error: Exception) -> None:
                self.error = error

            def __call__(self, *_args: Any, **_kwargs: Any) -> Broken:
                return self

            def login(self, *_args: Any) -> None:
                pass

            def send_message(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
                raise self.error

            def quit(self) -> None:
                raise smtplib.SMTPServerDisconnected("gone")

        for error, code, message in (
            (smtplib.SMTPServerDisconnected("gone"), "timeout", executors.SEND_UNSURE),
            (smtplib.SMTPResponseException(451, b"later"), "upstream_error", executors.COMMAND),
            (TimeoutError(), "timeout", executors.SEND_UNSURE),
            (ssl.SSLError(), "upstream_error", executors.TLS),
            (ValueError(), "upstream_error", executors.SEND_UNSURE),
        ):
            monkeypatch.setattr(executors, "smtp_factory", Broken(error))
            failed = await _fails(executors.send, env, op_env, {"mailbox": "office", **params})
            assert (failed.code, failed.message, failed.retryable) == (code, message, False), error
        assert [row[3] for row in _audit(op_env)] == [
            "timeout",
            "upstream_error",
            "timeout",
            "upstream_error",
            "upstream_error",
        ]

    run(store_dsn, body)


def test_a_held_send_waits_for_the_hub_and_its_refusals_reach_the_session(
    store_dsn: str, mail: Callable[[], MailDouble], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule E-76: the device asks the hub before it acts and again, after the seconds the hub names, while the hub holds
    the send; it never decides, and an answer that holds without saying when to ask again is `decision_missing`."""
    double = _double(mail)
    held: tuple[int, dict[str, Any]] = (200, {"held_until": "2026-12-11T10:15:00.000Z", "retry_after_seconds": 1})

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(mailbox_body(double, OWNER, name="office", wgs=[WG], smtp=True))
        params = {"mailbox": "office", "to": [TO], "subject": "x", "body": "y"}
        hub.write_decisions[:] = [held, held]
        started = time.monotonic()
        assert (await _call(executors.send, env, op_env, params))["recipients"] == 1
        assert time.monotonic() - started >= 2  # twice the hub's one second
        assert len(hub.write_uses) == 3
        assert len({use["operation_id"] for _, use in hub.write_uses}) == 1
        cases: list[tuple[tuple[int, dict[str, Any]], str, str]] = [
            (
                (403, {"error": "forbidden", "detail": {"reason": "declined"}}),
                "rights_denied",
                mailboxes.REASONS["declined"],
            ),
            ((403, {"error": "forbidden", "detail": {"reason": "owner"}}), "rights_denied", mailboxes.REASONS["owner"]),
            ((403, {"error": "forbidden", "detail": {"reason": "revoked"}}), "rights_denied", mailboxes.CENTRAL),
            ((403, {"error": "forbidden"}), "rights_denied", mailboxes.CENTRAL),
            ((404, {"error": "not_found"}), "not_found", mailboxes.GONE),
            ((429, {"error": "rate_limited"}), "hub_unreachable", mailboxes.UNREACHABLE),
            ((503, {"error": "unavailable"}), "hub_unreachable", mailboxes.UNREACHABLE),
            ((409, {"error": "conflict"}), "upstream_error", mailboxes.HUB_REFUSED.format(code="conflict")),
            ((200, {}), "upstream_error", mailboxes.NO_DECISION),
        ]
        for answer, code, message in cases:
            hub.write_decisions[:] = [answer]
            failed = await _fails(executors.send, env, op_env, params)
            assert (failed.code, failed.message) == (code, message), answer
        assert len(_stored(double, TO, "INBOX")) == 1  # nothing else was sent
        client = credential_cache._sync(env.context).client
        listing = client.request
        malformed: list[dict[str, Any]] = [
            {"held_until": "soon", "retry_after_seconds": 1},
            {"held_until": "2026-12-11T10:15:00.000Z"},
            {"held_until": "2026-12-11T10:15:00.000Z", "retry_after_seconds": None},
            {"held_until": "2026-12-11T10:15:00.000Z", "retry_after_seconds": 0},
            {"held_until": "2026-12-11T10:15:00.000Z", "retry_after_seconds": 61},
            {"held_until": "2026-12-11T10:15:00.000Z", "retry_after_seconds": True},
        ]
        for broken in malformed:

            async def wrong(method: str, target: str, *args: Any, answer: dict[str, Any] = broken) -> Any:
                return await listing(method, target, *args) if method == "GET" else answer

            monkeypatch.setattr(client, "request", wrong)
            failed = await _fails(executors.send, env, op_env, params)
            assert (failed.code, failed.message) == ("upstream_error", mailboxes.NO_DECISION), broken
        assert mailboxes.NO_DECISION.startswith("decision_missing")
        assert len(_stored(double, TO, "INBOX")) == 1

        async def unreachable(method: str, target: str, *args: Any) -> Any:
            if method == "GET":
                return await listing(method, target, *args)
            raise HubTransportError("down")

        monkeypatch.setattr(client, "request", unreachable)
        failed = await _fails(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:1", "add": ["seen"]})
        assert (failed.code, failed.retryable) == ("hub_unreachable", True)

    run(store_dsn, body)


def test_a_label_sets_flags_and_moves_a_mail(store_dsn: str, mail: Callable[[], MailDouble]) -> None:
    double = _double(mail)
    for subject in ("one", "two"):
        double.deliver({"to": OWNER, "from": TO, "subject": subject})

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(mailbox_body(double, OWNER, name="office", wgs=[WG]))
        flags = {"mailbox": "office", "id": "inbox:1", "add": ["seen", "$label1"], "remove": ["flagged"]}
        found = await _call(executors.label, env, op_env, flags)
        env.hub.check("ops/mail.label.result.json", found)
        assert found["moved_to"] is None
        assert double.store.summary(OWNER, "INBOX")[0]["flags"] == ["$label1", "\\Seen"]
        same = await _call(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:1", "move": "inbox"})
        assert same["moved_to"] == "inbox"
        assert len(double.store.summary(OWNER, "INBOX")) == 2
        moved = await _call(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:2", "move": "archive"})
        assert moved["moved_to"] == "archive"
        assert [item["subject"] for item in double.store.summary(OWNER, "Archive")] == ["two"]
        await _call(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:1", "move": "spam"})
        assert [item["subject"] for item in double.store.summary(OWNER, "Junk")] == ["one"]
        gone = await _fails(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:9", "add": ["seen"]})
        assert (gone.code, gone.message) == ("not_found", executors.NO_FOLDER)
        assert _audit(op_env) == [("ok", "label", 0, "ok")] * 4 + [("failed", "label", 0, "not_found")]

    run(store_dsn, body)


def test_the_failures_of_the_mailbox_server(
    store_dsn: str, mail: Callable[[], MailDouble], monkeypatch: pytest.MonkeyPatch
) -> None:
    double = _double(mail, special=False)
    double.deliver({"to": OWNER, "from": TO, "subject": "one"})

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(mailbox_body(double, OWNER, name="office", wgs=[WG]))
        hub.add({**mailbox_body(double, OWNER, name="wrong", wgs=[WG]), "imap_password": "not-the-password"})
        failed = await _fails(executors.draft, env, op_env, {"mailbox": "office"})  # no drafts folder
        assert (failed.code, failed.message) == ("not_found", executors.NO_FOLDER)
        failed = await _fails(executors.draft, env, op_env, {"mailbox": "wrong"})
        assert (failed.code, failed.message) == ("upstream_error", executors.SIGN_IN_REFUSED)
        failed = await _fails(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:1", "move": "trash"})
        assert (failed.code, failed.message) == ("not_found", executors.NO_FOLDER)

        class NoMove(imaplib.IMAP4_SSL):
            def capability(self) -> tuple[str, list[bytes]]:
                return "OK", [b"IMAP4rev1"]

        monkeypatch.setattr(executors, "imap_factory", NoMove)
        failed = await _fails(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:1", "move": "spam"})
        assert (failed.code, failed.message) == ("upstream_error", executors.NO_MOVE)

        class Refusing(imaplib.IMAP4_SSL):
            def append(self, *_args: Any) -> tuple[str, list[bytes]]:
                return "NO", [b"over quota"]

        class Erring(imaplib.IMAP4_SSL):
            def select(self, *_args: Any, **_kwargs: Any) -> Any:
                raise imaplib.IMAP4.error("BAD")

        monkeypatch.setattr(executors, "imap_factory", Erring)
        failed = await _fails(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:1", "add": ["seen"]})
        assert (failed.code, failed.message) == ("upstream_error", executors.COMMAND)

        double.add_account(OWNER, PASSWORD, special_folders=True)
        monkeypatch.setattr(executors, "imap_factory", Refusing)
        failed = await _fails(executors.draft, env, op_env, {"mailbox": "office"})
        assert (failed.code, failed.message) == ("upstream_error", executors.COMMAND)

        class Slow(imaplib.IMAP4_SSL):
            """Signed in, then the server stops answering."""

            def append(self, *_args: Any) -> Any:
                raise TimeoutError

            def select(self, *_args: Any, **_kwargs: Any) -> Any:
                raise TimeoutError

        monkeypatch.setattr(executors, "imap_factory", Slow)
        failed = await _fails(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:1", "add": ["seen"]})
        assert (failed.code, failed.retryable, failed.message) == ("timeout", True, executors.SLOW)
        failed = await _fails(executors.draft, env, op_env, {"mailbox": "office"})
        assert (failed.code, failed.retryable, failed.message) == ("timeout", False, executors.DRAFT_UNSURE)

        def unreachable(*_args: Any, **_kwargs: Any) -> Any:
            raise TimeoutError

        # no connection at all: nothing left the device, so a draft may be asked again
        monkeypatch.setattr(executors, "imap_factory", unreachable)
        failed = await _fails(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:1", "add": ["seen"]})
        assert (failed.code, failed.retryable, failed.message) == ("timeout", True, executors.NOT_REACHED)
        failed = await _fails(executors.draft, env, op_env, {"mailbox": "office"})
        assert (failed.code, failed.retryable, failed.message) == ("timeout", True, executors.NOT_REACHED)

        def broken(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError

        monkeypatch.setattr(executors, "imap_factory", broken)
        failed = await _fails(executors.label, env, op_env, {"mailbox": "office", "id": "inbox:1", "add": ["seen"]})
        assert (failed.code, failed.message) == ("upstream_error", executors.BROKEN)

    run(store_dsn, body)


class _Lister:
    """A connection whose LIST answers the given lines."""

    def __init__(self, status: str, lines: list[Any]) -> None:
        self.answer = (status, lines)

    def list(self) -> tuple[str, list[Any]]:
        return self.answer


def test_a_folder_is_found_by_its_flag_else_by_its_name() -> None:
    flagged = _Lister("OK", [b'(\\HasNoChildren \\Sent) "/" "Gesendet"', b'(\\HasNoChildren) "/" Sent'])
    assert writer._folder(flagged, writer.SENT) == '"Gesendet"'
    named = _Lister("OK", [b'(\\HasNoChildren) "." INBOX.Drafts', b"* bogus", b'() "." "Deleted Items"'])
    assert writer._folder(named, writer.DRAFTS) == "INBOX.Drafts"
    assert writer._folder(named, writer.TRASH) == '"Deleted Items"'
    assert writer._folder(named, reader.INBOX) == "INBOX"
    for broken in (_Lister("NO", []), _Lister("OK", "not a list")):  # type: ignore[arg-type]
        with pytest.raises(writer.Missing):
            writer._folder(broken, writer.ARCHIVE)
    with pytest.raises(writer.Missing):
        writer._folder(_Lister("OK", []), reader.SPAM)


def test_the_smtp_server_of_a_mailbox_body() -> None:
    body = {"imap_host": "h", "imap_port": 993, "imap_user": "u", "imap_password": "p", "email": OWNER}
    assert mailboxes._smtp(body) is None
    assert mailboxes._smtp({**body, "smtp_host": "s"}) is None
    assert mailboxes._smtp({**body, "smtp_host": "s", "smtp_port": 465}) == writer.Smtp("s", 465, False)
    assert mailboxes._smtp({**body, "smtp_host": "s", "smtp_port": 465, "smtp_saves_sent": True}) == writer.Smtp(
        "s", 465, True
    )
    assert mailboxes._mailbox("id", "owner", {**body, "smtp_host": "s", "smtp_port": "x"}, WG, 1) is None


def test_the_rules_between_the_fields() -> None:
    rules.recipients_check({"to": ["a@example.org"] * 20, "cc": ["b@example.org"] * 20, "bcc": ["c@example.org"] * 10})
    with pytest.raises(CheckFailed) as failed:
        rules.recipients_check({"to": ["a@example.org"] * 50, "bcc": ["c@example.org"]})
    assert (failed.value.code, failed.value.pointers) == ("params_invalid", ["/to"])
    rules.label_check({"move": "trash"})
    rules.label_check({"add": ["seen"]})
    rules.label_check({"remove": ["seen"]})
    with pytest.raises(CheckFailed):
        rules.label_check({"add": [], "remove": []})


def test_a_mailbox_with_the_providers_own_sign_in_is_refused_before_anything_is_asked(
    store_dsn: str, mail: Callable[[], MailDouble]
) -> None:
    """After stage S2c: the writing operations sign in with the IMAP password, so a mailbox with `oauth` fails visibly -
    no crash, no hub asked, nothing stored - until a later step adopts `oauth.access` for them."""
    double = _double(mail)

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        plain = mailbox_body(double, OWNER, name="provider", wgs=[WG])
        del plain["imap_password"]
        grant = {"token_url": "https://login.example.com/token", "client_id": "client", "refresh_token": "refresh"}
        hub.add({**plain, "oauth": grant})
        for executor, params in (
            (executors.draft, {"mailbox": "provider", **MESSAGE}),
            (executors.send, {"mailbox": "provider", **MESSAGE}),
            (executors.label, {"mailbox": "provider", "id": "INBOX:1", "add": ["seen"]}),
        ):
            failed = await _fails(executor, env, op_env, params)
            assert (failed.code, failed.message, failed.retryable) == (
                "upstream_error",
                executors.PROVIDER_SIGN_IN,
                False,
            )
        assert "nothing was sent or stored" in executors.PROVIDER_SIGN_IN
        assert hub.write_uses == []
        assert hub.uses == []
        assert _audit(op_env) == [
            ("failed", "draft", 3, "upstream_error"),
            ("failed", "send", 3, "upstream_error"),
            ("failed", "label", 0, "upstream_error"),
        ]
        assert _stored(double, OWNER, "Drafts") == []
        assert _stored(double, TO, "INBOX") == []

    run(store_dsn, body)
