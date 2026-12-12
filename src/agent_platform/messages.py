"""Direct messages between members of an organization (ADR-1050 C7; 11-agent-access.md section 8.4; the routes of
03-api.md section 4.12a, feature `direct_messages`).

- `message send --org <org> --to <user> --text <text|->`: the readers are computed from the organization's verified
  membership log - both persons and their active agents (`readers`) - the message is sealed under a fresh key wrapped
  to each of them and signed by the actor (`agent_runner.crypto.directmessage`), and sent with
  `POST /v1/direct-messages`. The hub refuses a reader set that does not match its log (`409 conflict`,
  `readers_changed`): the tool then reads the log again and seals once more, once.
- `message reply --message <id> --text <text|->`: reads the message (`GET /v1/direct-messages/{id}`) and answers its
  other person in its organization with `reply_to` = the message.
- `message list --org <org> [--with <user>] [--before <message>]`: without `--with` the conversations of the user in
  the organization with the hub's unread counts; with it one page of the conversation, newest first, each message
  verified (the author's key from the verified log, the header against the row, the author acting for the sender) and
  opened with the actor's key; a message that fails any check is `verified: false` and carries no text.
- `message read --org <org> --with <user> --until <message>`: marks the messages from `--with` as read up to
  `--until` (`PUT /v1/direct-messages/read`).

The texts are cleaned like the community's (`community.clean_text`) and checked by the format's rule. The feature is
the hub's switch (ADR-906 section 11): `features.direct_messages` of `GET /v1/config` is read first, and while it is not
true every command ends as `hub_refused`, `reason` `direct_messages_off`, before anything else is asked.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree, text_argument
from agent_platform.community import clean_text
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_runner.crypto import directmessage
from agent_runner.crypto.encoding import b64u_decode, format_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import USER, OrgState

FEATURE = "direct_messages"
CONFIG = "/v1/config"
SWITCHED_OFF = "direct_messages_off"
READERS_CHANGED = "readers_changed"
ROUTE = "/v1/direct-messages"
ROW_KEYS = frozenset({"id", "org", "from", "author", "to", "reply_to", "thread", "created_at", "read_at", "message"})


def enabled(account: Account) -> bool:
    """Whether the hub has direct messages switched on: `features.direct_messages` of its signed `GET /v1/config` is
    true. Anything else is off; a failure of the request stays what it is (an unreachable hub is not a switched-off
    one)."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


def _require_on(account: Account) -> None:
    if not enabled(account):
        raise PlatformError("hub_refused", reason=SWITCHED_OFF)


def _id(value: str, reason: str) -> str:
    if not is_uuid7(value):
        raise PlatformError("invalid_argument", reason=reason)
    return value


def _text(value: str) -> str:
    text = clean_text(value)
    try:
        return directmessage.check_text(text)
    except CryptoError:
        raise PlatformError("invalid_argument", reason="text") from None


def is_person(state: OrgState, user: str) -> bool:
    """`user` is an active user member of the organization in its verified log."""
    member = state.member(user)
    return member is not None and member.kind == USER


def readers(state: OrgState, sender: str, recipient: str) -> dict[str, bytes]:
    """Reader ID -> X25519 public key: both persons and their active agents (ADR-1050 section 1)."""
    found = [sender, recipient]
    for person in (sender, recipient):
        found += [agent.id for agent in state.agents_of(person)]
    return {reader: b64u_decode(state.principals[reader].kem, 32) for reader in sorted(set(found))}


def _seal(account: Account, org: str, to: str, text: str, *, reply_to: str, message_id: str) -> dict[str, Any]:
    state = account.org_log(org).state
    sender = account.user_id  # whether the sender may write there is the hub's check (`403 forbidden`)
    if to == sender or not is_person(state, to):
        raise PlatformError("invalid_argument", reason="to")
    return directmessage.seal_message(
        id=message_id,
        org=org,
        author=account.signer.sig,
        author_id=account.actor,
        to=to,
        reply_to=reply_to,
        ts=format_time(datetime.now(UTC)),
        readers=readers(state, sender, to),
        text=text,
    )


