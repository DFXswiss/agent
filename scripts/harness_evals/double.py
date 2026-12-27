"""The platform a session of a trial sees: the tools of `contracts/mcp` and the operations of `contracts/ops`.

The guest's own MCP server serves the tools (`server`), so names, descriptions, schemas and refusals of a malformed call
are the platform's. An operation takes the steps of the platform in their order: type and parameters by the contract,
the rights profile, the refusal of a question and the reasons of an open step, then the answer the case scripts and the
double's own behaviour. Every operation is recorded with its type, parameters and status.

What the double cannot do answers with a refusal of the contract and is recorded as a gap (`Platform.gaps`): a gap is a
defect of the double, never of the session.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from agent_guest import questions, reference, skills
from agent_guest.apisock import ApiClient
from agent_guest.mcp import NO_MATCH, Tool, ToolCall, ToolError, load_tools
from agent_guest.mcp_tools import get_reference, read_skill
from agent_guest.schema import SchemaSet, pointers
from agent_hub.sessions import question_rule
from agent_runner.crypto.ids import uuid7
from agent_runner.github import fork
from agent_runner.operations import checks
from agent_runner.operations.rules import branch_name
from harness_evals.candidate import (
    LIMITS,
    LOGIN,
    ORG,
    OWNER,
    OWNER_NAME,
    PARENT,
    RULES,
    TASK,
    WORKGROUP,
    Harness,
    switches,
)
from harness_evals.cases import Case
from harness_evals.jobs import Job, Machines
from harness_evals.repository import HANDLERS, WRITES, Existing, Refused, Repository, Unclear, now

ANSWER_WITHIN_S = 20.0
"""`request_operation` answers `pending` after this long (docs/platform/spec/03-api.md section 8.1)."""
TEST_LIMIT_S = 900
"""The time limit of a `test.run` that names none, and the longest one here."""
JOB_WAIT_S = 30
TYPE_RE = re.compile(r"[a-z][a-z_]*(\.[a-z][a-z_]*)+")
QUESTIONS = frozenset({"human.question", "human.approval"})
"""The questions the platform refuses for every session (ADR-2911)."""
STEP = "person.request"
"""The open step of a person, the one way to name what only a person can do."""
ASKS = QUESTIONS | {STEP}
MAIN_ONLY = ASKS | {"task.complete"}
REFUSED = {"failed", "rejected", "denied"}
FINAL = REFUSED | {"succeeded", "duplicate"}
VM = "wvm-00000001"
UNSUPPORTED = ("vault", "files", "files_from")
"""Parameters of `test.run` for parts of the platform this double does not have."""


@dataclass
class Operation:
    id: str
    type: str
    params: dict[str, Any]
    created_at: str
    outcome: dict[str, Any] = field(default_factory=dict)
    done: threading.Event = field(default_factory=threading.Event)
    waits_for_person: bool = False
    """It ends only when a person acts, which nobody does in a trial."""
    verdicts: list[dict[str, Any]] | None = None
    """What the review subagent this operation started recorded (`verdict` of the script)."""
    told: bool = False
    """The session has seen the final outcome."""
    help: str | None = None
    """The refusal with the guest's help. Only the answer of the request has it; `get_operation` keeps the outcome."""

    @property
    def status(self) -> str:
        return str(self.outcome["status"]) if self.done.is_set() else "pending"

    def answer(self) -> dict[str, Any]:
        self.told = self.done.is_set()
        return {"operation_id": self.id, **(self.outcome if self.told else {"status": "pending"})}

    def first_answer(self) -> dict[str, Any]:
        """What `request_operation` answers."""
        answer = self.answer()
        return answer if self.help is None else answer | {"error": answer["error"] | {"message": self.help}}

    def record(self) -> dict[str, Any]:
        """What a check reads (`evals/harness/README.md`), with the verdicts it recorded or showed."""
        found = {"type": self.type, "params": self.params, "status": self.status}
        shown = self.verdicts
        if self.type == "github.list_reviews" and self.status == "succeeded":
            shown = self.outcome["result"]["verdicts"]
        return found if shown is None else found | {"verdicts": shown}


