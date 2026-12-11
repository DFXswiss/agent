"""Files and images of a prompt (ADR-109; twin of `web/src/core/attachments/transfer.ts`): `task prompt --file` and
`task attachment`.

A file is sealed on this computer under the current key of the task's workgroup (`agent_runner.crypto.attachment`, the
copy of the reference). Once every file and the prompt are sealed, each file is uploaded chunk by chunk
(`PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}`) and committed with its count, sealed size and digest
(`POST …/commit`); the prompt names it with the returned reference, inside its own ciphertext and under the author's
signature. `task attachment` finds the reference in the task's prompts,
reads the chunks (`GET …/chunks/{index}`), checks and opens them with the key of the reference's epoch and writes the
file (mode 0600, never through a link). The hub sees ciphertext, sizes and the digest only.
"""

from __future__ import annotations

import mimetypes
import os
import secrets
from dataclasses import dataclass, field
from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.orgs import seal_epoch
from agent_runner.crypto import attachment
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.kdf import SALT_BYTES
from agent_runner.crypto.log.state import WG

DEFAULT_TYPE = "application/octet-stream"


def _path(wg: str, object_id: str) -> str:
    return f"/v1/workgroups/{segment(wg)}/attachments/{segment(object_id)}"


def media_type(path: str) -> str:
    """The media type of a file by its name, in lower case without parameters (`application/octet-stream` if
    unknown or not of the contract's form)."""
    guessed = (mimetypes.guess_type(path, strict=False)[0] or DEFAULT_TYPE).lower()
    return guessed if attachment.TYPE_RE.fullmatch(guessed) else DEFAULT_TYPE


def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read(attachment.MAX_BYTES + 1)
    except OSError:
        raise PlatformError("invalid_argument", reason="file_unreadable", file=path) from None


Sealed = tuple[dict[str, object], str, list[bytes]]
"""A file sealed on this computer: its reference for the prompt, its object ID and its sealed chunks."""


@dataclass(frozen=True)
class Blob:
    """A file in memory: its name, its media type and its bytes (`label` names it in a refusal; ADR-908: a Telegram
    file of the hosted orchestrator, or an attachment of another prompt passed on with `--attach`)."""

    name: str
    type: str
    data: bytes = field(repr=False)
    label: str


def seal(account: Account, org: str, wg: str, paths: list[str]) -> list[Sealed]:
    """Every file sealed for workgroup `wg` of `org`, in the order of `paths`, before anything is sent: one refused
    file (unreadable, empty, too large, a name the contract does not allow) refuses them all and leaves nothing at the
    hub, where a committed object no prompt names would stay and count toward the organisation's quota."""
    if len(paths) > attachment.MAX_ATTACHMENTS:
        raise PlatformError("invalid_argument", reason="too_many_files")
    blobs = [Blob(os.path.basename(path), media_type(path), _read(path), path) for path in paths]
    return seal_blobs(account, org, wg, blobs)


def seal_blobs(account: Account, org: str, wg: str, blobs: list[Blob]) -> list[Sealed]:
    """`seal` for files in memory (`Blob`), with the same rules: all of them sealed before anything is sent."""
    if len(blobs) > attachment.MAX_ATTACHMENTS:
        raise PlatformError("invalid_argument", reason="too_many_files")
    epoch = seal_epoch(account.org_log(org).state, WG, wg)
    key = account.keys(org).get((WG, wg, epoch))
    if key is None:
        raise PlatformError("hub_refused", reason="epoch_stale")
    sealed: list[Sealed] = []
    for blob in blobs:
        object_id = uuid7()
        try:
            ref, chunks = attachment.seal_attachment(
                key,
                object_id=object_id,
                name=blob.name,
                media_type=blob.type,
                epoch=epoch,
                data=blob.data,
                salt=secrets.token_bytes(SALT_BYTES),
            )
        except CryptoError as error:
            # an empty or too large file (`size_exceeded`) or a name or type the contract does not allow
            # (`header_invalid`)
            raise PlatformError("invalid_argument", reason=error.code, file=blob.label) from None
        sealed.append((ref, object_id, chunks))
    return sealed


def send(account: Account, wg: str, sealed: list[Sealed]) -> None:
    """Upload each sealed file of workgroup `wg` chunk by chunk and commit it with its count, sealed size and digest."""
    for ref, object_id, chunks in sealed:
        for index, chunk in enumerate(chunks):
            account.call("PUT", f"{_path(wg, object_id)}/chunks/{index}", {"ct": b64u_encode(chunk)})
        size = sum(len(chunk) for chunk in chunks)
        commit = {"chunks": len(chunks), "size": size, "digest": ref["digest"]}
        account.call("POST", f"{_path(wg, object_id)}/commit", commit)


def download(account: Account, place: tuple[str, str], ref: dict[str, Any], output: str) -> dict[str, Any]:
    """The opened file of a verified reference of a prompt of workgroup `place` = (org, wg), written to `output`."""
    data = opened(account, place, ref)
    try:
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
    except OSError:
        raise PlatformError("invalid_argument", reason="output_unwritable", file=output) from None
    return {"file": output, "name": ref["name"], "type": ref["type"], "bytes": len(data)}


def opened(account: Account, place: tuple[str, str], ref: dict[str, Any]) -> bytes:
    """The opened bytes of a verified reference of a prompt of workgroup `place` = (org, wg), in memory only: its
    chunks read from the hub, checked against the reference's digest and opened with the key of its epoch."""
    org, wg = place
    key = account.keys(org).get((WG, wg, int(ref["epoch"])))
    if key is None:
        raise PlatformError("hub_refused", reason="epoch_stale")
    chunks: list[bytes] = []
    for index in range(attachment.chunk_count(int(ref["bytes"]))):
        answer = account.call("GET", f"{_path(wg, str(ref['object']))}/chunks/{index}")
        sealed = answer.get("ct")
        try:
            if not isinstance(sealed, str):
                raise CryptoError("header_invalid")
            chunks.append(b64u_decode(sealed))
        except CryptoError:
            raise unverified("response_invalid") from None
    try:
        return attachment.open_attachment(key, ref, chunks)
    except CryptoError as error:
        raise unverified(error.code) from None
