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
reads the guest version and the guest's changes from the VM's golden record (`runner.vm.golden_version` ->
`runner.golden.guest_version`, `runner.golden.guest_changes`).

**Gates name a change (ADR-491).** Every gate up to 0.32.0 names the first version that has its feature (the tuples
below). A change of the guest's contracts after that is one file `src/agent_guest/contract_changes/<NAME>.json`
(`agent_guest.contract_version`), and its gate is `Change("<NAME>")`: a pull request does not pick a version, so two
pull requests never pick the same one and a gate stays right whichever is merged first. `Change` refuses a name
without a change file of this tree (`ValueError` at import); the version gates are closed (`VERSION_GATES`), and
`gate` refuses any other version as the first step of `knows`, `supports` and `current_guest` (`ValueError`: a later
number belongs to whichever change was merged first, an earlier one also to guests without the change); every
comparison of a guest version goes through `knows` (also `profiles.session_request.knows_profiles`). A golden holds
exactly the names of its tree (`runner.golden.guest_changes`, empty for a golden of the former rule).

- `current_guest(db_or_conn, vm_id, version=CURRENT)`: True when the VM's guest is at least the version `version` or
  has the change `version` (`supports`) - also for no VM yet (`vm_id` None: a new VM is cloned from the current
  golden). A VM or golden the store does not know, or a version that does not read as `major.minor.patch`, counts as an
  older guest (its answers stay valid for both).
- A guest before `FORKS` knows neither the operation error code `repo_read_only` nor `fork` in the results of the
  GitHub write types (HOT-33): `older_answer(answer)` leaves `fork` out of an operation answer and names the code
  `repo_read_only` as `repo_not_accessible` (`older_code`; its message, the exact sentence, stays), so the operation
  answer (`operations.pipeline`), `get_operation`, `list_operations` and `list_workgroup_operations` stay valid for it.
- A guest without `MOVES` (ADR-631) knows no operation error code `device_short` (the work VM start a cut withdrew):
  `without_move_codes(answer)` and `code_for` name it `upstream_error` with the same message (`MOVE_CODES`; a guest
  before `FORKS` gets the same through `older_answer`).
- A guest without `LABELS` (ADR-983) knows no operation error code `label_forbidden` (the label `ci` before a
  defect-free Review 1 of the current head): `without_label_codes(answer)` and `code_for` name it `params_invalid`
  with the same message (`LABEL_CODES`).
- A guest without `REVIEWS` (ADR-1145) knows no operation error code `review_duplicate` (a review comment that repeats
  one of the same kind and head): `without_review_codes(answer)` and `code_for` name it `params_invalid` with the same
  message (`REVIEW_CODES`).
- A guest without `VM_CPUS` (ADR-1085, the contract change `ADR-1085-vm-cpus`) knows no operation error code
  `vm_size_invalid`, no `cpus` of `workvm.request`, `test.run`, `workvm_exec` and `workvm_browse`, and still sends the
  former size names (`size`): `without_size_codes(answer)` and `code_for` name the code `params_invalid` with the same
  message (`SIZE_CODES`), so a refused size reaches such a session at once instead of an answer it refuses (the call
  stayed `pending` for good: its `size` is refused at once). A request of any guest that names no size gets the
  default the hub names (`default_cpus`, 1 core, KONZEPT E-84 point 2), so such a guest needs no form of its own for
  it. As for every gate, a session whose VM or golden the store does not know, or whose guest version does not read,
  counts as such an older guest on purpose: it gets `params_invalid`, which every guest accepts, instead of a refusal
  it may not be able to read; a session without a VM yet (`vm_id` None) counts as current.
- A guest without `RELEASES` knows no operation error code `merge_release_base` (`github.merge` of a release):
  `without_release_codes(answer)` and `code_for` name it `rights_denied` with the same message (`RELEASE_CODES`).
