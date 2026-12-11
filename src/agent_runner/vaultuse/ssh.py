"""SSH keys of the agent vault forwarded into a work VM job as an SSH agent connection (ADR-101 decision 2, ADR-904
decision 9, stage S1d; 13-work-vm.md section 5, 05-runner.md section 12.3d).

A session names up to `MAX_KEYS` items of kind `ssh_key` in `workvm_exec` (`ssh_keys`). The device that starts the job
asks the hub for each item for the session and the tool `ssh` (`item.use`): the hub decides (rule E-76) - the item's
policy, the owner's release of the item for exactly this task (reason `vm`, the release of stage S1c), the kind (reason
`kind`, `agent_hub.vault.store.SSH_KINDS`) and, when the owner switched it on, the owner's confirmation of the session
(reason `confirm`, decision 9) - and only the device rule E-62 names gets the record. That device opens the key in its
own memory (`open_keys`) and **never hands it to the VM**: the job gets an agent socket (`SSH_AUTH_SOCK`) whose requests
the VM's helper relays to the device (`agent_runner.workvm.sshagent`), and the device answers them here (`Agent`). The
key never lands in a file of the VM or of the device, a log, the audit or a result.

**The agent** answers the requests of the SSH agent protocol (the IETF draft of the OpenSSH agent protocol) that a
client needs: the list of the keys (`REQUEST_IDENTITIES`), a signature (`SIGN_REQUEST`) and the extension
`session-bind@openssh.com`, by which an OpenSSH client (8.9 or later) binds the connection to the host it talks to.
Every other request - adding, removing or locking keys, other extensions - is answered `FAILURE`: the keys are the
items of the job and nothing else. A message of more than `MAX_MESSAGE` bytes ends the connection.

**The owner's hosts.** An item may name the hosts its key may sign in to (field `hosts`, one known_hosts line per line:
host patterns, key type, the host's public key; at most `MAX_HOSTS`). The device cannot know which host a client
connects to by its name - the VM's root, which is the session, could claim any - but the bind is signed by the host's
own key over the session's ID, which this agent verifies. So a key with hosts signs only when every bind of the
connection names one of the owner's host keys with a valid signature, the last bind is an authentication (not a
forwarding), and the data to sign is an authentication request of exactly that session. A connection without a bind
(an older client, a client of its own) gets no signature of such a key. Only an item without the field `hosts` signs
for any host - which hosts are production the platform does not know: the owner keeps production out of the hosts of an
item, and production is reached only through the bastion and its existing rules (ADR-904 decision 9). A `hosts` field
that names no host (only blank lines or comments) fails closed: the key is refused with its reason (`HOSTS_EMPTY`),
never read as "any host" (Review 2 of #921).

**How long a decision holds.** Each answer of the hub for the tool `ssh` says how long its decision holds
(`valid_seconds`); the device asks again before it answers a message after that time (`still_allowed`,
`agent_runner.workvm.sshagent`) and refuses a key whose answer does not say it (`decision_missing`).

**A VM of the session alone** (decision of the main agent of stage S1d on decision 9): while the release asks for a
confirmation per session, the hub's answer says `session_vm_only` and the device carries it out - the key serves only
a job in a work VM of scope `session` of that very session (`Key.session_vm_only`, `SESSION_VM`), because in a task VM
every main session of the task could use the agent socket of a confirmed session's job.

Kinds of keys: Ed25519, ECDSA (P-256, P-384, P-521) and RSA (signatures `rsa-sha2-256` and `rsa-sha2-512` only, never
SHA-1), unencrypted OpenSSH or PEM text; an encrypted key or another type is refused before the job starts.
"""

from __future__ import annotations

import base64
import binascii
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature

from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import item

TOOL = "ssh"
"""The tool of the item's policy (`agent_hub.vault.store.SSH_TOOL`)."""
KINDS = frozenset({"ssh_key"})
MAX_KEYS = 4
"""The SSH keys of one job (`common.json#/$defs/vault_ssh_keys`, an answer bound of the job spec)."""
MAX_HOSTS = 64
"""The host entries of one item (an answer bound: the agent compares each bind with them)."""
MAX_MESSAGE = 256 * 1024
"""The longest agent message (OpenSSH's own bound of the agent protocol); a longer one ends the connection."""
MAX_BINDS = 16
"""The binds of one connection (OpenSSH's own bound); a further one is refused."""
MAX_SESSION_ID = 128
"""The longest session ID of a bind (OpenSSH's own bound); a longer one fails the bind and keeps nothing of it."""

