"""Opening the laptop bridge's sealed answer on the session's device (ADR-904 section 4, stage S4a).

The bridge (a part of the task owner's agent tool) seals its result in the event format of 04-crypto.md section 4.3 -
kind `host.answer`, workgroup scope, the task, session and operation (`ref`) of the request - under the workgroup key,
signed with its own key; the hub only relays it. This device accepts it only when every check holds, else the
operation fails `upstream_error` (`BROKEN`) and nothing of the answer is used:

1. the header has the form of an event header (E1, E2) and names this operation's organization, workgroup, task,
   session and operation with the kind `host.answer`;
2. its `lh` lies within the organization's log this device verified, and its author is, at `lh` and now, an active
   member (`OrgState.member`) that is the task owner or an agent of the task owner (`OrgState.acting`) - no other
   member, device or support person, and no agent revoked or member removed before `lh` or since;
3. the signature verifies under the author's key at `lh` and the ciphertext opens with the workgroup key of the
   header's epoch (`load_scope_key`);
4. the body is the operation's result object (`contracts/ops/objects.json#/$defs/result_host_exec` - also of
   `host.applescript` -, `result_host_file`, `result_host_browser` of every `host.browser.*`; `fits`), so the
   session's guest never receives an answer its contracts refuse.

Nothing of the answer is logged on this device. These are checks of what the hub relays, not decisions: the hub decided
the use (rule E-76).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast

from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.event import check_header, open_event
from agent_runner.operations.extensions import OperationFailed
from agent_runner.operations.records import Operation
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as db_session
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sync.runtime import runtime

KIND = "host.answer"
BROKEN = "The laptop bridge's answer could not be verified as the task owner's answer to this operation; not used."
TEXT_MAX = 65536
CONTENT_MAX = 174764
FILE_BYTES_MAX = 131072
EXEC_KEYS = frozenset(
    {"exit_code", "stdout", "stderr", "stdout_bytes", "stderr_bytes", "truncated", "timed_out", "duration_ms"}
)
FILE_KEYS = frozenset({"action", "path", "bytes", "content", "encoding"})
FILE_REQUIRED = frozenset({"action", "path", "bytes"})
BROWSER_REQUIRED = frozenset({"ok", "url", "title", "snapshot", "truncated"})
BROWSER_KEYS = BROWSER_REQUIRED | {"error", "value", "image"}
URL_MAX, TITLE_MAX, SNAPSHOT_MAX, VALUE_MAX, ERROR_MAX, IMAGE_MAX = 4096, 1000, 60000, 24000, 500, 160000
"""`contracts/ops/objects.json#/$defs/result_host_browser` (the agent tool's `hostchrome` bounds)."""
BASE64_RE = re.compile(r"[A-Za-z0-9+/]*={0,2}")


def _broken() -> OperationFailed:
    return OperationFailed("upstream_error", message=BROKEN)


def _count(value: Any, maximum: int | None = None) -> bool:
    return type(value) is int and value >= 0 and (maximum is None or value <= maximum)


def _text(value: Any, maximum: int) -> bool:
    return isinstance(value, str) and len(value) <= maximum


def _browser_fits(body: dict[str, Any]) -> bool:
    """`result_host_browser`: the page after the action (ADR-904 stage S4b)."""
    image, snapshot = body.get("image"), body.get("snapshot")
    return (
        BROWSER_REQUIRED <= set(body) <= BROWSER_KEYS
        and type(body["ok"]) is bool
        and type(body["truncated"]) is bool
        and _text(body["url"], URL_MAX)
        and _text(body["title"], TITLE_MAX)
        and (snapshot is None or _text(snapshot, SNAPSHOT_MAX))
        and ("error" not in body or _text(body["error"], ERROR_MAX))
        and ("value" not in body or _text(body["value"], VALUE_MAX))
        and (
            "image" not in body
            or (
                isinstance(image, dict)
                and set(image) == {"format", "data"}
                and image["format"] in ("png", "jpeg")
                and _text(image["data"], IMAGE_MAX)
                and BASE64_RE.fullmatch(image["data"]) is not None
            )
        )
    )


def fits(op_type: str, body: Any) -> bool:
    """The body is a result of the type's contract (module docstring, step 4)."""
    if not isinstance(body, dict):
        return False
    if op_type.startswith("host.browser."):
        return _browser_fits(body)
    if op_type in ("host.exec", "host.applescript"):
        code = body.get("exit_code")
        return (
            set(body) == EXEC_KEYS
            and (code is None or (type(code) is int and -255 <= code <= 255))
            and _text(body["stdout"], TEXT_MAX)
            and _text(body["stderr"], TEXT_MAX)
            and _count(body["stdout_bytes"])
            and _count(body["stderr_bytes"])
            and type(body["truncated"]) is bool
            and type(body["timed_out"]) is bool
            and _count(body["duration_ms"])
        )
    return (
        FILE_REQUIRED <= set(body) <= FILE_KEYS
        and body["action"] in ("read", "write")
        and _text(body["path"], 1024)
        and _count(body["bytes"], FILE_BYTES_MAX)
        and ("content" not in body or _text(body["content"], CONTENT_MAX))
        and body.get("encoding", "utf8") in ("utf8", "base64")
    )


def _header(sealed: Any, operation: Operation) -> dict[str, object]:
    """Step 1 of the module docstring."""
    if not isinstance(sealed, Mapping):
        raise _broken()
    try:
        header = check_header(sealed.get("header"))
    except CryptoError:
        raise _broken() from None
    expected = {
        "org": operation.org_id,
        "scope": "wg",
        "scope_id": operation.wg_id,
        "wg": operation.wg_id,
        "task": operation.task_id,
        "session": operation.session_id,
        "kind": KIND,
        "ref": operation.id,
    }
    if any(header[name] != value for name, value in expected.items()):
        raise _broken()
    return header


async def open_answer(context: Any, operation: Operation, owner: str | None, sealed: Any) -> dict[str, Any]:
    """The result in the bridge's sealed answer (module docstring); `OperationFailed` `upstream_error` otherwise."""
    header = _header(sealed, operation)
    book = book_for(context)
    log = book.log(operation.org_id)
    lh, author = cast(int, header["lh"]), str(header["author"])
    if owner is None or log is None or lh > log.head.seq:
        raise _broken()
    at, now = log.state_at(lh), log.state
    # active at lh and now, and the task owner or an agent of the task owner at both (Review 2 of #998, defect 6)
    signer = at.member(author)
    if signer is None or now.member(author) is None or at.acting(author) != owner or now.acting(author) != owner:
        raise _broken()
    found = runtime(context)
    if found is None:
        raise _broken()
    try:
        async with db_session(context.pool) as conn:
            key = await load_scope_key(conn, found.storage_key, "wg", operation.wg_id, cast(int, header["epoch"]))
        if key is None:
            raise _broken()
        body = parse_json(open_event(key, cast(Mapping[str, Any], sealed), b64u_decode(signer.sig)))
    except (CryptoError, KeyError, TypeError, ValueError):
        raise _broken() from None
    if not fits(operation.type, body):
        raise _broken()
    return cast(dict[str, Any], body)
