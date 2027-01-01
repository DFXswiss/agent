"""Helpers of the release gate suites (ADR-1821): a device of a deploy target that proposes release texts (in the
hub's real mailbox of ADR-849, #1827), software P-256 passkeys - the one a person signs in with (`sign_in_key`) or a
dedicated approval passkey (`enroll`) - that answer a WebAuthn `get` as an authenticator does and wrap it as an SSHSIG
(`deploy.sshsig.wrap_assertion`), the release pull request as the hub's
reader keeps it, its background facts, and the route."""

from __future__ import annotations

import hashlib
import json
import secrets
import struct
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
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
from agent_hub.automerge import release_hold
from agent_hub.automerge.hubfacts import GITHUB_MERGE
from agent_hub.automerge.rules.checks import IGNORED, LIFECYCLE_OPEN
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import ed25519_public_raw
from agent_hub.deploy import sshsig
from agent_hub.errors import HubError
from agent_hub.mergepolicy.inputs import KEY, config_subset
from agent_hub.release import text, trust
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.mergepolicy import corpus
from tests.platform.hub.merging.support import repo_id

NUMBER = 1830
BASE = "0123456789abcdef0123456789abcdef01234567"
HEAD = "fedcba9876543210fedcba9876543210fedcba98"
TREE = "89abcdef0123456789abcdef0123456789abcdef"


def path(checkpoints: Checkpoints, wg: Any = None) -> str:
    return f"/v1/workgroups/{wg or checkpoints.scene.wg}/release-approvals"


def forget_gestures(owner: Any) -> None:
    """Remove the gestures whose approval a reset of a timing test removed (outside the timer, the owner's connection):
    a measured call gives the same signature again, which the hub refuses `key_used` while its gesture is kept
    (`hub.release_gesture`, Review 2 of #4452, finding 1)."""
    owner.execute("ALTER TABLE hub.release_gesture DISABLE TRIGGER release_gesture_no_change")
    owner.execute(
        "DELETE FROM hub.release_gesture g WHERE NOT EXISTS (SELECT 1 FROM hub.release_approval a"
        " WHERE a.id = g.approval_id) AND NOT EXISTS (SELECT 1 FROM hub.release_approval_again a"
        " WHERE a.id = g.approval_id)"
    )
    owner.execute("ALTER TABLE hub.release_gesture ENABLE ALWAYS TRIGGER release_gesture_no_change")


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
        challenge: bytes | None = None,
    ) -> str:
        """The armored SSHSIG of one assertion over `release`; the arguments make a refused one (wrong origin or RP,
        no UV, crossOrigin, another namespace, the `challenge` of something else such as a sign-in), built byte by byte
        as a browser and `wrap_assertion` would."""
        self.counter += 1
        found_origin, found_rp = origin or self.origin, rp or self.rp
        own = challenge is None
        challenge = challenge or sshsig.signed_data(release.encode("ascii"), namespace)
        client_data = sshsig.client_data_prefix(challenge, found_origin) + tail.encode("ascii")
        auth_data = hashlib.sha256(found_rp.encode()).digest() + bytes([flags]) + struct.pack(">I", self.counter)
        der = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        if own and (flags, tail, namespace) == (0x05, ',"crossOrigin":false}', sshsig.NS_PRD):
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


def sign_in_key(checkpoints: Checkpoints, user: str, *, allowlisted: bool = True) -> Authenticator:
    """An active sign-in passkey of `user` (stored as `auth.register` stores one) and no approval passkey: the key a
    person approves a release with (ADR-1821 section 2). `allowlisted` as for `enroll`."""
    config = checkpoints.outbox.hub.config.public
    found = Authenticator(config.rp_id, config.origin)
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.passkey (credential_id, user_id, public_key, sign_count, transports, created_at,"
        " last_used_at) VALUES (%s, %s, %s, 0, '{internal}', %s, %s)",
        found.credential,
        user,
        found.point,
        now,
        now,
    )
    if allowlisted:
        allow(found)
    return found


