"""Direct messages between members of an organization (ADR-1050 C7; 11-agent-access.md section 8.4; the routes of
03-api.md section 4.12a, feature `direct_messages`).

- `message send --org <org> --to <user> --text <text|->`: the readers are computed from the organization's verified
  membership log - both persons and their active agents (`readers`) - the message is sealed under a fresh key wrapped
  to each of them and signed by the actor (`agent_runner.crypto.directmessage`), and sent with
  `POST /v1/direct-messages`. The hub refuses a reader set that does not match its log (`409 conflict`,
  `readers_changed`): the tool then reads the log again and seals once more, once.
- `message reply --message <id> --text <text|->`: reads the message (`GET /v1/direct-messages/{id}`), verifies it like
  `list` does and answers its other person in its organization, both taken from the verified header, with `reply_to` =
  the message; a message that does not verify is refused (`message_unverified`) and nothing is sent.
- `message list --org <org> [--with <user>] [--before <id>]`: without `--with` one page of the conversations of the
  user in the organization with the hub's unread counts and `total` (`--before` the other person of `next_before`);
  with it one page of the conversation, newest first (`--before` the message of `next_before`), each message verified
  (the author's key from the verified log, the header against the row - `id`, `org`, `author`, `to`, `reply_to` -, the
  author acting for the sender, the reader set: both persons and nobody but them and their agents, and the row being
  a message between the user and `--with` in `--org`) and opened with the actor's key; a message that fails any check is
  `verified: false` and carries no text. Only a failure that belongs to the message is such a check: a log the hub
  served that does not verify, or the refused log of an organization only the row names. A log that could not be read
  (an unreachable hub, a rate limit, a server error) ends the command with that error, as for `reply`.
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

from agent_platform import refusals
from agent_platform.account import Account, LogUnverifiable, unverified
from agent_platform.commands import Context, Tree, text_argument
from agent_platform.community import clean_text
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_runner.crypto import directmessage
from agent_runner.crypto.encoding import b64u_decode, format_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import USER, OrgState
from agent_runner.crypto.text import check_text

FEATURE = "direct_messages"
CONFIG = "/v1/config"
SWITCHED_OFF = "direct_messages_off"
READERS_CHANGED = "readers_changed"
UNVERIFIED = "message_unverified"
ROUTE = "/v1/direct-messages"
CONVERSATIONS_KEYS = frozenset({"org", "unread", "total", "complete", "next_before", "conversations"})
CONVERSATION_KEYS = frozenset({"with", "last_id", "last_at", "unread", "messages"})
READ_KEYS = frozenset({"org", "with", "unread", "marked"})
MAX_PAGE = 100
FOREIGN_LOG = frozenset({"not_found", "forbidden"})
"""The hub's refusals of the log of an organization a row names on its own: the row's failure, not the command's."""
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
        return check_text(text)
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
        refusals.again(error)
    account.forget(org)  # the hub's log names other readers: read it again and seal once more; a second refusal stays
    return _post(account, org, to, text, reply_to=reply_to, message_id=message_id)


def _row(value: object) -> dict[str, Any]:
    if not (isinstance(value, dict) and set(value) == ROW_KEYS and isinstance(value["message"], dict)):
        raise unverified("response_invalid")
    return value


def message(account: Account, message_id: str) -> dict[str, Any]:
    """One message of the user (`GET /v1/direct-messages/{id}`), as the hub stores it."""
    return _row(account.call("GET", f"{ROUTE}/{segment(message_id)}").get("message"))


def acts_for(state: OrgState, principal: str, user: str) -> bool:
    """`principal` is `user` or one of its agents in the log (removed ones included: the log keeps them)."""
    found = state.principals.get(principal)
    return principal == user or (found is not None and found.parent == user)