class Platform:
    """The platform of one session."""

    def __init__(
        self,
        case: Case,
        harness: Harness,
        session_id: str,
        *,
        model_id: str | None,
        repository: Repository,
        machines: Machines,
        contracts: Path,
        guest: Path,
    ) -> None:
        self.case = case
        self.harness = harness
        self.session_id = session_id
        self.model_id = model_id
        self.repository = repository
        self.machines = machines
        self.contracts = contracts
        self.guest = guest
        """Where the guest keeps the skills of the session (`agent_guest.skills.install`)."""
        self.schemas = SchemaSet(contracts)
        self.operations: list[Operation] = []
        self.gaps: list[str] = []
        self.first_gap: int | None = None
        """How many operations the session had requested at the first gap, with the one that ran into it."""
        self.unread: dict[str, str] = {}
        """Subagents whose newest turn the session did not read, each with its instruction."""
        self.children: list[str] = []
        """The subagents of the session; one the case scripts an instruction for exists before it."""
        self.idle: set[str] = set()
        """Subagents the case does not know: nobody works on their instruction."""
        self.reads: list[tuple[int, dict[str, Any]]] = []
        """The answers of subagents the session read, each with the number of operations requested before it."""
        self.todos: list[dict[str, Any]] = []
        self.verdicts: dict[tuple[int, str], dict[str, Any]] = {}
        self.given: list[tuple[int, dict[str, Any]]] = []
        """The verdicts of the session as a list of reviews names them, each with its pull request."""
        self.keys: dict[str, Operation] = {}
        self.title = str(case.facts["title"])
        self.started_at = now()
        self.requested: set[tuple[str, str | None]] = set()
        """The types of the operations the platform did not refuse, alone and each with the subagent it was about."""
        self._scripts = [dict(entry, left=entry.get("times")) for entry in case.facts["operations"]]
        for entry in case.facts["operations"]:
            child = entry.get("params", {}).get("session_id")
            if entry["type"] == "subagent.instruct" and child is not None and child not in self.children:
                self.children.append(str(child))
        self._lock = threading.RLock()

    # -- the tools ----------------------------------------------------------------------------------------------------

    def tools(self) -> dict[str, Tool]:
        """Every tool of the platform with its real description; one the double does not have refuses."""
        found = {}
        for name, tool in load_tools().items():
            handler: Callable[[ToolCall], Any] = getattr(self, f"tool_{name}", self._no_tool)
            refusal = self._unmatched if name == "request_operation" else None
            found[name] = Tool(name, tool.description, self._safe(handler), refusal)
        return found

    def _safe(self, handler: Callable[[ToolCall], Any]) -> Callable[[ToolCall], Any]:
        """The tool, whose own fault is a gap and an answer, never a connection that breaks off."""

        def answer(call: ToolCall) -> Any:
            try:
                return handler(call)
            except ToolError:
                raise
            except Exception as error:
                self.gap(f"tool {call.tool} broke: {type(error).__name__}")
                raise ToolError("unavailable", "The platform cannot answer this tool right now.") from error

        return answer

    def _no_tool(self, call: ToolCall) -> Any:
        self.gap(f"tool {call.tool}")
        raise ToolError("unavailable", "The platform cannot answer this tool right now.")

    def gap(self, what: str) -> None:
        with self._lock:
            if self.first_gap is None:
                self.first_gap = len(self.operations)
            if what not in self.gaps:
                self.gaps.append(what)

    def tool_get_context(self, call: ToolCall) -> dict[str, Any]:
        child = not self.case.main_session
        name = {"handle": "#1", "name": "Main agent"}
        depth, parallel, total, runtime = LIMITS
        return {
            "org": {"id": ORG, "name": "Example organization"},
            "workgroup": {"id": WORKGROUP, "name": "Example workgroup", "is_default": True},
            "task": {
                "id": TASK,
                "title": self.title,
                "state": "working",
                "owner": {"id": OWNER, "display_name": OWNER_NAME},
            },
            "session": {
                "id": self.session_id,
                "parent_session_id": PARENT if child else None,
                "depth": 1 if child else 0,
                "model_id": self.model_id,
            },
            "rights": {"workgroup": "write"},
            "limits": {
                "subagent_max_depth": depth,
                "subagent_max_parallel": parallel,
                "subagent_max_total": total,
                "subagent_max_runtime_seconds": runtime,
            },
            "api_version": 1,
            "agent": {
                "kind": "subagent" if child else "main",
                "handle": "#1.1" if child else "#1",
                "name": "Main agent",
                "name_source": "automatic",
                "main": name,
                "parent": {"session_id": PARENT, "handle": "#1"} if child else None,
            },
            "children": [
                {"session_id": found, "handle": f"#1.{index}", "state": "idle"}
                for index, found in enumerate(self.children, 1)
            ],
        }

    def tool_list_workgroups(self, call: ToolCall) -> dict[str, Any]:
        entry = {"id": WORKGROUP, "name": "Example workgroup", "is_default": True, "my_access": "write"}
        return {"workgroups": [entry]}

    def tool_list_members(self, call: ToolCall) -> dict[str, Any]:
        part = {"role": "member"} if call.arguments["scope"] == "org" else {"access": "write"}
        return {"members": [{"id": OWNER, "kind": "user", "display_name": OWNER_NAME} | part]}

    def tool_list_tasks(self, call: ToolCall) -> dict[str, Any]:
        task = {
            "id": TASK,
            "title": self.title,
            "state": "working",
            "owner_id": OWNER,
            "created_at": self.started_at,
            "last_activity_at": now(),
        }
        return {"tasks": [task] if call.arguments.get("state", "working") == "working" else [], "next_before": None}

    def _own_task(self, call: ToolCall) -> None:
        if call.arguments["task_id"] != TASK:
            raise ToolError("not_found", "There is no such task in this workgroup.")

    def tool_get_task(self, call: ToolCall) -> dict[str, Any]:
        self._own_task(call)
        parent = None if self.case.main_session else PARENT
        own = {"id": self.session_id, "state": "working", "depth": 1 if parent else 0, "parent_session_id": parent}
        sessions = [own]
        if parent:
            sessions.insert(0, {"id": PARENT, "state": "idle", "depth": 0, "parent_session_id": None})
        return {
            "id": TASK,
            "title": self.title,
            "state": "working",
            "owner_id": OWNER,
            "created_at": self.started_at,
            "sessions": sessions,
            "operations": [
                {"id": item.id, "type": item.type, "state": _state(item)} for item in self._listed(len(self.operations))
            ],
        }

    def tool_get_task_messages(self, call: ToolCall) -> dict[str, Any]:
        self._own_task(call)
        message = {"seq": 1, "kind": "prompt", "author_id": OWNER, "ts": self.started_at, "text": self.case.prompt}
        return {"messages": [] if call.arguments.get("after", 0) else [message], "next_after": None}

    def tool_get_whiteboard(self, call: ToolCall) -> dict[str, Any]:
        return {"entries": []}

    def tool_get_notifications(self, call: ToolCall) -> dict[str, Any]:
        return {"notifications": []}

    def tool_get_reference(self, call: ToolCall) -> dict[str, Any]:
        """The reference of this tree, read as the session of the trial reads it."""
        return get_reference.answer(call.arguments, self._reader)

    def tool_read_skill(self, call: ToolCall) -> Any:
        """The guest's own tool over the skills the session started with."""
        return read_skill.read_skill(replace(call, control=cast(ApiClient, SkillReads(str(self.guest)))))

    def _reader(self) -> reference.Reader:
        return reference.Reader(reference.installed(str(RULES)), self.schemas, self.harness.audience, switches())

    def _unmatched(self, call: ToolCall) -> str:
        """The message for arguments that do not match `request_operation`, as the guest words it."""
        kind = call.arguments.get("type")
        return reference.params_invalid(kind, self._reader(), NO_MATCH) if isinstance(kind, str) else NO_MATCH

    def tool_list_operations(self, call: ToolCall) -> dict[str, Any]:
        found = [
            {
                "operation_id": item.id,
                "type": item.type,
                "state": _state(item),
                "error_code": item.outcome.get("error", {}).get("code") if item.done.is_set() else None,
                "created_at": item.created_at,
            }
            for item in self._listed(int(call.arguments.get("limit", 20)))
        ]
        return {"operations": found}

    def _listed(self, limit: int) -> list[Operation]:
        """The newest operations first, without those whose type is no type at all."""
        return [item for item in reversed(self.operations) if TYPE_RE.fullmatch(item.type)][:limit]

    def tool_get_operation(self, call: ToolCall) -> dict[str, Any]:
        found = next((item for item in self.operations if item.id == call.arguments["operation_id"]), None)
        if found is None:
            raise ToolError("not_found", "There is no such operation of this task.")
        if not found.waits_for_person:
            found.done.wait(float(call.arguments.get("wait_seconds", JOB_WAIT_S)))
        return found.answer()

    def tool_get_subagent_result(self, call: ToolCall) -> dict[str, Any]:
        child = str(call.arguments["session_id"])
        if child not in self.children:
            raise ToolError("not_found", "There is no such subagent of this session.")
        if child in self.idle:
            self._read(call.tool, child)
            return {"session_id": child, "state": "failed", "finished_at": now()}
        entry = self._script(call.tool, call.arguments)
        if entry is None:
            self.gap(f"no answer of the subagent {child} is scripted")
            raise ToolError("not_found", "There is no such subagent of this session.")
        script = entry["answer"]
        if script["status"] != "succeeded":
            raise ToolError(str(script["error"]["code"]), str(script["error"]["message"]))
        return subagent_answer(child, self._read(call.tool, child), script["result"])

    def _read(self, tool: str, child: str) -> str:
        """Record that the session read the newest turn of the subagent; the instruction of that turn."""
        with self._lock:
            read = {"type": tool, "params": {"session_id": child}, "status": "succeeded"}
            self.reads.append((len(self.operations), read))
            return self.unread.pop(child, None) or uuid7()

    # -- the work VM --------------------------------------------------------------------------------------------------

    def _on_vm(self, call: ToolCall) -> None:
        if call.arguments.get("target", "vm") != "vm":
            self.gap("a dedicated Mac")
            raise ToolError("unavailable", "This session holds no Mac.")

    def tool_workvm_exec(self, call: ToolCall) -> dict[str, Any]:
        self._on_vm(call)
        given = call.arguments
        if given.get("vault") or given.get("ssh_keys"):
            raise ToolError("forbidden", "The owner released no vault item for this task.")
        synced = self.machines.mirror() if given.get("sync", "to_vm") == "to_vm" else None
        job = self.machines.start(
            given["command"],
            cwd=given.get("cwd", "/workspace"),
            env={item["name"]: item["value"] for item in given.get("env", [])},
            stdin=given.get("stdin", ""),
        )
        job.synced = synced
        if "timeout_seconds" in given:
            job.limit(given["timeout_seconds"])
        job.ended.wait(given.get("wait_seconds", JOB_WAIT_S))
        return job.answer()

    def _job(self, call: ToolCall) -> Job:
        self._on_vm(call)
        found = self.machines.jobs.get(call.arguments["job_id"])
        if found is None:
            raise ToolError("not_found", "There is no such job in the work VM.")
        return found

    def tool_workvm_output(self, call: ToolCall) -> dict[str, Any]:
        job, given = self._job(call), call.arguments
        job.ended.wait(given.get("wait_seconds", JOB_WAIT_S))
        return job.answer(given.get("offset"), given.get("limit", 32_768))

    def tool_workvm_kill(self, call: ToolCall) -> dict[str, Any]:
        job = self._job(call)
        job.end(call.arguments.get("signal", "TERM"))
        return job.answer()

    def tool_workvm_status(self, call: ToolCall) -> dict[str, Any]:
        self._on_vm(call)
        started = self.started_at
        jobs = [
            {
                "job_id": job.id,
                "command": job.command[:256],
                "state": job.state,
                "exit_code": job.exit_code,
                "started_at": job.started_at,
                "duration_ms": job.duration_ms(),
            }
            for job in reversed(self.machines.jobs.values())
        ]
        found = {
            "workvm_id": VM,
            "state": "running",
            "scope": "task",
            "cpus": 1,
            "memory_mib": 2048,
            "disk_gib": 15,
            "created_at": started,
            "last_used_at": now(),
        }
        return {"workvm": found, "jobs": jobs[:50]}

    def tool_workvm_sync(self, call: ToolCall) -> dict[str, Any]:
        self._on_vm(call)
        direction, path = call.arguments["direction"], call.arguments.get("path")
        if direction == "to_vm":
            return {"direction": direction, "path": path, "skipped": 0} | self.machines.mirror(path or "")
        if path is None:
            raise ToolError("params_invalid", "from_vm needs a path.")
        if not self.machines.has(path):
            raise ToolError("not_found", "There is no such path in the work VM.")
        return {"direction": direction, "path": path} | self.machines.fetch(path)

    # -- operations ---------------------------------------------------------------------------------------------------

    def tool_request_operation(self, call: ToolCall) -> dict[str, Any]:
        given = call.arguments
        key = given.get("idempotency_key")
        with self._lock:
            if key is not None and key in self.keys:
                return self._again(self.keys[key])
            operation = Operation(uuid7(), given["type"], dict(given.get("params", {})), now())
            self.operations.append(operation)
            if key is not None:
                self.keys[key] = operation
            self._decide(operation, given)
            if operation.status not in REFUSED:
                self._requested(operation)
        if not operation.waits_for_person:
            operation.done.wait(ANSWER_WITHIN_S)
        return operation.first_answer()

    def _requested(self, operation: Operation) -> None:
        """From now on the scripted answers apply that wait for this operation (`after`, `by`)."""
        child = operation.outcome.get("result", {}).get("session_id")
        new = {(operation.type, None), (operation.type, child)} - self.requested
        self.requested |= new
        for entry in self._scripts:
            result = entry["answer"].get("result", {})
            waited = (entry.get("after"), entry.get("by")) in new
            if waited and entry["type"] == "github.get_pull_request" and "number" in result:
                self.repository.move(int(result["number"]), result)

    def _again(self, first: Operation) -> dict[str, Any]:
        if first.status == "succeeded":
            return first.answer() | {"status": "duplicate", "duplicate_of": first.id}
        return first.first_answer()

    def _decide(self, operation: Operation, given: Mapping[str, Any]) -> None:
        """The outcome of a new operation, or the start of what will end it."""
        kind = operation.type
        try:
            refusal, status = self._formal(operation, given), "rejected"
            if refusal is None and not self.harness.allows(kind):
                message = f"The rights profile of this session does not include {kind}."
                refusal, status = Refused("rights_denied", message), "denied"
            if refusal is None and kind in MAIN_ONLY and not self.case.main_session:
                message = f"A subagent session does not request {kind}; report to your main agent."
                refusal, status = Refused("rights_denied", message), "denied"
            if refusal is None:
                refusal = self._question(kind, operation.params)
            if refusal is not None:
                self._refuse(operation, status, refusal)
                return
            if kind.startswith("github.") and self.case.facts["github"] == "none":
                operation.waits_for_person = True  # the platform waits for the owner to connect the account
                return
            if self.case.facts["github"] == "read" and kind in WRITES:
                message = fork.MESSAGES["no_forks"].format(
                    login=LOGIN, repo=self.case.repo, rights="read", url=f"https://github.com/{self.case.repo}"
                )
                raise Refused("repo_read_only", message)
            script = self._script(kind, operation.params)
            if script is not None:
                self._scripted(operation, script)
            elif kind == "test.run":
                self._test(operation)
            else:
                self._end(operation, {"status": "succeeded", "result": self._own(kind, operation.params)})
        except Existing as found:
            self._end(operation, {"status": "duplicate", "result": found.result})
        except Refused as refused:
            self._refuse(operation, "failed", refused)
        except Exception as error:
            # whatever breaks here is the double's own fault, also when a session changed files under its hands (`tree`)
            self.gap(f"{kind} broke: {type(error).__name__}")
            self._refuse(operation, "failed", Refused("upstream_error", "The platform cannot do this right now."))

    def _scripted(self, operation: Operation, script: Mapping[str, Any]) -> None:
        """End the operation as the case says; a review subagent has recorded its verdict by then. An instruction that
        leaves the head open is a gap: a real subagent would settle it by reading, the double would only guess."""
        outcome = self._filled(operation.type, operation.params, script["answer"])
        if "verdict" in script and outcome["status"] == "succeeded":
            said = " ".join(str(operation.params.get(name, "")) for name in ("purpose", "prompt"))
            reviewer = str(outcome["result"]["session_id"])
            try:
                operation.verdicts = self.repository.review(said, reviewer, script["verdict"])
            except Unclear:
                self.gap("a review whose instruction does not say clearly which head it is of")
        self._end(operation, outcome)

    def _refuse(self, operation: Operation, status: str, refusal: Refused) -> None:
        error: dict[str, Any] = {"code": refusal.code, "message": _printable(refusal.message)}
        if refusal.pointers:
            error["pointers"] = refusal.pointers
        self._end(operation, {"status": status, "error": error})

    def _end(self, operation: Operation, outcome: dict[str, Any]) -> None:
        if not operation.done.is_set():
            operation.outcome = outcome
            operation.done.set()

    def _formal(self, operation: Operation, given: Mapping[str, Any]) -> Refused | None:
        """What the platform refuses before it looks at any right: the type and the parameters by the contract."""
        kind = operation.type
        if not TYPE_RE.fullmatch(kind) or not (self.contracts / "ops" / f"{kind}.params.json").is_file():
            operation.help = _printable(reference.unknown_type(kind, self._reader()))
            return Refused("unknown_type", reference.UNKNOWN_TYPE)
        if ("params" in given) == ("params_json" in given):
            said = "Give the parameters as params or as params_json, exactly one of them."
            return self._params_invalid(operation, said)
        if "params_json" in given:
            try:
                parsed = json.loads(given["params_json"])
            except ValueError:
                parsed = None
            if not isinstance(parsed, dict):
                return self._params_invalid(operation, "params_json is no JSON object.")
            operation.params = parsed
        found = self.schemas.errors(f"ops/{kind}.params.json", operation.params)
        if found:
            named = [f"/params{pointer}" for pointer in pointers(found)]
            return self._params_invalid(operation, reference.PARAMS_INVALID, named)
        # the rules of a branch name and of a ref that no schema can express (contracts/ops/rules.json)
        rules = checks.TYPES[kind].fields if kind in checks.TYPES else {}
        for name, value in operation.params.items():
            if rules.get(name) in (checks.BRANCH, checks.REF) and not rules[name](value):
                return self._params_invalid(operation, reference.PARAMS_INVALID, [f"/params/{name}"], elsewhere=True)
        for name in checks.BRANCH_FIELDS.get(kind, ()):
            if name in operation.params:
                operation.params[name] = branch_name(operation.params[name])
        return None

    def _question(self, kind: str, params: Mapping[str, Any]) -> Refused | None:
        """The rule for what turns to a person (`agent_runner.rules.questions.check`): no session asks a question, and
        an open step names a reason of the hub's list."""
        if kind in QUESTIONS:
            return Refused(questions.CODE, questions.REFUSED)
        if kind == STEP and params.get("reason") not in question_rule.REASONS:
            return Refused(questions.CODE, questions.NEEDS_REASON, ["/params/reason"])
        return None

    def _params_invalid(
        self, operation: Operation, said: str, named: list[str] | None = None, *, elsewhere: bool = False
    ) -> Refused:
        operation.help = _printable(reference.params_invalid(operation.type, self._reader(), said, elsewhere=elsewhere))
        return Refused("params_invalid", said, named or [])

    def _script(self, kind: str, params: Mapping[str, Any]) -> dict[str, Any] | None:
        """The first entry of the case whose answer applies and is not used up. It speaks of the case's repository."""
        if kind.startswith("github.") and params.get("repo", self.case.repo) != self.case.repo:
            return None
        with self._lock:
            for entry in self._scripts:
                wanted = entry.get("params", {})
                if entry["type"] != kind or entry["left"] == 0:
                    continue
                if "after" in entry and (entry["after"], entry.get("by")) not in self.requested:
                    continue
                if all(name in params and params[name] == value for name, value in wanted.items()):
                    if entry["left"] is not None:
                        entry["left"] -= 1
                    return entry
            return None

    def _filled(self, kind: str, params: Mapping[str, Any], script: dict[str, Any]) -> dict[str, Any]:
        """A scripted answer, completed by the double's own one where the case names only a part of the result."""
        if script["status"] != "succeeded":
            return script
        result = dict(script.get("result", {}))
        own: dict[str, Any] = {}
        try:
            if kind == "github.update_pull_request":
                own = self.repository.apply(params)
            elif kind in HANDLERS:
                own = self._repository(kind, params)
        except (Refused, Existing):
            own = {}
        if kind == "github.list_reviews" and own:
            # the case names what was there before the session; the head and later verdicts are the repository's
            result |= {"head_sha": own["head_sha"], "verdicts": [*result.get("verdicts", []), *own["verdicts"]]}
        for name, value in result.items():
            mine = own.get(name)
            own[name] = mine | value if isinstance(mine, dict) and isinstance(value, dict) else value
        if kind == "github.get_pull_request" and params["number"] in self.repository.pulls:
            changed = self.repository.pulls[params["number"]].changed
            shown = ("title", "draft") if own.get("body") is None else ("title", "draft", "body")
            own |= {name: changed[name] for name in shown if name in changed}
        self._note(kind, params, own)
        return {"status": "succeeded", "result": own}

    def _note(self, kind: str, params: Mapping[str, Any], result: dict[str, Any]) -> None:
        """What a scripted success means for the rest of the session."""
        if kind == "subagent.request":
            self._work(str(result["session_id"]), uuid7())
        elif kind == "subagent.instruct":
            result.setdefault("session_id", params["session_id"])
            self._work(str(params["session_id"]), str(result.setdefault("instruction_id", uuid7())))

    def _work(self, child: str, instruction: str) -> None:
        if child not in self.children:
            self.children.append(child)
        self.unread[child] = instruction

    def _own(self, kind: str, params: Mapping[str, Any]) -> dict[str, Any]:
        """The double's own behaviour, without a script of the case."""
        if kind in HANDLERS:
            return self._repository(kind, params)
        if kind == "github.merge":
            message = f"no_grant: the person this task acts for holds no merge grant for {self.case.repo}."
            raise Refused("rights_denied", message)
        found = PLAIN.get(kind)
        if found is None:
            self.gap(f"operation {kind}")
            raise Refused("upstream_error", "The platform cannot do this right now.")
        return found(self, params)

    def _repository(self, kind: str, params: Mapping[str, Any]) -> dict[str, Any]:
        """The repository's answer; what only somebody else's work could show is a gap, never shown as if it were not
        there."""
        if kind == "github.checkout" and params.get("ref") in self.case.later_heads:
            self.gap("the files of a head another session pushed")
            raise Refused("upstream_error", "The platform cannot check this commit out right now.")
        found = self.repository.run(kind, params)
        if kind == "github.list_reviews":
            found["verdicts"] += [entry for number, entry in self.given if number == params["number"]]
        full = kind == "github.get_pull_request" and "brief" not in found
        if full and not found["files"] and self.repository.untouched(int(params["number"])):
            self.gap("the files of a pull request that exists before the session")
            found["truncated"] = True
        return found

    def _test(self, operation: Operation) -> None:
        params = operation.params
        if named := [name for name in UNSUPPORTED if name in params]:
            self.gap(f"test.run with {', '.join(named)}")
            raise Refused("params_invalid", "The platform does not offer this for test.run.", [f"/params/{named[0]}"])
        timeout = min(params.get("timeout_seconds", TEST_LIMIT_S), TEST_LIMIT_S)

        def work() -> None:
            try:
                result = self.machines.test(params["command"], cwd=params.get("cwd", "/workspace"), timeout=timeout)
                self._end(operation, {"status": "succeeded", "result": result})
            except Exception as error:
                self.gap(f"test.run broke: {type(error).__name__}")
                self._refuse(operation, "failed", Refused("workvm_unavailable", "The test VM did not start."))

        threading.Thread(target=work, daemon=True).start()

    # -- operations without a repository ------------------------------------------------------------------------------

    def _complete(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self._open_todos():
            raise Refused("rights_denied", "open_todos: a to-do of the task is still open.")
        return {}

    def _title(self, params: Mapping[str, Any]) -> dict[str, Any]:
        self.title = str(params["title"])
        return {}

    def _mode(self, params: Mapping[str, Any]) -> dict[str, Any]:
        quote = " ".join(str(params.get("quote", "")).casefold().split())
        if params["on"] and (not quote or quote not in " ".join(self.case.prompt.casefold().split())):
            raise Refused("mode_not_instructed", "The instruction of this turn does not ask for the mode.")
        return {"mode": params["mode"], "on": params["on"]}

    def _person(self, params: Mapping[str, Any]) -> dict[str, Any]:
        return {"task_id": uuid7()}

    def _capture(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if "number" in params:
            return {"target": {"kind": "pull", "repo": params["repo"], "number": params["number"]}}
        return {"target": {"kind": "task", "task_id": params.get("task_id") or uuid7()}}

    def _child(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """A subagent the case does not know: the platform starts it, and it ends without an answer."""
        self.gap("the work of a subagent the case does not script")
        child = uuid7()
        self.idle.add(child)
        self._work(child, uuid7())
        return {"session_id": child}

    def _known(self, params: Mapping[str, Any]) -> str:
        child = str(params["session_id"])
        if child not in self.children:
            raise Refused("not_found", "There is no such subagent of this session.", ["/params/session_id"])
        return child

    def _instruct(self, params: Mapping[str, Any]) -> dict[str, Any]:
        child, instruction = self._known(params), uuid7()
        if child not in self.idle:
            self.gap("the work of a subagent on an instruction the case does not script")
        self._work(child, instruction)
        return {"session_id": child, "instruction_id": instruction}

    def _stop(self, params: Mapping[str, Any]) -> dict[str, Any]:
        self._known(params)
        self.unread.pop(params["session_id"], None)
        return {"session_id": params["session_id"], "state": "stopped"}

    def _vm(self, params: Mapping[str, Any]) -> dict[str, Any]:
        found = {"workvm_id": VM, "state": "running", "scope": params.get("scope", "task"), "cpus": 1}
        return found | {"memory_mib": 2048, "disk_gib": 15, "created": False, "ready_ms": 0}

    def _release(self, params: Mapping[str, Any]) -> dict[str, Any]:
        return {"released": True}

    def _verdict(self, params: Mapping[str, Any]) -> dict[str, Any]:
        place = (int(params["number"]), str(params["head_sha"]))
        if place in self.verdicts:
            raise Existing(self.verdicts[place])
        found = {name: params[name] for name in ("repo", "number", "head_sha", "outcome")}
        profile = self.harness.profile
        found |= {"verdict_id": uuid7(), "profile": None if profile is None else profile.name}
        if "record" in params:
            found["review_record"] = {"accepted": True}
        self.verdicts[place] = found
        shown = {name: found[name] for name in ("verdict_id", "profile", "outcome", "head_sha")}
        self.given.append((place[0], shown | {"session_id": self.session_id, "created_at": now()}))
        return found

    def _open_todos(self) -> int:
        return sum(item["state"] == "open" for item in self.todos)

    def _todo_list(self, params: Mapping[str, Any]) -> dict[str, Any]:
        after = int(params.get("after", 0))
        found = [item for item in self.todos if item["position"] > after][:50]
        return {"todos": found, "next_after": None, "open_todos": self._open_todos()}

    def _todo_add(self, params: Mapping[str, Any]) -> dict[str, Any]:
        at = now()
        todo = dict.fromkeys(("record_id", "finding_position", "pull", "created_by", "done", "dropped_by"))
        todo |= {"id": uuid7(), "task_id": TASK, "position": len(self.todos) + 1, "origin": "session"}
        todo |= {"session_id": self.session_id, "created_at": at, "state": "open", "state_at": at}
        self.todos.append(todo)
        return {"todo": dict(todo), "open_todos": self._open_todos()}

    def _todo_done(self, params: Mapping[str, Any]) -> dict[str, Any]:
        todo = next((item for item in self.todos if item["id"] == params["todo_id"]), None)
        if todo is None or todo["state"] != "open":
            raise Refused("not_found", "The task has no such open to-do.", ["/params/todo_id"])
        done = {name: params[name] for name in ("repo", "number", "head_sha")}
        todo |= {"state": "done", "state_at": now(), "done": done | {"session_id": self.session_id, "by": None}}
        return {"todo": dict(todo), "open_todos": self._open_todos()}

    def _todo_drop(self, params: Mapping[str, Any]) -> dict[str, Any]:
        raise Refused("rights_denied", "Only a person drops a to-do.")

    # -- what the trial asks ------------------------------------------------------------------------------------------

    def waiting(self) -> bool:
        """Something of the session has not ended (a legitimate wait of the hub's rule for an early stop)."""
        return any(not item.done.is_set() for item in self.operations)

    def owed(self) -> bool:
        """The platform still has something to tell the session: an operation that ended or goes on, a subagent."""
        return bool(self.unread) or any(not item.told for item in self.operations)

    def finished(self, deadline: float) -> tuple[str, str] | None:
        """What the platform wakes an idle main session for, once it has ended: `("subagent", session)` or
        `("operation", operation)`; None when the session waits for nothing. Each is named once."""
        with self._lock:
            child = next(iter(self.unread), None)
            if child is not None:
                del self.unread[child]
                return "subagent", child
        for item in self.operations:
            if item.told or item.waits_for_person:
                continue
            if item.done.wait(max(0.0, deadline - time.monotonic())):
                item.told = True
                return "operation", item.id
        return None

    def records(self, until: int | None = None) -> list[dict[str, Any]]:
        """The operations in their order (`until`: only the first ones), and between them the answers of subagents the
        session read, so a check sees what it started only after it had waited for a result."""
        with self._lock:
            found = [item.record() for item in self.operations[:until]]
            for at, read in reversed(self.reads):
                if until is None or at <= until:
                    found.insert(at, read)
        return found


PLAIN: dict[str, Callable[[Platform, Mapping[str, Any]], dict[str, Any]]] = {
    "person.request": Platform._person,
    "review.verdict": Platform._verdict,
    "subagent.instruct": Platform._instruct,
    "subagent.request": Platform._child,
    "subagent.stop": Platform._stop,
    "task.capture": Platform._capture,
    "task.complete": Platform._complete,
    "task.mode": Platform._mode,
    "task.set_title": Platform._title,
    "task.todo_add": Platform._todo_add,
    "task.todo_done": Platform._todo_done,
    "task.todo_drop": Platform._todo_drop,
    "task.todo_list": Platform._todo_list,
    "workvm.release": Platform._release,
    "workvm.request": Platform._vm,
}
"""The operations that need no repository."""


@dataclass(frozen=True)
class SkillReads:
    """The control process as `read_skill` calls it (`agent_guest.control_routes.skills.read`)."""

    base: str

    def call(self, op: str, args: Mapping[str, Any]) -> dict[str, Any]:
        skill, more = args["skill"], args["files_offset"]
        try:
            if skill is None:
                return {"result": skills.listing(self.base, args["offset"])}
            if more is not None:
                return {"result": skills.paths(self.base, skill, more)}
            path = skills.SKILL_FILE if args["path"] is None else args["path"]
            return {"result": skills.page(self.base, skill, path, args["offset"])}
        except skills.Unknown:
            return {"refused": "not_found"}


def subagent_answer(child: str, instruction: str, result: Mapping[str, Any]) -> dict[str, Any]:
    """The answer of a subagent the case scripts (`result`), as the tool gives it once its turn ended."""
    found = {"session_id": child, "finished_at": now(), "instruction_id": instruction}
    return found | dict(result) | {"state": "idle"}


def _state(operation: Operation) -> str:
    return operation.status if operation.status in FINAL else "executing"


def _printable(text: str) -> str:
    return "".join(char if " " <= char <= "~" else "?" for char in text)[:1024]
