"""Accounts, peers, messages and auth keys of the MTProto double, and the API methods it serves on them.

`Store.call` answers one request (its TL name and its fields as `agent_doubles.mtproto.tl` reads them) for one auth
key with the encoded result, or raises `RpcError`. Without a signed-in account only ``help.getConfig`` and the
sign-in methods are served; every other method answers ``AUTH_KEY_UNREGISTERED`` (401), as Telegram does for a key
that was never signed in or whose authorization was revoked.

Message IDs follow Telegram: one ascending counter per account for users and basic groups, one per channel.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from hashlib import sha1
from typing import Any

from agent_doubles.mtproto.crypto import DH_G, DH_PRIME_BYTES, SrpPassword
from agent_doubles.mtproto.tl import encode, encode_value

PEER_KINDS = ("user", "chat", "channel", "supergroup")
PAGE_LIMIT = 100
SRP_ALGO = "passwordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow"


class RpcError(Exception):
    """An ``rpc_error`` answer: `code` and Telegram's `message` (``FLOOD_WAIT_30``, ``PEER_ID_INVALID`` ...)."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"{code} {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Peer:
    """A user, basic group (``chat``), channel or supergroup as one account sees it."""

    kind: str
    id: int
    title: str
    username: str | None = None
    access_hash: int = 0

    @property
    def key(self) -> tuple[str, int]:
        """The TL peer type (``user``, ``chat`` or ``channel``) and the ID."""
        return ("channel" if self.kind in ("channel", "supergroup") else self.kind, self.id)

    @property
    def marked_id(self) -> int:
        """The ID as Telethon's ``utils.get_peer_id`` marks it: users as is, chats negative, channels -100…"""
        kind, ident = self.key
        return {"user": ident, "chat": -ident}.get(kind, -(10**12 + ident))

    def tl(self) -> dict[str, Any]:
        """The ``Peer`` object (``peerUser``, ``peerChat`` or ``peerChannel``)."""
        kind, ident = self.key
        return {"_": f"peer{kind.title()}", f"{kind}_id": ident}


@dataclass(frozen=True)
class Message:
    """A stored message; `id` ascends as Telegram counts (see the module documentation).

    `reply_to` is the ID of the message it answers, `media` gives it ``messageMediaUnsupported`` and `service` makes
    it a ``messageService`` that renames the chat to `text` (``messageActionChatEditTitle``).
    """

    id: int
    peer: Peer
    text: str
    date: int
    out: bool = False
    from_id: int | None = None
    reply_to: int | None = None
    media: bool = False
    service: bool = False


@dataclass(eq=False)
class Account:
    """A Telegram account of the double: its own user, its peers, messages and the messages sent through the API."""

    user_id: int
    first_name: str
    username: str | None
    phone: str
    code: str
    password: SrpPassword | None
    access_hash: int = field(default_factory=lambda: secrets.randbits(63))
    peers: dict[tuple[str, int], Peer] = field(default_factory=dict)
    messages: list[Message] = field(default_factory=list)
    sent: list[dict[str, Any]] = field(default_factory=list)
    random_ids: set[int] = field(default_factory=set)
    pts: int = 0
    last_id: int = 0
    channel_last_id: dict[int, int] = field(default_factory=dict)

    @property
    def me(self) -> Peer:
        """The account's own user (Saved Messages)."""
        return Peer("user", self.user_id, self.first_name, self.username, self.access_hash)

    def peer(self, key: tuple[str, int]) -> Peer | None:
        return self.me if key == self.me.key else self.peers.get(key)


@dataclass(eq=False)
class Authorization:
    """What an auth key is signed in as, and a sign-in in progress (sent code, then the 2FA password)."""

    account: Account | None = None
    code: tuple[Account, str] | None = None
    password: Account | None = None


@dataclass(eq=False)
class AuthKey:
    key: bytes
    auth: Authorization

    @property
    def key_id(self) -> bytes:
        return key_id(self.key)


def key_id(key: bytes) -> bytes:
    """The auth key ID as it travels: the low 64 bits of SHA-1 of the key."""
    return sha1(key).digest()[12:20]


def digits(phone: str) -> str:
    return "".join(ch for ch in phone if ch.isdigit())