def _agrees(state: OrgState, row: dict[str, Any], header: dict[str, Any]) -> bool:
    """The header against the row, the author acting for the sender, and the reader set (ADR-1050 section 5,
    04-crypto.md section 4.19): both persons are readers and every reader is one of them or an agent of one of them."""
    keys = header.get("keys")
    if not isinstance(keys, dict):
        return False
    sender, recipient = str(row["from"]), str(row["to"])
    return (
        header.get("id") == row["id"]
        and header.get("org") == row["org"]
        and header.get("author") == row["author"]
        and header.get("to") == recipient
        and header.get("reply_to") == (row["reply_to"] or "")
        and acts_for(state, str(row["author"]), sender)
        and sender in keys
        and recipient in keys
        and all(acts_for(state, reader, sender) or acts_for(state, reader, recipient) for reader in keys)
    )


def log_state(account: Account, org: str, *, asked: bool) -> OrgState | None:
    """The verified membership log of `org`, or None when the failure is the row's own: a log the hub served that does
    not verify (`account.LogUnverifiable`) or - for the organization a row names that nobody asked for (`asked`
    false) - the hub's `not_found`/`forbidden` for its log (an organization the user is no member of). Every other
    failure (an unreachable hub, a rate limit, a server error, an answer out of form, a refusal of the organization
    asked for) says nothing about a message and ends the command with it."""
    try:
        return account.org_log(org).state
    except LogUnverifiable:
        return None
    except PlatformError as error:
        if asked or error.fields.get("hub_error") not in FOREIGN_LOG:
            raise
        return None


def _item(row: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "org", "from", "author", "to", "reply_to", "thread", "created_at", "read_at")
    return {key: row[key] for key in keys}


def _unverified(row: dict[str, Any], code: str) -> dict[str, Any]:
    return {**_item(row), "verified": False, "text": None, "code": code}


def checked(
    account: Account, row: dict[str, Any], state: OrgState | None, pair: tuple[str, str] | None = None
) -> dict[str, Any]:
    """The row with its verified text under the log `state` of its organization, or `verified: false` and no text
    (`log_unverifiable` without a log; module docstring). `pair` (the user and the other person of a requested
    conversation) also requires the row to be a message between exactly those two."""
    if state is None:
        return _unverified(row, "log_unverifiable")
    try:
        author = state.principals.get(str(row["author"]))
        header = row["message"].get("header")
        if author is None or not isinstance(header, dict):
            raise CryptoError("signature_invalid")
        between = pair is None or (row["from"], row["to"]) in (pair, pair[::-1])
        if not (between and _agrees(state, row, header)):
            raise CryptoError("header_invalid")
        body = directmessage.open_message(
            account.signer.kem, account.actor, row["message"], b64u_decode(author.sig, 32)
        )
    except CryptoError as error:
        return _unverified(row, error.code)
    return {**_item(row), "verified": True, "text": body["text"]}


def opened(account: Account, row: dict[str, Any], pair: tuple[str, str] | None = None) -> dict[str, Any]:
    """A row that names its own organization (nobody asked for one: `message reply`), checked under that
    organization's log (`log_state`, `checked`)."""
    return checked(account, row, log_state(account, str(row["org"]), asked=False), pair)


