"""Operator CLI of the platform log: `agent-hub platform …` (ADR-023, 04-crypto.md sections 4.8 and 5.9).

The platform root key is created offline and kept by the operator outside the hub (`init`, key file 0600). Every
other command talks to the hub with root-signed requests (`agent-request-v1`, key ID `platform-root`):

1. `GET /v1/config`: the hub's `platform_root_key` must be the operator's key (`platform_root_mismatch`); the hub key
   named there is pinned on first use in the operator record `<key file>.state` (a changed key: `hub_key_changed`) and
   verifies every further response (`agent-response-v1`); `--hub` must be https (http only for localhost);
2. `GET /v1/platform/enrollments`: the platform log, verified here with P1-P4 against the operator's own key (a hub
   cannot make the CLI extend a log the root did not sign) and required to extend the head recorded in the operator
   record (`log_rollback`: a hub cannot make the root sign a fork of a shortened log), and the pending enrollments;
   the log is read page by page (`?after=&limit=1000`), or in one answer from a hub without paging;
3. the new entries are built on the verified head, checked locally with the same rules as the hub, signed with the
   root key and sent with `POST /v1/platform/log` (a `root` entry first while the log is empty). A concurrent append
   (`seq_conflict`) is retried on the new head.

Commands (entries they append):

- `init --key-file F [--hub URL]`: creates the key (never overwrites one) and prints its public key; with `--hub` it
  appends `root`;
- `invite-user [--expires-hours H]`: `user_invite` with `pk_inv` (ADR-043); prints the code (the hub sees only
  `invite_id` and `pk_inv`);
- `invite-device [--expires-hours H]`: `device_invite` with `pk_inv`; prints the code;
- `certify-pending [--device ID ...]`: one `device_certify` per verified pending enrollment (or the named devices), at
  most `rules.MAX_CERTIFICATIONS` per append and as many appends as they need, then `key`; a named device that the log
  certifies already counts as done, so the same command can be repeated after a failure;
- `key` (ADR-470): appends nothing to the log; creates the first epoch of the platform key, or the next one when a
  `device_decertify` follows the newest certificate, and wraps the newest epoch for every certified platform device
  without a wrap (`GET`/`POST /v1/platform/key`; the device keys from the log verified here, every epoch derived from
  the root seed, so the operator keeps nothing else);
- `central --device ID` (rule E-62, ADR-538 section 1): appends nothing to the log; signs the central certificate of a
  device the log verified here certifies now, at its head, and stores it (`POST /v1/platform/central`); the hub then
  routes credential work to that device (step P1). Only for a device that runs no session VM;
- `grant-org-access --org ID [--revoke]`: `org_platform_access` (ADR-026);
- `grant-role inviter|operator|support --user ID [--name NAME]`, `revoke-role inviter|operator|support --user ID`:
  `role_grant`, `role_revoke` (`operator`: receives the requests of ADR-079 §4; `support`: reads and writes the
  workgroups released to support, ADR-096 - the account must be certified first (`certify-user`), and `--name` then
  sets the display name the organizations see, `PUT /v1/platform/support/{user}`);
- `support-name --user ID --name NAME` (ADR-096): sets the display name of a support person only;
- `set-policy NAME on|off` (ADR-079): `platform_policy` - `open_platform_access` (organizations without an
  `org_platform_access` of their own use platform devices), `open_platform_invites` (every user may invite);
- `grant-operator-subscriptions --org ID [--revoke]` (ADR-079): `org_operator_subscriptions` (the organization's
  members use the operator's subscriptions; the runner reads it from the verified log, no restart);
- `settings`: appends nothing; prints the switches, the organizations with an explicit platform access and the
  organizations granted the operator's subscriptions, from the log verified here;
- `decertify --device ID`: `device_decertify`, then `key` (the next epoch, without the decertified device);
- `certify-user --user ID [--code XXXX-XXXX-XXXX] …` (ADR-060): one `user_certify` per named user with the identity
  keys the hub registered for it (`GET /v1/platform/users/{user}`). The command prints each user's account code and
  the platform invitation it registered through; with `--code` (the code the person reads from its own settings, which
  its browser computes from its unlocked identity) a different code is refused (`account_code_mismatch`), so the
  certification then does not rest on the hub's word. A user that is already certified is skipped. There is no "all"
  form: the operator names every account;
- `decertify-user --user ID`: `user_decertify`;
- `secret --kind K ...` (ADR-538 sections 4c and 5): appends nothing; seals one of the operator's secrets to every
  central executor (`put_secret`);
- `build-rule --label L ...` (ADR-538 section 4c point 1): appends nothing; signs and stores one version of a build
  rule of the image builds (`put_build_rule`), a branch rule or with `--kind external` an external image rule
  (`--path`, `--source` once per allowed source, `--fail-on`, `--app-id`, `--token-host` and the names of its four
  values on the executor device's secrets socket, amendment of #1632; the rule names no value, and no value of it is
  ever a central secret);
- `central-builds`: appends nothing; lists the newest image every external rule published with its signed digest and
  revision tag (`published` of `GET /v1/platform/build-rules`, `show_published`);
- `waiting`: appends nothing; lists the workgroups whose tasks wait for the operator (`GET /v1/platform/waiting`,
  ADR-075 section 7): a device the operator must provide, or - ADR-079 - credit (`credit_exhausted`): organization,
  workgroup, reason, number of tasks, oldest, and whether the organization has platform access.

Output never contains the root key or a hub secret; the invitation code is printed because the operator hands it on.
Exit codes: 0 done, 1 refused (by the hub or by a local check; the line names the code), 2 usage or key-file error.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import stat
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, TextIO, cast

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_core.signing import (
    HEADER_HUB_KEY,
    HEADER_HUB_SIGNATURE,
    HEADER_HUB_TIME,
    format_time,
    request_text,
    response_text,
    sha256_hex,
)
from agent_hub import vm_size
from agent_hub.central import buildrule, secretformat
from agent_hub.clock import Clock, epoch_seconds, system_clock
from agent_hub.config import LIMITS
from agent_hub.crypto import central, platformkey
from agent_hub.crypto import identity as identity_codes
from agent_hub.crypto import invite as invite_codes
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.encoding import format_time as entry_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import is_uuid7, uuid7
from agent_hub.crypto.keys import ed25519_private, ed25519_public_raw, ed25519_seed, ed25519_verify
from agent_hub.crypto.subaddress import is_address
from agent_hub.log.entries import (
    PLATFORM_POLICIES,
    PLATFORM_ROLES,
    PLATFORM_ROOT,
    VERSION,
    Head,
    check_extends,
    entry_hash,
    sign_platform_entry,
)
from agent_hub.log.platform import CERTIFIED, VerifiedPlatformLog, append_platform, verify_platform_log
from agent_hub.platform.rules import MAX_CERTIFICATIONS

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
KEY_FILE_VERSION = 1
KEY_FILE_KEYS = frozenset({"v", "root"})
MAX_ATTEMPTS = 3
ENROLLMENTS = "/v1/platform/enrollments"
LOG_PAGE = 1000
"""Platform log entries per page of `GET /v1/platform/enrollments` (the maximum of the contract)."""
WRAP_PAGE = 1000
"""Wraps per request of `POST /v1/platform/key` (the maximum of the contract)."""
HOURS = 3600


class Refused(Exception):
    """A refusal with a code (from the hub or a local check)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


