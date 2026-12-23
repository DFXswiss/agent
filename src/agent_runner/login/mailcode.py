"""The sign-in mail of the login automation (KOR-73, ADR-100 section 4; 05-runner.md section 11.3): its link, or -
when the provider's page asks for the code from the mail and the mail carries no sign-in link - its code.

`newest_sign_in` reads the mailbox (reusing the helpers of the legacy `agent_cli.account_login`, which stays
untouched): IMAPS with certificate verification, INBOX only and read-only (never the spam folder), at most
`MAX_MESSAGES` newest messages that the server finds for the sender domain, of at most `MAX_MESSAGE_BYTES`. A mail
counts only when its single `From` header holds one `@` and one address, written in the header as it is, and that
address - never the display name - is at exactly the sender domain `mail_from`, and only when the mail server
received it (its `INTERNALDATE`, never the sender's `Date` header) after `since` minus `DATE_SLACK_SECONDS` (the
legacy poll's slack for the mail server's clock); a mail received earlier and a mail without a receive time are
skipped. The messages are read from the highest sequence number down. A link is the
first `https://` match of the pattern (`newest_link`); a code is six digits within 40 characters after the word "code"
in a text part (`newest_code`). The link and the code are never logged.

The receive time is parsed and windowed by `agent_runner.mail.reader` (`_arrival`, `_within`). Its `find` is not used:
its job is the `mail.find` look that shows a session the mails of INBOX and the spam folder (headers, a text reduced
from the preferred part, at most `MAX_LINKS` filtered links); this module's job is to take one value for the login
automation from the newest mail of one sender domain, which needs the parsed message itself (the single `From`
header, `_link_in`, `code_in`) and never shows a mail to anyone.
"""

from __future__ import annotations

import contextlib
import imaplib
import re
import ssl
from collections.abc import Callable
from datetime import UTC, datetime
from email import message_from_bytes
from email import policy as email_policy
from email.message import Message
from email.utils import getaddresses
from typing import Any, cast

from agent_cli.account_login import (
    _EMAIL,
    DATE_SLACK_SECONDS,
    IMAP_TIMEOUT_SECONDS,
    MAX_MESSAGE_BYTES,
    MAX_MESSAGES,
    Mailbox,
    _link_in,
    _message_bytes,
)
from agent_cli.store import StoreError
from agent_runner.mail.reader import INBOX, Query, _within
from agent_runner.mail.reader import Message as Received
from agent_runner.mail.reader import _arrival as internal_date

CODE_RE = re.compile(r"code[^0-9]{0,40}?\b([0-9]{6})\b", re.IGNORECASE)
INTERNALDATE_RE = re.compile(rb'INTERNALDATE "([^"]+)"')


def code_in(message: Message) -> str | None:
    """The code of the first text part that has one."""
    for part in message.walk():
        if part.get_content_type() not in ("text/html", "text/plain"):
            continue
        payload = cast(bytes, part.get_payload(decode=True))  # a text part always decodes to bytes
        found = CODE_RE.search(re.sub(r"<[^>]{0,200}>", " ", payload.decode("latin-1")))
        if found is not None:
            return found.group(1)
    return None


def arrival(fetched: list[Any]) -> datetime | None:
    """The time the mail server received the message (`INTERNALDATE` of the FETCH answer, read like `mail.reader`
    reads it), None without one or when it does not parse.

    The server may answer the item before or after the message text; only the answer's own lines are read, never the
    text of the message."""
    for item in fetched:
        line = item[0] if isinstance(item, tuple) else item
        found = INTERNALDATE_RE.search(line) if isinstance(line, bytes) else None
        if found is not None:
            return internal_date(found.group(1).decode("ascii", "replace"))
    return None


def sender_domain(message: Message) -> str | None:
    """The domain (lower case) of the one address of the one `From` header; None for several headers or addresses.

    The header must hold exactly one `@` and the address must stand in it as it is: then the address does not depend
    on how the interpreter's address parser treats comments and quotes."""
    headers = message.get_all("From") or []
    if len(headers) != 1:
        return None
    header = str(headers[0])
    found = getaddresses([header])
    if header.count("@") != 1 or len(found) != 1 or not _EMAIL.fullmatch(found[0][1]) or found[0][1] not in header:
        return None
    return found[0][1].rsplit("@", 1)[1].casefold()


