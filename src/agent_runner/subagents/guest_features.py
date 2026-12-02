"""Whether the guest of a VM knows ADR-088 (full subagents and limits as settings), the names of KOR-52 or the
`known` export of FIX-02 (`KNOWN_EXPORT`).

A guest validates its answers against the contracts bundled with it and refuses an answer its contracts do not allow
(`request_invalid`: the tool call then times out). A guest before ADR-088 (golden with guest version below `CURRENT`)
still has the former contracts: `get_context.limits` with depth at most 2, parallel at most 3, total at most 10 and no
nulls; `get_subagent_result` without a result while `idle`; no `subagent.instruct` or `subagent.stop`. A guest before
`NAMES` knows no `agent` and no `children` in `get_context` (KOR-52, ADR-095 section 3; HOT-23). A guest before
`START_ANSWER` knows neither the `starting` answer of `workvm_exec` and `workvm_browse` nor `started_at` and
`queue_position` in `workvm_status` (13-work-vm.md section 3, contracts/changes/KOR-29-implicit-start.md). A guest
before `FILE_MODES` writes every imported file `0600` and names no `mode` in an export (HOT-62). The runner
reads the guest version from the VM's golden record (`runner.vm.golden_version` -> `runner.golden.guest_version`).

- `current_guest(db_or_conn, vm_id, version=CURRENT)`: True when the VM's guest is at least `version` - also for no VM
  yet (`vm_id` None: a new VM is cloned from the current golden). A VM or golden the store does not know, or a version
  that does not read as `major.minor.patch`, counts as an older guest (its answers stay valid for both).
- A guest before `FORKS` knows neither the operation error code `repo_read_only` nor `fork` in the results of the
  GitHub write types (HOT-33): `older_answer(answer)` leaves `fork` out of an operation answer and names the code
  `repo_read_only` as `repo_not_accessible` (`older_code`; its message, the exact sentence, stays), so the operation
  answer (`operations.pipeline`), `get_operation`, `list_operations` and `list_workgroup_operations` stay valid for it.
- A guest before `RESOURCES` knows no `resources` in the results of `workvm_exec`, `workvm.request` and `test.run`
  (ADR-390): the work VM manager leaves it out of a tool result, `without_resources(answer)` out of an operation
  answer. A guest before `VERIFICATION` knows neither `commits` (the list) of `github.push` nor `written` of
  `github.rebase` (FIX-03): `without_verification(answer)` leaves them out. `answer_for(db, vm_id, answer)` applies
  every older form the guest of the VM needs.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

CURRENT = (0, 3, 0)
"""The first guest version that knows ADR-088."""
NAMES = (0, 5, 0)
"""The first guest version that knows `agent` and `children` in `get_context` (KOR-52, ADR-095 section 3)."""
KNOWN_EXPORT = (0, 12, 0)
"""The first guest version whose `files/export` takes `known` and answers `omitted` (FIX-02)."""
FORKS = (0, 8, 0)
"""The first guest version that knows `repo_read_only` and the results' `fork` (HOT-33)."""
OLDER_CODES = {"repo_read_only": "repo_not_accessible"}
"""Operation error codes of a newer contract -> the code an older guest knows."""
START_ANSWER = (0, 11, 0)
"""The first guest version that knows the answer of a work VM that is still starting (13-work-vm.md section 3)."""
FILE_MODES = (0, 24, 0)
"""The first guest version whose `files/import` keeps the owner execute bit and whose `files/export` names each file's
`mode` (HOT-62)."""
RESOURCES = (0, 25, 0)
"""The first guest version that knows `resources` in the results of `workvm_exec`, `workvm.request` and `test.run`,
`command`/`cwd` in the parameters of `workvm.request` and `head` of `files/export` (ADR-390)."""
INSTRUCTION_WAITING = (0, 32, 0)
"""The first guest version that tells a working main session that an instruction waits (`agent_guest.waiting`), waits
a moment after an interrupt before it types a held prompt and drops, without a refusal, a held prompt whose session a
pause suspended: only such a guest gets the next prompt of a working session at once (`prompts.deliver`, 2026-12-02)."""
VERIFICATION = (0, 33, 0)
"""The first guest version that knows GitHub's verification in the results of `github.push` (`commits`) and
`github.rebase` (`written`), and `github.list_commits` (FIX-03)."""


def older_code(code: Any) -> Any:
    """The code an older guest knows (module docstring); any other value as it is."""
    return OLDER_CODES.get(code, code) if isinstance(code, str) else code


def older_answer(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `FORKS` accepts (module docstring)."""
    out = dict(answer)
    result, error = out.get("result"), out.get("error")
    if isinstance(result, dict):
        out["result"] = {key: value for key, value in result.items() if key != "fork"}
    if isinstance(error, dict):
        out["error"] = {**error, "code": older_code(error.get("code"))}
    return out


def without_resources(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `RESOURCES` accepts: its result without `resources`."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict):
        out["result"] = {key: value for key, value in result.items() if key != "resources"}
    return out


def without_verification(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `VERIFICATION` accepts: its result without the list `commits`
    (of `github.push`; the count `commits` of `github.rebase` stays) and without `written`."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict):
        out["result"] = {
            key: value
            for key, value in result.items()
            if key != "written" and not (key == "commits" and isinstance(value, list))
        }
    return out


async def answer_for(db_or_conn: Any, vm_id: str | None, answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form the guest of `vm_id` accepts (`older_answer` before `FORKS`,
    `without_resources` before `RESOURCES`, `without_verification` before `VERIFICATION`)."""
    out = dict(answer)
    if not await current_guest(db_or_conn, vm_id, FORKS):
        out = older_answer(out)
    if not await current_guest(db_or_conn, vm_id, RESOURCES):
        out = without_resources(out)
    if not await current_guest(db_or_conn, vm_id, VERIFICATION):
        out = without_verification(out)
    return out


_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")
_QUERY = "SELECT g.guest_version FROM runner.vm v JOIN runner.golden g ON g.version = v.golden_version WHERE v.id = %s"


def knows(guest_version: str | None, version: tuple[int, int, int] = CURRENT) -> bool:
    """`guest_version` is at least `version`."""
    match = None if guest_version is None else _VERSION_RE.match(guest_version)
    if match is None:
        return False
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) >= version


async def _version(conn: AsyncConnection[Any], vm_id: str) -> str | None:
    cursor = await conn.execute(_QUERY, (vm_id,))
    row = await cursor.fetchone()
    return None if row is None else str(row[0])


async def current_guest(db_or_conn: Any, vm_id: str | None, version: tuple[int, int, int] = CURRENT) -> bool:
    """True when the guest of `vm_id` is at least `version` (module docstring); `db_or_conn` is a pool or a
    connection."""
    if vm_id is None:
        return True
    if isinstance(db_or_conn, AsyncConnection):
        return knows(await _version(db_or_conn, vm_id), version)
    async with db_or_conn.connection() as conn:
        return knows(await _version(conn, vm_id), version)
