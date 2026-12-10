"""The sealed object a test run or CI check is handed over with (ADR-631 section 8; contracts/changes/ADR-631.md).

**Payload**: a tar with `spec.json` (what to run: the parameters of the `test.run`, or the controller's check) and one
file (`workspace.tar`, the export of the session's workspace, or `head.tar.gz`, the controller's head archive). It is
written to the context scratch directory (0700, wiped at start) and removed by the caller.

**Upload** (`upload`): the payload is gzip-compressed in pieces (`archive.compress_chunks`), each piece sealed under
`k_ctx` of a new object (UUIDv7, random salt) and the **current** epoch key of the workgroup - exactly a checkpoint's
crypto (04-crypto.md section 4.11) - and written to the local object cache; then the pieces are sent with
`PUT /v1/device/contexts/{object}/chunks/{index}` (`kind: workspace`, the owner's session) and committed with a context
manifest signed by the device key (`POST /v1/device/contexts/{object}/commit`). The cache copy goes afterwards. Without
a key of the workgroup nothing is sent (`None`).

**Fetch** (`fetch`): the device the run or check was handed to reads it with the restore's verified download
(`contexts.restore.Restorer.fetch_verified`: the author device's signature at the manifest's epoch, the IDs of the
owner's task, the chunk digests, gzip within the restore's limits) into the scratch directory and takes the spec and
the file out of the payload (`unpack`). Any failure is `HandoverFailed`.
"""

from __future__ import annotations

import io
import json
import os
import tarfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_runner import bulkio, sealfile
from agent_runner.contexts import archive
from agent_runner.contexts.checkpoint import current_key
from agent_runner.contexts.env import ContextEnv
from agent_runner.contexts.restore import RestoreFailed, Restorer
from agent_runner.crypto import context as crypto
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.kdf import SALT_BYTES
from agent_runner.sessions.records import LocalSession

SPEC = "spec.json"
SPEC_MAX = 64 * 1024
KIND = "workspace"


class HandoverFailed(Exception):
    """The object could not be built, sent, read or opened."""


@dataclass(frozen=True)
class Owner:
    """The task a run or check belongs to and the session it is registered with."""

    org_id: str
    wg_id: str
    task_id: str
    session_id: str

    def bearer(self, at: datetime) -> LocalSession:
        """A stand-in session of the owner: the restore and the work VMs read its IDs and nothing else."""
        return LocalSession(
            id=self.session_id,
            task_id=self.task_id,
            org_id=self.org_id,
            wg_id=self.wg_id,
            vm_id=None,
            parent_id=None,
            depth=0,
            state="working",
            claude_session_id=None,
            model_access=None,
            model_id=None,
            owner_id=None,
            created_at=at,
            ready_at=None,
            ended_at=None,
        )


def pack(target: Path, spec: Mapping[str, Any], name: str, source: Path) -> None:
    """Write the payload (`spec.json` and `source` as `name`) to `target` (blocking; run it with `bulkio.run`)."""
    text = json.dumps(dict(spec), sort_keys=True).encode()
    # the files of a task's scratch are sealed with its key (`sealfile`, ADR-776 section 2b)
    with sealfile.open_write(target) as sink, tarfile.open(fileobj=sink, mode="w") as out:
        info = tarfile.TarInfo(SPEC)
        info.size = len(text)
        out.addfile(info, io.BytesIO(text))
        member = tarfile.TarInfo(name)
        member.size, member.mode = sealfile.plain_size(source), 0o600
        with sealfile.open_read(source) as content:
            out.addfile(member, content)