def _readers_changed(error: PlatformError) -> bool:
    return error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == READERS_CHANGED


def _sent(answer: dict[str, Any], message_id: str, org: str) -> dict[str, Any]:
    if not (
        answer.get("id") == message_id
        and answer.get("org") == org
        and is_uuid7(answer.get("thread"))
        and isinstance(answer.get("created_at"), str)
        and isinstance(answer.get("replayed"), bool)
    ):
        raise unverified("response_invalid")
    return {key: answer[key] for key in ("id", "org", "thread", "created_at", "replayed")}


def _post(account: Account, org: str, to: str, text: str, *, reply_to: str, message_id: str) -> dict[str, Any]:
    message = _seal(account, org, to, text, reply_to=reply_to, message_id=message_id)
    answer = account.call("POST", ROUTE, {"message": message})
    return {**_sent(answer, message_id, org), "to": to}


def send(account: Account, org: str, to: str, text: str, reply_to: str = "") -> dict[str, Any]:
    """Seal and send one message (module docstring); the hub's answer, checked, with `to`."""
    message_id = uuid7()
    try:
        return _post(account, org, to, text, reply_to=reply_to, message_id=message_id)
    except PlatformError as error:
        if not _readers_changed(error):
            raise
    account.forget(org)  # the hub's log names other readers: read it again and seal once more; a second refusal stays
    return _post(account, org, to, text, reply_to=reply_to, message_id=message_id)


def _row(value: object) -> dict[str, Any]:
    if not (isinstance(value, dict) and set(value) == ROW_KEYS and isinstance(value["message"], dict)):
        raise unverified("response_invalid")
    return value


def message(account: Account, message_id: str) -> dict[str, Any]:
    """One message of the user (`GET /v1/direct-messages/{id}`), as the hub stores it."""
    return _row(account.call("GET", f"{ROUTE}/{segment(message_id)}").get("message"))


def opened(account: Account, row: dict[str, Any]) -> dict[str, Any]:
    """The row with its verified text, or `verified: false` and no text (module docstring)."""
    item = {key: row[key] for key in ("id", "org", "from", "author", "to", "reply_to", "thread", "created_at")}
    item["read_at"] = row["read_at"]
    try:
        state = account.org_log(str(row["org"])).state
        author = state.principals.get(str(row["author"]))
        header = row["message"].get("header")
        if author is None or not isinstance(header, dict):
            raise CryptoError("signature_invalid")
        agrees = (
            header.get("id") == row["id"]
            and header.get("org") == row["org"]
            and header.get("author") == row["author"]
            and header.get("to") == row["to"]
            and state.acting(author.id) == row["from"]
        )
        if not agrees:
            raise CryptoError("header_invalid")
        body = directmessage.open_message(
            account.signer.kem, account.actor, row["message"], b64u_decode(author.sig, 32)
        )
    except (CryptoError, PlatformError) as error:
        code = error.code if isinstance(error, CryptoError) else "log_unverifiable"
        return {**item, "verified": False, "text": None, "code": code}
    return {**item, "verified": True, "text": body["text"]}


def conversations(account: Account, org: str) -> dict[str, Any]:
    answer = account.call("GET", f"{ROUTE}/conversations?{urlencode({'org': org})}")
    listed = answer.get("conversations")
    if answer.get("org") != org or not isinstance(listed, list):
        raise unverified("response_invalid")
    return {"org": org, "unread": answer.get("unread"), "complete": answer.get("complete"), "conversations": listed}


def conversation(account: Account, org: str, other: str, before: str | None) -> dict[str, Any]:
    query = {"org": org, "with": other, **({} if before is None else {"before": before})}
    answer = account.call("GET", f"{ROUTE}?{urlencode(query)}")
    rows = answer.get("messages")
    if answer.get("org") != org or answer.get("with") != other or not isinstance(rows, list):
        raise unverified("response_invalid")
    return {
        "org": org,
        "with": other,
        "total": answer.get("total"),
        "unread": answer.get("unread"),
        "next_before": answer.get("next_before"),
        "messages": [opened(account, _row(row)) for row in rows],
    }


