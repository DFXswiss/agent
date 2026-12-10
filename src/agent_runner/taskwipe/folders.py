"""The keys of a task's encrypted session folders in the guests of its workgroup VMs (ADR-776 section 4).

A session's directory in a workgroup VM (transcript, workspace, the staged context of a restore, the deferred initial
prompt) is encrypted by the guest with an fscrypt v2 policy under a key of that session, which the runner derives from
the task's key (`taskkeys`) and sends with every start and resume of the session (`fs_key`, `session_request.AMENDERS`)
and with the stage of a restored context (`stage_key`). The kernel keeps the key in memory only; the guest removes it
when it purges the session (`taskwipe.guest`). The wipe destroys the task's key, so no key that opens the folder - also
its blocks in the VM disk's free space - can be derived again.

- `session_key(task_key, session_id)` = HKDF-SHA256(task key, info `P || "guest-session-folder\\0" || session_id`, 64
  bytes): fscrypt's AES-256-XTS master key size; one key per session, so a session's folder never opens with another
  session's key.
- Only a guest with the change `GUEST-FSCRYPT` (`guest_features.FSCRYPT`) gets a key: its golden's file system has the
  `encrypt` feature; an older guest keeps the folder as before (named in ADR-776 section 4).
- `volume_key(task_key, workvm_id)`: the key of the task volume of a work, browser or test VM (`WorkVms.open_volume`,
  `workvm-job crypt`): what the task writes there lies on a dm-crypt device under it.
"""

from __future__ import annotations

from typing import Any

from agent_runner.crypto import kdf
from agent_runner.crypto.encoding import P, b64u_encode
from agent_runner.operations import records
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features

KEY_BYTES = 64
INFO = P + b"guest-session-folder\0"
VOLUME_INFO = P + b"workvm-volume\0"


def session_key(task_key: bytes, session_id: str) -> bytes:
    """The folder key of the session (module docstring)."""
    return kdf.hkdf(task_key, INFO + session_id.encode("ascii"), length=KEY_BYTES)


def volume_key(task_key: bytes, workvm_id: str) -> bytes:
    """The key of the task volume of a work, browser or test VM (`workvm-job crypt`, aes-xts-plain64 with 512 bits):
    HKDF-SHA256(task key, info `P || "workvm-volume\\0" || workvm_id`, 64 bytes)."""
    return kdf.hkdf(task_key, VOLUME_INFO + workvm_id.encode("ascii"), length=KEY_BYTES)


async def folder_key(pool: Any, session: LocalSession) -> str | None:
    """The folder key of the session as the guest takes it (base64url), None when the session's VM is not known or its
    guest has no `GUEST-FSCRYPT`. The task's key is read - and on its first use made - in the bulk-file pool."""
    if session.vm_id is None or not await guest_features.current_guest(pool, session.vm_id, guest_features.FSCRYPT):
        return None
    key = await records.task_key(session.task_id)
    assert key is not None  # made on its first use
    return b64u_encode(session_key(key, session.id))
