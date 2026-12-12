"""TL serialisation of the MTProto double: exactly the constructors it reads and writes, from layer 233.

`SCHEMA` holds the constructor lines as the TL schema of Telethon 1.46.0 writes them, with two changes that keep the
bytes on the wire the same:

- Optional fields (``name:flags.N?type``) the double never writes are left out of the lines of the objects it writes.
  The lines of the requests it reads keep every optional field it understands; a request that sets any other flag
  bit is refused (`TLError`), so the double never misreads a request.
- MTProto fields of the type ``string`` that carry binary data (``pq``, ``encrypted_data``, ``g_a`` ...) are written
  as ``bytes``: in TL both are the same length-prefixed bytes; ``string`` values are ``str`` here, ``bytes`` values
  ``bytes``.

Objects are dictionaries: ``"_"`` names the constructor, the other keys its fields (a ``true`` flag is a bool, an
absent optional field None). `encode` writes one boxed object, `Reader.object` reads one.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any

VECTOR = 0x1CB5C415
BOOL_TRUE = 0x997275B5
BOOL_FALSE = 0xBC799737
_FIXED = {"int": "<i", "long": "<q", "double": "<d"}
_RAW = {"int128": 16, "int256": 32}

SCHEMA = (
    # MTProto: auth key creation and service messages.
    "resPQ#05162463 nonce:int128 server_nonce:int128 pq:bytes server_public_key_fingerprints:Vector<long> = ResPQ;",
    "p_q_inner_data#83c95aec pq:bytes p:bytes q:bytes nonce:int128 server_nonce:int128 new_nonce:int256"
    " = P_Q_inner_data;",
    "server_DH_params_ok#d0e8075c nonce:int128 server_nonce:int128 encrypted_answer:bytes = Server_DH_Params;",
    "server_DH_inner_data#b5890dba nonce:int128 server_nonce:int128 g:int dh_prime:bytes g_a:bytes server_time:int"
    " = Server_DH_inner_data;",
    "client_DH_inner_data#6643b654 nonce:int128 server_nonce:int128 retry_id:long g_b:bytes = Client_DH_Inner_Data;",
    "dh_gen_ok#3bcbf734 nonce:int128 server_nonce:int128 new_nonce_hash1:int128 = Set_client_DH_params_answer;",
    "req_pq_multi#be7e8ef1 nonce:int128 = ResPQ;",
    "req_DH_params#d712e4be nonce:int128 server_nonce:int128 p:bytes q:bytes public_key_fingerprint:long"
    " encrypted_data:bytes = Server_DH_Params;",
    "set_client_DH_params#f5045f1f nonce:int128 server_nonce:int128 encrypted_data:bytes"
    " = Set_client_DH_params_answer;",
    "msgs_ack#62d6b459 msg_ids:Vector<long> = MsgsAck;",
    "rpc_error#2144ca19 error_code:int error_message:string = RpcError;",
    "pong#347773c5 msg_id:long ping_id:long = Pong;",
    "ping#7abe77ec ping_id:long = Pong;",
    "ping_delay_disconnect#f3427b8c ping_id:long disconnect_delay:int = Pong;",
    # API types the double reads.
    "inputPeerEmpty#7f3b18ea = InputPeer;",
    "inputPeerSelf#7da07ec9 = InputPeer;",
    "inputPeerChat#35a95cb9 chat_id:long = InputPeer;",
    "inputPeerUser#dde8a54c user_id:long access_hash:long = InputPeer;",
    "inputPeerChannel#27bcbbfc channel_id:long access_hash:long = InputPeer;",
    "inputChannel#f35aec28 channel_id:long access_hash:long = InputChannel;",
    "inputReplyToMessage#75c1ad70 flags:# reply_to_msg_id:int = InputReplyTo;",
    "inputUserSelf#f7c1b13f = InputUser;",
    "inputUser#f21158c6 user_id:long access_hash:long = InputUser;",
    "inputClientProxy#75588b3f address:string port:int = InputClientProxy;",
    "codeSettings#ad253d78 flags:# allow_flashcall:flags.0?true current_number:flags.1?true allow_app_hash:flags.4?true"
    " allow_missed_call:flags.5?true allow_firebase:flags.7?true unknown_number:flags.9?true"
    " logout_tokens:flags.6?Vector<bytes> token:flags.8?string app_sandbox:flags.8?Bool = CodeSettings;",
    "inputCheckPasswordSRP#d27ff082 srp_id:long A:bytes M1:bytes = InputCheckPasswordSRP;",
    "inputMessagesFilterEmpty#57e2f66c = MessagesFilter;",
    # API types the double writes.
    "peerUser#59511722 user_id:long = Peer;",
    "peerChat#36c6019a chat_id:long = Peer;",
    "peerChannel#a2a5371e channel_id:long = Peer;",
    "user#b1b8cc83 flags:# self:flags.10?true flags2:# id:long access_hash:flags.0?long first_name:flags.1?string"
    " username:flags.3?string phone:flags.4?string = User;",
    "chatPhotoEmpty#37c1011c = ChatPhoto;",
    "chat#41cbf256 flags:# id:long title:string photo:ChatPhoto participants_count:int date:int version:int = Chat;",
    "channel#7ad15240 flags:# broadcast:flags.5?true megagroup:flags.8?true flags2:# id:long access_hash:flags.13?long"
    " title:string username:flags.6?string photo:ChatPhoto date:int = Chat;",
    "message#7600b9d3 flags:# out:flags.1?true post:flags.14?true flags2:# id:int from_id:flags.8?Peer peer_id:Peer"
    " reply_to:flags.3?MessageReplyHeader date:int message:string media:flags.9?MessageMedia = Message;",
    "messageService#7a800e0a flags:# out:flags.1?true post:flags.14?true id:int from_id:flags.8?Peer peer_id:Peer"
    " reply_to:flags.3?MessageReplyHeader date:int action:MessageAction = Message;",
    "messageReplyHeader#ddb5ab75 flags:# reply_to_msg_id:flags.4?int = MessageReplyHeader;",
    "messageMediaUnsupported#9f84f49e = MessageMedia;",
    "messageActionChatEditTitle#b5a1ce5a title:string = MessageAction;",
    "messages.chats#64ff9fd5 chats:Vector<Chat> = messages.Chats;",
    "peerNotifySettings#99622c0c flags:# = PeerNotifySettings;",
    "dialog#fc89f7f3 flags:# peer:Peer top_message:int read_inbox_max_id:int read_outbox_max_id:int unread_count:int"
    " unread_mentions_count:int unread_reactions_count:int unread_poll_votes_count:int"
    " notify_settings:PeerNotifySettings = Dialog;",
    "messages.dialogs#15ba6c40 dialogs:Vector<Dialog> messages:Vector<Message> chats:Vector<Chat> users:Vector<User>"
    " = messages.Dialogs;",
    "messages.dialogsSlice#71e094f3 count:int dialogs:Vector<Dialog> messages:Vector<Message> chats:Vector<Chat>"
    " users:Vector<User> = messages.Dialogs;",
    "messages.messages#1d73e7ea messages:Vector<Message> topics:Vector<ForumTopic> chats:Vector<Chat>"
    " users:Vector<User> = messages.Messages;",
    "messages.messagesSlice#5f206716 flags:# count:int messages:Vector<Message> topics:Vector<ForumTopic>"
    " chats:Vector<Chat> users:Vector<User> = messages.Messages;",
    "messages.channelMessages#c776ba4e flags:# pts:int count:int messages:Vector<Message> topics:Vector<ForumTopic>"
    " chats:Vector<Chat> users:Vector<User> = messages.Messages;",
    "contacts.resolvedPeer#7f077ad9 peer:Peer chats:Vector<Chat> users:Vector<User> = contacts.ResolvedPeer;",
    "updateShortSentMessage#9015e101 flags:# out:flags.1?true id:int pts:int pts_count:int date:int = Updates;",
    "auth.sentCodeTypeApp#3dbb5986 length:int = auth.SentCodeType;",
    "auth.sentCode#5e002502 flags:# type:auth.SentCodeType phone_code_hash:string = auth.SentCode;",
    "auth.authorization#2ea2c0d4 flags:# user:User = auth.Authorization;",
    "passwordKdfAlgoUnknown#d45ab096 = PasswordKdfAlgo;",
    "passwordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow#3a912d4a salt1:bytes salt2:bytes g:int p:bytes"
    " = PasswordKdfAlgo;",
    "securePasswordKdfAlgoUnknown#004a8537 = SecurePasswordKdfAlgo;",
    "account.password#957b50fb flags:# has_password:flags.2?true current_algo:flags.2?PasswordKdfAlgo"
    " srp_B:flags.2?bytes srp_id:flags.2?long new_algo:PasswordKdfAlgo new_secure_algo:SecurePasswordKdfAlgo"
    " secure_random:bytes = account.Password;",
    "updates.state#a56c2a3e pts:int qts:int date:int seq:int unread_count:int = updates.State;",
    "updates.differenceEmpty#5d75a138 date:int seq:int = updates.Difference;",
    "dcOption#18b7a10d flags:# id:int ip_address:string port:int = DcOption;",
    "config#cc1a241e flags:# date:int expires:int test_mode:Bool this_dc:int dc_options:Vector<DcOption>"
    " dc_txt_domain_name:string chat_size_max:int megagroup_size_max:int forwarded_count_max:int"
    " online_update_period_ms:int offline_blur_timeout_ms:int offline_idle_timeout_ms:int online_cloud_timeout_ms:int"
    " notify_cloud_delay_ms:int notify_default_delay_ms:int push_chat_period_ms:int push_chat_limit:int"
    " edit_time_limit:int revoke_time_limit:int revoke_pm_time_limit:int rating_e_decay:int stickers_recent_limit:int"
    " channels_read_media_period:int call_receive_timeout_ms:int call_ring_timeout_ms:int"
    " call_connect_timeout_ms:int call_packet_timeout_ms:int me_url_prefix:string caption_length_max:int"
    " message_length_max:int webfile_dc_id:int = Config;",
    # Requests the double serves.
    "invokeWithLayer#da9b0d0d {X:Type} layer:int query:!X = X;",
    "invokeWithoutUpdates#bf9459b7 {X:Type} query:!X = X;",
    "initConnection#c1cd5ea9 {X:Type} flags:# api_id:int device_model:string system_version:string app_version:string"
    " system_lang_code:string lang_pack:string lang_code:string proxy:flags.0?InputClientProxy params:flags.1?JSONValue"
    " query:!X = X;",
    "help.getConfig#c4f9186b = Config;",
    "users.getUsers#0d91a548 id:Vector<InputUser> = Vector<User>;",
    "updates.getState#edd4882a = updates.State;",
    "updates.getDifference#19c2f763 flags:# pts:int pts_limit:flags.1?int pts_total_limit:flags.0?int date:int qts:int"
    " qts_limit:flags.2?int = updates.Difference;",
    "auth.sendCode#a677244f phone_number:string api_id:int api_hash:string settings:CodeSettings = auth.SentCode;",
    "auth.signIn#8d52a951 flags:# phone_number:string phone_code_hash:string phone_code:flags.0?string"
    " email_verification:flags.1?EmailVerification = auth.Authorization;",
    "account.getPassword#548a30f5 = account.Password;",
    "auth.checkPassword#d18b4d16 password:InputCheckPasswordSRP = auth.Authorization;",
    "messages.getDialogs#a0f4cb4f flags:# exclude_pinned:flags.0?true offset_date:int offset_id:int"
    " offset_peer:InputPeer limit:int hash:long = messages.Dialogs;",
    "messages.getHistory#4423e6c5 peer:InputPeer offset_id:int offset_date:int add_offset:int limit:int max_id:int"
    " min_id:int hash:long = messages.Messages;",
    "messages.search#29ee847a flags:# peer:InputPeer q:string filter:MessagesFilter min_date:int max_date:int"
    " offset_id:int add_offset:int limit:int max_id:int min_id:int hash:long = messages.Messages;",
    "contacts.resolveUsername#725afbbc flags:# username:string referer:flags.0?string = contacts.ResolvedPeer;",
    "messages.sendMessage#fef48f62 flags:# no_webpage:flags.1?true silent:flags.5?true background:flags.6?true"
    " clear_draft:flags.7?true noforwards:flags.14?true update_stickersets_order:flags.15?true"
    " invert_media:flags.16?true allow_paid_floodskip:flags.19?true peer:InputPeer reply_to:flags.0?InputReplyTo"
    " message:string random_id:long entities:flags.3?Vector<MessageEntity> = Updates;",
    "messages.getChats#49e9528f id:Vector<long> = messages.Chats;",
    "channels.getChannels#0a7f6bbb id:Vector<InputChannel> = messages.Chats;",
)


class TLError(ValueError):
    """Bytes that are no object of `SCHEMA`; `constructor` is the unknown constructor ID, when that was the cause."""

    def __init__(self, text: str, constructor: int | None = None) -> None:
        super().__init__(text)
        self.constructor = constructor


@dataclass(frozen=True)
class Field:
    """One field of a constructor; `flag` names the flags field of an optional one."""

    name: str
    type: str
    flag: str | None = None
    bit: int = 0


@dataclass(frozen=True)
class Constructor:
    name: str
    id: int
    fields: tuple[Field, ...]


def parse_line(line: str) -> Constructor:
    """One schema line as a `Constructor` (generic parameters ``{X:Type}`` are skipped)."""
    head = line.partition(" = ")[0].split()
    name, _, number = head[0].partition("#")
    fields = []
    for token in head[1:]:
        if token.startswith("{"):
            continue
        field_name, _, kind = token.partition(":")
        if "?" in kind:
            condition, _, kind = kind.partition("?")
            flag, _, bit = condition.partition(".")
            fields.append(Field(field_name, kind, flag, int(bit)))
        else:
            fields.append(Field(field_name, kind))
    return Constructor(name, int(number, 16), tuple(fields))


BY_NAME = {c.name: c for c in map(parse_line, SCHEMA)}
BY_ID = {c.id: c for c in BY_NAME.values()}


def tl_bytes(data: bytes) -> bytes:
    """`data` as the TL type ``bytes`` (length prefix and padding to four bytes)."""
    head = bytes([len(data)]) if len(data) < 254 else b"\xfe" + len(data).to_bytes(3, "little")
    body = head + data
    return body + bytes(-len(body) % 4)


def _present(field: Field, value: Any) -> bool:
    return bool(value) if field.type == "true" else value is not None


def encode(obj: dict[str, Any]) -> bytes:
    """One boxed object."""
    constructor = BY_NAME[obj["_"]]
    out = [struct.pack("<I", constructor.id)]
    for field in constructor.fields:
        value = obj.get(field.name)
        if field.type == "#":
            # Several optional fields may share one bit (``account.password``), hence OR and not a sum.
            bits = 0
            for other in constructor.fields:
                if other.flag == field.name and _present(other, obj.get(other.name)):
                    bits |= 1 << other.bit
            out.append(struct.pack("<I", bits))
        elif field.type != "true" and (field.flag is None or value is not None):
            out.append(encode_value(field.type, value))
    return b"".join(out)


def encode_value(kind: str, value: Any) -> bytes:
    """One value of the TL type `kind`."""
    if kind in _FIXED:
        return struct.pack(_FIXED[kind], value)
    if kind in _RAW:
        return bytes(value)
    if kind in ("string", "bytes"):
        return tl_bytes(value.encode("utf-8") if kind == "string" else value)
    if kind == "Bool":
        return struct.pack("<I", BOOL_TRUE if value else BOOL_FALSE)
    if kind.startswith("Vector<"):
        item = kind[7:-1]
        return struct.pack("<Ii", VECTOR, len(value)) + b"".join(encode_value(item, v) for v in value)
    return encode(value)


class Reader:
    """Reads TL values from `data`; every short read or unknown constructor raises `TLError`."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def read(self, size: int) -> bytes:
        if self.pos + size > len(self.data):
            raise TLError(f"need {size} bytes at {self.pos} of {len(self.data)}")
        chunk = self.data[self.pos : self.pos + size]
        self.pos += size
        return chunk

    def unpack(self, fmt: str) -> Any:
        return struct.unpack(fmt, self.read(struct.calcsize(fmt)))[0]

    def peek_id(self) -> int:
        value: int = struct.unpack("<I", self.data[self.pos : self.pos + 4].ljust(4, b"\0"))[0]
        return value

    def tl_bytes(self) -> bytes:
        size = self.read(1)[0]
        head = 1
        if size == 254:
            size, head = int.from_bytes(self.read(3), "little"), 4
        data = self.read(size)
        self.read(-(head + size) % 4)
        return data

    def object(self) -> dict[str, Any]:
        """One boxed object of `SCHEMA`."""
        number = self.unpack("<I")
        constructor = BY_ID.get(number)
        if constructor is None:
            raise TLError(f"unknown constructor {number:08x}", number)
        return self.fields(constructor)

    def fields(self, constructor: Constructor, *, until: str | None = None) -> dict[str, Any]:
        """The fields of `constructor` (after its ID); with `until` it stops before that field."""
        out: dict[str, Any] = {"_": constructor.name}
        flags: dict[str, int] = {}
        for field in constructor.fields:
            if field.name == until:
                break
            if field.type == "#":
                value = self.unpack("<I")
                known = sum({1 << f.bit for f in constructor.fields if f.flag == field.name})  # bits may be shared
                if value & ~known:
                    raise TLError(f"{constructor.name}: unknown flags {value & ~known:#x}")
                flags[field.name] = value
            elif field.flag is not None and not flags[field.flag] >> field.bit & 1:
                out[field.name] = False if field.type == "true" else None
            elif field.type == "true":
                out[field.name] = True
            else:
                out[field.name] = self.value(field.type)
        return out

    def value(self, kind: str) -> Any:
        """One value of the TL type `kind` (``!X`` and every boxed type read as an object)."""
        if kind in _FIXED:
            return self.unpack(_FIXED[kind])
        if kind in _RAW:
            return self.read(_RAW[kind])
        if kind in ("string", "bytes"):
            data = self.tl_bytes()
            return data.decode("utf-8") if kind == "string" else data
        if kind == "Bool":
            return self._bool()
        if kind.startswith("Vector<"):
            if self.unpack("<I") != VECTOR:
                raise TLError("not a vector")
            return [self.value(kind[7:-1]) for _ in range(self.unpack("<i"))]
        return self.object()

    def _bool(self) -> bool:
        number = self.unpack("<I")
        if number not in (BOOL_TRUE, BOOL_FALSE):
            raise TLError(f"not a Bool: {number:08x}")
        return bool(number == BOOL_TRUE)