- A guest without `OUTDATED` (`RUNNER-OUTDATED`) knows no operation error code `runner_outdated` (the hub refused a
  registration of a runner older than its release): `without_outdated_codes(answer, op_type)` and `code_for` name it
  `params_invalid`, for a `github.merge` `rights_denied` (the code by the operation's type, `OUTDATED_FALLBACKS`), with
  the same message, which names the reason (`OUTDATED_CODES`).
- A guest without `LOST` (`PARAMS-LOST`) knows no operation error code `params_lost` (the hub could not route the
  hand-over of a registration, ADR-538 section 4b; nothing ran): `without_lost_codes(answer)` and `code_for` name it
  `upstream_error` with the same message (`LOST_CODES`). Such a guest is never handed over itself, but it may read the
  operation of another session of its task or workgroup (`list_operations`, `list_workgroup_operations`).
- A guest without `QUESTION_RULE` (`WORK-THROUGH`, ADR-2194) knows no operation error code `question_needs_reason` (a
  question or approval of a main session without a reason only a person can give): `without_question_codes(answer)`
  and `code_for` name it `params_invalid` with the same message (`QUESTION_CODES`). Such a guest's own questions are
  never checked, but it may read the refusal of another session of its task or workgroup.
- A guest before `SHA256` knows only 40-digit object IDs in the `sha` fields of operation parameters and results
  (`contracts/ops/objects.json#/$defs/sha`; a SHA-256 repository names every object with 64): `without_sha256(answer)`
  turns an answer that names such an ID in one of those fields (`SHA_FIELDS`) into a failed answer with
  `OLDER_SHA256` (`upstream_error`) that it accepts, instead of an answer it refuses (the tool call would time out).
- A guest before `RESOURCES` knows no `resources` in the results of `workvm_exec`, `workvm.request` and `test.run`
  (ADR-390): the work VM manager leaves it out of a tool result, `without_resources(answer)` out of an operation
  answer. A guest before `VERIFICATION` knows neither `commits` (the list) of `github.push` nor `written` of
  `github.rebase` (FIX-03): `without_verification(answer)` leaves them out. A guest before `PUSH_BEFORE` knows no
  `before` of `github.push` (ADR-695 addendum of 2026-12-29): `without_push_before(answer)` leaves it out. A guest
  before `WAITING` knows no
  `waiting` in a `pending` operation answer (HOT-52): `without_waiting(answer)` leaves it out, and the pipeline never
  answers such a guest's call early with it. A guest before `RELEASE_IN_USE` knows no `in_use` in the result of
  `workvm.release` (a task VM another session holds stays): `without_in_use(answer)` leaves it out (the answer stays
  `released: false`). A guest before `RUN_LIFETIME` knows neither `lifetime` in the result of `test.run` nor its
  reason `lifetime` (ADR-1849): `without_lifetime(answer)` leaves the field out and names the reason null, for the
  executor's answer, a stored result read with `get_operation` and a duplicate's answer alike.
  A guest before `APP_LOGINS` refuses the bot login `<slug>[bot]` of a company account's GitHub App in
  `github.list_identities` (ADR-681): `without_app_logins(answer)` leaves such an identity out of the list.
  A guest before `MAC_BOOKING` knows no scope `workgroup` of a dedicated Mac (ADR-1106): `task_scope(answer)` names
  the scope `task` in the result of `mac.request`.
  A guest before `READABLE` knows neither `body_offset` nor `body_next_offset` in the full results of `github.get_issue`
  and `github.get_pull_request`, nor `comment_offset`, `comment_next_offset` and `note` in `github.get_issue`
  (2026-12-18): the executors cut its answer in the former order (`pulls.readable`), and `without_body_window(answer)`
  leaves the fields out and marks a body or comment that starts later or goes on `truncated`, as such a guest cannot
  ask for the rest, and turns a `comments_next_page` above its former bound of 1000 into null.
  A guest without `MERGE_REQUESTS` (ADR-1905) knows no merge request as the result of `github.merge`:
  `without_merge_request(answer)` turns such a succeeded answer into a failed one (`upstream_error`) that names the
  request and how to see the merge (`OLDER_MERGE`); the hub's executor still carries the request out.
  A guest before `HUB_PULL_STATE` knows no `hub_read_at` in the brief result of `github.get_pull_request` (ADR-1417
  addendum of 2026-12-21): `without_hub_read_at(answer)` leaves it out; the rest of the answer is the same.
  A guest before `TODO_TEXTS` knows neither `text` nor `text_state` of a to-do in the result of `task.todo_list`
  (#4476): `without_todo_texts(answer)` leaves both out, so its sessions get the list they always got.
  A guest before `MIRROR_SOURCE` knows neither `source` nor `mirror_fallback` in the results of `github.checkout`,
  `github.bundle` and `github.merge_base` (ADR-4717): `without_mirror_source(answer)` leaves both out.
  A guest before `FORK_NOTICE` knows no `fork_notice` in the results of `github.create_branch` and
  `github.create_pull_request` (HOT-33 addendum of 2026-12-31): `without_fork_notice(answer)` leaves it out.
  A guest before `FORK_OF` knows no `fork_of` in the result of `github.push` (the same addendum, point 12):
  `without_fork_of(answer)` leaves it out.
  A guest before `SESSION_MIRROR` knows no `session_mirror` in the results of `github.commit` and `github.push`
  (ADR-5951): `without_session_mirror(answer)` leaves it out.
  `answer_for(db, vm_id, answer)` applies every older form the guest of the VM needs.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from psycopg import AsyncConnection

from agent_guest import contract_version

CURRENT = (0, 3, 0)
"""The first guest version that knows ADR-088."""
NAMES = (0, 5, 0)
"""The first guest version that knows `agent` and `children` in `get_context` (KOR-52, ADR-095 section 3)."""
KNOWN_EXPORT = (0, 12, 0)
"""The first guest version whose `files/export` takes `known` and answers `omitted` (FIX-02)."""
FORKS = (0, 8, 0)
"""The first guest version that knows `repo_read_only` and the results' `fork` (HOT-33)."""
MOVE_CODES = {"device_short": "upstream_error"}
"""Operation error codes of ADR-631 -> the code a guest without `MOVES` knows (the message stays)."""
OLDER_CODES = {"repo_read_only": "repo_not_accessible", **MOVE_CODES}
"""Operation error codes of a newer contract -> the code a guest before `FORKS` knows (it has no later change either,
so `device_short` as well)."""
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


def without_waiting(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer without `waiting`, for a guest before `WAITING` (module docstring)."""
    return {key: value for key, value in answer.items() if key != "waiting"}


VM_ROOM = "vm_room"
"""The reason of `waiting` of an operation whose VM waits for room (contracts/changes/VM-ROOM-WAITING.md)."""


def without_vm_room(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer for a guest before `VM_ROOM_WAITING`: without a `waiting` of the reason it does not know."""
    waiting = answer.get("waiting")
    if isinstance(waiting, Mapping) and waiting.get("reason") == VM_ROOM:
        return without_waiting(answer)
    return dict(answer)


SUBAGENT_WAITING = "subagent_waits"
"""The reason of `waiting` of a `subagent.instruct` whose subagent stands still (contracts/changes/ADR-4686.md)."""


def without_subagent_waits(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer for a guest before `SUBAGENT_WAITS`: without a `waiting` of the reason it does not know."""
    waiting = answer.get("waiting")
    if isinstance(waiting, Mapping) and waiting.get("reason") == SUBAGENT_WAITING:
        return without_waiting(answer)
    return dict(answer)


SUBAGENT_START = "subagent_start"
"""The reason of `waiting` of a `subagent.request` whose child does not run yet
(contracts/changes/SUBAGENT-START-WAITING.md)."""


def without_subagent_start(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer for a guest before `SUBAGENT_START_WAITING`: without a `waiting` of the reason it does not
    know."""
    waiting = answer.get("waiting")
    if isinstance(waiting, Mapping) and waiting.get("reason") == SUBAGENT_START:
        return without_waiting(answer)
    return dict(answer)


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


def without_in_use(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `RELEASE_IN_USE` accepts: its result without `in_use`."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict):
        out["result"] = {key: value for key, value in result.items() if key != "in_use"}
    return out


LIFETIME_REASON = "lifetime"
"""The reason of a `test.run` its VM's lifetime ended (`workvm.lifetime.REASON`, ADR-1849)."""


def without_lifetime(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `RUN_LIFETIME` accepts: a `test.run` result (its `run_id` names a
    run, `tr-...`) without `lifetime` and with the reason null for `lifetime` (ADR-1849); every other answer stays as it
    is. The executor's own answer, the stored result a later `get_operation` reads and a duplicate's answer all take it
    (`answer_for`)."""
    out = dict(answer)
    result = out.get("result")
    if not isinstance(result, dict) or not str(result.get("run_id", "")).startswith("tr-"):
        return out
    if "lifetime" not in result and result.get("reason") != LIFETIME_REASON:
        return out
    older = {key: value for key, value in result.items() if key != "lifetime"}
    if older.get("reason") == LIFETIME_REASON:
        older["reason"] = None
    out["result"] = older
    return out


def without_files(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `RUN_FILES` accepts: a `test.run` result without `files` and
    `files_from` (ADR-2488). A result without them is returned as it is."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and str(result.get("run_id", "")).startswith("tr-"):
        out["result"] = {key: value for key, value in result.items() if key not in ("files", "files_from")}
    return out


def task_scope(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `MAC_BOOKING` accepts: a `mac.request` result of a Mac of the
    workgroup's booking (scope `workgroup`, ADR-1106) names scope `task`, the scope such a guest knows; the Mac is the
    same."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and result.get("scope") == "workgroup" and "mac_id" in result:
        out["result"] = {**result, "scope": "task"}
    return out


def without_push_before(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `PUSH_BEFORE` accepts: the result of a `github.push` (the one
    result with `branch`, `sha` and `url`) without `before` and `boundaries`."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and {"branch", "sha", "url"} <= result.keys() and result.keys() & PUSH_FIELDS:
        out["result"] = {key: value for key, value in result.items() if key not in PUSH_FIELDS}
    return out


PUSH_FIELDS = frozenset({"before", "boundaries", "base"})
"""The fields of the result of `github.push` a guest before `PUSH_BEFORE` does not know."""


def without_push_base(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `PUSH_BASE` accepts: the result of a `github.push` without
    `base`."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and {"branch", "sha", "url"} <= result.keys() and "base" in result:
        out["result"] = {key: value for key, value in result.items() if key != "base"}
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


async def answer_for(
    db_or_conn: Any, vm_id: str | None, answer: Mapping[str, Any], op_type: str | None = None
) -> dict[str, Any]:
    """An operation answer of an operation of `op_type` in the form the guest of `vm_id` accepts (`older_answer` before
    `FORKS`,
    `without_resources` before `RESOURCES`, `without_verification` before `VERIFICATION`, `without_waiting` before
    `WAITING`, `without_vm_room` before `VM_ROOM_WAITING`, `without_subagent_start` before `SUBAGENT_START_WAITING`,
    `without_subagent_waits` before `SUBAGENT_WAITS`,
    `without_push_before` before `PUSH_BEFORE`,
    `without_sha256` before `SHA256`,
    `without_in_use` before `RELEASE_IN_USE`, `without_lifetime` before `RUN_LIFETIME`,
    `without_files` before `RUN_FILES`, `without_move_codes` without
    `MOVES`, `without_host_codes` without `HOSTS`, `without_label_codes` without `LABELS`, `without_review_codes`
    without `REVIEWS`, `without_size_codes` without `VM_CPUS`, `without_release_codes` without `RELEASES`,
    `without_outdated_codes` without `OUTDATED`, `without_lost_codes` without `LOST`, `without_question_codes` without
    `QUESTION_RULE`, `without_app_logins` before
    `APP_LOGINS`, `task_scope` before `MAC_BOOKING`, `without_body_window` before `READABLE`, `without_merge_request`
    without `MERGE_REQUESTS`, `without_hub_read_at` before `HUB_PULL_STATE`, `without_todo_texts` before `TODO_TEXTS`,
    `without_mirror_source` before `MIRROR_SOURCE`, `without_fork_notice` before `FORK_NOTICE`, `without_fork_of`
    before `FORK_OF`, `without_session_mirror` before `SESSION_MIRROR`), in the order of `older_forms`; `without_outdated_codes` names `runner_outdated` by
    `op_type`."""
    out = dict(answer)
    for feature, form in older_forms(op_type):
        if not await current_guest(db_or_conn, vm_id, feature):
            out = form(out)
    return out


def older_forms(
    op_type: str | None = None,
) -> tuple[tuple[Feature, Callable[[Mapping[str, Any]], dict[str, Any]]], ...]:
    """Each gate of an operation answer of an operation of `op_type` with the older form a guest without it gets
    (`answer_for`), in the order they apply."""

    def without_outdated(answer: Mapping[str, Any]) -> dict[str, Any]:
        return without_outdated_codes(answer, op_type)

    return (
        (FORKS, older_answer),
        (MOVES, without_move_codes),
        (HOSTS, without_host_codes),
        (LABELS, without_label_codes),
        (REVIEWS, without_review_codes),
        (VM_CPUS, without_size_codes),
        (RELEASES, without_release_codes),
        (OUTDATED, without_outdated),
        (LOST, without_lost_codes),
        (QUESTION_RULE, without_question_codes),
        (RESOURCES, without_resources),
        (RELEASE_IN_USE, without_in_use),
        (RUN_LIFETIME, without_lifetime),
        (RUN_FILES, without_files),
        (WAITING, without_waiting),
        (VM_ROOM_WAITING, without_vm_room),
        (SUBAGENT_START_WAITING, without_subagent_start),
        (SUBAGENT_WAITS, without_subagent_waits),
        (VERIFICATION, without_verification),
        (PUSH_BEFORE, without_push_before),
        (PUSH_BASE, without_push_base),
        (SHA256, without_sha256),
        (APP_LOGINS, without_app_logins),
        (MAC_BOOKING, task_scope),
        (READABLE, without_body_window),
        (MERGE_REQUESTS, without_merge_request),
        (HUB_PULL_STATE, without_hub_read_at),
        (TODO_TEXTS, without_todo_texts),
        (MIRROR_SOURCE, without_mirror_source),
        (FORK_NOTICE, without_fork_notice),
        (FORK_OF, without_fork_of),
        (SESSION_MIRROR, without_session_mirror),
    )


@dataclass(frozen=True)
class Change:
    """A gate by the name of a guest contract change (module docstring, ADR-491)."""

    name: str

    def __post_init__(self) -> None:
        if not (contract_version.DIRECTORY / f"{self.name}.json").is_file():
            raise ValueError(
                f"guest change {self.name!r}: no {self.name}.json in {contract_version.DIRECTORY}; a gate names the "
                "change file of its pull request (scripts/guest_version.py --record)"
            )


Feature = tuple[int, int, int] | Change
"""What a gate asks of a guest: at least a version (one of `VERSION_GATES`) or a named change."""

VERIFICATION = Change("FIX-03")
"""The guest change that knows GitHub's verification in the results of `github.push` (`commits`) and `github.rebase`
(`written`), and `github.list_commits` (FIX-03)."""

PUSH_BEFORE = Change("ADR-695-push-before")
"""The guest change that knows `before` and `boundaries` in the result of `github.push`, the head the branch was at
before and the boundary commits of the head (ADR-695 addendum of 2026-12-29)."""

PUSH_BASE = Change("ADR-695-push-base")
"""The guest change that knows `base` in the result of `github.push`, the head of the default branch the walk of the
boundaries passed over (ADR-695 addendum of 2026-12-29)."""

RUN_FILES = Change("ADR-2488")
"""The guest change that knows the result files of a `test.run`: `files` and `files_from` in its parameters and its
result (ADR-2488)."""

WAITING = Change("HOT-52-waiting")
"""The guest change that knows `waiting` in a `pending` operation answer (HOT-52)."""
VM_ROOM_WAITING = Change("VM-ROOM-WAITING")
"""The guest change that knows the reason `vm_room` of that `waiting` (`VM_ROOM`)."""
SUBAGENT_START_WAITING = Change("SUBAGENT-START-WAITING")
"""The guest change that knows the reason `subagent_start` of that `waiting` (`SUBAGENT_START`)."""
SUBAGENT_WAITS = Change("ADR-4686")
"""The guest change that knows the reason `subagent_waits` of that `waiting` (`SUBAGENT_WAITING`) and the state
`unknown` of a running answer of `get_subagent_result` (`subagents.retries.rests_elsewhere`)."""
END_TURN = Change("CHECKPOINT-CAUSE")
"""The guest change that knows the control action `end_turn` and names the cause of a failed export
(`contexts.checkpoint`)."""

MOVES = Change("ADR-631")
"""The guest change that knows the operation error code `device_short` (the start a cut withdraws, ADR-631)."""

WAKE_NOTE = Change("WAKE-NOTE")
"""The guest change that knows `wake` in a `pending` answer of `get_operation` and a running answer of
`get_subagent_result` (`pings.note`): a guest without it gets these answers without the field."""

SUBAGENT_RETRY = Change("SUBAGENT-RETRY")
"""The guest change that knows `reason` and `cause` in the failed and the running answer of `get_subagent_result`
(`subagents.retries`): a guest without it gets these answers without the fields."""

WAITING_BOUNDS = Change("E-92-V5-WAITING-LIMITS")
"""The guest change that knows the optional `subagent_max_task_live` and `subagent_max_device_waiting` in
`get_context.limits` (E-92-V5, ADR-088 section 2): a guest without it gets the limits without them
(`agent_runner.subagents.limits.context_limits`), as its contract allows no further field."""

WAITS = Change("ADR-4759")
"""The guest change that knows the task states `pending` and `unknown` and the `meaning` of a session in `get_context`,
`list_tasks`, `get_task` and `get_usage` (ADR-4759): a guest without it refuses the whole answer, so these reads name
the state `queries.device_api.older_state` and leave `meaning` out for it (`queries.common.knows_waits`)."""


def move_code(code: Any) -> Any:
    """The code a guest without `MOVES` knows; any other value as it is."""
    return MOVE_CODES.get(code, code) if isinstance(code, str) else code


def without_move_codes(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest without `MOVES` accepts: `device_short` named `upstream_error`, with
    its message."""
    out = dict(answer)
    error = out.get("error")
    if isinstance(error, dict):
        out["error"] = {**error, "code": move_code(error.get("code"))}
    return out


HOSTS = Change("HOST-BRIDGE")
"""The guest change that knows the operations of the owner's laptop bridge and the operation error code
`host_offline` (ADR-904 stage S4a). A guest without it never requests a host operation (its contracts refuse the
types), but it may read one of another session of its workgroup (`list_operations`, `list_workgroup_operations`)."""
HOST_CODES = {"host_offline": "upstream_error"}
"""Operation error codes of ADR-904 stage S4a -> the code a guest without `HOSTS` knows (the message stays)."""


def host_code(code: Any) -> Any:
    """The code a guest without `HOSTS` knows; any other value as it is."""
    return HOST_CODES.get(code, code) if isinstance(code, str) else code


def without_host_codes(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest without `HOSTS` accepts: `host_offline` named `upstream_error`, with
    its message."""
    out = dict(answer)
    error = out.get("error")
    if isinstance(error, dict):
        out["error"] = {**error, "code": host_code(error.get("code"))}
    return out


def code_for(
    code: Any,
    *,
    forks: bool,
    moves: bool,
    hosts: bool = True,
    labels: bool = True,
    reviews: bool = True,
    sizes: bool = True,
    releases: bool = True,
    outdated: bool = True,
    lost: bool = True,
    questions: bool = True,
    op_type: str | None = None,
) -> Any:
    """An operation error code of an operation of `op_type` in the form a guest accepts: `older_code` before `FORKS`,
    `move_code` without `MOVES`, `host_code` without `HOSTS`, `label_code` without `LABELS`, `review_code` without
    `REVIEWS`, `size_code` without `VM_CPUS`, `release_code` without `RELEASES`, `outdated_code` without `OUTDATED`,
    `lost_code` without `LOST`, `question_code` without `QUESTION_RULE` (`list_operations`,
    `list_workgroup_operations`)."""
    found = code if forks else older_code(code)
    found = found if moves else move_code(found)
    found = found if hosts else host_code(found)
    found = found if labels else label_code(found)
    found = found if sizes else size_code(found)
    found = found if reviews else review_code(found)
    found = found if releases else release_code(found)
    found = found if outdated else outdated_code(found, op_type)
    found = found if questions else question_code(found)
    return found if lost else lost_code(found)


VM_CPUS = Change("ADR-1085-vm-cpus")
"""The guest change that knows the VM sizes in cores (`cpus` of the work VM and test run operations and tools) and the
operation error code `vm_size_invalid` (ADR-1085)."""
SIZE_CODES = {"vm_size_invalid": "params_invalid"}
"""Operation error codes of ADR-1085 -> the code a guest without `VM_CPUS` knows (the message stays)."""


def size_code(code: Any) -> Any:
    """The code a guest without `VM_CPUS` knows; any other value as it is."""
    return SIZE_CODES.get(code, code) if isinstance(code, str) else code


def without_size_codes(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest without `VM_CPUS` accepts: `vm_size_invalid` named `params_invalid`,
    with its message (the sentence of the sizes and the reason)."""
    out = dict(answer)
    error = out.get("error")
    if isinstance(error, dict):
        out["error"] = {**error, "code": size_code(error.get("code"))}
    return out


RELEASES = Change("MERGE-RELEASE-BASE")
"""The guest change that knows the operation error code `merge_release_base` (`github.merge` of a release, which that
operation never merges)."""
RELEASE_CODES = {"merge_release_base": "rights_denied"}
"""The operation error code of `RELEASES` -> the code a guest without it knows (the message stays)."""


def release_code(code: Any) -> Any:
    """The code a guest without `RELEASES` knows; any other value as it is."""
    return RELEASE_CODES.get(code, code) if isinstance(code, str) else code


def without_release_codes(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest without `RELEASES` accepts: `merge_release_base` named
    `rights_denied`, with its message."""
    out = dict(answer)
    error = out.get("error")
    if isinstance(error, dict):
        out["error"] = {**error, "code": release_code(error.get("code"))}
    return out


LABELS = Change("ADR-983")
"""The guest change that knows the operation error code `label_forbidden` (the label `ci` before a defect-free Review 1
of the current head, ADR-983)."""
LABEL_CODES = {"label_forbidden": "params_invalid"}
"""Operation error codes of ADR-983 -> the code a guest without `LABELS` knows (the message stays)."""


def label_code(code: Any) -> Any:
    """The code a guest without `LABELS` knows; any other value as it is."""
    return LABEL_CODES.get(code, code) if isinstance(code, str) else code


def without_label_codes(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest without `LABELS` accepts: `label_forbidden` named `params_invalid`, with
    its message where it has one (the hub's refusal has none)."""
    out = dict(answer)
    error = out.get("error")
    if isinstance(error, dict):
        out["error"] = {**error, "code": label_code(error.get("code"))}
    return out


REVIEWS = Change("ADR-1145")
"""The guest change that knows the operation error code `review_duplicate` (a review comment that repeats one of the
same kind and head, ADR-1145)."""
REVIEW_CODES = {"review_duplicate": "params_invalid"}
"""Operation error codes of ADR-1145 -> the code a guest without `REVIEWS` knows (the message stays)."""


def review_code(code: Any) -> Any:
    """The code a guest without `REVIEWS` knows; any other value as it is."""
    return REVIEW_CODES.get(code, code) if isinstance(code, str) else code


def without_review_codes(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest without `REVIEWS` accepts: `review_duplicate` named `params_invalid`,
    with its message."""
    out = dict(answer)
    error = out.get("error")
    if isinstance(error, dict):
        out["error"] = {**error, "code": review_code(error.get("code"))}
    return out


OUTDATED = Change("RUNNER-OUTDATED")
"""The guest change that knows the operation error code `runner_outdated` (the hub refused a registration because the
runner of the device is older than the hub's release and lacks what the hub needs to judge it)."""
OUTDATED_CODES = {"runner_outdated": "params_invalid"}
"""The operation error code of `RUNNER-OUTDATED` -> the code a guest without `OUTDATED` knows (the message stays),
unless the operation's type names another one (`OUTDATED_FALLBACKS`)."""
OUTDATED_FALLBACKS = {"github.merge": "rights_denied"}
"""The operation types whose refusal `runner_outdated` a guest without `OUTDATED` reads as another code than
`params_invalid`: the code the hub answered for the same refusal before (`agent_hub.compat.fallback_for`, a test
compares them; `github.merge` without `merge_release`)."""


def outdated_code(code: Any, op_type: str | None = None) -> Any:
    """The code a guest without `OUTDATED` knows for an operation of `op_type`; any other value as it is."""
    if not isinstance(code, str) or code not in OUTDATED_CODES:
        return code
    return OUTDATED_FALLBACKS.get(op_type, OUTDATED_CODES[code]) if isinstance(op_type, str) else OUTDATED_CODES[code]


def without_outdated_codes(answer: Mapping[str, Any], op_type: str | None = None) -> dict[str, Any]:
    """An operation answer of an operation of `op_type` in the form a guest without `OUTDATED` accepts:
    `runner_outdated` named `outdated_code(code, op_type)`, with its message, which names the reason."""
    out = dict(answer)
    error = out.get("error")
    if isinstance(error, dict):
        out["error"] = {**error, "code": outdated_code(error.get("code"), op_type)}
    return out


LOST = Change("PARAMS-LOST")
"""The guest change that knows the operation error code `params_lost` (the hub could not route the hand-over of a
registration to a central executor, ADR-538 section 4b; nothing ran)."""
LOST_CODES = {"params_lost": "upstream_error"}
"""The operation error code of `PARAMS-LOST` -> the code a guest without `LOST` knows (the message stays)."""


def lost_code(code: Any) -> Any:
    """The code a guest without `LOST` knows; any other value as it is."""
    return LOST_CODES.get(code, code) if isinstance(code, str) else code


def without_lost_codes(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest without `LOST` accepts: `params_lost` named `upstream_error`, with its
    message."""
    out = dict(answer)
    error = out.get("error")
    if isinstance(error, dict):
        out["error"] = {**error, "code": lost_code(error.get("code"))}
    return out


SHA256 = Change("SHA256-REPOS")
"""The guest change that knows the full object IDs of SHA-256 repositories (64 hex digits) in the `sha` fields of
operation parameters and results, and in the expected blobs of an import of changes."""

EXCLUDE = Change("CHECKPOINT-EXCLUDE")
"""The guest change that takes the hub's rule of what a checkpoint leaves out with the export order (`exclude`,
ADR-072 addendum 2026-12-12) and refuses an order without it (`contexts.checkpoint`)."""

RELEASE_IN_USE = Change("WORKVM-RELEASE-IN-USE")
"""The guest change that knows `in_use` in the result of `workvm.release` (a task VM another session holds stays)."""

RUN_LIFETIME = Change("ADR-1849")
"""The guest change that knows `lifetime` in the result of `test.run` and its reason `lifetime` (ADR-1849)."""

MAC_BOOKING = Change("ADR-1106")
"""The guest change that knows the scope `workgroup` of a dedicated Mac of a workgroup's booking (ADR-1106) in the
result of `mac.request` and in `workvm_status` with `target: "mac"`."""

FSCRYPT = Change("GUEST-FSCRYPT")
"""The guest change that encrypts a session's folder with the key of its start or resume (`fs_key`) and of the stage of
its restored context (`X-Folder-Key`), ADR-776 section 4 (`taskwipe.folders`)."""

APP_LOGINS = Change("ADR-681")
"""The guest change that knows the bot login `<slug>[bot]` of a company account's GitHub App in the result of
`github.list_identities` (`contracts/changes/ADR-681.md`)."""

NO_WORKSPACE = Change("CONTEXT-NO-WORKSPACE")
"""The guest change whose context export carries no workspace and takes the repositories' `trees` to count what of
the workspace git does not hold (`unsaved`, ADR-072 addendum 2026-12-12, `contexts.checkpoint`). An older guest gets
the former request and still exports its workspace, which the runner leaves out before it seals anything
(`contexts.gitpart.strip`)."""
TREE_MODES = Change("CONTEXT-TREE-MODES")
"""The guest change that takes the `executable` files of each of those `trees` and counts a changed execute bit or file
type as unsaved (ADR-4681 section 8). An older guest compares contents only and refuses the field, so it gets none, and
its clean workspace is no proof for the session's rest (`contexts.checkpoint`)."""
MODE_BITS = Change("CONTEXT-MODE-BITS")
"""The guest change that takes the executable files of a tree as `executable_bits`, one bit per path in code point
order, so the length of the paths adds nothing to the modes. A guest with `TREE_MODES` alone gets them by name."""
BOT_SUFFIX = "[bot]"

READABLE = Change("READABLE-GITHUB-ANSWERS")
"""The guest change that knows `body_offset` and `body_next_offset` in the full results of `github.get_issue` and
`github.get_pull_request`, and `comment_offset`, `comment_next_offset` and `note` in the result of `github.get_issue`
(incident of 2026-12-18, task 01a27edc)."""
BODY_FIELDS = frozenset({"body_offset", "body_next_offset", "comment_offset", "comment_next_offset", "note"})
"""The fields of `READABLE` in a full answer of `github.get_issue` or `github.get_pull_request`."""


GUEST_HUB_LINK = Change("GUEST-HUB-LINK")
"""The guest change that takes the hub's code of the session VM's own link (`POST /v1/hub-link`, ML-06 second part) and
then reports the VM's health to the hub itself (`agent_runner.vm.guest_hub`): an older guest has no such route, so the
device hands a code only to a guest with this change."""

HUB_PULL_STATE = Change("HUB-PULL-STATE")
"""The guest change that knows `hub_read_at` in the brief result of `github.get_pull_request` (ADR-1417 addendum of
2026-12-21: the answer came from the hub's state of a core pull request, `github.hubpull`)."""


def without_hub_read_at(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `HUB_PULL_STATE` accepts: a result without `hub_read_at`; every
    other answer stays as it is."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and "hub_read_at" in result:
        out["result"] = {key: value for key, value in result.items() if key != "hub_read_at"}
    return out


TODO_TEXTS = Change("PR-4476")
"""The guest change that knows `text` and `text_state` of a to-do in the result of `task.todo_list` (#4476)."""
TODO_TEXT_FIELDS = frozenset({"text", "text_state"})
"""The fields of a listed to-do a guest before `TODO_TEXTS` does not know."""


def without_todo_texts(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `TODO_TEXTS` accepts: the to-dos of a `task.todo_list` result
    without `TODO_TEXT_FIELDS`; every other answer stays as it is."""
    out = dict(answer)
    result = out.get("result")
    listed = result.get("todos") if isinstance(result, dict) else None
    if isinstance(result, dict) and isinstance(listed, list):
        kept = [{key: value for key, value in todo.items() if key not in TODO_TEXT_FIELDS} for todo in listed]
        out["result"] = {**result, "todos": kept}
    return out


MIRROR_SOURCE = Change("ADR-4717")
"""The guest change that knows where the commits of a `github.checkout`, `github.bundle` or `github.merge_base` were
read (`MIRROR_FIELDS` of their results, ADR-4717)."""
MIRROR_FIELDS = frozenset({"source", "mirror_fallback"})
"""The fields of those results a guest before `MIRROR_SOURCE` does not know."""


def without_mirror_source(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `MIRROR_SOURCE` accepts: a result that names the commits' source
    (`github.gitmirror.Reads.result`) without `MIRROR_FIELDS`; every other answer stays as it is."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and "repo" in result and result.get("source") in ("mirror", "github"):
        out["result"] = {key: value for key, value in result.items() if key not in MIRROR_FIELDS}
    return out


SESSION_MIRROR = Change("ADR-5951")
"""The guest change that knows `session_mirror` in the results of `github.commit` and `github.push`: how many commits of
the session the Git mirror did not confirm (`github.gitmirror_sessions`, ADR-5951)."""


def without_session_mirror(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `SESSION_MIRROR` accepts: a result without `session_mirror`; every
    other answer stays as it is."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and "session_mirror" in result:
        out["result"] = {key: value for key, value in result.items() if key != "session_mirror"}
    return out


FORK_NOTICE = Change("HOT-33-fork-notice")
"""The guest change that knows `fork_notice` in the results of `github.create_branch` and `github.create_pull_request`
(HOT-33 addendum of 2026-12-31)."""


def without_fork_notice(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `FORK_NOTICE` accepts: a result without `fork_notice` (its `fork`
    still names the fork); every other answer stays as it is."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and "fork_notice" in result:
        out["result"] = {key: value for key, value in result.items() if key != "fork_notice"}
    return out


FORK_OF = Change("HOT-33-fork-of")
"""The guest change that knows `fork_of` in the result of `github.push` (HOT-33 addendum of 2026-12-31, point 12)."""


def without_fork_of(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `FORK_OF` accepts: a result without `fork_of` (its `fork` still
    names the fork); every other answer stays as it is."""
    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and "fork_of" in result:
        out["result"] = {key: value for key, value in result.items() if key != "fork_of"}
    return out


def without_body_window(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `READABLE` accepts: a result that names `body_offset` (a full
    answer of `github.get_issue` or `github.get_pull_request`) without the fields of `BODY_FIELDS`; it is `truncated`
    when its body or its comment starts later or goes on, since such a guest cannot ask for the rest, and a
    `comments_next_page`
    above the former bound (`pages.MAX_PAGE`) becomes null and `truncated` as well. Every other answer stays as it is
    (the `note` of `github.list_issues` as well). The executors give such a guest the former order of the cuts
    (`pulls.readable`), so this form only removes what an answer read for a newer guest names."""
    from agent_runner.github import pages  # noqa: PLC0415 - the gates are imported before the GitHub executors

    out = dict(answer)
    result = out.get("result")
    if isinstance(result, dict) and "body_offset" in result:
        kept = {key: value for key, value in result.items() if key not in BODY_FIELDS}
        # a text that goes on, or a part that starts later (an answer read for a newer guest): either way the former
        # answer would not hold the whole text
        goes_on = (
            result.get("body_next_offset") is not None
            or result.get("comment_next_offset") is not None
            or bool(result.get("body_offset"))
            or bool(result.get("comment_offset"))
        )
        following = result.get("comments_next_page")
        if isinstance(following, int) and following > pages.MAX_PAGE:
            # an answer read for a newer guest (`get_operation` of another session of the task) names a page by
            # depth; the former contract ends at `pages.MAX_PAGE`
            kept["comments_next_page"] = None
            goes_on = True
        kept["truncated"] = bool(result.get("truncated")) or goes_on
        out["result"] = kept
    return out


def without_app_logins(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `APP_LOGINS` accepts: `github.list_identities` without the
    identities whose login is a bot's (a company account's GitHub App, ADR-681); `current` keeps its ID (an ID the old
    contract accepts), every other answer stays as it is."""
    out = dict(answer)
    result = out.get("result")
    listed = result.get("identities") if isinstance(result, dict) else None
    if isinstance(result, dict) and isinstance(listed, list):
        kept = [
            item for item in listed if not (isinstance(item, dict) and str(item.get("login", "")).endswith(BOT_SUFFIX))
        ]
        out["result"] = {**result, "identities": kept}
    return out


SHA_FIELDS = frozenset(
    {
        "base_sha",
        "commit_id",
        "commit_sha",
        "expected_sha",
        "head",
        "head_sha",
        "merge_base_sha",
        "merge_parent",
        "new_sha",
        "old_sha",
        "parent_sha",
        "sha",
        "tree_sha",
    }
)
"""The properties of the operation contracts whose value is `contracts/ops/objects.json#/$defs/sha`."""
OLDER_SHA256 = (
    "The answer of this operation names object IDs of a SHA-256 repository, which the guest of this session's VM"
    " does not know (an older golden); the operation ran on the platform as it is recorded there. A new session gets"
    " a guest that knows them."
)
_LONG_ID = re.compile(r"[0-9a-f]{64}")


def _names_long_id(value: Any, field: str | None = None) -> bool:
    """Whether `value` holds a 64-digit object ID in one of `SHA_FIELDS`, at any depth."""
    if isinstance(value, Mapping):
        return any(_names_long_id(item, str(key)) for key, item in value.items())
    if isinstance(value, list):
        return any(_names_long_id(item, field) for item in value)
    return field in SHA_FIELDS and isinstance(value, str) and _LONG_ID.fullmatch(value) is not None


MOVED_TARGET_RULE = Change("MOVED-TARGET-RULE")
"""The guest change that takes the hub's moved-target rule with a session's start and applies it to the final text of
each turn (`sessions-create.request.json#/properties/moved_target_rule`, ADR-1316 P9b): an older guest refuses the
field (its contract is closed), so it is sent only to a guest with this change (`agent_runner.rules.moved_target`)."""
RECORDS_RULES = Change("RECORDS-RULES")
"""The guest change that takes the hub's switches of the review records with a session's start and renders the rules
file with their blocks (`sessions-create.request.json#/properties/harness/properties/rule_switches`,
`agent_guest.harness.switched`): an older guest refuses the field (its contract is closed), so it is sent only to a
guest with this change (`agent_runner.rules.switches`)."""
RECORDS_ALL_RULES = Change("RECORDS-ALL-RULES")
"""The guest change that also takes the switch `pull_records_all_repositories` in `harness.rule_switches` (the records
of the pull requests outside the core repositories, docs/platform/pull-request-records.md, "Light checks, Ready and the
prompts outside the core repositories"): a guest with `RECORDS_RULES` alone refuses that value (its enum is closed), so
it is sent only to a guest with this change (`agent_runner.rules.switches`)."""
SELF_MERGE_RULES = Change("SELF-MERGE-RULES")
"""The guest change that also takes the switch `hub_self_merge` in `harness.rule_switches` (the hub merges by itself,
docs/pull-request-lifecycle.md, "The hub merges by itself"): an older guest refuses that value (its enum is closed), so
it is sent only to a guest with this change (`agent_runner.rules.switches`)."""
OUTSIDE_HUB_RULES = Change("OUTSIDE-HUB-RULES")
"""The guest change that also takes the switch `pull_records_outside_hub` in `harness.rule_switches` (the hub's own
light checks, Ready and merge outside the core repositories, docs/platform/pull-request-records.md, "The hub acts
outside the core repositories"): an older guest refuses that value (its enum is closed), so it is sent only to a guest
with this change (`agent_runner.rules.switches`)."""
HARNESS_CORE = Change("HARNESS-CORE")
"""The guest change whose session rules are a small core with topics and operation entries read on demand (ADR-2944):
the runner adds short lines to the harness context, none for what those rules or the guest's own block say (the parent
session, the size of a work VM), and the working modes only for a main session. A guest without it keeps the former
lines, whose words its rules refer to (`sessions.harness`, `modes`, `profiles`, `subagents.controller`, `workvm`)."""
WORK_THROUGH = Change("WORK-THROUGH")
"""The one guest change of ADR-2194 (the switch `work_through`, one guest version step): the guest takes the hub's
question rule and early-stop rule with the start of a main session. An older guest refuses both fields (its contract is
closed), so each is sent only to a guest with this change; `QUESTION_RULE` and `EARLY_STOP_RULE` name it for each
rule."""
EARLY_STOP_RULE = WORK_THROUGH
"""The gate of the early-stop rule: the guest applies it to the last instruction of a person and the final text of each
turn (`sessions-create.request.json#/properties/early_stop_rule`, `agent_runner.rules.early_stop`)."""
QUESTION_RULE = WORK_THROUGH
"""The gate of the question rule (`sessions-create.request.json#/properties/question_rule`): the guest refuses
`AskUserQuestion` of the session with the text of `question_needs_reason` instead of passing it on (a guest with the
change `OPEN-STEPS` does so without the rule as well), knows `reason` of `human.question`, `human.approval` and
`person.request` and the operation error code `question_needs_reason`; only the reason of a `person.request` of such a
guest's sessions is checked (`agent_runner.rules.questions`), while a question of any session is refused."""
QUESTION_ACCEPTED = Change("WORK-THROUGH-ACCEPTED")
"""The guest change of #2310 (one guest version step): the guest's `sandbox_ready` names the question rule of the start
it accepted (`question_rule`, null for none), so the runner expects that form of acknowledgement from it
(`agent_runner.rules.questions`, form `rule`); a record of such a guest that names neither acknowledges nothing (Review
2 of #2335 at 80407f6, finding 4). It adds no request field, so nothing is gated on the way to the guest."""
HANDOVER = Change("WORK-THROUGH-HANDOVER")
"""The guest change of #2335 (Review 2 of #2310, findings 1 and 2; one guest version step): the guest binds a
hand-over of the work-through rules to its own state. `CONTINUATION_TURN`, `CONTINUATION_AGAIN` and `QUESTION_ATTEMPT`
name it for each part; an older guest refuses the new fields (its contracts are closed), so each is sent only to a
guest with it."""
CONTINUATION_TURN = HANDOVER
"""The gate of the turn of a continuation (`agent_runner.notices.delivery`): the start of a main session names how many
prompts its guest accepted (`sessions-create.request.json#/properties/accepted_turns`), the registration of the hub's
continuation of an early stop names the turn it answers (`session-prompts.request.json#/properties/turn`), and the
guest registers and accepts it only while its own count is that turn; a continuation a newer turn overtook is
withdrawn and journaled `prompt_refused unregistered` with its own prompt ID, so the runner reports it `held`. The
registration with the turn also names the identity of its attempt (`session-prompts.request.json#/properties/attempt`),
which the guest names in its `prompt_refused` and `prompt_accepted` of that row (Review 2 of #2335 at 25f020d, finding
3); it goes only with the turn, so this gate covers it and no guest with the turn lacks it."""
CONTINUATION_AGAIN = HANDOVER
"""The gate of the registration again of a bound continuation (`agent_runner.notices.delivery.again`): it carries
`again` (`session-prompts.request.json#/properties/again`), which the guest takes only while the unused row of exactly
that prompt still holds its turn, so a registration again never brings back a continuation the guest refused, withdrew
or accepted. A guest without it gets no registration again: its binding is left for the acceptance or a newer turn
(Review 1 of #2335 at 820195a, finding 3)."""
JOBS_ATTEMPT = Change("COORDINATOR-ATTEMPT")
"""The gate of the attempt of a prompt with jobs of the coordinator (`agent_runner.notices.delivery._keeping`, #4786):
the guest takes `attempt` also without `turn` and names it in its refusal; an older guest refuses the registration."""
QUESTION_ATTEMPT = HANDOVER
"""The gate of the attempt of a start (`agent_runner.rules.questions`): the start of a main session names the runner's
attempt (`sessions-create.request.json#/properties/question_attempt`), and the guest's `sandbox_ready` names the
attempt it accepted, so the runner records its own stored rule of exactly that attempt."""
QUESTION_CODES = {"question_needs_reason": "params_invalid"}
"""The operation error code of `QUESTION_RULE` -> the code a guest without it knows (the message stays): the refusal of
such a guest's own question, and of another session's it reads (`list_operations`, `list_workgroup_operations`)."""


def question_code(code: Any) -> Any:
    """The code a guest without `QUESTION_RULE` knows; any other value as it is."""
    return QUESTION_CODES.get(code, code) if isinstance(code, str) else code


def without_question_codes(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest without `QUESTION_RULE` accepts: `question_needs_reason` named
    `params_invalid`, with its message."""
    out = dict(answer)
    error = out.get("error")
    if isinstance(error, dict):
        out["error"] = {**error, "code": question_code(error.get("code"))}
    return out


SERVED_BY = Change("USAGE-SERVED-BY")
"""The guest change that takes the subscription record of a credential (`session-credential.request.json`,
`subscription_id`) and names it in the `usage` record of every request that credential served: an older guest refuses
the field (its contract is closed), so it is sent only to a guest with this change (`agent_runner.model.served`)."""

MERGE_REQUESTS = Change("ADR-1905")
"""The guest change that knows the hub's merge request as the result of `github.merge` (`result_github_merge_requested`,
ADR-1905)."""
OLDER_MERGE = (
    "The hub took this merge as its merge request {request} (state {state}); the guest of this session's VM does not"
    " know that answer yet (an older golden). Read the pull request with github.get_pull_request to see whether the hub"
    " merged it; a new session gets a guest that shows the request."
)


def without_merge_request(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest without `MERGE_REQUESTS` accepts: a succeeded `github.merge` whose result
    is the hub's merge request (`requested`) becomes a failed answer `upstream_error` that names the request and how to
    see the merge (`OLDER_MERGE`); every other answer stays as it is. The request is not withdrawn: the hub's executor
    still carries it out."""
    result = answer.get("result")
    if not isinstance(result, Mapping) or result.get("requested") is not True:
        return dict(answer)
    message = OLDER_MERGE.format(request=result.get("request_id"), state=result.get("state"))
    return {
        "operation_id": answer.get("operation_id"),
        "status": "failed",
        "error": {"code": "upstream_error", "message": message},
    }


def without_sha256(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An operation answer in the form a guest before `SHA256` accepts (module docstring): one whose result names a
    64-digit object ID becomes a failed answer with `OLDER_SHA256`; every other answer stays as it is."""
    if not _names_long_id(answer.get("result")):
        return dict(answer)
    error = {"code": "upstream_error", "message": OLDER_SHA256}
    return {"operation_id": answer.get("operation_id"), "status": "failed", "error": error}


_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")
_QUERY = (
    "SELECT g.guest_version, g.guest_changes FROM runner.vm v JOIN runner.golden g ON g.version = v.golden_version"
    " WHERE v.id = %s"
)


VERSION_GATES = frozenset(
    {
        CURRENT,
        (0, 4, 0),  # profiles.session_request.PROFILE_GUEST
        NAMES,
        FORKS,
        START_ANSWER,
        KNOWN_EXPORT,
        (0, 17, 0),  # rules.session_request.RULES_GUEST
        FILE_MODES,
        RESOURCES,
        INSTRUCTION_WAITING,
    }
)
"""Every gate that names a version: the gates of the former rule, all up to 0.32.0 (`contract_changes/base.json`), and
closed (ADR-491). A version after them is derived from the change files in the order of the merges, and a version
before them does not tell the guests of a change from those without it, so a new gate names its change instead."""


def gate(feature: Feature) -> Feature:
    """`feature` itself; `ValueError` for a version that is none of `VERSION_GATES`. Every entry point calls it first,
    so such a gate fails in every test that reaches it, not only on a VM with a golden record."""
    if not isinstance(feature, Change) and feature not in VERSION_GATES:
        raise ValueError(
            f"guest version gate {'.'.join(map(str, feature))}: the version gates are closed (VERSION_GATES); a new "
            'gate names its change, Change("<NAME>") (ADR-491)'
        )
    return feature


def knows(guest_version: str | None, version: tuple[int, int, int] = CURRENT) -> bool:
    """`guest_version` is at least `version`, one of `VERSION_GATES` (`gate`)."""
    gate(version)
    match = None if guest_version is None else _VERSION_RE.match(guest_version)
    if match is None:
        return False
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) >= version


def supports(guest: tuple[str, Sequence[str]] | None, feature: Feature) -> bool:
    """Whether a guest `(guest_version, guest_changes)` of a golden record has `feature`; None (no record) has
    nothing."""
    gate(feature)
    if guest is None:
        return False
    if isinstance(feature, Change):
        return feature.name in guest[1]
    return knows(guest[0], feature)


async def _guest(conn: AsyncConnection[Any], vm_id: str) -> tuple[str, list[str]] | None:
    cursor = await conn.execute(_QUERY, (vm_id,))
    row = await cursor.fetchone()
    return None if row is None else (str(row[0]), [str(name) for name in row[1]])


KNOWN_CHANGES: Mapping[str, Change] = MappingProxyType({name: Change(name) for name in contract_version.changes()})
"""The gate of every guest contract change of this tree, by name (`contract_version.changes`, the change files of
the installed guest): read once when the module is imported, outside the event loop, like every other `Change` of
this module, so `holds_change` asks the filesystem nothing while a start or resume runs (second review of #2229,
L3). The tree is installed and does not change while the daemon runs."""


async def holds_change(db_or_conn: Any, vm_id: str | None, name: str) -> bool:
    """Whether the guest of `vm_id` holds the guest contract change `name` that the hub named (not a gate of this
    tree: `decisions.model_guest_changes`, decisions/CLI-355.md decision 9, amendment of 2026-12-23). A name this tree
    has no change file for (`KNOWN_CHANGES`, in memory) is held by no golden of this device - a golden holds exactly the
    names of the tree it was built from - so it is False, also for a new VM (`vm_id` None): fail closed. Every other
    name is `current_guest` of its `Change`, which reads only the VM's golden record."""
    change = KNOWN_CHANGES.get(name)
    if change is None:
        return False
    return await current_guest(db_or_conn, vm_id, change)


async def current_guest(db_or_conn: Any, vm_id: str | None, version: Feature = CURRENT) -> bool:
    """True when the guest of `vm_id` has `version`: at least that version, or that named change (module docstring);
    `db_or_conn` is a pool or a connection."""
    gate(version)
    if vm_id is None:
        return True
    if isinstance(db_or_conn, AsyncConnection):
        return supports(await _guest(db_or_conn, vm_id), version)
    async with db_or_conn.connection() as conn:
        return supports(await _guest(conn, vm_id), version)