def reply(account: Account, message_id: str, text: str) -> dict[str, Any]:
    """Answer the other person of a message in its organization."""
    row = message(account, message_id)
    other = row["to"] if row["from"] == account.user_id else row["from"]
    return send(account, str(row["org"]), str(other), text, reply_to=message_id)


def mark_read(account: Account, org: str, other: str, until: str) -> dict[str, Any]:
    answer = account.call("PUT", f"{ROUTE}/read", {"org": org, "with": other, "until": until})
    if answer.get("org") != org or answer.get("with") != other or not isinstance(answer.get("marked"), int):
        raise unverified("response_invalid")
    return answer


# --- commands ---


def _send(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    org, to = _id(args.org, "org"), _id(args.to, "to")
    text = _text(text_argument(args, context))
    _require_on(account)
    return send(account, org, to, text)


def _reply(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    message_id = _id(args.message, "message")
    text = _text(text_argument(args, context))
    _require_on(account)
    return reply(account, message_id, text)


def _list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    org = _id(args.org, "org")
    other = None if args.with_ is None else _id(args.with_, "with")
    before = None if args.before is None else _id(args.before, "before")
    if other is None and before is not None:
        raise PlatformError("invalid_argument", reason="before")
    _require_on(account)
    if other is None:
        return conversations(account, org)
    return conversation(account, org, other, before)


def _read(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    org, other, until = _id(args.org, "org"), _id(args.with_, "with"), _id(args.until, "until")
    _require_on(account)
    return mark_read(account, org, other, until)


def register(tree: Tree) -> None:
    group = tree.group("message", "direct messages between members of an organization")
    send_cmd = tree.command(
        group,
        "send",
        _send,
        "write a direct message to another member of an organization (end-to-end encrypted)",
        example='agent-platform message send --org <org_id> --to <user_id> --text "Can you look at #12?"',
        words="nachricht schreiben senden direktnachricht privat mitglied message send direct dm chat write person",
        then="agent-platform message list --org <org_id> --with <user_id>",
    )
    send_cmd.add_argument("--org", required=True, help="the organization both of you belong to")
    send_cmd.add_argument("--to", required=True, help="the user ID of the recipient (`member list`)")
    send_cmd.add_argument("--text", required=True, help="the text (at most 2000 characters), or - to read stdin")
    reply_cmd = tree.command(
        group,
        "reply",
        _reply,
        "answer a direct message",
        example='agent-platform message reply --message <message_id> --text "Done."',
        words="antworten antwort nachricht reply answer respond direct message dm",
        then="agent-platform message list --org <org_id> --with <user_id>",
    )
    reply_cmd.add_argument("--message", required=True, help="the message to answer (`message list`)")
    reply_cmd.add_argument("--text", required=True, help="the text (at most 2000 characters), or - to read stdin")
    list_cmd = tree.command(
        group,
        "list",
        Account.reading(_list),
        "list your conversations in an organization, or the messages of one conversation, newest first",
        example="agent-platform message list --org <org_id> --with <user_id>",
        words="nachrichten lesen liste ungelesen posteingang messages list read inbox unread conversations dm",
        then="agent-platform message reply --message <message_id> --text <text>",
        trim="first",
    )
    list_cmd.add_argument("--org", required=True, help="the organization")
    list_cmd.add_argument("--with", dest="with_", help="the other person: list the messages of this conversation")
    list_cmd.add_argument("--before", help="the next page: the message ID of `next_before`")
    read_cmd = tree.command(
        group,
        "read",
        _read,
        "mark the messages of a conversation as read up to one message",
        example="agent-platform message read --org <org_id> --with <user_id> --until <message_id>",
        words="gelesen markieren nachricht read mark seen messages",
    )
    read_cmd.add_argument("--org", required=True, help="the organization")
    read_cmd.add_argument("--with", dest="with_", required=True, help="the other person")
    read_cmd.add_argument("--until", required=True, help="the newest message to mark as read")
