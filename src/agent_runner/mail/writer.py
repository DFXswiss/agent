"""Writing to a mailbox over IMAP and SMTP (ADR-904 stage S2a; 05-runner.md section 12.2): the mechanics of
`mail.draft`, `mail.send` and `mail.label`, executed by the central executor after the hub allowed the use
(`agent_runner.mail.mailboxes.use`, rule E-76). This module decides nothing: what it does and where comes from the
session's parameters, the owner's mailbox record and the hub's decision.

- `compose(email, draft, now)`: one plain-text mail (`From` the mailbox's address, `To`, `Cc`, the subject, `Date` and
  a `Message-ID` of the mailbox's domain - never the device's host name); `Bcc` only in a stored copy (a draft or the
  sent copy), never in what the SMTP server receives.
- `store_draft(server, mail)`: IMAP `APPEND` to the drafts folder with the flags `\\Draft` and `\\Seen`.
- `send(server, smtp, mail, recipients, sent_copy)`: SMTP over implicit TLS with the mailbox's sign-in (`smtp` names
  host and port; user and password are the IMAP ones), then - when `sent_copy` (the record does not say the server
  stores it itself) - `APPEND` of the copy to the sent folder with `\\Seen`. A failure of that copy after the send
  is no failure of the send: the answer says `sent_copy: false`.
- `label(server, folder, uid, add, remove, move)`: in the folder of a `mail.find` id (read-write `SELECT`), `UID
  STORE +FLAGS.SILENT` / `-FLAGS.SILENT` (`seen`, `flagged`, `answered` are the system flags, any other name a keyword)
  and `UID MOVE` to the target folder (RFC 6851; a server without `MOVE` is refused, nothing is copied or expunged).

A folder is found by its RFC 6154 special-use flag (`\\Drafts`, `\\Sent`, `\\Archive`, `\\Trash`; the spam folder as
`mail.find` finds it), else by a usual name, also below `INBOX` (`NAMES`); none is `Missing`. Every connection uses TLS
with the device's trust store and `TIMEOUT_SECONDS` per command and always signs out.

Failures: `reader.Refused` (the server refused the sign-in, `login`, or a command, also a server that offers no
sign-in), `Missing` (no such folder, or the mail of the id is gone), `Unsupported` (no `MOVE`), `SendRefused` (the SMTP
server refused the sender, every recipient or the data), `NotSent` (the server could not be reached: nothing left the
device), `TimeoutError`/`OSError` (the network), `ssl.SSLError`. The password is used for the sign-in only and
never appears in a message of this module.
"""

from __future__ import annotations

import contextlib
import imaplib
import smtplib
import ssl
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any

from agent_cli.account_login import _junk_folder, _list_entry
from agent_runner.mail.reader import INBOX, SPAM, TIMEOUT_SECONDS, ImapFactory, Refused, Server

SmtpFactory = Callable[..., Any]
DRAFTS, SENT, ARCHIVE, TRASH = "drafts", "sent", "archive", "trash"
SPECIAL_USE = {DRAFTS: "\\drafts", SENT: "\\sent", ARCHIVE: "\\archive", TRASH: "\\trash"}
"""The RFC 6154 flag of each folder (as `_list_entry` lowers it)."""
NAMES = {
    DRAFTS: ("drafts", "draft"),
    SENT: ("sent", "sent items", "sent messages", "sent mail"),
    ARCHIVE: ("archive", "archives"),
    TRASH: ("trash", "deleted items", "deleted messages", "bin"),
}
"""The usual names of each folder of a server without special-use flags (compared without case)."""
SYSTEM_FLAGS = {"seen": "\\Seen", "flagged": "\\Flagged", "answered": "\\Answered"}


class Missing(Exception):
    """The folder of the mailbox does not exist, or the mail is gone."""


class Unsupported(Exception):
    """The server cannot do what the operation asks (no IMAP `MOVE`)."""


class SendRefused(Exception):
    """The SMTP server refused the sender, every recipient or the data."""


class NotSent(Exception):
    """The server could not be reached (no connection, no answer to the greeting): nothing left the device."""


@dataclass(frozen=True)
class Smtp:
    """The SMTP server of a mailbox (its record's `smtp_host`, `smtp_port`) and whether it stores sent mail itself."""

    host: str
    port: int
    saves_sent: bool = False


@dataclass(frozen=True)
class Draft:
    """What a session asks to draft or send (`params_mail_draft` / `params_mail_send`)."""

    to: tuple[str, ...] = ()
    cc: tuple[str, ...] = ()
    bcc: tuple[str, ...] = ()
    subject: str = ""
    body: str = field(default="", repr=False)

    @property
    def recipients(self) -> tuple[str, ...]:
        return (*self.to, *self.cc, *self.bcc)


def _addresses(found: Sequence[str]) -> list[Address]:
    """Each address as an `Address` of its addr-spec: a header is built from these objects and never parsed from text,
    so nothing in an address is decoded (an RFC 2047 encoded word) into a display name or another address; an
    addr-spec a header does not accept raises `ValueError` (a defect such as a bad local part) or
    `email.errors.HeaderParseError` (one that starts with a special such as `(`, `:` or `<`), both `MessageError` or
    `ValueError`, which `executors._composed` turns into `params_invalid` (Review 2 of #967)."""
    return [Address(addr_spec=address) for address in found]


def compose(email: str, draft: Draft, now: float, *, bcc: bool) -> EmailMessage:
    """The mail of a draft (module docstring); `bcc` keeps the `Bcc` header (a stored copy)."""
    mail = EmailMessage()
    mail["From"] = _addresses([email])
    if draft.to:
        mail["To"] = _addresses(draft.to)
    if draft.cc:
        mail["Cc"] = _addresses(draft.cc)
    if bcc and draft.bcc:
        mail["Bcc"] = _addresses(draft.bcc)
    mail["Subject"] = draft.subject
    mail["Date"] = formatdate(now, usegmt=True)
    mail["Message-ID"] = make_msgid(domain=email.rpartition("@")[2])
    mail.set_content(draft.body)
    return mail


