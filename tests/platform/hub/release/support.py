"""Helpers of the release gate suites (ADR-1821): a device of a deploy target that proposes release texts (in the
hub's real mailbox of ADR-849, #1827), software P-256 approval passkeys that answer a WebAuthn `get` as an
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
from psycopg.types.json import Jsonb

from agent_core.signing import b64url_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import ed25519_public_raw
from agent_hub.deploy import sshsig
from agent_hub.errors import HubError
from agent_hub.release import text, trust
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
class Device:
    """The device of a deploy target of a workgroup in the hub's real mailbox of ADR-849 (#1827): its row of
    `hub.deploy_target` (the public signing key line; the sealed record stands in, the gate never opens it) and its
    proposals as rows of `hub.deploy_entry`, signed with its Ed25519 key in `dfx-deploy-proposal`."""

    desk: Any
    wg: UUID
    target: UUID = field(default_factory=lambda: UUID(uuid7()))
    key: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    seq: int = 0

    def __post_init__(self) -> None:
        self.desk.execute(
            "INSERT INTO hub.deploy_target (id, org_id, wg_id, device_sig, device_kem, reader_kem, ask, version, epoch,"
            " header_text, ct, sig, created_by, created_at, updated_by, updated_at) VALUES (%s, %s, %s, %s, %s, %s,"
            " '{}'::uuid[], 1, 1, '{}', '\\x00'::bytea, %s, %s, now(), %s, now())",
            self.target,
            self.desk.org,
            self.wg,
            sshsig.ed25519_key_line(ed25519_public_raw(self.key)),
            secrets.token_bytes(32),
            secrets.token_bytes(32),
            secrets.token_bytes(64),
            self.desk.scene.admin.id,
            self.desk.scene.admin.id,
        )

    def rekey(self, raw: bytes) -> None:
        """Another signing key on the target's row (the hub's stored device key changed)."""
        self.desk.execute(
            "UPDATE hub.deploy_target SET device_sig = %s WHERE id = %s", sshsig.ed25519_key_line(raw), self.target
        )

    def retire(self) -> None:
        self.desk.execute(
            "UPDATE hub.deploy_target SET retired_at = now(), retired_by = %s WHERE id = %s",
            self.desk.scene.admin.id,
            self.target,
        )

    def propose(self, release: str) -> tuple[int, str]:
        """Put `release` into the mailbox as the next proposal entry; its seq and the device's signature."""
        self.seq += 1
        parsed = text.parse(release)
        self.desk.execute(
            "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, not_after, entry,"
            " received_at) VALUES (%s, %s, %s, %s, %s, 'proposal', %s, %s, '{}', now())",
            self.target,
            self.seq,
            uuid7(),
            self.desk.org,
            self.wg,
            parsed.request_id,
            parsed.not_after,
        )
        return self.seq, sshsig.sign_ed25519(self.key, release.encode("ascii"), sshsig.NS_PROPOSAL)

    def deliver(self, release: str, fingerprint: str, by: str) -> int:
        """Put the sealed signature entry of the key `fingerprint` over `release` into the mailbox, stored by the person
        `by`, as the browser of the approving person does before it gives the approval to the hub (`POST
        .../signatures`, device first); its seq."""
        self.seq += 1
        self.desk.execute(
            "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, fingerprint, by_user,"
            " entry, received_at) VALUES (%s, %s, %s, %s, %s, 'signature', %s, %s, %s, '{}', now())",
            self.target,
            self.seq,
            uuid7(),
            self.desk.org,
            self.wg,
            text.parse(release).request_id,
            fingerprint,
            by,
        )
        return self.seq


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
    approved: list[int] | None = None,
    no_access: list[int] | None = None,
) -> None:
    """The background facts of the release pull request as the job `release.facts` keeps them."""
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    merge = None if parents is None else "c" * 40
    desk.execute(
        "INSERT INTO hub.release_fact (org_id, number, head_sha, main_sha, merge_sha, parent_base, parent_head, tree,"
        " read_at, approved_by, approved_no_access) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::bigint[],"
        " %s::bigint[]) ON CONFLICT (org_id, number) DO UPDATE SET"
        " head_sha = EXCLUDED.head_sha, main_sha = EXCLUDED.main_sha, merge_sha = EXCLUDED.merge_sha,"
        " parent_base = EXCLUDED.parent_base, parent_head = EXCLUDED.parent_head, tree = EXCLUDED.tree,"
        " read_at = EXCLUDED.read_at, approved_by = EXCLUDED.approved_by,"
        " approved_no_access = EXCLUDED.approved_no_access",
        desk.org,
        NUMBER,
        head,
        main,
        merge,
        None if parents is None else parents[0],
        None if parents is None else parents[1],
        None if parents is None else tree,
        read_at or hub.clock(),
        approved or [],
        no_access or [],
    )


def github_facts(checkpoints: Checkpoints, kept: dict[str, Any] | None = None, *, approvals: int = 1) -> None:
    """The reader's facts of the head as the merge executor reads them (`hub.core_pull_facts`), built one second from
    now: `kept`, else facts that name nothing but the number of GitHub approvals."""
    now = checkpoints.outbox.hub.clock() + timedelta(seconds=1)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base, %s, true, %s,"
        " GREATEST(%s, p.read_at, p.changed_at) FROM hub.core_pull p WHERE p.number = %s"
        " ON CONFLICT (repo_id, number) DO UPDATE SET facts = EXCLUDED.facts, built_at = EXCLUDED.built_at,"
        " source_read_at = EXCLUDED.source_read_at",
        Jsonb({"approvals": approvals} if kept is None else kept),
        now,
        now,
        NUMBER,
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
    deliver: bool = True,
    review: Any = None,
) -> tuple[int, Any]:
    """`POST .../release-approvals` by `actor` (an actor of the scene or an agent client): the device proposes
    `release` first unless `seq` and `proposal_sig` are given, and the key's sealed signature entry goes into the
    device's mailbox first unless `deliver` is false (the order of the web client, device first), stored by the
    approving person (an agent client: the scene's writer, whose agent it is in these suites). `review` is the sealed
    `github.release_review` handed in with it."""
    if seq is None or proposal_sig is None:
        seq, proposal_sig = device.propose(release)
    if deliver and _parses(release):
        device.deliver(release, fingerprint_of(authenticator), str(getattr(actor, "id", checkpoints.scene.writer.id)))
    body = {
        "target": str(device.target),
        "seq": seq,
        "text": release,
        "proposal_sig": proposal_sig,
        "credential_id": authenticator.credential_id,
        "signature": signature or authenticator.approve(release),
    }
    if review is not None:
        body["review"] = review
    client = getattr(actor, "browser", actor)
    return error(client.post(path(checkpoints, wg), json=body))


def _parses(release: str) -> bool:
    try:
        text.parse(release)
    except HubError:
        return False
    return True


def configure_mailbox(checkpoints: Checkpoints) -> tuple[Any, Device]:
    """One deploy target of the scene's workgroup in the real mailbox, which the trusted configuration binds
    (`trusted`; keys enrolled after it are allowlisted unless `enroll` says otherwise); the desk and the device."""
    desk = checkpoints.outbox.desk
    device = Device(desk, UUID(str(checkpoints.scene.wg)))
    trusted(device)
    return desk, device