FAILURES = (Refused, httpx.HTTPError, ValueError, KeyError, TypeError)
"""What a request to the hub ends with when it fails: a refusal, no connection, or an answer of another form."""


@dataclass(frozen=True)
class Appended:
    """What an append did: whether it wrote the `root` entry first, and the `seq` of each requested entry."""

    root: bool
    seqs: list[int]


Builder = Callable[["VerifiedPlatformLog | None", list[dict[str, Any]]], list[dict[str, Any]]]


class UsageError(Exception):
    """A usage error (exit code 2); the message never contains key material."""


class KeyFileError(UsageError):
    """The key file is missing, unreadable, too open or malformed."""


LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def state_path(key_file: Path) -> Path:
    """The operator's record next to the key file: per hub the pinned hub key and the last verified log head."""
    return key_file.with_name(key_file.name + ".state")


def load_state(path: Path) -> dict[str, Any]:
    """The operator record (empty when missing); a damaged record is a usage error, never silently replaced."""
    if not path.exists():
        return {"v": 1, "hubs": {}}
    try:
        data = json.loads(path.read_text(encoding="ascii"))
        if not isinstance(data, dict) or data.get("v") != 1 or not isinstance(data.get("hubs"), dict):
            raise ValueError
    except (OSError, ValueError) as error:
        raise UsageError(f"{path} is not an operator record") from error
    return data


def save_state(path: Path, data: dict[str, Any]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, sort_keys=True, indent=1) + "\n", encoding="ascii")
    temporary.chmod(0o600)
    temporary.replace(path)


def create_key_file(path: Path) -> Ed25519PrivateKey:
    """Create a new root key in `path` (mode 0600); refuses an existing file."""
    key = ed25519_private(secrets.token_bytes(32))
    text = json.dumps({"v": KEY_FILE_VERSION, "root": b64u_encode(ed25519_seed(key))}) + "\n"
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as error:
        raise KeyFileError(f"{path} exists; refusing to overwrite a root key") from error
    except OSError as error:
        raise KeyFileError(f"{path} cannot be created") from error
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        handle.write(text)
    return key


def load_key_file(path: Path) -> Ed25519PrivateKey:
    """The root key of `path`; the file must belong to nobody but its owner (no group or other permissions)."""
    try:
        mode = path.stat().st_mode
        raw = path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as error:
        raise KeyFileError(f"{path} cannot be read") from error
    if stat.S_IMODE(mode) & 0o077:
        raise KeyFileError(f"{path} must not be accessible to group or others (chmod 600)")
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != KEY_FILE_KEYS or data["v"] != KEY_FILE_VERSION:
            raise ValueError
        return ed25519_private(b64u_decode(data["root"], 32))
    except (ValueError, CryptoError) as error:
        raise KeyFileError(f"{path} is not a platform root key file") from error


def public_text(key: Ed25519PrivateKey) -> str:
    """b64u of the root public key (the value of `AGENT_HUB_PLATFORM_ROOT_KEY`)."""
    return b64u_encode(ed25519_public_raw(key))


