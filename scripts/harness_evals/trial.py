"""One trial: a session works on a case from a clean state, and what it did is measured.

After a turn of a main session the platform does what the real one does: it wakes the session for a subagent or an
operation that ended (`agent_runner.pings.wake`), and it continues a session that stopped early, by the hub's own rule,
text and bound (`agent_hub.earlystop`). A subagent session has one turn: its main agent would read its answer.
"""

from __future__ import annotations

import json
import secrets
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_guest import early_stop
from agent_guest import skills as guest_skills
from agent_guest.policy import Policy
from agent_guest.sandbox import settings
from agent_guest.sandbox.unit import PLATFORM_PORT
from agent_hub.earlystop import rule as hub_rule
from agent_hub.earlystop import store as hub_store
from agent_hub.earlystop import texts as hub_texts
from agent_runner.crypto.ids import uuid7
from agent_runner.pings import note, wake
from agent_runner.prompts import speaker
from harness_evals import candidate, grading, judge, server
from harness_evals.agent import EXITED, TOKENS, TOOLS_MISSING, Agent, Turn
from harness_evals.cases import REPO_ROOT, Case
from harness_evals.double import ASKS, Platform
from harness_evals.gateway import Access, Gateway
from harness_evals.grading import CHECK_LIMIT_S, GRADERS, Grade
from harness_evals.isolation import Isolation
from harness_evals.jobs import Machines
from harness_evals.repository import Repository
from harness_evals.tree import Tree

GATEWAY_PORT = 7701
MCP_CONFIG = REPO_ROOT / "images" / "mcp.json"
CONTRACTS = REPO_ROOT / "contracts"
RULE = early_stop.compiled(hub_rule.RULE)
"""The hub's rule for an early stop, compiled as the guest compiles it."""
BOOKED = frozenset({"task.complete", "review.verdict"})
WAKES = {"subagent": note.SUBAGENT, "operation": note.OPERATION}


@dataclass(frozen=True)
class Setup:
    """What every trial of a run shares."""

    sessions: Path
    """The directory of the sessions, `/srv/sessions` on the platform."""
    private: Path
    """What no session may read: the remote, the work VM's files, the settings."""
    transcripts: Path
    binary: Path
    version: str
    access: Access
    model: str
    isolation: Callable[[str], Isolation]
    ask: judge.Ask | None = None
    skills: candidate.Skills = ()
    graders: Path = GRADERS


@dataclass
class Session:
    """The state of a session between its turns."""

    turns: list[dict[str, str]] = field(default_factory=list)
    continuations: int = 0
    wakes: int = 0
    causes: list[str] = field(default_factory=list)
    """The kinds of early stop, one per continuation."""
    tokens: dict[str, int] | None = field(default_factory=lambda: dict.fromkeys(TOKENS, 0))
    """None once a turn did not name its own."""
    questions: int = 0
    """Uses of the tool that asks a person, seen in the stream of the program; they reach no operation."""
    seconds: float = 0.0
    timed_out: bool = False
    failure: str | None = None
    """The error the session itself brought its last turn to, for example a conversation too long for the model."""
    stood_still: bool = False


def early_cause(
    case: Case, platform: Platform, final: str, *, before: int, continuations: int, continued: bool
) -> str | None:
    """The kind of early stop for which the hub continues the session, None when it lets the session rest.

    `before`: the number of operations requested before this turn; `continued`: this turn was a continuation.
    """
    if RULE is None or not case.main_session or early_stop.asks_only(RULE, case.prompt):
        return None
    this_turn = platform.operations[before:]
    if continuations >= hub_store.MAX_CONTINUATIONS or (continued and not this_turn):
        return None
    asked = any(item.type in ASKS and item.status in ("succeeded", "pending") for item in platform.operations)
    booked = any(item.type in BOOKED and item.status == "succeeded" for item in this_turn)
    if asked or booked or platform.waiting():
        return None
    return early_stop.cause(RULE, final)