def unpack(payload: Path, name: str, target: Path) -> dict[str, Any]:
    """The spec of a payload and its file `name` written to `target` (blocking); `HandoverFailed` for anything else."""
    try:
        with sealfile.open_read(payload) as sealed, tarfile.open(fileobj=sealed, mode="r") as found:
            spec_member, file_member = found.getmember(SPEC), found.getmember(name)
            if not spec_member.isfile() or not file_member.isfile() or spec_member.size > SPEC_MAX:
                raise HandoverFailed("payload_invalid")
            spec_file, data = found.extractfile(spec_member), found.extractfile(file_member)
            assert spec_file is not None  # a regular file
            assert data is not None
            spec = json.loads(spec_file.read())
            with sealfile.open_write(target) as out:
                while piece := data.read(1024 * 1024):
                    out.write(piece)
    except (tarfile.TarError, KeyError, ValueError, OSError, CryptoError):
        raise HandoverFailed("payload_invalid") from None
    if not isinstance(spec, dict):
        raise HandoverFailed("payload_invalid")
    return spec


def _seal(env: ContextEnv, key: bytes, object_id: str, payload: Path, task_id: str) -> list[bytes]:
    """Compress and seal the payload into the object cache; the chunk hashes (blocking)."""
    hashes: list[bytes] = []

    def emit(index: int, piece: bytes) -> None:
        chunk = crypto.seal_chunk(key, object_id, index, piece)
        env.cache.write_chunk(task_id, object_id, index, chunk)
        hashes.append(crypto.chunk_hash(chunk))

    with sealfile.open_read(payload) as source:
        archive.compress_chunks(source, emit)
    return hashes


async def upload(env: ContextEnv, owner: Owner, payload: Path) -> str | None:
    """Seal, send and commit the payload as an object of kind `workspace` (module docstring); its ID, or None without
    a key of the workgroup. `HandoverFailed` when the hub refuses or cannot be reached."""
    async with env.sessions.transaction() as conn:
        found = await current_key(conn, env.sessions.storage_key, owner.wg_id)
    if found is None:
        env.line(f"handover_key_missing session_id={owner.session_id}")
        return None
    epoch, workgroup_key = found
    object_id, salt = uuid7(), os.urandom(SALT_BYTES)
    key = crypto.context_key(workgroup_key, salt, object_id)
    try:
        hashes = await bulkio.run(_seal, env, key, object_id, payload, owner.task_id)
        size = 0
        for index in range(len(hashes)):
            chunk = await bulkio.run(env.cache.read_chunk, owner.task_id, object_id, index)
            assert chunk is not None  # written by `_seal`
            size += len(chunk)
            body = {"session_id": owner.session_id, "ct": b64u_encode(chunk), "kind": KIND}
            await env.hub.request("PUT", f"/v1/device/contexts/{object_id}/chunks/{index}", body)
        manifest: dict[str, object] = {
            "v": crypto.VERSION,
            "object": object_id,
            "org": owner.org_id,
            "wg": owner.wg_id,
            "task": owner.task_id,
            "session": owner.session_id,
            "author": env.device_id,
            "epoch": epoch,
            "salt": b64u_encode(salt),
            "chunks": len(hashes),
            "size": size,
            "digest": crypto.digest_of_hashes(hashes),
            "ts": env.sessions.at(),
        }
        sig = crypto.sign_manifest(env.signing_key, manifest)
        await env.hub.request("POST", f"/v1/device/contexts/{object_id}/commit", {"manifest": manifest, "sig": sig})
    except Exception as error:
        env.line(f"handover_upload_failed object_id={object_id} error={type(error).__name__}")
        raise HandoverFailed("upload_failed") from None
    finally:
        await bulkio.run(env.cache.remove, object_id)
    env.line(f"handover_uploaded object_id={object_id} chunks={len(hashes)}")
    return object_id


async def fetch(env: ContextEnv, owner: Owner, object_id: str, payload: Path) -> None:
    """The verified, decrypted payload of a handed object into `payload` (module docstring)."""
    try:
        await Restorer(env).fetch_verified(owner.bearer(env.now()), object_id, None, payload)
    except RestoreFailed as failed:
        env.line(f"handover_fetch_failed object_id={object_id} reason={failed.reason}")
        raise HandoverFailed(failed.reason) from None
    finally:
        await bulkio.run(env.cache.remove, object_id)
