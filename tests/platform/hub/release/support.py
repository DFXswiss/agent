"""Helpers of the release gate suites (ADR-1821): a device of a deploy target that proposes release texts (a fake
mailbox source of `agent_hub.release.targets`), software P-256 approval passkeys that answer a WebAuthn `get` as an
authenticator does and wrap it as an SSHSIG (`deploy.sshsig.wrap_assertion`), the release pull request as the hub's
reader keeps it, its background facts, and the route."""

from __future__ import annotations

import hashlib
import secrets
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_core.signing import b64url_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import ed25519_public_raw
from agent_hub.deploy import sshsig
from agent_hub.release import targets, text, trust
from agent_hub.release.targets import ProposalMeta
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import repo_id

NUMBER = 1830
BASE = "0123456789abcdef0123456789abcdef01234567"
HEAD = "fedcba9876543210fedcba9876543210fedcba98"
TREE = "89abcdef0123456789abcdef0123456789abcdef"


def path(checkpoints: Checkpoints, wg: Any = None) -> str:
    return f"/v1/workgroups/{wg or checkpoints.scene.wg}/release-approvals"


def release_text(now: datetime, *, base: str = BASE, head: str = HEAD, tree: str = TREE, hours: int = 12) -> str:
    """A fresh release text of the release pull request, issued at `now`, valid `hours`, with a new nonce."""
    return text.render(
        pull=NUMBER,
        base=base,
        head=head,
        tree=tree,
        issued=now.replace(microsecond=0),
        not_after=now.replace(microsecond=0) + timedelta(hours=hours),
        nonce=secrets.token_hex(16),
    )


@dataclass
class Mailbox:
    """A fake mailbox source (`targets.Source`): the device keys of targets and the proposal entries of each."""

    keys: dict[tuple[UUID, UUID], bytes] = field(default_factory=dict)
    entries: dict[tuple[UUID, UUID, int], ProposalMeta] = field(default_factory=dict)

    def device_signing_key(self, connection: Any, wg: UUID, target: UUID) -> bytes | None:
        return self.keys.get((wg, target))

    def proposal_meta(self, connection: Any, wg: UUID, target: UUID, seq: int) -> ProposalMeta | None:
        return self.entries.get((wg, target, seq))


@dataclass
class Device:
    """The device of a deploy target of a workgroup: it signs proposals with its Ed25519 key in
    `dfx-deploy-proposal` and puts each as an entry into the mailbox."""

    mailbox: Mailbox
    wg: UUID
    target: UUID = field(default_factory=lambda: UUID(uuid7()))
    key: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    seq: int = 0

    def __post_init__(self) -> None:
        self.mailbox.keys[(self.wg, self.target)] = ed25519_public_raw(self.key)

    def propose(self, release: str) -> tuple[int, str]:
        """Put `release` into the mailbox as the next proposal entry; its seq and the device's signature."""
        self.seq += 1
        parsed = text.parse(release)
        self.mailbox.entries[(self.wg, self.target, self.seq)] = ProposalMeta(parsed.request_id, parsed.not_after)
        return self.seq, sshsig.sign_ed25519(self.key, release.encode("ascii"), sshsig.NS_PROPOSAL)


class Authenticator:
    """A software P-256 approval passkey of `rp` that answers a WebAuthn `get` as a platform authenticator does."""

    def __init__(self, rp: str, origin: str) -> None:
        self.rp, self.origin = rp, origin
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.point = self.key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self.credential = secrets.token_bytes(32)
        self.counter = 0

    @property
    def credential_id(self) -> str:
        return b64url_encode(self.credential)

    def approve(
        self,
        release: str,
        *,
        origin: str | None = None,
        rp: str | None = None,
        flags: int = 0x05,
        tail: str = ',"crossOrigin":false}',
        namespace: str = sshsig.NS_PRD,
    ) -> str:
        """The armored SSHSIG of one assertion over `release`; the arguments make a refused one (wrong origin or RP,
        no UV, crossOrigin, another namespace), built byte by byte as a browser and `wrap_assertion` would."""
        self.counter += 1
        found_origin, found_rp = origin or self.origin, rp or self.rp
        challenge = sshsig.signed_data(release.encode("ascii"), namespace)
        client_data = sshsig.client_data_prefix(challenge, found_origin) + tail.encode("ascii")
        auth_data = hashlib.sha256(found_rp.encode()).digest() + bytes([flags]) + struct.pack(">I", self.counter)
        der = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        if (flags, tail, namespace) == (0x05, ',"crossOrigin":false}', sshsig.NS_PRD):
            return sshsig.wrap_assertion(
                message=release.encode("ascii"),
                point=self.point,
                application=found_rp,
                origin=found_origin,
                authenticator_data=auth_data,
                client_data_json=client_data,
                der_signature=der,
            )
        return _raw_wrap(
            self.point,
            found_rp,
            found_origin,
            auth_data=auth_data,
            client_data=client_data,
            der=der,
            namespace=namespace,
        )


def _string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _mpint(value: int) -> bytes:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return _string(b"\x00" + raw if raw[0] & 0x80 else raw)


def _raw_wrap(
    point: bytes, rp: str, origin: str, *, auth_data: bytes, client_data: bytes, der: bytes, namespace: str
) -> str:
    """The SSHSIG of an assertion without `wrap_assertion`'s checks (which refuse what the hub must refuse too)."""
    r, s = decode_dss_signature(der)
    inner = [
        _string(sshsig.WEBAUTHN_SK),
        _string(_mpint(r) + _mpint(s)),
        auth_data[32:33],
        auth_data[33:37],
        _string(origin.encode("ascii")),
        _string(client_data),
        _string(b""),
    ]
    head = [
        sshsig.MAGIC,
        struct.pack(">I", sshsig.VERSION),
        _string(sshsig.sk_key_blob(point, rp)),
        _string(namespace.encode("ascii")),
        _string(b""),
    ]
    return sshsig.armor(b"".join([*head, _string(b"sha512"), _string(b"".join(inner))]))


