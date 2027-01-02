"""The local copies of a task's events sealed with the task's key (ADR-776 section 2a): what the device keeps of a
task's results and outputs beyond `runner.operation` opens only while the task's key exists.

The device keeps a task's events in three more places, each under keys it holds for good - the device's storage key
(`crypto.storage`) or the workgroup's epoch keys (`orgs.keys`): the outbox (`runner.outbox`, `runner.outbox_held`: the
draft of every event the device writes until the hub acknowledged it, among them `operation.result` with what an
operation answered, the session's `session.output` and its `session.tool` - only the facts of a call, no result text
since 2026-12-12, ADR-025 addendum - and the sealed event of each push), the verified
`operation.result` events of the workgroup (`runner.operation_result`) and the kept chat (`runner.read_event`). The
wipe deletes their rows, but PostgreSQL keeps dead row versions, WAL and clones of the store. So the part that carries
content is sealed once more with the key of the event's task (`taskkeys`, purpose `task`) before it is stored:

- `wrap_draft`: an event draft keeps its header (IDs, kind, time: the outbox's queues, numbering and the wipe's gate
  read it) and stores its body as `{"task_ct": ...}`; `unwrap_draft` restores it for the push and the local readers.
- `wrap_event`: a sealed event (the push's copy, a verified event the inbox keeps) keeps only its header in the clear
  and stores the whole sealed event as `task_ct` - also its ciphertext under the workgroup's key, so that key alone no
  longer opens the local copy; `unwrap_event` restores it.
- An event without a task (`header.task` empty) stays as it is, and so does a copy written before this change (no
  `task_ct`): both open as before.
- `wrap_text`: a text of a task that is kept outside an event - the result text of a subagent's instruction
  (`runner.subagent_instruction.final_text`, `subagents.results.keep`) - sealed as a whole; `unwrap_text` restores it.

Once the wipe destroyed the task's key (`taskkeys.TaskKeys.destroy`), no key the device still holds opens such a copy:
`unwrap_*` answers None. The key is taken from the process's memory (`TaskKeys.cached`); the daemon loads every key at
its start (`TaskKeys.warm`) and makes a task's key before the transactions that write its first events (the session
start, the pipeline, the inbox, `operations.records.task_key`), so a writer in a transaction does no file work; a key
missing there all the same is read or made at once (`fallback`, counted in `cold`).

`tag(task_id)`: the SHA-256 of a fixed prefix and the task ID, stored with each outbox item of a task
(`runner.outbox.task_tag`), so the wipe waits until none of them is left - acknowledged and pruned, or held (gate
`outbox`) - without the ID in the clear.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from agent_runner import taskkeys
from agent_runner.crypto import storage
from agent_runner.crypto.errors import CryptoError
from agent_runner.encoding import b64u_decode, b64u_encode

TASK_CT = "task_ct"
"""The key of the sealed part of a wrapped copy."""
TAG_PREFIX = b"agent-runner/outbox-task\x00"
TASK_LOCK = 742180211
"""The class of the per-task advisory lock (`lock`; two-key form, next to the store's 742180200 and 742180201)."""
cold = 0
"""How often a writer had to read or make a key that was not in memory (`fallback`)."""


def tag(task_id: str) -> bytes:
    """The digest that names the task of an outbox item (module docstring)."""
    return hashlib.sha256(TAG_PREFIX + task_id.encode("ascii")).digest()


async def lock(conn: Any, task_id: str) -> None:
    """Hold the task's advisory lock until the end of the caller's transaction (`TASK_LOCK`, the task ID's hash): the
    inbox keeps an event of a task under it, and the wipe marks, deletes and destroys the key under it, so an event is
    kept either before the wipe's mark (then marked and deleted, asked from the hub again) or after the wipe's commit
    (then sealed with a new key) - never sealed with the key the wipe destroys and left above the mark."""
    await conn.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (TASK_LOCK, task_id))


def task_of(header: object) -> str | None:
    """The task an event header names, None for an event without a task."""
    task = header.get("task") if isinstance(header, Mapping) else None
    return task if isinstance(task, str) and task else None


def _key(task_id: str, *, create: bool) -> bytes | None:
    global cold  # noqa: PLW0603 - one counter per process
    keys = taskkeys.current()
    found = keys.cached(task_id)
    if found is None:
        found = keys.key(task_id, create=create)  # fallback: the writers load the key before their transactions
        if create:
            cold += 1
    return found


def _seal(task_id: str, context: str, value: object) -> str:
    key = _key(task_id, create=True)
    assert key is not None
    plain = json.dumps(value, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode()
    return b64u_encode(storage.seal_local(key, taskkeys.PURPOSE, context, plain))


def _open(task_id: str, context: str, sealed: object) -> Any:
    """The sealed value; None when the task's key is gone, is another one or the copy was changed."""
    if not isinstance(sealed, str):
        return None
    try:
        key = _key(task_id, create=False)
        if key is None:
            return None
        return json.loads(storage.open_local(key, taskkeys.PURPOSE, context, b64u_decode(sealed)))
    except (CryptoError, ValueError):
        return None


def wrap_draft(draft: Mapping[str, Any]) -> dict[str, Any]:
    """An event draft `{header, body}` with its body sealed with the task's key (module docstring)."""
    header = draft["header"]
    task_id = task_of(header)
    if task_id is None:
        return dict(draft)
    return {"header": header, "body": {TASK_CT: _seal(task_id, f"draft:{header['id']}", draft["body"])}}


def unwrap_draft(draft: Mapping[str, Any]) -> dict[str, Any] | None:
    """The draft with its plaintext body; as stored when it is not wrapped; None when its task's key is gone."""
    body = draft.get("body")
    if not isinstance(body, Mapping) or set(body) != {TASK_CT}:
        return dict(draft)
    header = draft["header"]
    task_id = task_of(header)
    opened = None if task_id is None else _open(task_id, f"draft:{header['id']}", body[TASK_CT])
    return None if not isinstance(opened, dict) else {"header": header, "body": opened}


def wrap_event(sealed: Mapping[str, Any]) -> dict[str, Any]:
    """A sealed event kept with only its header in the clear, the whole event sealed with the task's key."""
    header = sealed.get("header")
    task_id = task_of(header)
    if task_id is None or not isinstance(header, Mapping):
        return dict(sealed)
    return {"header": header, TASK_CT: _seal(task_id, f"event:{header.get('id')}", dict(sealed))}


def unwrap_event(stored: object) -> dict[str, Any] | None:
    """The sealed event of a kept copy; as stored when it is not wrapped; None when its task's key is gone."""
    if not isinstance(stored, Mapping):
        return None
    if TASK_CT not in stored:
        return dict(stored)
    header = stored.get("header")
    task_id = task_of(header)
    if task_id is None or not isinstance(header, Mapping):
        return None
    opened = _open(task_id, f"event:{header.get('id')}", stored[TASK_CT])
    # the header in the clear is the one sealed with the event: a changed copy opens no more
    return opened if isinstance(opened, dict) and opened.get("header") == header else None


def wrap_text(task_id: str, context: str, text: str) -> str:
    """`text` of the task sealed with the task's key; `context` names what it is (it is authenticated, so a sealed
    text opens only as what it was kept as)."""
    return _seal(task_id, context, text)


def unwrap_text(task_id: str, context: str, sealed: object) -> str | None:
    """The text of `wrap_text`; None when the task's key is gone, is another one or the copy was changed."""
    opened = _open(task_id, context, sealed)
    return opened if isinstance(opened, str) else None