def remove_sign_in(checkpoints: Checkpoints, key: Authenticator) -> None:
    """The person removed the sign-in passkey `key` (`auth.passkeys_manage`)."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.passkey SET removed_at = %s WHERE credential_id = %s",
        checkpoints.outbox.hub.clock(),
        key.credential,
    )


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
        trust.install(replace(found, fingerprints=frozenset(added)))  # the listed keys of agents stay (ADR-5312)


def withdraw(*keys: Authenticator) -> None:
    """Take the keys' lines out of the trusted allowlist in memory (an operator's edit, read by the next reload)."""
    found = trust.current()
    assert found is not None
    kept = found.fingerprints - {fingerprint_of(key) for key in keys}
    trust.install(replace(found, fingerprints=frozenset(kept)))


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
    kept_constraints(checkpoints)


def kept_constraints(checkpoints: Checkpoints) -> None:
    """The default merge constraints of the scene's workgroup, as its writer publishes them for the newest settings
    event, unless some are kept already: without any the hub merges nothing for it (`merge_criteria`)."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.wg_merge_constraints (wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile,"
        " checks_green, github_approvals, separate_duties, protected_branches, published_kind, published_by,"
        " published_at) SELECT %s, %s, COALESCE(e.scope_seq, 0), e.id, 0, 'review', false, 0, false, '{}', 'user', %s,"
        " now() FROM (SELECT 1) one LEFT JOIN LATERAL (SELECT scope_seq, id FROM hub.event WHERE scope_id = %s"
        " AND kind = 'settings.workgroup' ORDER BY scope_seq DESC LIMIT 1) e ON true ON CONFLICT (wg_id) DO NOTHING",
        desk.wg,
        desk.org,
        checkpoints.scene.writer.id,
        desk.wg,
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
        Jsonb(
            {
                "heavy_rows_v2": "success",
                "rules_files": "none",
                **({"approvals": approvals} if kept is None else kept),
            }
        ),
        now,
        now,
        NUMBER,
    )


def pull_facts(
    checkpoints: Checkpoints,
    *,
    head: str = HEAD,
    gate: str | None = "success",
    lifecycle: dict[str, Any] | None = None,
    ignored: dict[str, Any] | None = None,
    github: tuple[bool | None, str] | None = None,
    approvals: int = 1,
    hold: str | None = None,
    **changes: Any,
) -> None:
    """The facts of the merge assessment the hub's reader keeps of the release pull request, green unless `changes`
    (`conditions.Facts`), `gate` (the commit status `release gate`), `lifecycle` (`rules.checks.lifecycle_open`) or
    `ignored` (`rules.checks.ignored_checks`) say otherwise. `github`: GitHub's own two answers `mergeable` and
    `mergeable_state`; without it what GitHub answers where it requires nothing on `main` (`draft`, `unstable` with an
    open check, else `clean`). Both facts are built from them as the reader builds them (`hubfacts.build`,
    `hubfacts.GITHUB_MERGE`). `approvals`: the approving reviews of the head; `hold`: what the reader keeps of a
    missing one (`release_hold.KEY`)."""
    if github is None:
        waits = gate in ("failure", "pending") or changes.get("red_checks") is True
        github = (True, "draft" if changes.get("draft") else "unstable" if waits else "clean")
    repo = corpus.REPOS[0]
    found = replace(
        corpus.release_facts(repo), **{**changes, "approvals": approvals, "mergeable": github == (True, "clean")}
    )
    data = {key: value for key, value in asdict(found).items() if key not in _UNSTORED}
    data["head_at"] = format_time(found.head_at)
    data["merge_methods"] = list(found.merge_methods or ())
    data[KEY] = {"config": config_subset(repo.config()), "release_gate": gate}
    if lifecycle is not None:
        data[LIFECYCLE_OPEN] = lifecycle
    if ignored is not None:
        data[IGNORED] = ignored
    data[GITHUB_MERGE] = {"mergeable": github[0], "state": github[1]}
    if hold is not None:
        data[release_hold.KEY] = hold
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'main', %s::jsonb, true, %s, GREATEST(%s, now() + interval '1 day'))"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts,"
        " built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at",
        repo_id(checkpoints),
        NUMBER,
        checkpoints.outbox.desk.org,
        head,
        json.dumps({"heavy_rows_v2": "success", **data}),
        now,
        now,
    )