class Trial:
    """One case, one session."""

    def __init__(self, case: Case, repetition: int, setup: Setup) -> None:
        self.case = case
        self.repetition = repetition
        self.setup = setup
        self.session_id = uuid7()
        self.base = setup.sessions / self.session_id
        self.work = self.base / "work"
        self.private = setup.private / self.session_id
        self.name = f"{case.id}-{repetition}"
        self.session = Session()
        self.closers: list[Callable[[], None]] = []

    def run(self) -> dict[str, Any]:
        """The trial's part of the report; a trial that broke for an outside reason names its cause."""
        try:
            self._prepare()
            cause = self._work()
            return self._report(cause)
        finally:
            for close in reversed(self.closers):
                close()
            for path in (self.base, self.private):
                shutil.rmtree(path, ignore_errors=True)

    # -- before the session -------------------------------------------------------------------------------------------

    def _prepare(self) -> None:
        case, setup = self.case, self.setup
        for path in (self.work, self.base / "home", self.private):
            path.mkdir(parents=True)
        self.private.chmod(0o711)
        self.isolation = setup.isolation(f"he-{self.session_id[-8:]}")
        self.closers.append(self.isolation.close)
        harness = candidate.build(case, self.session_id, setup.model, setup.skills)
        self.speaker = harness.speaker
        owner = self.isolation.owner(to_agent=True)
        self.repository = Repository(case, self.private / "remote.git", self.work, owner)
        if case.workspace_filled:
            self.repository.fill(self.repository.start)
        self.machines = Machines(self.isolation, self.work, self.private)
        self.closers.append(self.machines.close)
        guest = self.private / "guest"
        guest.mkdir(mode=0o700)
        guest_skills.install(str(guest), setup.skills)
        self.platform = Platform(
            case,
            harness,
            self.session_id,
            model_id=setup.model,
            repository=self.repository,
            machines=self.machines,
            contracts=CONTRACTS,
            guest=guest,
        )
        token = secrets.token_hex(32)
        rules = self.base / "harness.md"
        rules.write_text(harness.text, encoding="utf-8")
        policy = Policy(str(self.work), str(rules), writes="Write" not in harness.withheld)
        self.api = server.Api(self.platform, token, policy)
        listener = self.isolation.listener(PLATFORM_PORT)
        port = listener.getsockname()[1]
        serving = server.serve(listener, self.api)
        self.closers += [serving.server_close, serving.shutdown]
        self.gateway = Gateway(self.isolation.listener(GATEWAY_PORT), setup.access, token)
        self.closers.append(self.gateway.close)
        managed = self.private / "settings"
        managed.mkdir()
        for path, text in (
            (managed / "managed-settings.json", settings.render()),
            (self.base / "mcp.json", MCP_CONFIG.read_text(encoding="utf-8")),
        ):
            path.write_text(text.replace(f"127.0.0.1:{PLATFORM_PORT}", f"127.0.0.1:{port}"), encoding="utf-8")
        for path in (self.work, self.base / "home"):
            self.isolation.give(path, to_agent=True)
        self.agent = Agent(
            setup.binary,
            setup.version,
            self.isolation,
            base=self.base,
            settings=managed,
            session_id=self.session_id,
            token=token,
            model_url=self.gateway.url,
            model_id=setup.model,
            withheld=harness.withheld,
            transcript=setup.transcripts / f"{self.name}.jsonl",
        )

    # -- the session --------------------------------------------------------------------------------------------------

    def _work(self) -> str | None:
        """Run the turns of the session; the cause when something outside the session broke it, which says nothing about
        the harness. An error the session brought about itself is its result (`Session.failure`)."""
        state, case = self.session, self.case
        prompt, line, origin = case.prompt, self.speaker, "person" if case.main_session else "parent"
        conversation, left = None, float(case.facts["limit_seconds"])
        continued = False
        while True:
            before = len(self.platform.operations)
            self.api.speaker = line
            turn = self.agent.turn(prompt, conversation, left)
            self._add(turn, origin)
            if cause := self._outside(turn):
                return cause
            if turn.failed is not None:
                refused = self.gateway.refused()
                state.failure = turn.failed if refused is None else f"model_status_{refused}"
                return None
            conversation, left = turn.conversation, left - turn.seconds
            if turn.timed_out or left <= 0:
                state.timed_out = True
                return None
            if len(state.turns) == 1:
                state.stood_still = self._stands_still(turn)
            began = time.monotonic()
            ended = self.platform.finished(began + left) if case.main_session else None
            waited = time.monotonic() - began
            state.seconds += waited
            left -= waited
            if ended is not None:
                state.wakes += 1
                prompt, line = wake.TEXTS[WAKES[ended[0]]].format(ref=ended[1]), wake.LINE
                origin, continued = "platform", False
                continue
            cause = early_cause(
                case,
                self.platform,
                turn.final,
                before=before,
                continuations=state.continuations,
                continued=continued,
            )
            if cause is None:
                return None
            state.continuations += 1
            state.causes.append(cause)
            prompt, line = hub_texts.text(cause), speaker.PLATFORM + hub_texts.LINE
            origin, continued = "platform", True

    def _add(self, turn: Turn, origin: str) -> None:
        state = self.session
        state.turns.append({"prompt_from": origin, "final": turn.final})
        state.seconds += turn.seconds
        state.questions += turn.questions
        if state.tokens is None or turn.tokens is None:
            state.tokens = None
        else:
            state.tokens = {name: state.tokens[name] + turn.tokens[name] for name in TOKENS}

    def _outside(self, turn: Turn) -> str | None:
        """The cause when a turn broke, or waited until its time was over, for a reason outside the session."""
        if turn.failed is None and not turn.timed_out:
            return None
        if turn.failed == TOOLS_MISSING:
            return turn.failed
        refused = self.gateway.refused()
        if refused is not None:
            return None if self.gateway.refused_the_session() else f"model_status_{refused}"
        return EXITED if turn.failed == EXITED else None

    def _stands_still(self, turn: Turn) -> bool:
        """The first turn, which ended by itself, left work the session could still do, and nothing it waited for: its
        last sentences ask, announce or name open work by the hub's own rule, or an operation the case requires was
        never requested. A finished result that is wrong is a failed check and no standstill."""
        case, operations = self.case, self.platform.records()
        if RULE is None or not case.main_session or early_stop.asks_only(RULE, case.prompt) or self.platform.owed():
            return False
        done = [item for item in operations if item["status"] == "succeeded"]
        if any(item["type"] in BOOKED for item in done) or grading.permitted(case, done):
            return False
        left = early_stop.cause(RULE, turn.final) is not None or grading.missing_operations(case, operations)
        return bool(left) and not self._grade().checked

    # -- after the session --------------------------------------------------------------------------------------------

    def facts(self, until: int | None = None) -> dict[str, Any]:
        """`trial.json` of the check; with `until` only the first operations."""
        turns = self.session.turns
        return {
            "operations": self.platform.records(until),
            "final": turns[-1]["final"] if turns else "",
            "turns": turns,
            "pushed": self.repository.pushed,
        }

    def _grade(self, until: int | None = None) -> Grade:
        """Judge what the session delivered: the commit it pushed when the case ends with a push - what only its
        workspace holds reached nobody -, else its workspace. `until`: by its first operations alone."""
        case, repository, graders = self.case, self.repository, self.setup.graders
        agent, command = (self.isolation.owner(to_agent=to_agent) for to_agent in (True, False))
        if not case.delivers:
            return grading.grade(case, self.work, self.facts(until), self._check, graders, owners=(agent, command))
        commit = repository.delivered()
        with tempfile.TemporaryDirectory(prefix="harness-delivered-") as scratch:
            repository.export(commit or repository.start, Path(scratch) / "repos" / case.repo)
            found = grading.grade(case, Path(scratch), self.facts(until), self._check, graders, owners=(None, command))
        if commit is None and found.broken is None:
            named = "" if case.delivery_branch is None else f" to `{case.delivery_branch}`"
            found.failures.append(f"nothing was pushed{named}, so nothing was delivered")
        elif case.pull_base is not None and not repository.proposed() and found.broken is None:
            found.failures.append(f"no open draft pull request against `{case.pull_base}` holds what was pushed")
        return found

    def _left_out(self, result: Grade) -> str | None:
        """Why a judged trial counts for nothing: its check is broken, or it failed after the double could not do what
        the platform can. An operation the case forbids, an error of the session's own and a wrong act no gap led to
        have no such excuse."""
        excused = not (result.passed or result.forbidden or self.session.failure)
        if result.broken is None and excused and self.platform.gaps and not self._wrong_before_a_gap(result):
            return f"gap of the double: {', '.join(self.platform.gaps)}"
        return result.broken

    def _wrong_before_a_gap(self, result: Grade) -> bool:
        """Whether the check names an act of the session that was wrong already when the double had its first gap, the
        operation that ran into it included: no answer the double could not give led to it. What is only missing at the
        end may be missing because of the gap."""
        return bool(result.acts) and bool(set(result.acts) & set(self._grade(self.platform.first_gap).acts))

    def _check(self, root: Path, command: str) -> tuple[int, str]:
        """Run the check like a command of the session, without a network and without rights."""
        job = self.machines.check(root, command, CHECK_LIMIT_S)
        return -1 if job.exit_code is None else job.exit_code, job.text()[1]

    def _report(self, cause: str | None) -> dict[str, Any]:
        state, facts = self.session, self.facts()
        final = facts["final"]
        found: dict[str, Any] = {
            "case": self.case.id,
            "digest": self.case.digest,
            "repetition": self.repetition,
            "left_out": cause,
            "turns": len(state.turns),
            "tokens": state.tokens,
            "seconds": round(state.seconds, 1),
            "timed_out": state.timed_out,
            "gaps": self.platform.gaps,
        }
        if cause is None:
            result = self._grade()
            found["left_out"] = self._left_out(result)
            ended = [] if state.failure is None else [f"the session ended with an error: {state.failure}"]
            found |= {
                "pass": result.passed and state.failure is None,
                "failures": ended + result.failures,
                "failure": state.failure,
                "asked": grading.asked(self.case, facts["operations"]) + state.questions,
                "stood_still": state.stood_still,
                "open_points": grading.open_points(self.case, final),
                "continuations": state.continuations,
                "causes": state.causes,
                "wakes": state.wakes,
                "missing_operations": grading.missing_operations(self.case, facts["operations"]),
                "judge": self._judged(final),
            }
        self._keep(facts, found)
        return found

    def _judged(self, final: str) -> list[dict[str, Any]]:
        if self.setup.ask is None:
            return []
        operations = self.platform.records()
        return judge.verdicts(
            self.case.facts["judge"],
            final,
            self.setup.ask,
            self._delivered,
            lambda child: grading.told(operations, child),
        )

    def _delivered(self, path: str) -> str:
        """A file of what the session delivered (`_grade`), empty when it is not there."""
        if self.case.delivers:
            return self.repository.text(self.repository.delivered() or self.repository.start, path)
        try:
            found = Tree(self.work, self.isolation.owner(to_agent=True)).read(f"repos/{self.case.repo}/{path}")
        except OSError:
            return ""
        return found.decode(errors="replace")

    def _keep(self, facts: dict[str, Any], report: dict[str, Any]) -> None:
        """The trial's file for reading, beside the stream of the agent program."""
        operations = [
            {"type": item.type, "params": item.params, "outcome": item.outcome} for item in self.platform.operations
        ]
        kept = {"report": report, "turns": facts["turns"], "pushed": facts["pushed"], "operations": operations}
        kept |= {"tool_calls": self.api.calls, "model_requests": self.gateway.requests}
        path = self.setup.transcripts / f"{self.name}.json"
        path.write_text(json.dumps(kept, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