def _ok(answer: tuple[str, Any]) -> Any:
    status, data = answer
    if status != "OK":
        raise Refused()
    return data


def _folder(conn: Any, kind: str) -> str:
    """The folder of `kind` as it is to be sent to the server (module docstring), `Missing` without one."""
    if kind == INBOX:
        return "INBOX"
    if kind == SPAM:
        found = _junk_folder(conn)
        if found is None:
            raise Missing()
        return str(found)
    status, lines = conn.list()
    entries = [
        entry for entry in map(_list_entry, lines if status == "OK" and isinstance(lines, list) else []) if entry
    ]
    for flags, _, _name, sent in entries:
        if SPECIAL_USE[kind] in flags:
            return str(sent)
    for _, delimiter, name, sent in entries:
        leaf = name
        if delimiter and leaf.upper().startswith("INBOX" + delimiter.upper()):
            leaf = leaf[len("INBOX") + len(delimiter) :]
        if leaf.casefold() in NAMES[kind]:
            return str(sent)
    raise Missing()


def _session(server: Server, imap_factory: ImapFactory, work: Callable[[Any], Any]) -> Any:
    """Sign in, run `work`, always sign out (module docstring)."""
    try:
        conn = imap_factory(server.host, server.port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT_SECONDS)
    except ssl.SSLError:
        raise
    except (OSError, imaplib.IMAP4.error):  # no connection, or a greeting that is `BYE` or never came (`abort`)
        raise NotSent() from None
    try:
        try:
            conn.login(server.user, server.password)
        except imaplib.IMAP4.error:
            raise Refused(login=True) from None
        try:
            return work(conn)
        except imaplib.IMAP4.error:
            raise Refused() from None
    finally:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            conn.logout()


def _append(conn: Any, kind: str, flags: str, mail: EmailMessage) -> None:
    _ok(conn.append(_folder(conn, kind), flags, imaplib.Time2Internaldate(time.time()), mail.as_bytes()))


def store_draft(server: Server, mail: EmailMessage, *, imap_factory: ImapFactory = imaplib.IMAP4_SSL) -> None:
    """The draft in the drafts folder (module docstring)."""
    _session(server, imap_factory, lambda conn: _append(conn, DRAFTS, "(\\Draft \\Seen)", mail))


def send(
    server: Server,
    smtp: Smtp,
    mail: EmailMessage,
    recipients: Sequence[str],
    *,
    sent_copy: EmailMessage | None,
    smtp_factory: SmtpFactory = smtplib.SMTP_SSL,
    imap_factory: ImapFactory = imaplib.IMAP4_SSL,
) -> tuple[int, bool]:
    """Send the mail (module docstring): the number of recipients the server refused and whether the copy is stored."""
    sender = str(mail["From"])
    try:
        client = smtp_factory(smtp.host, smtp.port, context=ssl.create_default_context(), timeout=TIMEOUT_SECONDS)
    except ssl.SSLError:
        raise
    except (OSError, smtplib.SMTPException):
        raise NotSent() from None
    try:
        try:
            client.login(server.user, server.password)
        except smtplib.SMTPAuthenticationError:
            raise Refused(login=True) from None
        except smtplib.SMTPNotSupportedError:  # a server that offers no sign-in takes no mail of this mailbox
            raise Refused(login=True) from None
        try:
            refused = client.send_message(mail, from_addr=sender, to_addrs=list(recipients))
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
            raise SendRefused() from None
        except smtplib.SMTPServerDisconnected:
            raise OSError("disconnected") from None
        except smtplib.SMTPException:
            raise Refused() from None
    finally:
        with contextlib.suppress(smtplib.SMTPException, OSError):
            client.quit()
    if sent_copy is None:
        return len(refused), smtp.saves_sent
    try:
        _session(server, imap_factory, lambda conn: _append(conn, SENT, "(\\Seen)", sent_copy))
    except (Refused, Missing, NotSent, OSError, ssl.SSLError):
        return len(refused), False
    return len(refused), True


def _flags(names: Iterable[str]) -> str:
    return "(" + " ".join(SYSTEM_FLAGS.get(name, name) for name in names) + ")"


def _label(conn: Any, folder: str, uid: int, *, add: Sequence[str], remove: Sequence[str], move: str | None) -> None:
    if move is not None and b"MOVE" not in b" ".join(_ok(conn.capability())).upper().split():
        raise Unsupported()
    _ok(conn.select(_folder(conn, folder)))
    found = _ok(conn.uid("SEARCH", "UID", str(uid)))
    if str(uid).encode() not in (found[0] or b"").split():
        raise Missing()
    if add:
        _ok(conn.uid("STORE", str(uid), "+FLAGS.SILENT", _flags(add)))
    if remove:
        _ok(conn.uid("STORE", str(uid), "-FLAGS.SILENT", _flags(remove)))
    if move is not None and move != folder:
        _ok(conn.uid("MOVE", str(uid), _folder(conn, move)))


def label(
    server: Server,
    folder: str,
    uid: int,
    *,
    add: Sequence[str] = (),
    remove: Sequence[str] = (),
    move: str | None = None,
    imap_factory: ImapFactory = imaplib.IMAP4_SSL,
) -> None:
    """Set and clear flags of one mail and move it (module docstring)."""
    _session(server, imap_factory, lambda conn: _label(conn, folder, uid, add=add, remove=remove, move=move))