FAILURE, SUCCESS = 5, 6
REQUEST_IDENTITIES, IDENTITIES_ANSWER = 11, 12
SIGN_REQUEST, SIGN_RESPONSE = 13, 14
EXTENSION = 27
RSA_SHA2_256, RSA_SHA2_512 = 2, 4
USERAUTH_REQUEST = 50
SESSION_BIND = b"session-bind@openssh.com"
ANSWER_FAILURE = bytes([FAILURE])
ANSWER_SUCCESS = bytes([SUCCESS])
_CURVES: Mapping[str, tuple[type[ec.EllipticCurve], type[hashes.HashAlgorithm]]] = {
    "nistp256": (ec.SECP256R1, hashes.SHA256),
    "nistp384": (ec.SECP384R1, hashes.SHA384),
    "nistp521": (ec.SECP521R1, hashes.SHA512),
}
_CURVE_NAMES: Mapping[str, str] = {"secp256r1": "nistp256", "secp384r1": "nistp384", "secp521r1": "nistp521"}
_RSA: Mapping[bytes, type[hashes.HashAlgorithm]] = {b"rsa-sha2-256": hashes.SHA256, b"rsa-sha2-512": hashes.SHA512}

WORDS = item.Words(
    reasons={
        "revoked": "The vault item is revoked; no SSH key was forwarded. The owner adds a new item.",
        "expired": (
            "The vault item has expired; no SSH key was forwarded. The owner renews it (agent-platform vault rotate)."
        ),
        "workgroup": (
            "The vault item's policy does not name this workgroup; no SSH key was forwarded. The owner releases it with"
            " agent-platform vault policy --wg."
        ),
        "task": (
            "The vault item's policy does not name this task; no SSH key was forwarded. The owner releases it with"
            " agent-platform vault policy --task (or --any-task)."
        ),
        "tool": (
            "The vault item's policy does not allow SSH forwarding; no SSH key was forwarded. The owner allows it with"
            " agent-platform vault policy --tool ssh (or --any-tool)."
        ),
        "owner": (
            "This personal vault item serves only its owner's tasks in a workgroup of the owner's private organization"
            " in which the owner alone writes (ADR-904 decision 13); no SSH key was forwarded."
        ),
        "vm": (
            "The owner has not released this vault item into the VMs of this task, the release ended (at most 8"
            " hours), or the task's workgroup has a writer other than the task's owner or a write release to support"
            " now (ADR-904 decision 3); no SSH key was forwarded. The owner releases it with agent-platform vault vm"
            " --id <item> --task <task>."
        ),
        "kind": "Only a vault item of kind ssh_key is forwarded as an SSH key; no SSH key was forwarded.",
        "confirm": (
            "The owner asks to confirm each session before an SSH key reaches it (ADR-904 decision 9), and has not"
            " confirmed this session; no SSH key was forwarded. The owner confirms it with agent-platform vault confirm"
            " --id <item> --session <session>."
        ),
    },
    central=(
        "This device may not forward vault items for this session; no SSH key was forwarded. For a session on a"
        " platform device only the central executor of the platform opens them (rule E-62, ADR-538), which has no path"
        " into a work VM yet (step P7); a session on a device of its organization can use them now."
    ),
    kind="A vault item of kind {kind} is not an SSH key; use an item of kind ssh_key.",
)
KEY_UNUSABLE = (
    "The SSH key of the vault item cannot be used: it is encrypted, or not an Ed25519, ECDSA or RSA key in OpenSSH or"
    " PEM text; no SSH key was forwarded. The owner stores it again unencrypted with agent-platform vault rotate."
)
SESSION_VM = (
    "The owner asks to confirm each session before an SSH key reaches it (ADR-904 decision 9), so the key serves only a"
    " job in a work VM of this session alone, not a task VM other sessions of the task share; no SSH key was forwarded"
    " and nothing ran. Request a VM of your own (request_operation type workvm.request with scope session) and run the"
    " command there."
)
DECISION_MISSING = (
    "The hub's answer for the SSH key does not say how long its decision holds (valid_seconds); no SSH key was"
    " forwarded and nothing ran. The hub of this device is older than the device; try again once it is updated."
)
HOSTS_UNUSABLE = (
    "The hosts of the SSH key's vault item are not known_hosts lines (host patterns, key type, public key; at most"
    f" {MAX_HOSTS}, no marker); no SSH key was forwarded. The owner stores them again with agent-platform vault rotate."
)
HOSTS_EMPTY = (
    "The hosts of the SSH key's vault item name no host (only blank lines or comments); such a key signs for no host,"
    " so no SSH key was forwarded. The owner names the hosts with agent-platform vault rotate, or removes the field"
    " hosts to let the key sign for any host."
)