@dataclass
class Operator:
    """Root-signed requests to one hub."""

    http: httpx.Client
    key: Ed25519PrivateKey
    clock: Clock
    record: Path | None = None
    hub_key: bytes | None = None
    hub_key_id: str = ""

    @property
    def origin(self) -> str:
        return str(self.http.base_url).rstrip("/")

    def _record(self) -> dict[str, Any]:
        if self.record is None:
            return {}
        hubs: dict[str, Any] = load_state(self.record)["hubs"]
        return cast(dict[str, Any], hubs.get(self.origin, {}))

    def _remember(self, **values: Any) -> None:
        if self.record is None:
            return
        data = load_state(self.record)
        data["hubs"][self.origin] = {**data["hubs"].get(self.origin, {}), **values}
        save_state(self.record, data)

    def connect(self) -> None:
        """Read `/v1/config`: the hub must use this root key; its hub key is pinned on first use (a changed hub key
        is refused) and verifies every further response."""
        response = self.http.get("/v1/config")
        if response.status_code != 200:
            raise Refused("unavailable")
        config = response.json()
        if config.get("platform_root_key") != public_text(self.key):
            raise Refused("platform_root_mismatch")
        hub_key = {"id": str(config["hub_key"]["id"]), "public_key": str(config["hub_key"]["public_key"])}
        pinned = self._record().get("hub_key")
        if pinned is not None and pinned != hub_key:
            raise Refused("hub_key_changed")
        self.hub_key = b64u_decode(hub_key["public_key"], 32)
        self.hub_key_id = hub_key["id"]
        if pinned is None:
            self._remember(hub_key=hub_key)

    def request(self, method: str, target: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """One signed request; the JSON answer of a 2xx response with a valid hub signature, else `Refused`."""
        content = b"" if body is None else json.dumps(body, separators=(",", ":")).encode("ascii")
        agent_time = format_time(epoch_seconds(self.clock))
        nonce = b64u_encode(secrets.token_bytes(16))
        host = self.http.base_url.netloc.decode("ascii")
        text = request_text(PLATFORM_ROOT, method, host, target, agent_time, nonce, sha256_hex(content))
        headers = {
            "Agent-Key": PLATFORM_ROOT,
            "Agent-Time": agent_time,
            "Agent-Nonce": nonce,
            "Agent-Signature": b64u_encode(self.key.sign(text)),
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        response = self.http.request(method, target, content=content, headers=headers)
        self._check_signature(response, nonce, agent_time)
        data = response.json()
        if response.status_code >= 300:
            raise Refused(str(data.get("error", "unavailable")) if isinstance(data, dict) else "unavailable")
        return cast(dict[str, Any], data)

    def _check_signature(self, response: httpx.Response, nonce: str, agent_time: str) -> None:
        hub_time = response.headers.get(HEADER_HUB_TIME, "")
        text = response_text(
            PLATFORM_ROOT, nonce, agent_time, response.status_code, hub_time, sha256_hex(response.content)
        )
        try:
            if response.headers.get(HEADER_HUB_KEY) != self.hub_key_id or self.hub_key is None:
                raise ValueError
            ed25519_verify(self.hub_key, b64u_decode(response.headers.get(HEADER_HUB_SIGNATURE, ""), 64), text)
        except Exception as error:
            raise Refused("signature_invalid") from error

    def log_and_enrollments(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """The whole platform log, read page by page (`?after=&limit=`, ADR-086 section 2), and the pending enrollments
        of the last page. A hub without the paging parameters refuses them with `request_invalid`; then the log comes
        in one answer as before."""
        entries: list[dict[str, Any]] = []
        target = f"{ENROLLMENTS}?limit={LOG_PAGE}"
        while True:
            try:
                data = self.request("GET", target)
            except Refused as refusal:
                if refusal.code != "request_invalid" or entries:
                    raise
                data = self.request("GET", ENROLLMENTS)
                return list(data["log"]), list(data["enrollments"])
            entries += data["log"]
            after = data.get("next_after")
            if after is None:
                return entries, list(data["enrollments"])
            target = f"{ENROLLMENTS}?after={after}&limit={LOG_PAGE}"

    def snapshot(self) -> tuple[VerifiedPlatformLog | None, list[dict[str, Any]]]:
        """The verified platform log (None while empty) and the pending enrollments."""
        entries, pending = self.log_and_enrollments()
        stored = self._record().get("head")
        try:
            log = verify_platform_log(entries, public_text(self.key)) if entries else None
            check_extends(None if stored is None else Head(int(stored["seq"]), str(stored["hash"])), entries)
        except CryptoError as error:
            raise Refused(error.code) from error
        if log is not None:
            self._remember(head=log.state.head_value().to_json())
        return log, pending

    def append(self, build: Builder) -> Appended:
        """Build bodies on the verified head, sign and append them (with `root` first while the log is empty)."""
        attempt = 1
        while True:
            log, pending = self.snapshot()
            bodies = build(log, pending)
            planned = ([{"type": "root", "pub": public_text(self.key)}] if log is None else []) + bodies
            if not planned:
                return Appended(root=False, seqs=[])
            entries = self._sign(log, planned)
            try:
                append_platform(log, entries, public_text(self.key))
            except CryptoError as error:
                raise Refused(error.code) from error
            expected = 0 if log is None else log.state.seq + 1
            try:
                answer = self.request("POST", "/v1/platform/log", {"expected_seq": expected, "entries": entries})
            except Refused as refusal:
                if refusal.code != "seq_conflict" or attempt >= MAX_ATTEMPTS:
                    raise
                attempt += 1
                continue
            self._remember(head=answer["head"])
            first = expected + len(planned) - len(bodies)
            return Appended(root=log is None, seqs=list(range(first, expected + len(planned))))

    def _sign(self, log: VerifiedPlatformLog | None, planned: list[dict[str, Any]]) -> list[dict[str, object]]:
        ts = entry_time(self.clock())
        seq, prev = (0, "") if log is None else (log.state.seq + 1, log.state.head)
        entries: list[dict[str, object]] = []
        for fields in planned:
            body = {"seq": seq, "prev": prev, "by": PLATFORM_ROOT, "ts": ts, "v": VERSION, **fields}
            entry = sign_platform_entry(body, self.key)
            entries.append(entry)
            prev = entry_hash(entry)
            seq += 1
        return entries


def uuid_text(value: str) -> str:
    """argparse type: a UUIDv7 in lower-case text form (the ID form of the logs)."""
    if not is_uuid7(value):
        raise argparse.ArgumentTypeError("expected a UUIDv7 in lower-case text form")
    return value


def hours(value: str) -> int:
    """argparse type: whole hours from 1 to the invitation maximum of 30 days (ADR-005)."""
    if not value.isdigit() or not 1 <= int(value) <= LIMITS["invite_max_seconds"] // HOURS:
        raise argparse.ArgumentTypeError("expected whole hours from 1 to 720")
    return int(value)


def _expires(operator: Operator, hours_ahead: int) -> str:
    return entry_time(operator.clock() + timedelta(hours=hours_ahead))


def invite(operator: Operator, kind: str, hours_ahead: int, out: TextIO) -> None:
    """`user_invite` or `device_invite` for a new code; prints the code, the invitation ID and the expiry."""
    code = invite_codes.generate_code()
    derived = invite_codes.invite_secrets(code)
    expires = _expires(operator, hours_ahead)
    body: dict[str, Any] = {
        "type": f"{kind}_invite",
        "invite_id": derived.invite_id,
        "pk_inv": derived.pk_inv,
        "expires": expires,
    }
    done = operator.append(lambda _log, _pending: [body])
    print(f"invitation code {invite_codes.format_code(code)}", file=out)
    print(f"invite_id {derived.invite_id} expires {expires} (seq {done.seqs[0]})", file=out)


def certify_bodies(
    log: VerifiedPlatformLog | None, pending: list[dict[str, Any]], devices: Sequence[str]
) -> list[dict[str, Any]]:
    """`device_certify` bodies for the pending enrollments: all, or those of the named devices. A named device without
    one must be certified by the log verified here, which makes it done already; any other name is `not_found`."""
    chosen = [item for item in pending if not devices or item["device_id"] in devices]
    for device in set(devices) - {item["device_id"] for item in chosen}:
        if log is None or log.state.status(device) != CERTIFIED:
            raise Refused("not_found")
    return [
        {
            "type": "device_certify",
            "device": item["device_id"],
            "pub": item["pub"],
            "invite_id": item["invite_id"],
            "enroll_sig": item["enroll_sig"],
            "inv_sig": item["inv_sig"],
            "agent_version": item["agent_version"],
            "os": item["os"],
            "arch": item["arch"],
            "capacity": item["capacity"],
        }
        for item in chosen
    ]


def _certify_batch(operator: Operator, devices: Sequence[str], out: TextIO) -> tuple[set[str], bool]:
    """Certify the first `MAX_CERTIFICATIONS` of the pending enrollments; the devices certified and whether more of
    them wait."""
    built: list[dict[str, Any]] = []
    left: list[dict[str, Any]] = []

    def build(log: VerifiedPlatformLog | None, pending: list[dict[str, Any]]) -> list[dict[str, Any]]:
        chosen = certify_bodies(log, pending, devices)
        built[:], left[:] = chosen[:MAX_CERTIFICATIONS], chosen[MAX_CERTIFICATIONS:]
        return list(built)

    done = operator.append(build)
    for body, seq in zip(built, done.seqs, strict=True):
        print(f"certified {body['device']} (seq {seq})", file=out)
    return {body["device"] for body in built}, bool(left)


def certify_pending(operator: Operator, devices: Sequence[str], out: TextIO) -> None:
    """Certify pending enrollments; the enrollment signatures are verified locally before signing. More than the hub
    takes in one append (`MAX_CERTIFICATIONS`) go in several, each on the head the one before it made. With named
    devices the command ends with the last of them. When a later append fails, the devices certified before it still
    get the platform key (`sync_key`), and the command ends with the failure of that append. The same command then
    does the rest: a named device that is certified by now counts as done (`certify_bodies`)."""
    left = set(devices)
    certified, more = _certify_batch(operator, devices, out)
    if not certified:
        print("no pending enrollments", file=out)
    while more:
        left -= certified
        if devices and not left:  # no name means all pending enrollments, which a command with names never asks for
            return
        try:
            certified, more = _certify_batch(operator, sorted(left), out)
        except FAILURES:
            try:
                sync_key(operator, out)
            except FAILURES:
                print("platform key not written; the command key writes it", file=out)
            raise


def _code_of(user: str, pub: object) -> str:
    try:
        return identity_codes.account_code(user, cast(dict[str, str], pub))
    except CryptoError as error:
        raise Refused(error.code) from None


def _typed_code(text: str) -> str:
    try:
        return identity_codes.parse_account_code(text)
    except CryptoError as error:
        raise Refused(error.code) from None


def certify_users(operator: Operator, users: Sequence[str], codes: Sequence[str], out: TextIO) -> None:
    """`user_certify` for the named users (module docstring); `codes` are optional, matched to `users` by position."""
    if len(codes) > len(users):
        raise UsageError("more --code than --user")
    bodies: list[dict[str, Any]] = []
    for index, user in enumerate(users):
        found = operator.request("GET", f"/v1/platform/users/{user}")
        if found["user_id"] != user:
            raise Refused("response_invalid")
        # the code of exactly the keys that will be signed, never the hub's `account_code` (a hub could pair a
        # correct code with keys of its own)
        code = _code_of(user, found["pub"])
        shown = identity_codes.format_account_code(code)
        if index < len(codes) and _typed_code(codes[index]) != code:
            raise Refused("account_code_mismatch")
        through = found["platform_invite_id"] or "an org invitation"
        print(f"user {user} account code {shown} registered through {through}", file=out)
        if found["certified_seq"] is not None:
            print(f"user {user} is certified already (seq {found['certified_seq']})", file=out)
            continue
        bodies.append({"type": "user_certify", "user": user, "pub": found["pub"]})
    if not bodies:
        return
    done = operator.append(lambda _log, _pending: list(bodies))
    for body, seq in zip(bodies, done.seqs, strict=True):
        print(f"certified user {body['user']} (seq {seq})", file=out)


def key_bodies(
    log: VerifiedPlatformLog, current: dict[str, Any], root_seed: bytes, key: Ed25519PrivateKey
) -> tuple[dict[str, object] | None, int, list[dict[str, object]]]:
    """The certificate to add (None while the hub lists the current epoch), the epoch to wrap and the root-signed wraps
    of it for every device the verified log certifies now that has none (ADR-470). The epoch is one more than the number
    of device decertifications in the verified log, never taken from the hub's list: a hub that hides certificates can
    never get an epoch a decertified device held certified again under a later `seq`. The keys come from the verified
    log, never from the hub; every epoch is derived from the root seed, so nothing else is kept."""
    state = log.state
    certified = sorted(device for device in state.devices if state.status(device) == CERTIFIED)
    certs = {
        cast(int, body["epoch"])
        for body in (platformkey.verify_certificate(ed25519_public_raw(key), item) for item in current["keys"])
    }
    epoch = 1 + sum(1 for c in state.certifications.values() if c.decertified_seq is not None)
    certificate: dict[str, object] | None = None
    if epoch not in certs:
        certificate = platformkey.make_certificate(
            key, platformkey.derive_platform_key(root_seed, epoch), epoch=epoch, seq=state.seq
        )
    secret = platformkey.derive_platform_key(root_seed, epoch)
    have = {item["device_id"] for item in current["wraps"] if item["epoch"] == epoch}
    wraps: list[dict[str, object]] = []
    for device in certified:
        if device in have:
            continue
        found = state.certifications[state.devices[device]]
        wrap = platformkey.wrap_platform_key(
            b64u_decode(found.kem, 32), epoch=epoch, recipient=device, platform_key=secret
        )
        sig = platformkey.sign_platform_wrap(key, epoch=epoch, recipient=device, wrap=wrap)
        wraps.append({"epoch": epoch, "device_id": device, "wrap": wrap, "sig": sig})
    return certificate, epoch, wraps


def sync_key(operator: Operator, out: TextIO) -> None:
    """`key`: create the epoch of the platform key the verified log calls for (one more than its device
    decertifications) when the hub does not list it, and wrap it for every certified platform device that has no wrap
    of it (ADR-470), at most `WRAP_PAGE` wraps per request and the certificate with the first. Run by itself after
    `certify-pending` and `decertify`; repeating it changes nothing."""
    log, _pending = operator.snapshot()
    if log is None:
        raise Refused("log_empty")
    current = operator.request("GET", "/v1/platform/key")
    try:
        certificate, epoch, wraps = key_bodies(log, current, ed25519_seed(operator.key), operator.key)
    except CryptoError as error:
        raise Refused(error.code) from error
    if certificate is None and not wraps:
        print(f"platform key epoch {epoch}: every certified device holds it", file=out)
        return
    made = "created" if certificate is not None else "kept"
    stored = ignored = 0
    for start in range(0, max(len(wraps), 1), WRAP_PAGE):
        body = {"certificate": certificate if start == 0 else None, "wraps": wraps[start : start + WRAP_PAGE]}
        answer = operator.request("POST", "/v1/platform/key", body)
        stored += answer["stored"]
        ignored += answer["ignored"]
    print(f"platform key epoch {epoch} {made}; wraps stored {stored} ignored {ignored}", file=out)


def central_certificate(log: VerifiedPlatformLog, key: Ed25519PrivateKey, device: str) -> dict[str, object]:
    """The root-signed central certificate of `device` at the head of the log verified here (ADR-538 section 1): only
    for a device that log certifies now (`not_certified` otherwise), never from the hub's word."""
    state = log.state
    if state.status(device) != CERTIFIED:
        raise Refused("not_certified")
    return central.make_certificate(key, device=device, seq=state.seq)


def certify_central(operator: Operator, device: str, out: TextIO) -> None:
    """`central --device ID`: name a certified platform device a central executor (ADR-538 section 1). The operator
    names only a device that runs no session VM (the runbook of the central executor); repeating it changes nothing
    while the hub holds a certificate of the same head."""
    log, _pending = operator.snapshot()
    if log is None:
        raise Refused("log_empty")
    certificate = central_certificate(log, operator.key, device)
    answer = operator.request("POST", "/v1/platform/central", {"certificate": certificate})
    made = "stored" if answer["stored"] else "already stored"
    print(f"central certificate of {device} at seq {log.state.seq} {made}", file=out)


SECRET_KINDS = {
    "platform-key": "platform_model_key",
    "management-key": "platform_management_key",
    "pool": "operator_subscription",
    "registry": secretformat.REGISTRY_TOKEN,
    "github-app": secretformat.GITHUB_APP,
}
"""The `--kind` of `secret` and the kind of the central secret (ADR-538 sections 4c and 5)."""
NAMED_KINDS = frozenset(kind for kind, name in secretformat.KINDS.items() if name is None)
"""The kinds the operator names with `--name`: the label of a pool entry, the registry host, the App's slug."""


def account_address(text: str) -> str:
    """An address in the form of the subscription record; without it the record is not stored (ADR-1892 section 6e)."""
    if not is_address(text):
        raise argparse.ArgumentTypeError("expected the mail address of the account")
    return text


KIND_OPTIONS = {
    secretformat.REGISTRY_TOKEN: ("username", "token_host"),
    secretformat.GITHUB_APP: ("app_id",),
    "operator_subscription": ("email",),
}
"""The options of `secret` that only one kind takes, every one of them required unless `--remove` (ADR-538 section 4c
point 1)."""
SECRET_OPTIONS: tuple[tuple[str, Callable[[str], Any], str], ...] = (
    ("--username", str, "--kind registry: the account the token belongs to"),
    ("--token-host", str, "--kind registry: the host of the registry's token service"),
    ("--app-id", int, "--kind github-app: the App's numeric ID"),
    ("--email", account_address, "--kind pool: the address of the account the token belongs to"),
)
"""The arguments of those options (`register`)."""
RULE_OPTIONS: tuple[tuple[str, Callable[[str], Any], str], ...] = (
    ("--task", str, "the repository's fixed task (a UUIDv7) the build VM belongs to and is billed to"),
    ("--repo", str, "the repository <owner>/<name>"),
    ("--branch", str, "the branch whose heads are built"),
    ("--app", str, "the slug of the github-app record the tarball is read with"),
    ("--registry", str, "the host of the registry-token record"),
    ("--image", str, "the image repository <namespace>/<name>"),
    ("--tag", str, "the channel tag"),
    ("--cpus", int, "the cores of the build VM"),
    (
        "--timeout-seconds",
        int,
        f"the time limit of a build (default {buildrule.TIMEOUT_DEFAULT}, at most {buildrule.TIMEOUT_RANGE[1]})",
    ),
    ("--max-bytes", int, f"the bound of the image archive (default {buildrule.MAX_BYTES_DEFAULT})"),
)
"""The options of `build-rule` (ADR-538 section 4c point 1); all but the last two are required unless `--remove`."""
RULE_DEFAULTS = {"timeout_seconds": buildrule.TIMEOUT_DEFAULT, "max_bytes": buildrule.MAX_BYTES_DEFAULT}
TIMEOUT_TOO_LONG = (
    f"--timeout-seconds may be at most {buildrule.TIMEOUT_RANGE[1]}: the build's VM lives 90 minutes from its"
    " allocation, and its last 2 minutes are kept for the output and the deletion (ADR-1849)"
)
"""The refusal of a build's time limit above the work time of its VM, before the rule is signed (`rule_of`)."""
EXTERNAL_OPTIONS: tuple[tuple[str, Callable[[str], Any], str], ...] = (
    ("--path", str, "--kind external: the recipe directory (Dockerfile and build.conf) in the repository"),
    (
        "--fail-on",
        str,
        f"--kind external: the lowest severity of a finding that refuses the image (default "
        f"{buildrule.FAIL_ON_DEFAULT})",
    ),
    ("--app-id", int, "--kind external: the numeric ID of the build App whose key is on the secrets socket"),
    ("--token-host", str, "--kind external: the host of the registry's token service"),
    ("--registry-token-name", str, "--kind external: the socket's name of the registry token (default REGISTRY_TOKEN)"),
    (
        "--registry-username-name",
        str,
        "--kind external: the socket's name of the registry account (default REGISTRY_USERNAME)",
    ),
    (
        "--signing-key-name",
        str,
        "--kind external: the socket's name of the image signing key (default IMAGE_SIGNING_KEY)",
    ),
    (
        "--app-key-name",
        str,
        "--kind external: the socket's name of the build App's private key (default BUILD_APP_KEY)",
    ),
)
"""The options of `build-rule --kind external` besides `--source` (amendment of #1632); `--tag` is not taken. The last
six make the rule's `credentials`: the executor device's secrets socket and the names of the values on it - the rule
names no value, and none is ever a central secret."""
CREDENTIAL_OPTIONS = (
    "app_id",
    "token_host",
    "registry_token_name",
    "registry_username_name",
    "signing_key_name",
    "app_key_name",
)
"""The options of `EXTERNAL_OPTIONS` that go into the rule's `credentials` (a name option without its `_name`)."""
EXTERNAL_DEFAULTS = {
    "fail_on": buildrule.FAIL_ON_DEFAULT,
    "registry_token_name": "REGISTRY_TOKEN",
    "registry_username_name": "REGISTRY_USERNAME",
    "signing_key_name": "IMAGE_SIGNING_KEY",
    "app_key_name": "BUILD_APP_KEY",
}
STDIN = "-"
"""`--file -`: the secret is read from standard input."""
MAX_SECRET_BYTES = 4096
MAX_KEY_BYTES = 8192
"""What `--kind github-app` reads at most: a private key in PEM form (`secretformat.PEM_RE`)."""


def central_recipients(
    log: VerifiedPlatformLog, certificates: Sequence[object], root_public: bytes
) -> dict[str, bytes]:
    """The central executors to seal to, with their device `kem` from the log verified here (ADR-538 section 1): every
    certificate of the hub's list whose root signature verifies and whose device that log certifies now, by a
    certification made at or before the certificate's `seq`; never a device from the hub's word alone."""
    state = log.state
    found: dict[str, bytes] = {}
    for item in certificates:
        try:
            body = central.verify_certificate(root_public, item)
        except CryptoError:
            continue
        device, seq = cast(str, body["device"]), cast(int, body["seq"])
        if state.status(device) != CERTIFIED or state.devices[device] > seq:
            continue
        found[device] = b64u_decode(state.certifications[state.devices[device]].kem, 32)
    return found


def _secret_bytes(file: str, bound: int) -> bytes:
    """The bytes of the file the operator names, or of standard input for `--file -` (`STDIN`), at most `bound` + 1."""
    try:
        if file == STDIN:
            return sys.stdin.buffer.read(bound + 1)
        with Path(file).open("rb") as handle:
            return handle.read(bound + 1)
    except OSError:
        raise Refused("secret_unreadable") from None


def secret_value(file: str) -> str:
    """The secret of a file the operator names, or of standard input (`--file -`): one printable token (as
    `OPENROUTER_KEY_FILE` and a token file hold it), never echoed. A file or input longer than `MAX_SECRET_BYTES` is
    refused whole, also when blank space at its end made the rest fit: the read stops at the bound."""
    data = _secret_bytes(file, MAX_SECRET_BYTES)
    text = data.decode("ascii", errors="replace").strip()
    if len(data) > MAX_SECRET_BYTES or not text or any(not "!" <= char <= "~" for char in text):
        raise Refused("secret_invalid")
    return text


def key_value(file: str) -> str:
    """The private key of a GitHub App in PEM form from a file or from standard input (`--file -`), never echoed."""
    data = _secret_bytes(file, MAX_KEY_BYTES)
    found = None if len(data) > MAX_KEY_BYTES else secretformat.pem(data.decode("ascii", errors="replace"))
    if found is None:
        raise Refused("secret_invalid")
    return found


def _kind_options(kind: str, args: argparse.Namespace) -> None:
    """The options of one kind (`KIND_OPTIONS`): only with that kind, and all of them unless `--remove`."""
    for other, names in KIND_OPTIONS.items():
        given = [name for name in names if getattr(args, name) is not None]
        flags = ", ".join("--" + name.replace("_", "-") for name in names)
        if given and (other != kind or args.remove):
            raise UsageError(f"{flags} only with --kind {_kind_flag(other)} and without --remove")
        if other == kind and not args.remove and len(given) != len(names):
            raise UsageError(f"--kind {_kind_flag(other)} needs {flags}")


def _kind_flag(kind: str) -> str:
    return next(flag for flag, found in SECRET_KINDS.items() if found == kind)


def secret_body(kind: str, args: argparse.Namespace) -> dict[str, object]:
    """The body of the secret (`secretformat`): the value read from `--file`, or the removal (`--remove`)."""
    if args.remove:
        return {"secret": None}
    if kind == secretformat.GITHUB_APP:
        return {"secret": key_value(args.file), "app_id": args.app_id}
    body: dict[str, object] = {"secret": secret_value(args.file)}
    if kind == secretformat.REGISTRY_TOKEN:
        body.update({"username": args.username, "token_host": args.token_host})
    elif kind == "operator_subscription":
        body.update({"owner": args.owner, "email": args.email})
    return body


def seal_secret(
    operator: Operator,
    *,
    kind: str,
    name: str,
    body: dict[str, object],
) -> tuple[list[dict[str, Any]], int]:
    """The items of the next version of the secret `(kind, name)` for every central executor (module docstring of
    `agent_hub.central.secretformat`) and that version."""
    log, _pending = operator.snapshot()
    if log is None:
        raise Refused("log_empty")
    root_public = ed25519_public_raw(operator.key)
    recipients = central_recipients(log, operator.request("GET", "/v1/platform/central")["certificates"], root_public)
    if not recipients:
        raise Refused("no_central_executor")
    known = [
        item
        for item in operator.request("GET", "/v1/platform/central-secrets")["secrets"]
        if item["kind"] == kind and item["name"] == name
    ]
    secret_id = str(known[0]["id"]) if known else uuid7()
    version = int(known[0]["version"]) + 1 if known else 1
    created = entry_time(operator.clock())
    items = [
        secretformat.seal(
            operator.key,
            {"created_at": created, "device": device, "id": secret_id, "kind": kind, "name": name, "version": version},
            kem,
            body,
        )
        for device, kem in sorted(recipients.items())
    ]
    return items, version


def put_secret(operator: Operator, args: argparse.Namespace, out: TextIO) -> None:
    """`secret`: import one of the operator's secrets sealed to every central executor (ADR-538 sections 2, 4c and 5):
    the platform key, the management key of the DFX key issuer, a token of the operator's pool (`--name` its label,
    `--owner` the operator's account its `use: pool` record belongs to, `--email` the address of the token's account),
    the token of a registry (`--name` its host, `--username`, `--token-host`) or the private key of a GitHub App
    (`--name` its slug, `--app-id`); `--remove` ends it. A token or a key is read only from `--file`, `-` for standard
    input, never from an argument, and a registry token or an App's key that does not fit is refused before anything is
    sealed (`secretformat.body_refusal`). Repeating it writes a new version; after a new central executor is named it
    seals the newest value for it as well."""
    kind = SECRET_KINDS[args.kind]
    if (kind == "operator_subscription") != (args.owner is not None):
        raise UsageError("--owner with --kind pool only, and then required")
    if (kind in NAMED_KINDS) != (args.name is not None):
        raise UsageError("--name with --kind pool, registry and github-app only, and then required")
    _kind_options(kind, args)
    if args.remove == (args.file is not None):
        raise UsageError("exactly one of --file and --remove")
    name = str(args.name if kind in NAMED_KINDS else secretformat.KINDS[kind])
    if secretformat.NAME_RE.fullmatch(name) is None or (
        kind == secretformat.REGISTRY_TOKEN and secretformat.HOST_RE.fullmatch(name) is None
    ):
        raise Refused("name_invalid")
    body = secret_body(kind, args)
    if kind in (secretformat.REGISTRY_TOKEN, secretformat.GITHUB_APP):
        refusal = secretformat.body_refusal(kind, body)
        if refusal is not None:
            body.clear()
            raise Refused(refusal)
    items, version = seal_secret(operator, kind=kind, name=name, body=body)
    body.clear()
    answer = operator.request("POST", "/v1/platform/central-secrets", {"items": items})
    results = sorted(f"{entry['device']}:{entry['result']}" for entry in answer["results"])
    print(f"secret {kind} {name} version {version}: {' '.join(results)}", file=out)


def _option_names(options: Sequence[tuple[str, Any, str]]) -> list[str]:
    return [flag[2:].replace("-", "_") for flag, _type, _text in options]


def rule_of(args: argparse.Namespace) -> dict[str, Any] | None:
    """The rule of `build-rule` (`RULE_OPTIONS`; with `--kind external` without `--tag` and with `EXTERNAL_OPTIONS`
    and `--source`, whose credential options make the rule's `credentials`: the executor device's secrets socket),
    None with `--remove`."""
    external = getattr(args, "kind", None) == buildrule.EXTERNAL
    names = [name for name in _option_names(RULE_OPTIONS) if not (external and name == "tag")]
    extra = _option_names(EXTERNAL_OPTIONS)
    given = [name for name in names + extra + ["sources"] if getattr(args, name, None) is not None]
    if args.remove:
        if given or getattr(args, "kind", None) is not None:
            raise UsageError("--remove takes only --label")
        return None
    if external and getattr(args, "tag", None) is not None:
        raise UsageError("--kind external takes no --tag: its tags are the revision tags of its build.conf")
    if not external and any(name in given for name in [*extra, "sources"]):
        raise UsageError(
            "--path, --source, --fail-on, --app-id, --token-host and the socket names only with --kind external"
        )
    wanted = names + ([*extra, "sources"] if external else [])
    defaults = {**RULE_DEFAULTS, **(EXTERNAL_DEFAULTS if external else {})}
    missing = [name for name in wanted if name not in defaults and name not in given]
    if missing:
        flags = ["--source" if name == "sources" else "--" + name.replace("_", "-") for name in missing]
        raise UsageError("build-rule needs " + ", ".join(flags))
    rule = {name: getattr(args, name) if getattr(args, name, None) is not None else defaults[name] for name in wanted}
    if isinstance(rule["timeout_seconds"], int) and rule["timeout_seconds"] > buildrule.TIMEOUT_RANGE[1]:
        raise UsageError(TIMEOUT_TOO_LONG)
    if external:
        rule["kind"] = buildrule.EXTERNAL
        credentials: dict[str, Any] = {"source": buildrule.SOCKET}
        for name in CREDENTIAL_OPTIONS:
            credentials[name.removesuffix("_name")] = rule.pop(name)
        rule["credentials"] = credentials
    return rule


def put_build_rule(operator: Operator, args: argparse.Namespace, out: TextIO) -> None:
    """`build-rule --label L ...`: sign and store one version of a build rule of the image builds (ADR-538 section 4c
    point 1, `agent_hub.central.buildrule`); `--remove` ends it. A rule on a production branch or a name that may
    resolve to one, with the channel tag `latest` or one of the form of a commit SHA, with cores that are no size of
    the package catalogue, or that conflicts with another rule in force (one image and tag once, one image from one
    repository only, one branch of a repository once) is refused before it is signed; the hub checks the same
    again."""
    if buildrule.LABEL_RE.fullmatch(args.label) is None:
        raise Refused("name_invalid")
    rule = rule_of(args)
    known = list(operator.request("GET", "/v1/platform/build-rules")["rules"])
    # the one ID of the label (the hub gives a label to one ID for good): a new version renews or ends its rule, also
    # one that comes back after its removal
    own = next((item for item in known if item["label"] == args.label), None)
    if rule is not None:
        others = [item["rule"] for item in known if item["label"] != args.label and item["rule"] is not None]
        refusal = buildrule.rule_refusal(rule, vm_size.ALL_SIZES) or buildrule.conflict(rule, others)
        if refusal is not None:
            raise Refused(refusal)
    fields = {
        "created_at": entry_time(operator.clock()),
        "id": str(own["id"]) if own is not None else uuid7(),
        "label": args.label,
        "removed": rule is None,
        "rule": rule,
        "version": int(own["version"]) + 1 if own is not None else 1,
    }
    answer = operator.request("POST", "/v1/platform/build-rules", {"item": buildrule.sign(operator.key, fields)})
    reason = f" ({answer['reason']})" if "reason" in answer else ""
    print(f"build-rule {args.label} version {fields['version']}: {answer['result']}{reason}", file=out)
    if answer["result"] == "refused":
        raise Refused(str(answer["reason"]))


def show_published(operator: Operator, out: TextIO) -> None:
    """Print the newest image every external rule published, one line each: its label, the image with its signed
    digest (the reference a consumer pins), the revision tag and the head of the recipe it was built from."""
    images = list(operator.request("GET", "/v1/platform/build-rules").get("published", []))
    if not images:
        print("no external image published", file=out)
    for image in images:
        print(
            f"{image['label']} {image['image']}@{image['digest']} tag {image['tag']} head {image['head']}"
            f" at {image['at']}",
            file=out,
        )


def show_waiting(operator: Operator, out: TextIO) -> None:
    """Print the workgroups whose tasks wait for the operator (one line each)."""
    data = operator.request("GET", "/v1/platform/waiting")
    rows = list(data["waiting"])
    if not rows:
        print("no tasks wait for a device", file=out)
    for row in rows:
        access = "yes" if row["platform_access"] else "no"
        print(
            f"org {row['org_id']} wg {row['wg_id']} {row['reason']} tasks {row['tasks']} since {row['oldest_at']}"
            f" platform access {access}",
            file=out,
        )
    if data.get("truncated") is True:
        print(f"only the {len(rows)} longest waiting workgroups are shown", file=out)


def show_settings(operator: Operator, out: TextIO) -> None:
    """Print the switches and lists of the platform log verified with the operator's own key (ADR-079)."""
    log, _pending = operator.snapshot()
    state = None if log is None else log.state
    for name in PLATFORM_POLICIES:
        print(f"policy {name} {'on' if state is not None and state.policy(name) else 'off'}", file=out)
    access = {} if state is None else state.org_access
    subscriptions = {} if state is None else state.operator_subscriptions
    for org, granted in sorted(access.items()):
        print(f"org {org} platform access {'granted' if granted else 'revoked'}", file=out)
    for org, granted in sorted(subscriptions.items()):
        print(f"org {org} operator subscriptions {'granted' if granted else 'revoked'}", file=out)


def roles(operator: Operator, args: argparse.Namespace, out: TextIO) -> None:
    """`grant-role`, `revoke-role` and `support-name` (module docstring)."""
    if args.platform_command == "support-name":
        support_name(operator, args.user, args.name, out)
        return
    kind = "role_grant" if args.platform_command == "grant-role" else "role_revoke"
    if args.name is not None and (kind != "role_grant" or args.role != "support"):
        raise UsageError("--name only with grant-role support")
    simple(operator, {"type": kind, "subject": args.user, "role": args.role}, out)
    if args.name is not None:
        support_name(operator, args.user, args.name, out)


def support_name(operator: Operator, user: str, name: str, out: TextIO) -> None:
    """Set the display name of a support person (ADR-096)."""
    found = operator.request("PUT", f"/v1/platform/support/{user}", {"name": name})
    state = "in the roster" if found["active"] is True else "not in the roster"
    print(f"support person {user} is named {found['name']} ({state})", file=out)


def simple(operator: Operator, body: dict[str, Any], out: TextIO) -> None:
    """Append one entry and print its type and `seq`."""
    done = operator.append(lambda _log, _pending: [body])
    print(f"appended {body['type']} (seq {done.seqs[0]})", file=out)


def init(args: argparse.Namespace, http: httpx.Client | None, clock: Clock, out: TextIO) -> int:
    path = Path(args.key_file)
    if args.hub is None or not path.exists():
        key = create_key_file(path)
        print(f"root public key {public_text(key)}", file=out)
        print(f"key file {path} (mode 0600); keep it offline", file=out)
    if args.hub is None:
        return EXIT_OK
    operator = open_operator(args, http, clock)
    done = operator.append(lambda _log, _pending: [])
    print("root entry appended (seq 0)" if done.root else "root entry present", file=out)
    return EXIT_OK


def open_operator(args: argparse.Namespace, http: httpx.Client | None, clock: Clock) -> Operator:
    path = Path(args.key_file)
    key = load_key_file(path)
    url = httpx.URL(args.hub)
    if url.scheme != "https" and not (url.scheme == "http" and url.host in LOCAL_HOSTS):
        raise UsageError("--hub must be an https URL (http only for localhost)")
    client = http if http is not None else httpx.Client(base_url=args.hub, timeout=30.0)
    operator = Operator(http=client, key=key, clock=clock, record=state_path(path))
    operator.connect()
    return operator


def dispatch(args: argparse.Namespace, http: httpx.Client | None, clock: Clock, out: TextIO) -> int:
    """Run one command (the parsed arguments of `register`)."""
    if args.platform_command == "init":
        return init(args, http, clock, out)
    operator = open_operator(args, http, clock)
    command = args.platform_command
    if command in ("invite-user", "invite-device"):
        invite(operator, command.removeprefix("invite-"), args.expires_hours, out)
    elif command in ("certify-pending", "key", "decertify"):
        devices(operator, args, out)
    elif command == "grant-org-access":
        simple(operator, {"type": "org_platform_access", "org": args.org, "granted": not args.revoke}, out)
    elif command == "certify-user":
        certify_users(operator, args.user, args.code or [], out)
    elif command == "decertify-user":
        simple(operator, {"type": "user_decertify", "user": args.user}, out)
    elif command == "waiting":
        show_waiting(operator, out)
    elif command == "settings":
        show_settings(operator, out)
    elif command == "set-policy":
        simple(operator, {"type": "platform_policy", "name": args.name, "on": args.value == "on"}, out)
    elif command == "grant-operator-subscriptions":
        simple(operator, {"type": "org_operator_subscriptions", "org": args.org, "granted": not args.revoke}, out)
    elif command in ("central", "secret", "build-rule", "central-builds", "image-build", "images"):
        central_command(operator, args, out)
    else:
        roles(operator, args, out)
    return EXIT_OK


def central_command(operator: Operator, args: argparse.Namespace, out: TextIO) -> None:
    """`central`, `secret`, `build-rule` and `central-builds` (ADR-538 sections 1, 4c and 5), and `image-build` and
    `images` (ADR-2020 D-2020-8, ML-05)."""
    if args.platform_command == "image-build":
        order_image(operator, args, out)
    elif args.platform_command == "images":
        show_images(operator, out)
    elif args.platform_command == "central":
        certify_central(operator, args.device, out)
    elif args.platform_command == "build-rule":
        put_build_rule(operator, args, out)
    elif args.platform_command == "central-builds":
        show_published(operator, out)
    else:
        put_secret(operator, args, out)


def order_image(operator: Operator, args: argparse.Namespace, out: TextIO) -> None:
    """`image-build --kind K --commit C --task T`: order the build of an image of the VMs of commit C (ADR-2020
    D-2020-8, ML-05, `POST /v1/platform/image-builds`); a build of that kind and commit that lives or was published is
    named again and nothing changes."""
    body: dict[str, Any] = {"kind": args.kind, "source_commit": args.commit, "task_id": args.task}
    for name in ("cpus", "timeout_seconds", "max_bytes"):
        if getattr(args, name) is not None:
            body[name] = getattr(args, name)
    answer = operator.request("POST", "/v1/platform/image-builds", body)
    build = answer["build"]
    print(
        f"image-build {build['kind']} {build['source_commit']}: {answer['result']} {build['id']} {build['state']}",
        file=out,
    )


def show_images(operator: Operator, out: TextIO) -> None:
    """`images`: the newest images of the VMs by digest and the newest builds, one line each (ML-05,
    `GET /v1/platform/images`)."""
    data = operator.request("GET", "/v1/platform/images")
    for image in data["images"]:
        print(
            f"image {image['kind']} {image['state']} sha256:{image['sha256']} commit {image['source_commit']}", file=out
        )
    for build in data["builds"]:
        reason = f" ({build['reason']})" if build["reason"] else ""
        print(f"build {build['id']} {build['kind']} {build['source_commit']} {build['state']}{reason}", file=out)
    if not data["images"] and not data["builds"]:
        print("no image and no build", file=out)


def commit_text(value: str) -> str:
    """A commit SHA of 40 lower-case hex digits (`image-build --commit`)."""
    if len(value) != 40 or any(char not in "0123456789abcdef" for char in value):
        raise argparse.ArgumentTypeError("a commit SHA of 40 lower-case hex digits")
    return value


def devices(operator: Operator, args: argparse.Namespace, out: TextIO) -> None:
    """`certify-pending`, `decertify` and `key`: every change of the certified devices ends with `key` (ADR-470)."""
    if args.platform_command == "certify-pending":
        certify_pending(operator, args.device or [], out)
    elif args.platform_command == "decertify":
        simple(operator, {"type": "device_decertify", "device": args.device}, out)
    sync_key(operator, out)


def run(
    args: argparse.Namespace,
    *,
    http: httpx.Client | None = None,
    clock: Clock = system_clock,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """The handler of `agent-hub platform …`; `http` and `clock` are injected by tests."""
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    try:
        return dispatch(args, http, clock, stdout)
    except UsageError as error:
        print(f"agent-hub platform: {error}", file=stderr)
        return EXIT_USAGE
    except Refused as refusal:
        print(f"agent-hub platform: refused: {refusal.code}", file=stderr)
        return EXIT_REFUSED
    except httpx.HTTPError:
        print("agent-hub platform: the hub cannot be reached", file=stderr)
        return EXIT_REFUSED
    except (ValueError, KeyError, TypeError):
        print("agent-hub platform: refused: unavailable (the hub's answer is malformed)", file=stderr)
        return EXIT_REFUSED


def _secret_command(secret: argparse.ArgumentParser) -> None:
    """The arguments of `secret` (`put_secret`)."""
    secret.add_argument("--kind", choices=sorted(SECRET_KINDS), required=True)
    secret.add_argument("--file", default=None, help="the file that holds the secret, - for standard input")
    secret.add_argument("--remove", action="store_true", help="end the secret")
    secret.add_argument(
        "--name", default=None, help="the label (pool), the registry host (registry) or the App's slug (github-app)"
    )
    secret.add_argument("--owner", type=uuid_text, default=None, help="--kind pool: the operator's account")
    for flag, value_type, text in SECRET_OPTIONS:
        secret.add_argument(flag, type=value_type, default=None, help=text)


def _rule_command(rules: argparse.ArgumentParser) -> None:
    """The arguments of `build-rule` (`put_build_rule`)."""
    rules.add_argument("--label", required=True, help="the operator's name of the rule")
    rules.add_argument("--remove", action="store_true", help="end the rule")
    rules.add_argument(
        "--kind", choices=[buildrule.EXTERNAL], default=None, help="external: an external image rule (default: branch)"
    )
    for flag, value_type, text in RULE_OPTIONS + EXTERNAL_OPTIONS:
        rules.add_argument(flag, type=value_type, default=None, help=text)
    rules.add_argument(
        "--source",
        dest="sources",
        action="append",
        default=None,
        help="--kind external: an allowed source repository's git URL (https), once per source",
    )


def _image_command(image: argparse.ArgumentParser) -> None:
    """The arguments of `image-build` (`order_image`, ML-05)."""
    image.add_argument("--kind", choices=["golden", "work"], required=True)
    image.add_argument("--commit", type=commit_text, required=True, help="the commit of this repository")
    image.add_argument("--task", type=uuid_text, required=True, help="the fixed task the build VM is billed to")
    image.add_argument("--cpus", type=int, default=None, help=f"build VM cores (default {vm_size.DEFAULT_CPUS})")
    image.add_argument(
        "--timeout-seconds",
        type=int,
        default=None,
        help=f"time limit of the build in seconds (default {buildrule.TIMEOUT_DEFAULT})",
    )
    image.add_argument(
        "--max-bytes",
        type=int,
        default=None,
        help="size limit of the image in bytes (default: the hub's, agent_hub.images.store.DEFAULT_MAX_BYTES)",
    )


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `agent-hub platform <command>`."""
    parser = subparsers.add_parser("platform", help="operator commands of the platform log (root key)")
    commands = parser.add_subparsers(dest="platform_command", metavar="command", required=True)

    def command(name: str, help_text: str, *, hub: bool = True) -> argparse.ArgumentParser:
        sub: argparse.ArgumentParser = commands.add_parser(name, help=help_text)
        sub.add_argument("--key-file", required=True, help="the platform root key file (0600)")
        sub.add_argument("--hub", required=hub, default=None, help="hub URL, e.g. https://agent.example")
        return sub

    command("init", "create the root key offline; with --hub also append the root entry", hub=False)
    user = command("invite-user", "append a user_invite and print the code")
    user.add_argument("--expires-hours", type=hours, default=LIMITS["invite_user_seconds"] // HOURS)
    device = command("invite-device", "append a device_invite and print the code")
    device.add_argument("--expires-hours", type=hours, default=LIMITS["invite_device_seconds"] // HOURS)
    certify = command("certify-pending", "certify pending platform-device enrollments")
    certify.add_argument("--device", type=uuid_text, action="append", help="only this device (repeatable)")
    access = command("grant-org-access", "grant (or with --revoke take back) platform access of an org")
    access.add_argument("--org", type=uuid_text, required=True)
    access.add_argument("--revoke", action="store_true")
    for name in ("grant-role", "revoke-role"):
        role = command(name, f"{name.split('-')[0]} a platform role")
        role.add_argument("role", choices=list(PLATFORM_ROLES))
        role.add_argument("--user", type=uuid_text, required=True)
        role.add_argument("--name", default=None, help="grant-role support: the display name (ADR-096)")
    named = command("support-name", "set the display name of a support person (ADR-096)")
    named.add_argument("--user", type=uuid_text, required=True)
    named.add_argument("--name", required=True)
    command("central-builds", "list the signed digest of the newest image of every external image rule")
    command("waiting", "list the organizations and workgroups whose tasks wait for the operator (device, credit)")
    command("settings", "print the switches and the operator-subscription list of the verified platform log")
    policy = command("set-policy", "turn a switch of the platform log on or off (ADR-079)")
    policy.add_argument("name", choices=list(PLATFORM_POLICIES))
    policy.add_argument("value", choices=["on", "off"])
    subscriptions = command(
        "grant-operator-subscriptions", "grant (or with --revoke take back) the operator's subscriptions to an org"
    )
    subscriptions.add_argument("--org", type=uuid_text, required=True)
    subscriptions.add_argument("--revoke", action="store_true")
    command("key", "create or renew the platform key and wrap it for every certified platform device (ADR-470)")
    named_central = command("central", "name a certified platform device a central executor (ADR-538)")
    named_central.add_argument("--device", type=uuid_text, required=True)
    _secret_command(command("secret", "import a secret of the operator sealed to every central executor (ADR-538 §5)"))
    _rule_command(command("build-rule", "sign and store a build rule of the image builds (ADR-538 section 4c)"))
    _image_command(command("image-build", "order the build of an image of the VMs of a commit (ADR-2020 D-2020-8)"))
    command("images", "list the newest images of the VMs by digest and the newest builds (ML-05)")
    decertify = command("decertify", "decertify a platform device")
    decertify.add_argument("--device", type=uuid_text, required=True)
    users = command("certify-user", "certify the identity keys of existing accounts (direct admission, ADR-060)")
    users.add_argument("--user", type=uuid_text, action="append", required=True, help="the account (repeatable)")
    users.add_argument("--code", action="append", help="the account code the person read out (by position)")
    undo = command("decertify-user", "end the identity certification of an account")
    undo.add_argument("--user", type=uuid_text, required=True)
    parser.set_defaults(handler=run)
