"""Executor of `mail.find` (ADR-099 sections 4 to 7; 05-runner.md section 12.2; `<area>/executors.py:EXECUTORS`).

The device reads the mailbox itself - no work VM, no browser VM, no slot: the session names a mailbox released to its
workgroup (`mailboxes.choose`), the runner opens the record on the device and looks into the mailbox over IMAP
(`reader.find`, in a thread: any number of operations read any number of mailboxes at once).

- **Waiting** (`wait_seconds` > 0): it looks every `POLL_SECONDS` until a mail matches or the wait ends; only mails
  that arrived at or after `since` count - without `since`, at or after `RECENT_SECONDS` before the request (a mail the
  session triggered just before it asked counts). No match in time is no failure (`timed_out: true`).
- **Answer**: `{mailbox {id, name, email}, messages, waited_seconds, timed_out}`; the texts of the oldest answered mails
  are left out (`text_truncated`) until the answer is at most `MAX_ANSWER_BYTES`.
- **Audit** (section 7): every outcome writes `mail.read` through the outbox (target the mailbox) with the operation,
  the owner, the folder, the number of mails, the seconds waited, whether the wait ran out and the result - never an
  address, subject, text, link or the password.
- **Failures**: `not_found` (no such mailbox released here, or the mail of `id` is gone), `upstream_error` (the server
  refused the sign-in or a command), `timeout` (the server did not answer in time; retryable), `hub_unreachable`.
- **The provider's own sign-in** (ADR-904 stage S2c): a mailbox with `oauth` first gets the hub's yes for this use
  and then a short-lived access token and the checked address of its IMAP host from `oauth.access` (once per
  operation; every look of a wait signs in with it, `AUTHENTICATE XOAUTH2`). Its failures (`rights_denied` when the hub
  refuses this device - on a platform runner device always, rule E-62 - or for an address that is not public,
  `hub_unreachable`, `upstream_error` with the remedy "sign in again", `timeout`) are audited like every outcome, with
  nothing looked at.
"""

from __future__ import annotations

import asyncio
import json
import ssl
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.errors import MessageError
from email.message import EmailMessage
from typing import Any

from agent_runner.mail import mailboxes, oauth, reader, writer
from agent_runner.operations.extensions import OperationContext, OperationFailed

POLL_SECONDS = 5.0
RECENT_SECONDS = 120
MAX_ANSWER_BYTES = 200 * 1024
DEFAULT_LIMIT = 5
REFUSED = "The mailbox server refused the sign-in; its owner checks the mailbox in the settings under Mailboxes."
COMMAND = "The mailbox server refused a command; try again later."
SLOW = "The mailbox server did not answer in time; try again later."
GONE = "There is no such mail in this mailbox anymore."
TLS = "The mailbox server's certificate was not accepted; its owner checks the IMAP host in the settings."
BROKEN = "The mailbox could not be read; try again later."
imap_factory: reader.ImapFactory | None = None
"""Tests replace the IMAP connection factory (None: `imaplib.IMAP4_SSL`)."""
pinned_factory: reader.ImapFactory | None = None
"""Tests replace the factory of the connection to a checked address (None: `reader.PinnedIMAP4_SSL`)."""


def _time(text: object) -> datetime | None:
    if not isinstance(text, str):
        return None
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def query(params: Any, now: datetime) -> reader.Query:
    """The look a request asks for (module docstring)."""
    since = _time(params.get("since"))
    if since is None and params.get("wait_seconds", 0) > 0:
        since = now - timedelta(seconds=RECENT_SECONDS)
    uid = None
    if "id" in params:
        folder, number = str(params["id"]).split(":")
        uid = (folder, int(number))
    return reader.Query(
        folder=params.get("folder", "all"),
        sender=params.get("from"),
        subject=params.get("subject"),
        since=since,
        until=_time(params.get("until")),
        limit=params.get("limit", DEFAULT_LIMIT),
        body=bool(params.get("body", False)),
        uid=uid,
    )


def _time_text(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def _message(found: reader.Message) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": found.id,
        "folder": found.folder,
        "from": found.sender,
        "to": found.to,
        "subject": found.subject,
        "date": _time_text(found.date),
        "size": found.size,
    }
    if found.text is not None:
        item["text"] = found.text
        item["links"] = found.links or []
        if found.text_truncated:
            item["text_truncated"] = True
    return item


def answer(mailbox: mailboxes.Mailbox, found: list[reader.Message], waited: int, timed_out: bool) -> dict[str, Any]:
    """The result object, within `MAX_ANSWER_BYTES`."""
    messages = [_message(item) for item in found]
    result = {
        "mailbox": {"id": mailbox.id, "name": mailbox.name, "email": mailbox.email},
        "messages": messages,
        "waited_seconds": waited,
        "timed_out": timed_out,
    }
    for item in reversed(messages):
        if len(json.dumps(result).encode()) <= MAX_ANSWER_BYTES:
            break
        if item.get("text") or item.get("links"):
            item["text"], item["links"], item["text_truncated"] = "", [], True
    return result