class _Short(Exception):
    """A message that ends before one of its fields."""


class Reader:
    """The fields of one message of the SSH wire format (RFC 4251 section 5)."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.at = 0

    def take(self, size: int) -> bytes:
        if self.at + size > len(self.data):
            raise _Short
        piece = self.data[self.at : self.at + size]
        self.at += size
        return piece

    def byte(self) -> int:
        return self.take(1)[0]

    def uint32(self) -> int:
        return int(struct.unpack(">I", self.take(4))[0])

    def string(self) -> bytes:
        return self.take(self.uint32())

    def mpint(self) -> int:
        return int.from_bytes(self.string(), "big", signed=True)

    def end(self) -> bool:
        return self.at == len(self.data)


def string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def mpint(value: int) -> bytes:
    """A non-negative integer as an SSH `mpint` (a leading zero byte keeps the sign)."""
    raw = value.to_bytes((value.bit_length() + 8) // 8, "big") if value else b""
    return string(raw)


@dataclass
class Key:
    """One opened SSH key of a job: the item, its public key blob and the owner's host keys (empty: any host); the
    private key is never printed and lives only here."""

    item_id: str
    scope: str
    blob: bytes
    hosts: frozenset[bytes]
    host_count: int
    private: Any = field(repr=False)
    signatures: int = 0
    refused: int = 0
    session_vm_only: bool = False
    """The hub's answer: the owner's release asks for a confirmation per session, so the key serves only a job in a
    VM of the session alone (ADR-904 decision 9, `SESSION_VM`)."""
    valid_seconds: int = 0
    """The hub's answer: how long its decision on the key holds before the device asks again (`valid_seconds`)."""
    retry_after: int | None = None
    """The hub's `Retry-After` seconds of its last answer when it could not be reached (`429`, `5xx`), else None."""

    def forget(self) -> None:
        """Drop the private key (the job ended, or the hub refused the item)."""
        self.private = None


def _blob(public: Any) -> bytes:
    text = public.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    return base64.b64decode(text.split()[1])


