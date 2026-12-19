"""Test support of the deploy targets and the sealed mailbox at the hub (ADR-849 sections 3 and 4).

`Bench` builds on the credentials desk (`tests/platform/hub/credentials/support.py`: an organization with the admin, a
writer and a reader of the workgroup `wg`, each with a registered identity, and a stranger in another organization)
and adds what a receiving device and a member's browser do:

- `create(...)`: a target as the page creates it - a reader key pair, the body sealed under the workgroup key and
  signed by the member (`agent_hub.deploy.record`), the device's public keys;
- `device(...)`: a request of the device, signed with its Ed25519 key in `dfx-deploy-hub` over the text of ADR-849
  section 3.6 as `ssh-keygen -Y sign` signs it, without any session of the hub;
- `proposal(...)`, `status(...)` and `signature(...)`: entries sealed as the device and the approval page seal them.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_hub.crypto.encoding import b64u_encode, canonical, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import ed25519_public_raw, x25519_public_raw
from agent_hub.deploy import mailbox, record, sshsig, vectors
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

Json = dict[str, Any]
WK = bytes(range(32))
"""The workgroup key of epoch 1 as the browser holds it (the hub never does)."""
BODY_LABEL = "CANARY-deploy-label-5c1e"
"""A label that must never appear in the hub's storage or audit."""