def enroll(
    checkpoints: Checkpoints,
    user: str,
    rp: str | None = None,
    origin: str | None = None,
    *,
    allowlisted: bool = True,
) -> Authenticator:
    """A new active approval passkey of `user` (stored as `approval_passkeys.finish` stores one); `allowlisted`: an
    operator also put its line into the device's allowlist (the trust in memory, `trusted`)."""
    config = checkpoints.outbox.hub.config.public
    found = Authenticator(rp or config.rp_id, origin or config.origin)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, sign_count, created_at)"
        " VALUES (%s, %s, %s, 0, now())",
        found.credential,
        user,
        found.point,
    )
    if allowlisted:
        allow(found)
    return found


def fingerprint_of(key: Authenticator) -> str:
    return sshsig.fingerprint(sshsig.sk_key_blob(key.point, key.rp))


def trusted(device: Device) -> None:
    """The trusted configuration of the hub's host in memory: `device`'s target and key, no key allowlisted yet."""
    trust.install(trust.Trust(device.target, ed25519_public_raw(device.key), frozenset()))


def allow(*keys: Authenticator) -> None:
    """Add the keys' lines to the trusted allowlist in memory (no effect while no trust is installed)."""
    found = trust.current()
    if found is not None:
        added = found.fingerprints | {fingerprint_of(key) for key in keys}
        trust.install(trust.Trust(found.target, found.device_key, frozenset(added)))


def withdraw(*keys: Authenticator) -> None:
    """Take the keys' lines out of the trusted allowlist in memory (an operator's edit, read by the next reload)."""
    found = trust.current()
    assert found is not None
    kept = found.fingerprints - {fingerprint_of(key) for key in keys}
    trust.install(trust.Trust(found.target, found.device_key, frozenset(kept)))


def allowed_signers_line(key: Authenticator, namespaces: str = "dfx-deploy-prd") -> str:
    """The key's line of a gate's `allowed_signers`."""
    return f'ops namespaces="{namespaces}" {sshsig.sk_key_line(key.point, key.rp)}'


def release_pull(
    checkpoints: Checkpoints, *, head: str = HEAD, state: str = "open", base: str = "main", branch: str = "staging"
) -> None:
    """The release pull request `staging` -> `main` of `dfxswiss/agent` as the reader keeps it (no task linked)."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Release: staging -> main', 'github-actions', false, %s, %s, %s, %s, now(), now(), 'release', true, false,"
        " true, now(), 'reconcile') ON CONFLICT (repo_id, number) DO UPDATE SET state = EXCLUDED.state,"
        " base = EXCLUDED.base, head = EXCLUDED.head, head_sha = EXCLUDED.head_sha",
        uuid7(),
        desk.org,
        repo_id(checkpoints),
        NUMBER,
        state,
        base,
        branch,
        head,
    )


def facts(
    checkpoints: Checkpoints,
    *,
    head: str = HEAD,
    main: str = BASE,
    parents: tuple[str, str] | None = (BASE, HEAD),
    tree: str = TREE,
    read_at: datetime | None = None,
) -> None:
    """The background facts of the release pull request as the job `release.facts` keeps them."""
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    merge = None if parents is None else "c" * 40
    desk.execute(
        "INSERT INTO hub.release_fact (org_id, number, head_sha, main_sha, merge_sha, parent_base, parent_head, tree,"
        " read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, number) DO UPDATE SET"
        " head_sha = EXCLUDED.head_sha, main_sha = EXCLUDED.main_sha, merge_sha = EXCLUDED.merge_sha,"
        " parent_base = EXCLUDED.parent_base, parent_head = EXCLUDED.parent_head, tree = EXCLUDED.tree,"
        " read_at = EXCLUDED.read_at",
        desk.org,
        NUMBER,
        head,
        main,
        merge,
        None if parents is None else parents[0],
        None if parents is None else parents[1],
        None if parents is None else tree,
        read_at or hub.clock(),
    )


def scene_release(checkpoints: Checkpoints) -> None:
    """The open release pull request with current facts."""
    release_pull(checkpoints)
    facts(checkpoints)


def approve(
    checkpoints: Checkpoints,
    actor: Any,
    device: Device,
    authenticator: Authenticator,
    release: str,
    *,
    seq: int | None = None,
    proposal_sig: str | None = None,
    signature: str | None = None,
    wg: Any = None,
) -> tuple[int, Any]:
    """`POST .../release-approvals` by `actor` (an actor of the scene or an agent client): the device proposes
    `release` first unless `seq` and `proposal_sig` are given."""
    if seq is None or proposal_sig is None:
        seq, proposal_sig = device.propose(release)
    body = {
        "target": str(device.target),
        "seq": seq,
        "text": release,
        "proposal_sig": proposal_sig,
        "credential_id": authenticator.credential_id,
        "signature": signature or authenticator.approve(release),
    }
    client = getattr(actor, "browser", actor)
    return error(client.post(path(checkpoints, wg), json=body))


def configure_mailbox(wg: Any) -> tuple[Mailbox, Device]:
    """A fake mailbox in use with one device of the workgroup `wg`, which the trusted configuration binds (`trusted`;
    keys enrolled after it are allowlisted unless `enroll` says otherwise)."""
    mailbox = Mailbox()
    targets.configure(mailbox)
    device = Device(mailbox, UUID(str(wg)))
    trusted(device)
    return mailbox, device