def private_key(text: str) -> Any:
    """The private key of an item's `private_key` (module docstring), `CheckFailed` `params_invalid` otherwise."""
    data = text.encode("utf-8")
    try:
        if b"OPENSSH PRIVATE KEY" in data:
            key: Any = serialization.load_ssh_private_key(data, password=None)
        else:
            key = serialization.load_pem_private_key(data, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise CheckFailed("params_invalid", message=KEY_UNUSABLE) from None
    curve_ok = not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name in _CURVE_NAMES
    if not isinstance(key, ed25519.Ed25519PrivateKey | ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey) or not curve_ok:
        raise CheckFailed("params_invalid", message=KEY_UNUSABLE)
    return key


def host_keys(text: str | None) -> tuple[frozenset[bytes], int]:
    """The public key blobs of the owner's host entries and their count (module docstring); `CheckFailed` otherwise.
    Only an item without the field (None) has no entries, which means any host; a field without an entry fails closed
    (`HOSTS_EMPTY`)."""
    if text is None:
        return frozenset(), 0
    blobs: list[bytes] = []
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        if len(words) < 3 or words[0].startswith("@") or len(blobs) >= MAX_HOSTS:
            raise CheckFailed("params_invalid", message=HOSTS_UNUSABLE)
        try:
            blob = base64.b64decode(words[2], validate=True)
            kind = Reader(blob).string()
        except (binascii.Error, ValueError, _Short):
            raise CheckFailed("params_invalid", message=HOSTS_UNUSABLE) from None
        if kind != words[1].encode("ascii", errors="replace"):
            raise CheckFailed("params_invalid", message=HOSTS_UNUSABLE)
        blobs.append(blob)
    if not blobs:
        raise CheckFailed("params_invalid", message=HOSTS_EMPTY)
    return frozenset(blobs), len(blobs)


def key_of(opened: item.Opened) -> Key:
    """The SSH key of an opened item (module docstring)."""
    private = private_key(opened.fields["private_key"])
    hosts, count = host_keys(opened.fields.get("hosts"))
    return Key(opened.item_id, opened.scope, _blob(private.public_key()), hosts, count, private)


async def open_keys(context: Any, session_id: str, item_ids: Sequence[str]) -> list[Key]:
    """Each item asked from the hub for the session and the tool `ssh`, opened and turned into a `Key`, right before
    the job starts; `CheckFailed` with the reason otherwise (nothing of an earlier item is kept)."""
    keys: list[Key] = []
    try:
        for item_id in item_ids:
            found, answer = await item.use_answer(context, session_id, item_id, TOOL, KINDS, words=WORDS)
            valid = valid_seconds(answer)
            if valid is None:
                raise CheckFailed(DECISION_MISSING_CODE, message=DECISION_MISSING)
            keys.append(key_of(found))
            keys[-1].session_vm_only = answer.get("session_vm_only") is True
            keys[-1].valid_seconds = valid
    except CheckFailed:
        for key in keys:
            key.forget()
        raise
    return keys


SESSION_VM_CODE = "session_vm"
"""The code of `still_allowed` for a key the hub now serves only in a VM of the session alone (`session_vm_only`) while
the job runs in another VM: the key is dropped like after a refusal of the hub."""
DECISION_MISSING_CODE = "decision_missing"
"""The code of `still_allowed` for an answer without `valid_seconds`: the device cannot tell how long the decision
holds, so the key is dropped."""


def valid_seconds(answer: Mapping[str, Any]) -> int | None:
    """The validity of the hub's decision in its answer (`valid_seconds`, a positive integer), None without it."""
    found = answer.get("valid_seconds")
    return found if type(found) is int and found > 0 else None


async def still_allowed(context: Any, session_id: str, key: Key, *, own_vm: bool) -> str | None:
    """The hub's decision on the key when its last one ran out (the hub decides each use, rule E-76): None while it
    allows it (its new validity kept in `key.valid_seconds`), else the code of its refusal (`rights_denied`,
    `not_found`, `hub_unreachable`, ...), `decision_missing` for an answer without `valid_seconds`, or `session_vm` when
    the answer says `session_vm_only` (the owner switched the release to a confirmation per session during the job) and
    the job does not run in a work VM of scope `session` of this session (`own_vm` false)."""
    key.retry_after = None
    try:
        answer = await item.ask(context, session_id, key.item_id, TOOL, WORDS)
    except item.Unreachable as unreachable:
        key.retry_after = unreachable.retry_after
        return unreachable.code
    except CheckFailed as refused:
        return refused.code
    only, valid = answer.get("session_vm_only") is True, valid_seconds(answer)
    answer.clear()
    if valid is None:
        return DECISION_MISSING_CODE
    key.valid_seconds = valid
    return SESSION_VM_CODE if only and not own_vm else None


# --- the agent ---------------------------------------------------------------------------------------------------


def _verify(host_blob: bytes, signature: bytes, data: bytes) -> bool:
    """Whether `signature` (SSH signature blob) is the host key's signature of `data`."""
    try:
        kind = Reader(host_blob).string().decode("ascii")
        public: Any = serialization.load_ssh_public_key(kind.encode() + b" " + base64.b64encode(host_blob))
        sig = Reader(signature)
        algorithm, raw = sig.string(), sig.string()
        if isinstance(public, ed25519.Ed25519PublicKey) and algorithm == b"ssh-ed25519":
            public.verify(raw, data)
            return True
        if isinstance(public, ec.EllipticCurvePublicKey) and algorithm == kind.encode():
            values = Reader(raw)
            der = encode_dss_signature(values.mpint(), values.mpint())
            public.verify(der, data, ec.ECDSA(_CURVES[kind.rsplit("-", 1)[1]][1]()))
            return True
        if isinstance(public, rsa.RSAPublicKey) and algorithm in _RSA:
            public.verify(raw, data, padding.PKCS1v15(), _RSA[algorithm]())
            return True
    except (InvalidSignature, ValueError, UnsupportedAlgorithm, UnicodeDecodeError, KeyError, _Short):
        return False
    return False


def _sign(key: Key, data: bytes, flags: int) -> bytes | None:
    """The SSH signature blob of `data` with the key, None for an RSA request without SHA-2 (never SHA-1)."""
    private = key.private
    if isinstance(private, ed25519.Ed25519PrivateKey):
        return string(b"ssh-ed25519") + string(private.sign(data))
    if isinstance(private, ec.EllipticCurvePrivateKey):
        name = _CURVE_NAMES[private.curve.name]
        r, s = decode_dss_signature(private.sign(data, ec.ECDSA(_CURVES[name][1]())))
        return string(f"ecdsa-sha2-{name}".encode()) + string(mpint(r) + mpint(s))
    if flags & RSA_SHA2_512:
        algorithm = b"rsa-sha2-512"
    elif flags & RSA_SHA2_256:
        algorithm = b"rsa-sha2-256"
    else:
        return None
    return string(algorithm) + string(private.sign(data, padding.PKCS1v15(), _RSA[algorithm]()))


@dataclass(frozen=True)
class Bind:
    """One `session-bind@openssh.com` of a connection: the host key, the session's ID, a forwarding or not."""

    host: bytes
    session: bytes
    forwarding: bool


class Agent:
    """The SSH agent of one connection of a job: the job's keys (shared by its connections) and the binds of this
    connection (module docstring)."""

    def __init__(self, keys: Sequence[Key]) -> None:
        self.keys = keys
        self.binds: list[Bind] = []
        self.bind_failed = False

    def answer(self, message: bytes) -> bytes:
        """The answer to one agent message (without its length); `FAILURE` for anything it does not serve."""
        try:
            reader = Reader(message)
            kind = reader.byte()
            if kind == REQUEST_IDENTITIES and reader.end():
                return self._identities()
            if kind == SIGN_REQUEST:
                return self._sign(reader.string(), reader.string(), reader.uint32())
            if kind == EXTENSION:
                return self._extension(reader)
        except _Short:
            return ANSWER_FAILURE
        return ANSWER_FAILURE

    def usable(self) -> list[Key]:
        return [key for key in self.keys if key.private is not None]

    def _identities(self) -> bytes:
        keys = self.usable()
        body = b"".join(string(key.blob) + string(f"vault:{key.item_id}".encode()) for key in keys)
        return bytes([IDENTITIES_ANSWER]) + struct.pack(">I", len(keys)) + body

    def _sign(self, blob: bytes, data: bytes, flags: int) -> bytes:
        key = next((key for key in self.usable() if key.blob == blob), None)
        if key is None:
            return ANSWER_FAILURE
        if not self._permitted(key, data):
            key.refused += 1
            return ANSWER_FAILURE
        signature = _sign(key, data, flags)
        if signature is None:
            key.refused += 1
            return ANSWER_FAILURE
        key.signatures += 1
        return bytes([SIGN_RESPONSE]) + string(signature)

    def _permitted(self, key: Key, data: bytes) -> bool:
        """The owner's hosts (module docstring): every bind names one of them, the last is an authentication, and the
        data is an authentication request of exactly that session."""
        if not key.hosts:
            return True
        if self.bind_failed or not self.binds or self.binds[-1].forwarding:
            return False
        if any(bind.host not in key.hosts for bind in self.binds):
            return False
        try:
            request = Reader(data)
            return request.string() == self.binds[-1].session and request.byte() == USERAUTH_REQUEST
        except _Short:
            return False

    def _extension(self, reader: Reader) -> bytes:
        if reader.string() != SESSION_BIND:
            return ANSWER_FAILURE
        host, session, signature, forwarding = reader.string(), reader.string(), reader.string(), reader.byte()
        if (
            not reader.end()
            or len(self.binds) >= MAX_BINDS
            or len(session) > MAX_SESSION_ID
            or not _verify(host, signature, session)
        ):
            self.bind_failed = True
            return ANSWER_FAILURE
        self.binds.append(Bind(host, session, forwarding != 0))
        return ANSWER_SUCCESS