RECIPIENT_HEADERS = ("To", "Cc", "X-Original-To")
"""The headers that name the address a mail was sent to (`addressed_to`); never `Delivered-To`, which the receiving
server writes with the mailbox's own address also for a mail to one of its aliases."""


def addressed_to(message: Message, recipient: str) -> bool:
    """Whether one of the mail's recipient headers names exactly `recipient` (case does not count): a mailbox that
    serves several addresses (aliases) holds the sign-in mails of each, and a mail for another address is not this
    login's (2026-12-23)."""
    wanted = recipient.casefold()
    headers = [str(value) for name in RECIPIENT_HEADERS for value in (message.get_all(name) or [])]
    return any(address.casefold() == wanted for _name, address in getaddresses(headers))


def _newest(
    conn: Any,
    since: float,
    mail_from: str,
    read: Callable[[Message], str | None],
    recipient: str | None = None,
) -> str | None:
    status, found = conn.search(None, "FROM", f'"{mail_from}"')
    if status != "OK":
        raise StoreError("mailbox search failed")
    ids = found[0].split() if found and isinstance(found[0], bytes) else []
    window = Query(folder=INBOX, since=datetime.fromtimestamp(since - DATE_SLACK_SECONDS, UTC))
    for message_id in reversed(ids[-MAX_MESSAGES:]):
        # A partial fetch bounds what any sender can make this loop read.
        status, fetched = conn.fetch(message_id, f"(INTERNALDATE BODY.PEEK[]<0.{MAX_MESSAGE_BYTES + 1}>)")
        if status != "OK":
            raise StoreError("mailbox fetch failed")
        raw = _message_bytes(fetched)
        if raw is None or len(raw) > MAX_MESSAGE_BYTES:
            continue
        received = Received(INBOX, int(message_id), "", "", "", arrival(fetched), len(raw))
        if not _within(received, window):
            continue
        message = message_from_bytes(raw, policy=email_policy.compat32)
        if sender_domain(message) != mail_from.casefold():
            continue
        if recipient is not None and not addressed_to(message, recipient):
            continue
        value = read(message)
        if value is not None:
            return value
    return None


def newest_sign_in(
    mailbox: Mailbox,
    since: float,
    *,
    mail_from: str,
    read: Callable[[Message], str | None],
    imap_factory: Callable[..., Any] = imaplib.IMAP4_SSL,
    recipient: str | None = None,
) -> str | None:
    """What `read` finds in the newest sign-in mail received after `since` (module docstring), None when none has it;
    with `recipient` only a mail addressed to it (`addressed_to`). The connection is always logged out."""
    conn = imap_factory(
        mailbox.host, mailbox.port, ssl_context=ssl.create_default_context(), timeout=IMAP_TIMEOUT_SECONDS
    )
    try:
        conn.login(mailbox.user, mailbox.password)
        status, _ = conn.select("INBOX", readonly=True)
        if status != "OK":
            raise StoreError("cannot open INBOX")
        return _newest(conn, since, mail_from, read, recipient)
    finally:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            conn.logout()


def newest_link(
    mailbox: Mailbox,
    since: float,
    *,
    pattern: re.Pattern[str],
    mail_from: str,
    imap_factory: Callable[..., Any] = imaplib.IMAP4_SSL,
    recipient: str | None = None,
) -> str | None:
    """The sign-in link of the newest sign-in mail received after `since` (with `recipient`: addressed to it)."""
    return newest_sign_in(
        mailbox,
        since,
        mail_from=mail_from,
        read=lambda message: _link_in(message, pattern),
        imap_factory=imap_factory,
        recipient=recipient,
    )


def newest_code(
    mailbox: Mailbox,
    since: float,
    *,
    mail_from: str,
    imap_factory: Callable[..., Any] = imaplib.IMAP4_SSL,
    recipient: str | None = None,
) -> str | None:
    """The code of the newest sign-in mail received after `since` (with `recipient`: addressed to it)."""
    return newest_sign_in(
        mailbox, since, mail_from=mail_from, read=code_in, imap_factory=imap_factory, recipient=recipient
    )
