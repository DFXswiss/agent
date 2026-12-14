"""U-DBL-mail writing (ADR-904 stage S2a): what the writing mail operations need of the double - the special-use
folders, IMAP `APPEND`, `UID STORE` and `UID MOVE`, SMTP `AUTH PLAIN` and the implicit-TLS SMTP listener."""

from __future__ import annotations

import base64
import imaplib
import smtplib
from collections.abc import Callable

import pytest

from agent_doubles.mail.store import MailStore, StoreError, parse_account

from .conftest import PASSWORD, USER, Mail, Wire

OTHER = "other@example.test"


def _imap(mail: Mail) -> imaplib.IMAP4_SSL:
    assert mail.double.imaps is not None
    assert mail.double.ca is not None
    conn = imaplib.IMAP4_SSL(
        "127.0.0.1", mail.double.imaps.port, ssl_context=mail.double.ca.client_context(), timeout=10
    )
    assert conn.login(USER, PASSWORD)[0] == "OK"
    return conn


def _special(mail: Mail, **options: bool) -> None:
    mail.double.add_account(USER, PASSWORD, special_folders=True, **options)


def test_the_special_use_folders_carry_their_flags_or_only_their_names(mail: Mail) -> None:
    _special(mail)
    conn = _imap(mail)
    try:
        assert conn.list()[1][2:] == [
            b'(\\HasNoChildren \\Drafts) "/" Drafts',
            b'(\\HasNoChildren \\Sent) "/" Sent',
            b'(\\HasNoChildren \\Archive) "/" Archive',
            b'(\\HasNoChildren \\Trash) "/" Trash',
        ]
    finally:
        conn.logout()
    _special(mail, special_names_only=True)
    conn = _imap(mail)
    try:
        assert conn.list()[1][2] == b'(\\HasNoChildren) "/" Drafts'
    finally:
        conn.logout()
    assert parse_account({"user": "a", "password": "b", "special_folders": True, "special_names_only": False}) == (
        "a",
        "b",
        {"special_folders": True, "special_names_only": False},
    )
    with pytest.raises(StoreError):
        parse_account({"user": "a", "password": "b", "special_folders": "yes"})


def test_append_stores_a_message_with_its_flags(mail: Mail) -> None:
    _special(mail)
    conn = _imap(mail)
    try:
        when = imaplib.Time2Internaldate(mail.clock())
        assert conn.append("Drafts", "(\\Draft \\Seen)", when, b"Subject: one\r\n\r\nbody\r\n")[0] == "OK"
        assert conn.append("Sent", None, None, b"Subject: two\r\n\r\nbody\r\n")[0] == "OK"
        assert conn.append("Nowhere", None, None, b"x")[0] == "NO"
    finally:
        conn.logout()
    drafts = mail.double.store.summary(USER, "Drafts")
    assert [(item["subject"], item["flags"]) for item in drafts] == [("one", ["\\Draft", "\\Seen"])]
    assert [item["subject"] for item in mail.double.store.summary(USER, "Sent")] == ["two"]
    appended = [r for r in mail.double.recorder.journal.records() if r["path"] == "APPEND"]
    assert [r["body"]["mailbox"] for r in appended] == ["Drafts", "Sent", "Nowhere"]


def test_append_refuses_malformed_commands(mail: Mail, wire: Callable[..., Wire]) -> None:
    client = wire(mail.double.imap.host, mail.double.imap.port)
    client.line()
    assert client.imap('a APPEND INBOX "x"')[-1] == "a BAD not authenticated\r\n"
    client.imap(f'b LOGIN "{USER}" "{PASSWORD}"')
    assert client.imap("c APPEND INBOX")[-1] == "c BAD invalid arguments\r\n"
    assert client.imap("d APPEND INBOX (x) a b c")[-1] == "d BAD invalid arguments\r\n"
    assert client.imap("e APPEND INBOX ((x)) y")[-1] == "e BAD invalid arguments\r\n"
    assert client.imap("f APPEND INBOX (x) ()")[-1] == "f BAD invalid arguments\r\n"
    assert client.imap('g APPEND INBOX "d-1" "raw"')[-1] == "g OK APPEND completed\r\n"