class Store:
    """The state of one double; callers hold `lock` around `call` and every change."""

    def __init__(self, *, api_id: int, api_hash: str, dc_id: int, clock: Callable[[], float] = time.time) -> None:
        self.api_id = api_id
        self.api_hash = api_hash
        self.dc_id = dc_id
        self.clock = clock
        self.address = ("127.0.0.1", 0)
        self.other_dcs: list[int] = []
        """Further data centres ``help.getConfig`` names, all at `address` (`MtprotoDouble.add_dc`)."""
        self.lock = threading.RLock()
        self.accounts: list[Account] = []
        self.keys: dict[bytes, AuthKey] = {}
        self._public: dict[str, Callable[[dict[str, Any], Authorization], bytes]] = {
            "help.getConfig": self._config,
            "auth.sendCode": self._send_code,
            "auth.signIn": self._sign_in,
            "account.getPassword": self._get_password,
            "auth.checkPassword": self._check_password,
        }
        self._private: dict[str, Callable[[dict[str, Any], Account], bytes]] = {
            "users.getUsers": self._get_users,
            "updates.getState": self._get_state,
            "updates.getDifference": self._get_difference,
            "messages.getDialogs": self._get_dialogs,
            "messages.getHistory": self._get_history,
            "messages.search": self._search,
            "contacts.resolveUsername": self._resolve_username,
            "messages.sendMessage": self._send_message,
            "messages.getChats": self._get_chats,
            "channels.getChannels": self._get_channels,
        }

    def now(self) -> int:
        return int(self.clock())

    # --- state ----------------------------------------------------------------------------------------------

    def register_key(self, key: bytes, account: Account | None = None) -> AuthKey:
        """Register an auth key (signed in as `account`, if given).

        Telethon 1.46 keeps a DH result with a leading zero byte as 255 bytes and its StringSession pads it at the
        end, so the zero-padded form is registered as the same key as well.
        """
        auth = Authorization(account=account)
        for raw in {key, key.ljust(256, b"\0")}:
            self.keys[key_id(raw)] = AuthKey(raw, auth)
        return self.keys[key_id(key)]

    def revoke(self, account: Account) -> None:
        for key in self.keys.values():
            if key.auth.account is account:
                key.auth.account = None

    def add_message(
        self,
        account: Account,
        peer: Peer,
        text: str,
        *,
        date: int,
        out: bool,
        from_id: int | None,
        reply_to: int | None = None,
        media: bool = False,
        service: bool = False,
    ) -> Message:
        kind, ident = peer.key
        if kind == "channel":
            number = account.channel_last_id[ident] = account.channel_last_id.get(ident, 0) + 1
        else:
            number = account.last_id = account.last_id + 1
        message = Message(number, peer, text, date, out, from_id, reply_to, media, service)
        account.messages.append(message)
        return message

    def _account_for_phone(self, phone: str) -> Account | None:
        return next((a for a in self.accounts if digits(a.phone) == digits(phone)), None)

    # --- dispatch -------------------------------------------------------------------------------------------

    def call(self, name: str, args: dict[str, Any], key: AuthKey) -> bytes:
        """The encoded result of request `name`, or `RpcError`."""
        public = self._public.get(name)
        if public is not None:
            return public(args, key.auth)
        private = self._private.get(name)
        if private is None:
            raise RpcError(400, "METHOD_INVALID")
        if key.auth.account is None:
            raise RpcError(401, "AUTH_KEY_UNREGISTERED")
        return private(args, key.auth.account)

    # --- objects --------------------------------------------------------------------------------------------

    def _user(self, account: Account, peer: Peer) -> dict[str, Any]:
        own = peer.id == account.user_id
        return {
            "_": "user",
            "self": own,
            "id": peer.id,
            "access_hash": peer.access_hash,
            "first_name": peer.title,
            "username": peer.username,
            "phone": digits(account.phone) if own else None,
        }

    @staticmethod
    def _chat(peer: Peer) -> dict[str, Any]:
        if peer.kind == "chat":
            photo = {"_": "chatPhotoEmpty"}
            return {
                "_": "chat",
                "id": peer.id,
                "title": peer.title,
                "photo": photo,
                "participants_count": 1,
                "date": 0,
                "version": 1,
            }
        return {
            "_": "channel",
            "broadcast": peer.kind == "channel",
            "megagroup": peer.kind == "supergroup",
            "id": peer.id,
            "access_hash": peer.access_hash,
            "title": peer.title,
            "username": peer.username,
            "photo": {"_": "chatPhotoEmpty"},
            "date": 0,
        }

    @staticmethod
    def _message(message: Message) -> dict[str, Any]:
        sender = None if message.from_id is None else {"_": "peerUser", "user_id": message.from_id}
        reply = None if message.reply_to is None else {"_": "messageReplyHeader", "reply_to_msg_id": message.reply_to}
        common = {
            "out": message.out,
            # Telegram marks the messages of a broadcast channel as posts; Telethon then takes the channel as sender.
            "post": message.peer.kind == "channel",
            "id": message.id,
            "from_id": sender,
            "peer_id": message.peer.tl(),
            "reply_to": reply,
            "date": message.date,
        }
        if message.service:
            return {
                "_": "messageService",
                **common,
                "action": {"_": "messageActionChatEditTitle", "title": message.text},
            }
        media = {"_": "messageMediaUnsupported"} if message.media else None
        return {"_": "message", **common, "message": message.text, "media": media}

    def _entities(self, account: Account, peers: Iterable[Peer], messages: Iterable[Message]) -> dict[str, Any]:
        """The ``chats`` and ``users`` fields for `peers` and the senders of `messages`."""
        seen: dict[tuple[str, int], Peer] = {}
        for peer in [*peers, *(account.peer(("user", m.from_id)) for m in messages if m.from_id is not None)]:
            if peer is not None:
                seen.setdefault(peer.key, peer)
        users = [self._user(account, p) for p in seen.values() if p.kind == "user"]
        chats = [self._chat(p) for p in seen.values() if p.kind != "user"]
        return {"chats": chats, "users": users}

    def _input_peer(self, account: Account, obj: dict[str, Any]) -> Peer:
        if obj["_"] == "inputPeerSelf":
            return account.me
        kind = {"inputPeerUser": "user", "inputPeerChat": "chat", "inputPeerChannel": "channel"}.get(obj["_"], "")
        peer = account.peer((kind, obj.get(f"{kind}_id", 0)))
        if peer is None or peer.access_hash != obj.get("access_hash", 0):
            raise RpcError(400, "PEER_ID_INVALID")
        return peer

    # --- public methods -------------------------------------------------------------------------------------

    def _config(self, args: dict[str, Any], auth: Authorization) -> bytes:
        host, port = self.address
        now = self.now()
        numbers = {
            "chat_size_max": 200,
            "megagroup_size_max": 200000,
            "forwarded_count_max": 100,
            "online_update_period_ms": 210000,
            "offline_blur_timeout_ms": 5000,
            "offline_idle_timeout_ms": 30000,
            "online_cloud_timeout_ms": 300000,
            "notify_cloud_delay_ms": 30000,
            "notify_default_delay_ms": 1500,
            "push_chat_period_ms": 60000,
            "push_chat_limit": 2,
            "edit_time_limit": 172800,
            "revoke_time_limit": 2147483647,
            "revoke_pm_time_limit": 2147483647,
            "rating_e_decay": 2419200,
            "stickers_recent_limit": 200,
            "channels_read_media_period": 604800,
            "call_receive_timeout_ms": 20000,
            "call_ring_timeout_ms": 90000,
            "call_connect_timeout_ms": 30000,
            "call_packet_timeout_ms": 10000,
            "caption_length_max": 1024,
            "message_length_max": 4096,
            "webfile_dc_id": self.dc_id,
        }
        options = [
            {"_": "dcOption", "id": dc_id, "ip_address": host, "port": port} for dc_id in (self.dc_id, *self.other_dcs)
        ]
        return encode(
            {
                "_": "config",
                "date": now,
                "expires": now + 3600,
                "test_mode": False,
                "this_dc": self.dc_id,
                "dc_options": options,
                "dc_txt_domain_name": "",
                "me_url_prefix": "",
                **numbers,
            }
        )

    def _send_code(self, args: dict[str, Any], auth: Authorization) -> bytes:
        if args["api_id"] != self.api_id or args["api_hash"] != self.api_hash:
            raise RpcError(400, "API_ID_INVALID")
        account = self._account_for_phone(args["phone_number"])
        if account is None:
            raise RpcError(400, "PHONE_NUMBER_INVALID")
        phone_code_hash = secrets.token_hex(9)
        auth.code = (account, phone_code_hash)
        code_type = {"_": "auth.sentCodeTypeApp", "length": len(account.code)}
        return encode({"_": "auth.sentCode", "type": code_type, "phone_code_hash": phone_code_hash})

    def _sign_in(self, args: dict[str, Any], auth: Authorization) -> bytes:
        account = self._account_for_phone(args["phone_number"])
        if auth.code != (account, args["phone_code_hash"]):
            raise RpcError(400, "PHONE_CODE_EXPIRED")
        assert account is not None  # auth.code names an account
        if args["phone_code"] != account.code:
            raise RpcError(400, "PHONE_CODE_INVALID")
        auth.code = None
        if account.password is not None:
            auth.password = account
            raise RpcError(401, "SESSION_PASSWORD_NEEDED")
        return self._authorize(auth, account)

    def _authorize(self, auth: Authorization, account: Account) -> bytes:
        auth.account = account
        return encode({"_": "auth.authorization", "user": self._user(account, account.me)})

    def _get_password(self, args: dict[str, Any], auth: Authorization) -> bytes:
        account = auth.password or auth.account
        if account is None:
            raise RpcError(401, "AUTH_KEY_UNREGISTERED")
        answer: dict[str, Any] = {
            "_": "account.password",
            "new_algo": {"_": "passwordKdfAlgoUnknown"},
            "new_secure_algo": {"_": "securePasswordKdfAlgoUnknown"},
            "secure_random": secrets.token_bytes(32),
        }
        password = account.password
        if password is not None:
            password.challenge()
            algo = {"_": SRP_ALGO, "salt1": password.salt1, "salt2": password.salt2, "g": DH_G, "p": DH_PRIME_BYTES}
            answer.update(has_password=True, current_algo=algo, srp_B=password.srp_b, srp_id=password.srp_id)
        return encode(answer)

    def _check_password(self, args: dict[str, Any], auth: Authorization) -> bytes:
        account = auth.password
        check = args["password"]
        password = None if account is None else account.password
        if password is None or not password.check(check["srp_id"], check["A"], check["M1"]):
            raise RpcError(400, "PASSWORD_HASH_INVALID")
        assert account is not None  # it has a password
        auth.password = None
        return self._authorize(auth, account)

    # --- methods of a signed-in account ---------------------------------------------------------------------

    def _get_users(self, args: dict[str, Any], account: Account) -> bytes:
        # A user whose access hash does not match is left out, as Telegram does (Telethon asks with hash 0 for an
        # ID it has not seen and then raises ValueError).
        users = []
        for item in args["id"]:
            own = item["_"] == "inputUserSelf"
            peer = account.me if own else account.peer(("user", item["user_id"]))
            if peer is not None and (own or peer.access_hash == item["access_hash"]):
                users.append(self._user(account, peer))
        return encode_value("Vector<User>", users)

    def _get_chats(self, args: dict[str, Any], account: Account) -> bytes:
        peers = [account.peer(("chat", ident)) for ident in args["id"]]
        if None in peers:
            raise RpcError(400, "PEER_ID_INVALID")
        return encode({"_": "messages.chats", "chats": [self._chat(p) for p in peers if p is not None]})

    def _get_channels(self, args: dict[str, Any], account: Account) -> bytes:
        chats = []
        for item in args["id"]:
            peer = account.peer(("channel", item["channel_id"]))
            if peer is None or peer.access_hash != item["access_hash"]:
                raise RpcError(400, "CHANNEL_INVALID")
            chats.append(self._chat(peer))
        return encode({"_": "messages.chats", "chats": chats})

    def _get_state(self, args: dict[str, Any], account: Account) -> bytes:
        state = {"_": "updates.state", "pts": account.pts, "qts": 0, "date": self.now(), "seq": 0, "unread_count": 0}
        return encode(state)

    def _get_difference(self, args: dict[str, Any], account: Account) -> bytes:
        return encode({"_": "updates.differenceEmpty", "date": self.now(), "seq": 0})

    def _top(self, account: Account, peer: Peer) -> Message | None:
        return next((m for m in reversed(account.messages) if m.peer.key == peer.key), None)

    def _get_dialogs(self, args: dict[str, Any], account: Account) -> bytes:
        candidates = list(account.peers.values())
        if self._top(account, account.me) is not None:
            candidates.append(account.me)

        def order(peer: Peer) -> tuple[int, int]:
            top = self._top(account, peer)
            return (-1, -1) if top is None else (top.date, top.id)

        rows = sorted(candidates, key=order, reverse=True)
        start = 0
        if args["offset_peer"]["_"] != "inputPeerEmpty":
            after = self._input_peer(account, args["offset_peer"])
            start = next((i + 1 for i, peer in enumerate(rows) if peer.key == after.key), len(rows))
        page = rows[start : start + max(1, min(args["limit"], PAGE_LIMIT))]
        tops = [m for m in (self._top(account, peer) for peer in page) if m is not None]
        dialogs = [
            {
                "_": "dialog",
                "peer": peer.tl(),
                "top_message": max(order(peer)[1], 0),
                "read_inbox_max_id": 0,
                "read_outbox_max_id": 0,
                "unread_count": 0,
                "unread_mentions_count": 0,
                "unread_reactions_count": 0,
                "unread_poll_votes_count": 0,
                "notify_settings": {"_": "peerNotifySettings"},
            }
            for peer in page
        ]
        answer = {"dialogs": dialogs, "messages": [self._message(m) for m in tops]}
        answer.update(self._entities(account, page, tops))
        if start + len(page) < len(rows):
            return encode({"_": "messages.dialogsSlice", "count": len(rows), **answer})
        return encode({"_": "messages.dialogs", **answer})

    def _messages(
        self,
        account: Account,
        peer: Peer,
        args: dict[str, Any],
        *,
        before: int,
        since: int,
        query: str = "",
    ) -> bytes:
        """One page of the messages of `peer`, newest first (history and search share the paging fields)."""
        offset_id, max_id, min_id = args["offset_id"], args["max_id"], args["min_id"]
        matching = [
            m
            for m in reversed(account.messages)
            if m.peer.key == peer.key
            and query.casefold() in m.text.casefold()
            and m.date >= since
            and not (query and m.service)  # a text search finds no service message
        ]
        selected = [
            m
            for m in matching
            if (not offset_id or m.id < offset_id)
            and (not max_id or m.id < max_id)
            and m.id > min_id
            and (not before or m.date < before)
        ]
        start = max(args["add_offset"], 0)
        page = selected[start : start + max(1, min(args["limit"], PAGE_LIMIT))]
        answer = {"messages": [self._message(m) for m in page], "topics": [], **self._entities(account, [peer], page)}
        # As Telegram: a channel always answers channelMessages with its count; otherwise messages.messages when the
        # page holds every match, else messagesSlice with the count (Telethon's `.total`).
        if peer.key[0] == "channel":
            return encode({"_": "messages.channelMessages", "pts": account.pts, "count": len(matching), **answer})
        if len(page) == len(matching):
            return encode({"_": "messages.messages", **answer})
        return encode({"_": "messages.messagesSlice", "count": len(matching), **answer})

    def _get_history(self, args: dict[str, Any], account: Account) -> bytes:
        peer = self._input_peer(account, args["peer"])
        return self._messages(account, peer, args, before=args["offset_date"], since=0)

    def _search(self, args: dict[str, Any], account: Account) -> bytes:
        peer = self._input_peer(account, args["peer"])
        before = args["max_date"] + 1 if args["max_date"] else 0
        return self._messages(account, peer, args, before=before, since=args["min_date"], query=args["q"])

    def _resolve_username(self, args: dict[str, Any], account: Account) -> bytes:
        wanted = args["username"].casefold()
        for peer in [account.me, *account.peers.values()]:
            if peer.username is not None and peer.username.casefold() == wanted:
                answer = {"_": "contacts.resolvedPeer", "peer": peer.tl(), **self._entities(account, [peer], [])}
                return encode(answer)
        raise RpcError(400, "USERNAME_NOT_OCCUPIED")

    def _send_message(self, args: dict[str, Any], account: Account) -> bytes:
        peer = self._input_peer(account, args["peer"])
        random_id = args["random_id"]
        reply_to = None if args["reply_to"] is None else args["reply_to"]["reply_to_msg_id"]
        if reply_to is not None and not any(m.peer.key == peer.key and m.id == reply_to for m in account.messages):
            raise RpcError(400, "REPLY_MESSAGE_ID_INVALID")
        if random_id in account.random_ids:
            raise RpcError(500, "RANDOM_ID_DUPLICATE")
        account.random_ids.add(random_id)
        message = self.add_message(
            account, peer, args["message"], date=self.now(), out=True, from_id=None, reply_to=reply_to
        )
        account.sent.append({"peer": peer, "text": message.text, "random_id": random_id, "reply_to": reply_to})
        account.pts += 1
        update = {
            "_": "updateShortSentMessage",
            "out": True,
            "id": message.id,
            "pts": account.pts,
            "pts_count": 1,
            "date": message.date,
        }
        return encode(update)