def second_time(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Device:
    """The keys of one receiving device and of its target's reader."""

    sig: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    kem: X25519PrivateKey = field(default_factory=X25519PrivateKey.generate)
    reader: X25519PrivateKey = field(default_factory=X25519PrivateKey.generate)

    @property
    def key_line(self) -> str:
        return sshsig.ed25519_key_line(ed25519_public_raw(self.sig))

    @property
    def kem_pk(self) -> bytes:
        return x25519_public_raw(self.kem)

    @property
    def reader_pk(self) -> bytes:
        return x25519_public_raw(self.reader)


@dataclass
class Bench:
    desk: Desk

    @property
    def hub(self) -> HubHarness:
        return self.desk.hub

    @property
    def wg(self) -> str:
        return self.desk.scene.wg

    def rows(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        return self.desk.world.rows(query, *params)

    def sealed(
        self, author: Actor, target: str, *, wg: str | None = None, epoch: int = 1, header_author: str | None = None
    ) -> Json:
        fields = record.new_header(
            id=target,
            wg=wg or self.wg,
            epoch=epoch,
            author=header_author or author.id,
            ts=format_time(self.hub.clock()),
        )
        body = {
            "label": BODY_LABEL,
            "repository": "example-org/service",
            "environment": "prd",
            "branch": "main",
            "target": "host-a/api/service",
            "reader_sk": b64u_encode(secrets.token_bytes(32)),
        }
        return record.seal_target(WK, fields, json.dumps(body).encode(), author.identity.sig)

    def create(
        self,
        author: Actor,
        device: Device | None = None,
        *,
        target: str | None = None,
        ask: list[str] | None = None,
        wg: str | None = None,
        epoch: int = 1,
        checked: bool = True,
    ) -> tuple[httpx.Response, str, Device]:
        found = device or Device()
        target_id = target or uuid7()
        body = {
            "record": self.sealed(author, target_id, wg=wg, epoch=epoch),
            "device_sig": found.key_line,
            "device_kem": b64u_encode(found.kem_pk),
            "reader_kem": b64u_encode(found.reader_pk),
            "ask": ask if ask is not None else [self.desk.scene.reader.id],
        }
        response = author.browser.post(
            f"/v1/workgroups/{wg or self.wg}/deploy-targets", json=body, extensions={"contract": checked}
        )
        return response, target_id, found

    def created(self, author: Actor | None = None, device: Device | None = None, **options: Any) -> tuple[str, Device]:
        response, target, found = self.create(author or self.desk.scene.writer, device, **options)
        assert response.status_code == 200, response.text
        assert response.json() == {"id": target}
        return target, found

    # --- the device ---

    def device(
        self,
        method: str,
        path: str,
        device: Device,
        target: str,
        *,
        body: bytes = b"",
        time: str | None = None,
        nonce: str | None = None,
        signed_path: str | None = None,
        signed_target: str | None = None,
        signed_body: bytes | None = None,
        key: Ed25519PrivateKey | None = None,
        headers: dict[str, str] | None = None,
        checked: bool = True,
    ) -> httpx.Response:
        """A device request as the device's hub client sends it (ADR-849 section 3.6); the `signed_*` options sign
        another path, target or body than the one sent."""
        when = time or second_time(self.hub.clock())
        once = nonce or secrets.token_hex(16)
        text = mailbox.device_request_text(
            method=method,
            path=signed_path or path,
            target=signed_target or target,
            time=when,
            nonce=once,
            body=body if signed_body is None else signed_body,
        )
        signature = sshsig.header_value(sshsig.sign_ed25519(key or device.sig, text, sshsig.NS_HUB))
        sent = {"X-Deploy-Time": when, "X-Deploy-Nonce": once, "X-Deploy-Signature": signature}
        if method != "GET":
            sent["Content-Type"] = "application/json"
        sent.update(headers or {})
        return self.hub.anon.request(
            method, path, content=body if method != "GET" else None, headers=sent, extensions={"contract": checked}
        )

    def entries(self, device: Device, target: str, after: int = 0, limit: int = 50) -> httpx.Response:
        return self.device("GET", f"/v1/deploy-targets/{target}/entries?after={after}&limit={limit}", device, target)

    def post_entry(self, kind: str, device: Device, target: str, entry: Json, **options: Any) -> httpx.Response:
        method, tail = ("PUT", "status") if kind == "status" else ("POST", "proposals")
        body = canonical(entry)
        return self.device(method, f"/v1/deploy-targets/{target}/{tail}", device, target, body=body, **options)

    # --- entries ---

    def _header(self, kind: str, target: str, meta: Json) -> Json:
        return {
            "enc_alg": mailbox.ENC_ALG,
            "id": uuid7(),
            "kind": kind,
            "meta": meta,
            "target": target,
            "ts": format_time(self.hub.clock()),
            "v": 1,
        }

    def request_text(self, target: str, hours: float = 24) -> tuple[str, str]:
        """A gate request text issued now (its `not-after` `hours` ahead) and its `not-after`."""
        now = self.hub.clock().replace(microsecond=0)
        not_after = second_time(now + timedelta(hours=hours))
        text = vectors.REQUEST_TEXT.replace("issued 2026-12-15T09:00:00Z", f"issued {second_time(now)}")
        text = text.replace("not-after 2026-12-16T09:00:00Z", f"not-after {not_after}")
        text = text.replace("nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f", f"nonce {secrets.token_hex(16)}")
        return text, not_after

    def proposal(self, target: str, device: Device, *, hours: float = 24) -> tuple[Json, str]:
        text, not_after = self.request_text(target, hours)
        meta = {"not_after": not_after, "request": mailbox.request_id(text)}
        body = {"sig": sshsig.sign_ed25519(device.sig, text.encode("ascii"), sshsig.NS_PROPOSAL), "text": text, "v": 1}
        return mailbox.seal_entry(self._header("proposal", target, meta), body, {"reader": device.reader_pk}), text

    def status(self, target: str, device: Device, deployed: str = "") -> Json:
        text = vectors.STATUS_TEXT
        body = {"sig": sshsig.sign_ed25519(device.sig, text.encode("ascii"), sshsig.NS_STATUS), "text": text, "v": 1}
        header = self._header("status", target, {"deployed": deployed})
        return mailbox.seal_entry(header, body, {"reader": device.reader_pk})

    def signature(self, target: str, device: Device, text: str, approver: Ed25519PrivateKey | None = None) -> Json:
        armored = sshsig.sign_ed25519(approver or Ed25519PrivateKey.generate(), text.encode("ascii"), sshsig.NS_PRD)
        meta = {"fingerprint": sshsig.key_fingerprint_of(armored), "request": mailbox.request_id(text)}
        recipients = {"device": device.kem_pk, "reader": device.reader_pk}
        return mailbox.seal_entry(self._header("signature", target, meta), {"sig": armored, "v": 1}, recipients)