def test_uid_store_sets_clears_and_replaces_flags(mail: Mail, wire: Callable[..., Wire]) -> None:
    mail.double.deliver({"to": USER, "from": OTHER, "subject": "one"})
    conn = _imap(mail)
    try:
        assert conn.select("INBOX")[0] == "OK"
        assert conn.uid("STORE", "1", "+FLAGS.SILENT", "(\\Seen $label1)") == ("OK", [None])
        assert conn.uid("STORE", "1", "-FLAGS", "(\\Seen)")[1] == [b"1 (UID 1 FLAGS ($label1))"]
        assert conn.uid("STORE", "1", "FLAGS", "(\\Flagged)")[1] == [b"1 (UID 1 FLAGS (\\Flagged))"]
        assert conn.uid("STORE", "9", "+FLAGS", "(\\Seen)") == ("OK", [None])
    finally:
        conn.logout()
    client = wire(mail.double.imap.host, mail.double.imap.port)
    client.line()
    client.imap(f'a LOGIN "{USER}" "{PASSWORD}"')
    client.imap("b EXAMINE INBOX")
    assert client.imap("c UID STORE 1 +FLAGS (\\Seen)")[-1] == "c NO Mailbox is read-only\r\n"
    assert client.imap("d UID STORE 1 COPY (\\Seen)")[-1] == "d BAD invalid arguments\r\n"
    assert client.imap("e UID STORE 1 +FLAGS \\Seen")[-1] == "e BAD invalid arguments\r\n"
    assert client.imap("f UID STORE 1 +FLAGS ((x))")[-1] == "f BAD invalid arguments\r\n"
    assert client.imap("g STORE 1 +FLAGS (\\Seen)")[-1] == "g BAD invalid arguments\r\n"


def test_uid_move_moves_a_message_and_expunges_it_from_the_selection(mail: Mail, wire: Callable[..., Wire]) -> None:
    _special(mail)
    for subject in ("one", "two"):
        mail.double.deliver({"to": USER, "from": OTHER, "subject": subject})
    client = wire(mail.double.imap.host, mail.double.imap.port)
    client.line()
    client.imap(f'a LOGIN "{USER}" "{PASSWORD}"')
    client.imap("b SELECT INBOX")
    client.imap("c UID STORE 1 +FLAGS.SILENT (\\Seen)")
    assert client.imap("d UID MOVE 1 Archive") == ["* 1 EXPUNGE\r\n", "d OK UID MOVE completed\r\n"]
    assert client.imap("e UID MOVE 2 Nowhere")[-1] == "e NO [TRYCREATE] Mailbox does not exist\r\n"
    assert client.imap("f UID MOVE 2")[-1] == "f BAD invalid arguments\r\n"
    assert client.imap("g MOVE 2 Trash")[-1] == "g BAD invalid arguments\r\n"
    assert client.imap("h UID SEARCH ALL")[0] == "* SEARCH 2\r\n"
    archived = mail.double.store.summary(USER, "Archive")
    assert [(item["subject"], item["flags"]) for item in archived] == [("one", ["\\Seen"])]
    assert [item["subject"] for item in mail.double.store.summary(USER, "INBOX")] == ["two"]


def test_a_folder_gives_up_a_moved_message() -> None:
    store = MailStore(clock=lambda: 1.0)
    account = store.add_account(USER, PASSWORD)
    inbox = account.folder("INBOX")
    assert inbox is not None
    first = inbox.append(b"a", 1.0, OTHER, (USER,), {"\\Seen"})
    second = inbox.append(b"b", 1.0, OTHER, (USER,))
    assert (first.flags, second.flags) == ({"\\Seen"}, set())
    assert inbox.take(second) == 2
    assert inbox.take(first) == 1
    assert inbox.messages == []


def test_smtps_with_auth_plain_delivers_to_known_accounts(mail: Mail) -> None:
    mail.double.add_account(OTHER, PASSWORD)
    assert mail.double.smtps is not None
    assert mail.double.ca is not None
    assert mail.double.endpoints()["smtps"] == {"host": "127.0.0.1", "port": mail.double.smtps.port}
    client = smtplib.SMTP_SSL("127.0.0.1", mail.double.smtps.port, context=mail.double.ca.client_context(), timeout=10)
    try:
        with pytest.raises(smtplib.SMTPAuthenticationError):
            client.login(USER, "wrong")
        client.login(USER, PASSWORD)
        refused = client.sendmail(USER, [OTHER, "nobody@example.test"], b"Subject: hi\r\n\r\nbody\r\n")
        assert list(refused) == ["nobody@example.test"]
    finally:
        client.quit()
    assert [item["subject"] for item in mail.double.store.summary(OTHER)] == ["hi"]
    auth = [r for r in mail.double.recorder.journal.records() if r["path"] == "AUTH"]
    assert [r["status"] for r in auth] == [535, 235]
    assert PASSWORD not in str(auth)


def test_auth_plain_on_the_wire(mail: Mail, wire: Callable[..., Wire]) -> None:
    client = wire(mail.double.smtp.host, mail.double.smtp.port)
    client.line()
    token = base64.b64encode(f"\0{USER}\0{PASSWORD}".encode()).decode()
    assert client.command(f"AUTH PLAIN {token}").startswith("503")  # before EHLO
    client.command("EHLO client.test")
    assert client.command("AUTH LOGIN").startswith("504")
    assert client.command("AUTH PLAIN not-base64!").startswith("501")
    assert client.command("AUTH PLAIN").startswith("334")
    assert client.command(token).startswith("235")
    assert client.command(f"AUTH PLAIN {token}").startswith("503")  # once only
    assert mail.double.state()["ok"] is True