_UNSTORED = ("head_key", "facts_key", "head_sha", "named_checks")
RED = ("platform / unit", "release gate")
"""The checks `red_checks` leaves red, as the page and an exception name them."""


def check(checkpoints: Checkpoints, name: str, conclusion: str | None, **row: Any) -> None:
    """One check run of the release head as the reader keeps it (`workflow` `platform`, completed), or another kind."""
    values = {"kind": "check_run", "workflow": "platform", "status": "completed", "head": HEAD, "id": 7, **row}
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now()) ON CONFLICT (repo_id, head_sha,"
        " kind, workflow, name) DO UPDATE SET status = EXCLUDED.status, conclusion = EXCLUDED.conclusion",
        uuid7(),
        checkpoints.outbox.desk.org,
        repo_id(checkpoints),
        values["head"],
        values["kind"],
        values["workflow"],
        name,
        values["status"],
        conclusion,
        values["id"],
    )


def red_checks(checkpoints: Checkpoints) -> None:
    """One failed check of the head, one that passed, and the commit status that sums them up, with their facts."""
    check(checkpoints, "unit", "failure")
    check(checkpoints, "lint", "success", id=8)
    check(checkpoints, "release gate", "failure", kind="status", workflow="", status="failure")
    pull_facts(checkpoints, gate="failure", checks="failure", red_checks=True)


def overview_row(
    checkpoints: Checkpoints,
    *,
    head: str = HEAD,
    base: str = BASE,
    required: tuple[str, ...] = (),
) -> None:
    """What the job `release.overview` kept of the release pull request for exactly `head` and `base`, and just now of
    the checks GitHub requires on `main` (`required`)."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.release_overview (org_id, number, head_sha, base_sha, contained, contained_total,"
        " migrations, switches, read_at, required, rules_read_at) VALUES (%s, %s, %s, %s,"
        ' ARRAY[1829, 1828], 2, \'{"hub": ["20261224111936_release_page"], "runner": []}\', ARRAY[\'merge_requests\'],'
        " %s, %s::text[], %s)"
        " ON CONFLICT (org_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, base_sha = EXCLUDED.base_sha,"
        " required = EXCLUDED.required, rules_read_at = EXCLUDED.rules_read_at",
        desk.org,
        NUMBER,
        head,
        base,
        now,
        list(required),
        now,
    )


def org_role(checkpoints: Checkpoints, user: str, role: str) -> None:
    """The role of `user` in the scene's organization as its signed membership log projects it."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.org_member SET role = %s WHERE org_id = %s AND principal_id = %s", role, desk.org, user)


def scene_release(checkpoints: Checkpoints) -> None:
    """The open release pull request with current facts, green checks, no approving review and its overview read."""
    release_pull(checkpoints)
    facts(checkpoints)
    pull_facts(checkpoints, approvals=0)
    overview_row(checkpoints)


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
    exception: Mapping[str, str] | Sequence[str] | None = None,
    extensions: dict[str, Any] | None = None,
    review: Any = None,
    act: Any = None,
) -> tuple[int, Any]:
    """`POST .../release-approvals` by `actor` (an actor of the scene or an agent client): the device proposes
    `release` first unless `seq` and `proposal_sig` are given, and the key's sealed signature entry goes into the
    device's mailbox first unless `deliver` is false (the order of the web client, device first), stored by the
    approving person (an agent client: the scene's writer, whose agent it is in these suites). `exception`: the excepted
    checks with the states the page showed, or only names, each of which it showed as `failed`. `review` is the sealed
    `github.release_review` handed in with it, `act` the person's own act on GitHub (ADR-3726)."""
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
    if exception is not None:
        body["exception"] = named(exception)
    if review is not None:
        body["review"] = review
    if act is not None:
        body["act"] = act
    client = getattr(actor, "browser", actor)
    return error(client.post(path(checkpoints, wg), json=body, extensions=extensions))


def named(exception: Mapping[str, str] | Sequence[str]) -> list[dict[str, str]]:
    """The checks of an exception in the form of the request (`approve`)."""
    pairs = exception.items() if isinstance(exception, Mapping) else [(name, "failed") for name in exception]
    return [{"name": name, "state": state} for name, state in pairs]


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
