"""Helpers of the release approval suites (ADR-1684): an approval passkey of a person as a software P-256 key that
answers a WebAuthn `get` ceremony as a platform authenticator does, its row in `hub.approval_passkey`, and the
routes."""

from __future__ import annotations

import hashlib
import secrets
import struct
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_core.signing import b64url_encode
from agent_hub.deploy import sshsig
from agent_hub.merging import release_approvals
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import HEAD, REPO


def approvals_path(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/release-approvals"


class Passkey:
    """An approval passkey of `user`: a software P-256 key, stored as a registration of ADR-849 section 5 stores it."""

    def __init__(self, checkpoints: Checkpoints, user: str, *, stored: bool = True) -> None:
        self.checkpoints = checkpoints
        self.user = user
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.point = self.key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self.credential = secrets.token_bytes(16)
        self.counter = 0
        if stored:
            checkpoints.outbox.desk.execute(
                "INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, created_at)"
                " VALUES (%s, %s, %s, now())",
                self.credential,
                user,
                self.point,
            )

    @property
    def credential_id(self) -> str:
        return b64url_encode(self.credential)

    def retire(self) -> None:
        self.checkpoints.outbox.desk.execute(
            "UPDATE hub.approval_passkey SET retired_at = now() WHERE credential_id = %s", self.credential
        )

    def sign(self, text: bytes, namespace: str = release_approvals.NAMESPACE) -> str:
        """The armored `webauthn-sk` SSHSIG of an assertion over `text` in `namespace` on the hub's RP ID and origin."""
        public = self.checkpoints.outbox.hub.config.public
        self.counter += 1
        challenge = sshsig.signed_data(text, namespace)
        client = sshsig.client_data_prefix(challenge, public.origin) + b',"crossOrigin":false}'
        auth = hashlib.sha256(public.rp_id.encode("ascii")).digest() + b"\x05" + struct.pack(">I", self.counter)
        der = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return sshsig.wrap_assertion(
            message=text,
            point=self.point,
            application=public.rp_id,
            origin=public.origin,
            authenticator_data=auth,
            client_data_json=client,
            der_signature=der,
            namespace=namespace,
        )

    def body(self, number: int, *, base: str = "main", head: str = HEAD, **extra: Any) -> dict[str, Any]:
        """The body of an approval of `head` of pull request `number` into `base`, signed over exactly that text."""
        text = release_approvals.message(REPO, number, base, head)
        return {
            "repo": REPO,
            "number": number,
            "base": base,
            "head_sha": head,
            "credential_id": self.credential_id,
            "signature": self.sign(text),
            **extra,
        }


def approve(checkpoints: Checkpoints, actor: Any, body: dict[str, Any], **extensions: Any) -> tuple[int, Any]:
    """`POST .../release-approvals` by `actor` (an actor of the scene or an agent client)."""
    client = getattr(actor, "browser", actor)
    return error(client.post(approvals_path(checkpoints), json=body, **extensions))


def approvals(checkpoints: Checkpoints, actor: Any, number: int, repo: str = REPO) -> tuple[int, Any]:
    """`GET .../release-approvals?repo=&number=` by `actor`."""
    client = getattr(actor, "browser", actor)
    return error(client.get(approvals_path(checkpoints), params={"repo": repo, "number": str(number)}))