async def _audit(ctx: OperationContext, mailbox: mailboxes.Mailbox, detail: dict[str, Any]) -> None:
    op, env = ctx.operation, ctx.env
    row = {
        "action": "mail.read",
        "result": "ok" if detail["result"] == "ok" else "failed",
        "task_id": op.task_id,
        "session_id": op.session_id,
        "target_kind": "credential",
        "target_id": mailbox.id,
        "detail": {
            "operation_id": op.id,
            "owner_id": mailbox.owner_id,
            "folder": ctx.params.get("folder", "all"),
            **detail,
        },
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", row)


async def _look(server: reader.Server, look: reader.Query) -> list[reader.Message]:
    factories: dict[str, reader.ImapFactory] = {}
    if imap_factory is not None:
        factories["imap_factory"] = imap_factory
    if pinned_factory is not None:
        factories["pinned_factory"] = pinned_factory
    return await asyncio.to_thread(reader.find, server, look, **factories)


async def _server(ctx: OperationContext, mailbox: mailboxes.Mailbox) -> reader.Server:
    """The server to sign in to: as stored, or with an access token of the provider's own sign-in (`oauth.access`)."""
    if mailbox.grant is None:
        return mailbox.server
    try:
        found = await oauth.access(ctx.context, mailbox, ctx.operation.id)
    finally:
        mailbox.grant.body.clear()
    return replace(mailbox.server, token=found.token, address=found.address)


async def find(ctx: OperationContext) -> dict[str, Any]:
    env, params = ctx.env, ctx.params
    mailbox = mailboxes.choose(await mailboxes.released(ctx.context, ctx.session), str(params["mailbox"]))
    look = query(params, datetime.fromtimestamp(env.wall(), UTC))
    wait = int(params.get("wait_seconds", 0))
    start = env.clock()
    try:
        server = await _server(ctx, mailbox)
    except OperationFailed as failed:
        await _audit(ctx, mailbox, {"count": 0, "waited_seconds": 0, "timed_out": False, "result": failed.code})
        raise
    deadline = start + wait
    found: list[reader.Message] = []
    outcome, failure = "ok", None
    try:
        while True:
            found = await _look(server, look)
            if found or env.clock() >= deadline:
                break
            await asyncio.sleep(min(POLL_SECONDS, max(deadline - env.clock(), 0.0)))
    except reader.Refused as refused:
        outcome = "upstream_error"
        failure = OperationFailed("upstream_error", message=REFUSED if refused.login else COMMAND)
    except ssl.SSLError:
        outcome = "upstream_error"
        failure = OperationFailed("upstream_error", message=TLS)
    except (TimeoutError, OSError):
        outcome = "timeout"
        failure = OperationFailed("timeout", retryable=True, message=SLOW)
    except Exception:
        outcome = "upstream_error"
        failure = OperationFailed("upstream_error", message=BROKEN)
    if failure is None and look.uid is not None and not found:
        outcome, failure = "not_found", OperationFailed("not_found", message=GONE)
    waited = min(int(env.clock() - start), 330)
    timed_out = failure is None and not found and wait > 0
    await _audit(
        ctx, mailbox, {"count": len(found), "waited_seconds": waited, "timed_out": timed_out, "result": outcome}
    )
    if failure is not None:
        try:
            raise failure
        finally:  # no cycle with its traceback (`GitHubClient._ask`)
            del failure
    return answer(mailbox, found, waited, timed_out)


# --- writing (ADR-904 stage S2a) ---

NO_SMTP = (
    "This mailbox has no SMTP server, so it sends nothing; its owner adds one with agent-platform mailbox change"
    " --smtp-host --smtp-port."
)
NO_FOLDER = "The mailbox has no such folder, or the mail is gone; nothing was done."
NO_MOVE = "The mailbox server cannot move mails (no IMAP MOVE); nothing was moved."
SEND_REFUSED = "The mail server refused the sender, every recipient or the mail; nothing was sent."
SEND_UNSURE = (
    "The mail server did not answer properly; the mail may have been sent. Check the mailbox's sent folder (mail.find)"
    " before you send it again."
)
DRAFT_UNSURE = (
    "The mailbox server did not answer properly; the draft may have been stored. Do not draft it again blindly."
)
SIGN_IN_REFUSED = f"{REFUSED} Nothing was sent or stored."
NOT_REACHED = "The mailbox server could not be reached; nothing was sent or stored. Try again later."
NOT_COMPOSED = (
    "The mail cannot be written: an address is one a mail header does not accept, or its subject or body holds text"
    " that cannot be encoded as UTF-8 (for example a lone surrogate character); nothing was sent or stored. Correct"
    " them and request it again."
)
PROVIDER_SIGN_IN = (
    "This mailbox signs in with the provider's own sign-in, which mail.draft, mail.send and mail.label do not use yet;"
    " nothing was sent or stored. Write with a mailbox that signs in with an IMAP password."
)
"""ADR-904 stage S2a writes with the IMAP password (and SMTP with the same sign-in); a mailbox with `oauth` (stage S2c)
fails visibly before the hub is asked, until a later step adopts `oauth.access` for the writing operations."""
smtp_factory: writer.SmtpFactory | None = None
"""Tests replace the SMTP connection factory (None: `smtplib.SMTP_SSL`)."""


def _draft(params: Mapping[str, Any]) -> writer.Draft:
    return writer.Draft(
        to=tuple(params.get("to", ())),
        cc=tuple(params.get("cc", ())),
        bcc=tuple(params.get("bcc", ())),
        subject=str(params.get("subject", "")),
        body=str(params.get("body", "")),
    )


def _imap() -> dict[str, Any]:
    return {} if imap_factory is None else {"imap_factory": imap_factory}


def _smtp() -> dict[str, Any]:
    return {} if smtp_factory is None else {"smtp_factory": smtp_factory}


FAILURES: tuple[tuple[type[Exception], str, str], ...] = (
    (writer.Missing, "not_found", NO_FOLDER),
    (writer.Unsupported, "upstream_error", NO_MOVE),
    (writer.SendRefused, "upstream_error", SEND_REFUSED),
    (ssl.SSLError, "upstream_error", TLS),
)
"""Errors of the mailbox servers that end a writing operation with the same code and sentence whatever it asked."""


def _failure(error: Exception, *, unsure: str | None) -> OperationFailed:
    """The operation's failure for an error of the mailbox servers; `unsure`: the sentence of a request that may have
    changed the mailbox when the server stopped answering (a send, an append), which is then never retried; None for
    a request that may run again (a label). A server that could not be reached at all (`writer.NotSent`) changed
    nothing: retryable, and the sentence says so."""
    if isinstance(error, reader.Refused):
        return OperationFailed("upstream_error", message=SIGN_IN_REFUSED if error.login else COMMAND)
    if isinstance(error, writer.NotSent):
        return OperationFailed("timeout", retryable=True, message=NOT_REACHED)
    found = next(((code, text) for kind, code, text in FAILURES if isinstance(error, kind)), None)
    if found is not None:
        return OperationFailed(found[0], message=found[1])
    if isinstance(error, (TimeoutError, OSError)):
        slow = OperationFailed("timeout", retryable=True, message=SLOW)
        return slow if unsure is None else OperationFailed("timeout", message=unsure)
    return OperationFailed("upstream_error", message=unsure or BROKEN)


async def _write_audit(ctx: OperationContext, mailbox: mailboxes.Mailbox, action: str, count: int, result: str) -> None:
    op, env = ctx.operation, ctx.env
    row = {
        "action": "mail.write",
        "result": "ok" if result == "ok" else "failed",
        "task_id": op.task_id,
        "session_id": op.session_id,
        "target_kind": "credential",
        "target_id": mailbox.id,
        "detail": {
            "operation_id": op.id,
            "owner_id": mailbox.owner_id,
            "action": action,
            "recipients": count,
            "result": result,
        },
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", row)


async def _allowed(ctx: OperationContext, mailbox: mailboxes.Mailbox) -> None:
    """Ask the hub until it allows the use (module docstring of `mailboxes`): while it holds a `mail.send` for the
    owner's confirmation the device asks again after the seconds the hub names (rule E-76); a refusal raises."""
    while (again := await mailboxes.use(ctx.context, ctx.session, mailbox, ctx.operation.id)) is not None:
        await asyncio.sleep(again)


def _composed(email: str, asked: writer.Draft, now: float, *, bcc: bool) -> EmailMessage:
    """The mail of a draft, serialised once so that an address or a text a mail header refuses fails here, before
    anything is asked or sent (`params_invalid`, audited as `mail.write`): also the mailbox's own address, which its
    record may hold in a form `Address` cannot parse (`email.errors.HeaderParseError`, a `MessageError` that is no
    `ValueError`; Review 2 of #967)."""
    try:
        mail = writer.compose(email, asked, now, bcc=bcc)
        mail.as_bytes()
    except (ValueError, TypeError, MessageError):
        raise OperationFailed("params_invalid", message=NOT_COMPOSED) from None
    return mail


async def _write[T](
    ctx: OperationContext,
    action: str,
    count: int,
    prepare: Callable[[mailboxes.Mailbox], T],
    work: Callable[[mailboxes.Mailbox, T], dict[str, Any]],
    *,
    unsure: str | None,
) -> dict[str, Any]:
    """One writing operation: the released mailbox, every local precondition (a mailbox with an IMAP password -
    `PROVIDER_SIGN_IN` for one with the provider's own sign-in of stage S2c; `prepare`: the SMTP server, the mail
    composed) before the hub is asked, the hub's decision, the work in a thread, the audit `mail.write` (operation,
    owner, action, number of recipients, outcome - never content)."""
    mailbox = mailboxes.choose(await mailboxes.released(ctx.context, ctx.session), str(ctx.params["mailbox"]))
    try:
        if mailbox.grant is not None:
            raise OperationFailed("upstream_error", message=PROVIDER_SIGN_IN)
        prepared = prepare(mailbox)
        await _allowed(ctx, mailbox)
    except OperationFailed as failed:
        await _write_audit(ctx, mailbox, action, count, failed.code)
        raise
    try:
        result = await asyncio.to_thread(work, mailbox, prepared)
    except Exception as error:
        failure = _failure(error, unsure=unsure)
        await _write_audit(ctx, mailbox, action, count, failure.code)
        try:
            raise failure from None
        finally:
            del failure
    await _write_audit(ctx, mailbox, action, count, "ok")
    return {"mailbox": {"id": mailbox.id, "name": mailbox.name, "email": mailbox.email}, **result}


async def draft(ctx: OperationContext) -> dict[str, Any]:
    """`mail.draft`: a plain-text draft in the drafts folder (ADR-904 stage S2a)."""
    asked = _draft(ctx.params)
    now = ctx.env.wall()

    def prepare(mailbox: mailboxes.Mailbox) -> EmailMessage:
        return _composed(mailbox.email, asked, now, bcc=True)

    def work(mailbox: mailboxes.Mailbox, mail: EmailMessage) -> dict[str, Any]:
        writer.store_draft(mailbox.server, mail, **_imap())
        return {"message_id": str(mail["Message-ID"]), "drafted": True}

    return await _write(ctx, "draft", len(asked.recipients), prepare, work, unsure=DRAFT_UNSURE)


Prepared = tuple[writer.Smtp, EmailMessage, EmailMessage | None]


async def send(ctx: OperationContext) -> dict[str, Any]:
    """`mail.send`: a plain-text mail as the mailbox's owner, with a copy in the sent folder unless the server keeps one
    itself (ADR-904 stage S2a, decision 8)."""
    asked = _draft(ctx.params)
    now = ctx.env.wall()

    def prepare(mailbox: mailboxes.Mailbox) -> Prepared:
        if mailbox.smtp is None:
            raise OperationFailed("upstream_error", message=NO_SMTP)
        mail = _composed(mailbox.email, asked, now, bcc=False)
        copy = None
        if not mailbox.smtp.saves_sent:
            copy = _composed(mailbox.email, asked, now, bcc=True)
            del copy["Message-ID"]
            copy["Message-ID"] = mail["Message-ID"]
        return mailbox.smtp, mail, copy

    def work(mailbox: mailboxes.Mailbox, prepared: Prepared) -> dict[str, Any]:
        smtp, mail, copy = prepared
        refused, stored = writer.send(
            mailbox.server, smtp, mail, asked.recipients, sent_copy=copy, **_smtp(), **_imap()
        )
        return {
            "message_id": str(mail["Message-ID"]),
            "recipients": len(asked.recipients) - refused,
            "refused": refused,
            "sent_copy": stored,
        }

    return await _write(ctx, "send", len(asked.recipients), prepare, work, unsure=SEND_UNSURE)


async def label(ctx: OperationContext) -> dict[str, Any]:
    """`mail.label`: flags of one mail of a `mail.find` answer and a move to another folder (ADR-904 stage S2a)."""
    params = ctx.params
    folder, number = str(params["id"]).split(":")
    move = params.get("move")

    def work(mailbox: mailboxes.Mailbox, _prepared: None) -> dict[str, Any]:
        writer.label(
            mailbox.server,
            folder,
            int(number),
            add=tuple(params.get("add", ())),
            remove=tuple(params.get("remove", ())),
            move=move,
            **_imap(),
        )
        return {"id": params["id"], "moved_to": move}

    return await _write(ctx, "label", 0, lambda _mailbox: None, work, unsure=None)


EXECUTORS: dict[str, Callable[..., Any]] = {
    "mail.find": find,
    "mail.draft": draft,
    "mail.send": send,
    "mail.label": label,
}