def is_count(value: object) -> bool:
    """A count of the hub: a non-negative integer (a bool is none)."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _conversation_row(value: object) -> bool:
    """One row of `GET /v1/direct-messages/conversations` as the contract has it: exactly `CONVERSATION_KEYS`, `with`
    and `last_id` IDs, `last_at` a time text, `unread` a count, `messages` at least 1."""
    return (
        isinstance(value, dict)
        and set(value) == CONVERSATION_KEYS
        and is_uuid7(value["with"])
        and is_uuid7(value["last_id"])
        and isinstance(value["last_at"], str)
        and is_count(value["unread"])
        and is_count(value["messages"])
        and value["messages"] >= 1
    )


def _conversations_answer(answer: dict[str, Any], org: str) -> bool:
    """The answer as the contract has it: exactly `CONVERSATIONS_KEYS`, the org asked for, counts, `complete` true
    exactly when `next_before` is null (else an ID), at most `MAX_PAGE` rows, each `_conversation_row`."""
    if set(answer) != CONVERSATIONS_KEYS:
        return False
    listed, complete, after = answer["conversations"], answer["complete"], answer["next_before"]
    return (
        answer["org"] == org
        and is_count(answer["unread"])
        and is_count(answer["total"])
        and isinstance(complete, bool)
        and complete == (after is None)
        and (after is None or is_uuid7(after))
        and isinstance(listed, list)
        and len(listed) <= MAX_PAGE
        and all(_conversation_row(row) for row in listed)
    )


def conversations(account: Account, org: str, before: str | None = None) -> dict[str, Any]:
    """One page of the user's conversations in `org` (`before`: the other person named by `next_before`); an answer
    out of contract is `hub_refused`, `response_invalid`."""
    query = {"org": org, **({} if before is None else {"before": before})}
    answer = account.call("GET", f"{ROUTE}/conversations?{urlencode(query)}")
    if not _conversations_answer(answer, org):
        raise unverified("response_invalid")
    return {key: answer[key] for key in ("org", "unread", "total", "complete", "next_before", "conversations")}


def conversation(account: Account, org: str, other: str, before: str | None) -> dict[str, Any]:
    """One page of the conversation with `other`, each message verified (`checked`) under the log of `org`, read once
    before the page (a failure to read it ends the command, `log_state`); a row of another organization - also a
    genuine message of the same two persons in another organization they share - is no message of this conversation
    and fails before any log is read. An answer out of contract (org and other person as asked, `total` and `unread`
    counts, `next_before` an ID or null, at most `MAX_PAGE` rows) is `hub_refused`, `response_invalid`."""
    state = log_state(account, org, asked=True)
    query = {"org": org, "with": other, **({} if before is None else {"before": before})}
    answer = account.call("GET", f"{ROUTE}?{urlencode(query)}")
    rows, after = answer.get("messages"), answer.get("next_before")
    if not (
        answer.get("org") == org
        and answer.get("with") == other
        and isinstance(rows, list)
        and len(rows) <= MAX_PAGE
        and is_count(answer.get("total"))
        and is_count(answer.get("unread"))
        and (after is None or is_uuid7(after))
    ):
        raise unverified("response_invalid")
    pair = (account.user_id, other)
    listed = [_row(row) for row in rows]
    return {
        "org": org,
        "with": other,
        "total": answer["total"],
        "unread": answer["unread"],
        "next_before": after,
        "messages": [
            checked(account, row, state, pair) if row["org"] == org else _unverified(row, "header_invalid")
            for row in listed
        ],
    }


def reply(account: Account, message_id: str, text: str) -> dict[str, Any]:
    """Answer the other person of a message in its organization. The message is verified first (`opened`); its org and
    other person come from the verified header (the author acting for the sender, `to`), never from the hub's row
    alone. A message that does not verify, or that is not the user's, is refused (`hub_refused`,
    `message_unverified`, `verified: false`, `cause` the failed check) and nothing is sent."""
    row = message(account, message_id)
    item = opened(account, row)
    header = row["message"]["header"]
    me = account.user_id
    if not item["verified"] or me not in (row["from"], row["to"]) or header["id"] != message_id:
        raise PlatformError("hub_refused", reason=UNVERIFIED, verified=False, cause=item.get("code", "header_invalid"))
    other = header["to"] if row["from"] == me else row["from"]
    return send(account, str(header["org"]), str(other), text, reply_to=message_id)


def mark_read(account: Account, org: str, other: str, until: str) -> dict[str, Any]:
    """Mark the messages from `other` as read up to `until`; the answer has exactly `READ_KEYS`, the org and the other
    person asked for, and counts for `unread` and `marked`."""
    answer = account.call("PUT", f"{ROUTE}/read", {"org": org, "with": other, "until": until})
    if not (
        set(answer) == READ_KEYS
        and answer.get("org") == org
        and answer.get("with") == other
        and is_count(answer.get("marked"))
        and is_count(answer.get("unread"))
    ):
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
    _require_on(account)
    if other is None:
        return conversations(account, org, before)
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
    list_cmd.add_argument(
        "--before", help="the next page: `next_before` of the page before (a user ID without --with, else a message ID)"
    )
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
