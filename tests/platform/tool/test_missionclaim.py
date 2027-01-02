"""`mission claim`, `lead`, `watch` and `passes` (`agent_platform.missionclaim`) against a hub double: the
requests each command sends, the name a session declares, who a handover names, and the hub's refusal with its holder
and end."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_platform import missionclaim, relay
from agent_platform.errors import PlatformError
from agent_platform.hub import refused as refused_by_hub
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, Request, User

PATH = "/v1/me/orchestration"
UNTIL = "2026-12-28T10:00:00.000Z"
TASK = uuid7()
OTHER = {"agent_id": uuid7(), "name": "release-lead"}
LEAD = {"target": {"task_id": TASK}, "holder": OTHER, "since": UNTIL, "until": UNTIL, "way": "set", "own": False}
READ = {
    "caller": {"agent_id": uuid7(), "name": "orchestrator"},
    "claim": None,
    "leads": [LEAD],
    "leads_cut": False,
    "watched": [{"task_id": TASK, "since": UNTIL}],
    "watched_cut": False,
}

PASSES = {
    "state": "stopped",
    "reason": "model_quota_exhausted",
    "until": UNTIL,
    "next_at": UNTIL,
    "holder": {"agent_id": None, "name": "hosted"},
    "paused_at": None,
    "interval_seconds": 600,
    "events": 2,
    "open": None,
    "last": {"pass_id": uuid7(), "cause": "event", "at": UNTIL, "session_id": uuid7()},
}


class Double:
    """The hub's routes: it keeps every body and the name each request declared."""

    def __init__(self, hub: HubFake, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hub = hub
        self.answer: tuple[int, Any] = (200, {"ok": True})
        self.read: tuple[int, Any] = (200, READ)
        self.passes: tuple[int, Any] = (200, PASSES)
        self.queries: list[dict[str, str]] = []
        self.names: list[str | None] = []
        handle = hub.handle

        def seen(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
            if target.startswith(PATH):
                self.names.append(headers.get("Agent-Lead"))
            return handle(method, target, headers, raw)

        monkeypatch.setattr(hub, "handle", seen)
        hub.add_route("GET", PATH, self._read)
        hub.add_route("GET", f"{PATH}/passes", lambda request, body: self.passes)
        for part in ("claim", "leads", "watched", "passes"):
            hub.add_route("POST", f"{PATH}/{part}", lambda request, body: self.answer)

    def _read(self, request: Request, body: Any) -> tuple[int, Any]:
        self.queries.append(request.query)
        return self.read

    def sent(self) -> tuple[str, Any]:
        last = next(r for r in reversed(self.hub.requests) if r.path.startswith(PATH))
        return last.path.removeprefix(PATH), json.loads(last.raw)


@pytest.fixture
def double(hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> Double:
    return Double(hub, monkeypatch)


def ran(tool: Tool, *argv: str, **options: Any) -> dict[str, Any]:
    code, answer = tool.run("mission", *argv, **options)
    assert code == 0, answer
    return answer


def test_the_claim_commands(tool: Tool, double: Double) -> None:
    for action in ("take", "renew", "release"):
        ran(tool, "claim", action, "--as", "orchestrator")
        assert double.sent() == ("/claim", {"action": action})
    ran(tool, "claim", "take", "--as", "orchestrator", "--minutes", "20")
    assert double.sent() == ("/claim", {"action": "take", "seconds": 1200})
    ran(tool, "claim", "handover", "--as", "orchestrator", "--to", "hosted")
    assert double.sent() == ("/claim", {"action": "handover", "to": {"name": "hosted"}})
    assert ran(tool, "claim", "show")["claim"] is None


def test_a_handover_names_a_session_of_this_or_of_another_computer(tool: Tool, double: Double) -> None:
    own = json.loads((tool.home / "state.json").read_text())["agent_id"]
    ran(tool, "claim", "handover", "--as", "orchestrator", "--to", "night")
    assert double.sent()[1]["to"] == {"agent_id": own, "name": "night"}
    ran(tool, "claim", "handover", "--as", "orchestrator", "--to", "night", "--to-agent", OTHER["agent_id"])
    assert double.sent()[1]["to"] == {"agent_id": OTHER["agent_id"], "name": "night"}
    for wrong in (("--to", "Not A Name"), ("--to", "hosted", "--to-agent", OTHER["agent_id"])):
        code, answer = tool.run("mission", "claim", "handover", "--as", "orchestrator", *wrong)
        assert (code != 0, answer["error"]) == (True, "invalid_argument")


def test_the_lead_commands(tool: Tool, double: Double) -> None:
    before = datetime.now(UTC)
    ran(tool, "lead", "set", "--as", "release-lead", "--task", TASK)
    path, body = double.sent()
    until = parse_time(body.pop("until"))
    assert (path, body) == ("/leads", {"action": "set", "target": {"task_id": TASK}, "force": False})
    assert timedelta(hours=23, minutes=59) < until - before < timedelta(hours=24, minutes=1)
    ran(tool, "lead", "set", "--as", "a", "--pr", "DFXswiss/agent#7", "--until", UNTIL, "--force")
    pull = {"repo": "DFXswiss/agent", "number": 7}
    assert double.sent()[1] == {"action": "set", "target": pull, "until": UNTIL, "force": True}
    ran(tool, "lead", "handover", "--as", "a", "--pr", "DFXswiss/agent#7", "--to", "hosted")
    assert double.sent()[1] == {"action": "handover", "target": pull, "to": {"name": "hosted"}, "force": False}
    ran(tool, "lead", "end", "--as", "a", "--task", TASK)
    assert double.sent()[1] == {"action": "end", "target": {"task_id": TASK}, "force": False}
    assert ran(tool, "lead", "list")["leads"] == [LEAD]
    ran(tool, "lead", "list", "--pr", "DFXswiss/agent#7")
    assert double.queries[-1] == {"repo": "DFXswiss/agent", "number": "7"}
    for wrong in (("--task", TASK, "--hours", "0"), ("--task", TASK, "--pr", "a/b#1"), ()):
        assert tool.run("mission", "lead", "set", "--as", "a", *wrong)[1]["error"] == "invalid_argument"


def test_the_watch_commands(tool: Tool, double: Double) -> None:
    for action in ("add", "remove"):
        ran(tool, "watch", action, "--task", TASK)
        assert double.sent() == ("/watched", {"action": action, "task_id": TASK})
    assert ran(tool, "watch", "list")["watched"] == READ["watched"]


def test_the_passes_commands(tool: Tool, double: Double) -> None:
    shown = ran(tool, "passes", "show")
    assert {name: shown[name] for name in PASSES} == PASSES  # the state, its reason, the last and the next pass
    double.answer = (200, PASSES | {"state": "paused"})
    for action in ("pause", "resume"):
        assert ran(tool, "passes", action)["state"] == "paused"
        assert double.sent() == ("/passes", {"action": action})
    double.answer = (409, {"error": "conflict", "detail": {"reason": "no_orchestrator"}})
    code, answer = tool.run("mission", "passes", "pause")
    assert (code != 0, answer["error"], answer["reason"]) == (True, "hub_refused", "no_orchestrator")


def test_a_session_declares_its_name_with_every_request(tool: Tool, double: Double) -> None:
    ran(tool, "claim", "show")
    ran(tool, "claim", "show", "--as", "orchestrator")
    ran(tool, "claim", "show", env={missionclaim.LEAD_ENV: "night"})
    ran(tool, "claim", "show", "--as", "orchestrator", env={missionclaim.LEAD_ENV: "night"})
    assert double.names == [None, "orchestrator", "night", "orchestrator"]
    for wrong in ("hosted", "Not A Name", "x" * 33):
        answer = tool.run("mission", "claim", "show", "--as", wrong)[1]
        assert (answer["error"], answer["reason"]) == ("invalid_argument", "lead_name_invalid")


def test_a_refusal_names_who_leads_until_when_and_the_next_step(tool: Tool, double: Double) -> None:
    double.answer = (409, {"error": "conflict", "detail": {"reason": "led_by_other", "holder": OTHER, "until": UNTIL}})
    code, answer = tool.run("mission", "lead", "end", "--as", "orchestrator", "--task", TASK)
    assert code != 0
    assert (answer["error"], answer["reason"], answer["holder"], answer["until"]) == (
        "hub_refused",
        "led_by_other",
        OTHER,
        UNTIL,
    )
    assert "leave it alone" in answer["next"]


class Stub:
    """An account whose hub answers the read of the leads."""

    def __init__(self, lead: str | None, answer: Any = READ) -> None:
        self.client = self
        self.lead = lead
        self.answer = answer
        self.asked: list[str] = []

    def call(self, _method: str, path: str) -> Any:
        self.asked.append(path)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_the_lead_of_a_pull_request_concerns_a_named_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    unnamed, named = Stub(None), Stub("orchestrator")
    assert missionclaim.lead_of_pull(unnamed, "a/b", 1) is None  # type: ignore[arg-type]
    assert unnamed.asked == []
    assert missionclaim.lead_of_pull(named, "a/b", 1) == LEAD  # type: ignore[arg-type]
    own = Stub("orchestrator", {**READ, "leads": [{**LEAD, "own": True}]})
    assert missionclaim.lead_of_pull(own, "a/b", 1) is None  # type: ignore[arg-type]
    # an agent with full access is held back by no lead (ADR-5431); one the hub does not name so is, as before
    full = Stub("orchestrator", {**READ, "full_access": True})
    assert missionclaim.lead_of_pull(full, "a/b", 1) is None  # type: ignore[arg-type]
    for other in (False, None, "true", 1):
        limited = Stub("orchestrator", {**READ, "full_access": other})
        assert missionclaim.lead_of_pull(limited, "a/b", 1) == LEAD  # type: ignore[arg-type]
    # in the hosted session the hub names the caller; it refuses the read to any other session, which no lead holds back
    monkeypatch.setattr(relay, "relay_path", lambda: "/run/relay")
    assert missionclaim.lead_of_pull(Stub(None), "a/b", 1) == LEAD  # type: ignore[arg-type]
    for code, status in (("mode_needs_instruction", 403), ("not_found", 404)):
        refused = Stub(None, refused_by_hub(code, status))
        assert missionclaim.lead_of_pull(refused, "a/b", 1) is None  # type: ignore[arg-type]
        assert len(refused.asked) == 1
    with pytest.raises(PlatformError):
        missionclaim.lead_of_pull(Stub(None, refused_by_hub("internal", 500)), "a/b", 1)  # type: ignore[arg-type]


def test_the_commands_run_in_the_hosted_session_as_well() -> None:
    for argv in (
        ["mission", "claim", "take"],
        ["mission", "lead", "set", "--task", TASK],
        ["mission", "watch", "add", "--task", TASK],
        ["mission", "passes", "pause"],
    ):
        assert relay.refused_in_session(argv) is False
