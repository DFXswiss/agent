"""U-GST-sessions: the hosted orchestrator's main session has no lifetime (ADR-320 section 4, owner decision of
2026-12-19; guest change ORCHESTRATOR-LIFETIME).

A start whose limits name `runtime_unbounded` gets `RuntimeMaxSec=infinity` as the unit's last `RuntimeMaxSec` - at its
first start (before any pairing), after the pairing reload and after a resume -, and nothing else of the guest ends it
for elapsed time; every other start keeps `runtime_max_sec`, a subagent may not name it, and a stop still ends it."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.sandbox import unit as unit_names
from agent_guest.schema import SchemaSet
from tests.platform.guest.sessions.conftest import LIMITS, PARENT, RESUME, SESSION, FakeSystem, request

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
CONFIG = "/opt/agent-guest/mcp-orchestrator.json"
SENTENCE = "You are now the user's main orchestrator."
UNBOUNDED = {**LIMITS, "runtime_unbounded": True}
EIGHT_HOURS = 8 * 3600


def props(session_paths: sessions.Paths) -> list[str]:
    launch = json.loads(Path(session_paths.launch_dir, f"{SESSION}.json").read_text())
    argv: list[str] = launch["argv"]
    return [argv[i + 1] for i, arg in enumerate(argv) if arg == "-p"]


def runtime(session_paths: sessions.Paths) -> str:
    """The `RuntimeMaxSec` systemd applies: the last one of the property list."""
    return [prop for prop in props(session_paths) if prop.startswith("RuntimeMaxSec=")][-1]


def set_session(context: ControlContext, **changes: Any) -> None:
    current = context.state.session(SESSION)
    assert current is not None
    context.state.save_session(dataclasses.replace(current, **changes))


def test_the_request_contract_takes_the_field_only_as_true() -> None:
    schemas = SchemaSet(CONTRACTS)
    assert schemas.errors("guest/sessions-create.request.json", request(limits=UNBOUNDED)) == []
    assert schemas.errors("guest/sessions-create.request.json", request(limits={**LIMITS, "runtime_unbounded": False}))
    assert schemas.errors("guest/sessions-create.request.json", request()) == []


def test_the_first_start_before_any_pairing_has_no_lifetime(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    manager.create(request(limits=UNBOUNDED))
    assert manager.start(SESSION)
    assert runtime(session_paths) == "RuntimeMaxSec=infinity"
    found = props(session_paths)
    # the main sessions' default of `unit.properties` comes first and is replaced; every other bound stays
    assert found.index("RuntimeMaxSec=8h") < found.index("RuntimeMaxSec=infinity")
    assert found[-6:] == [
        "MemoryMax=4294967296",
        "MemorySwapMax=512M",
        "CPUQuota=200%",
        "TasksMax=256",
        "RuntimeMaxSec=infinity",
        "TimeoutStopSec=10s",
    ]
    text = Path(session_paths.harness_file(SESSION)).read_text()
    assert "256 tasks, no session lifetime" in text
    assert f"{EIGHT_HOURS} s" not in text


def test_a_main_session_without_the_field_keeps_its_runtime(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    manager.create(request())
    assert manager.start(SESSION)
    assert runtime(session_paths) == f"RuntimeMaxSec={EIGHT_HOURS}"
    assert "RuntimeMaxSec=infinity" not in props(session_paths)
    assert f"256 tasks, runtime {EIGHT_HOURS} s" in Path(session_paths.harness_file(SESSION)).read_text()


def test_a_subagent_may_not_name_the_field(manager: sessions.SessionManager, context: ControlContext) -> None:
    body = request(parent_session_id=PARENT, depth=1, limits={**UNBOUNDED, "runtime_max_sec": 1800})
    with pytest.raises(sessions.SessionError) as raised:
        manager.create(body)
    assert raised.value.code == "request_invalid"
    assert context.state.session(SESSION) is None


@pytest.mark.parametrize(
    ("limits", "kind", "expected"),
    [
        (UNBOUNDED, "main", "RuntimeMaxSec=infinity"),
        (UNBOUNDED, "subagent", f"RuntimeMaxSec={EIGHT_HOURS}"),  # never for a child, also past `_check`
        (LIMITS, "main", f"RuntimeMaxSec={EIGHT_HOURS}"),
        ({**LIMITS, "runtime_unbounded": False}, "main", f"RuntimeMaxSec={EIGHT_HOURS}"),
        ({**LIMITS, "runtime_unbounded": "true"}, "main", f"RuntimeMaxSec={EIGHT_HOURS}"),
    ],
)
def test_the_unit_runtime_of_a_start(limits: dict[str, Any], kind: str, expected: str) -> None:
    assert sessions.unit_runtime(limits, kind) == expected


def test_the_pairing_reload_keeps_no_lifetime(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    """The incident: the reload after the pairing relaunched the unit with `RuntimeMaxSec=8h`, which ended it 8 h
    later. The reload relaunches with the limits of the session's start."""
    manager.create(request(limits=UNBOUNDED))
    assert manager.start(SESSION)
    set_session(context, state="idle", claude_session_id=RESUME)
    assert manager.reload(SESSION, (CONFIG,), SENTENCE)
    assert CONFIG in json.loads(Path(session_paths.launch_dir, f"{SESSION}.json").read_text())["argv"]
    assert runtime(session_paths) == "RuntimeMaxSec=infinity"


def test_a_resume_takes_the_limits_of_its_request(
    manager: sessions.SessionManager, context: ControlContext, session_paths: sessions.Paths
) -> None:
    """A pause and the runner's resume (`POST /v1/sessions` again): the resumed unit has no lifetime while the request
    names it, and the main sessions' runtime when an older runner's request does not."""
    manager.create(request(limits=UNBOUNDED))
    assert manager.start(SESSION)
    set_session(context, state="idle", claude_session_id=RESUME)
    manager.stop(SESSION, "suspended")
    manager.create(request(limits=UNBOUNDED))
    assert manager.start(SESSION)
    assert runtime(session_paths) == "RuntimeMaxSec=infinity"
    set_session(context, state="idle", claude_session_id=RESUME)
    manager.stop(SESSION, "suspended")
    manager.create(request())
    assert manager.start(SESSION)
    assert runtime(session_paths) == f"RuntimeMaxSec={EIGHT_HOURS}"


def test_nothing_of_the_guest_ends_it_past_eight_hours_and_a_stop_still_does(
    manager: sessions.SessionManager, context: ControlContext, fake_system: FakeSystem
) -> None:
    """Time beyond the former 8 h boundary without waiting it: the watcher of a running agent looks at its status file
    and pane only, so a pass 9 h after the start keeps watching and the session keeps its state; an explicit stop
    still stops its unit."""
    manager.create(request(limits=UNBOUNDED))
    assert manager.start(SESSION)
    set_session(context, state="idle", claude_session_id=RESUME)
    running = manager._running[SESSION]
    later = running.started + EIGHT_HOURS + 3600
    manager.monotonic = lambda: later
    assert manager._watch_pass(SESSION, running) is not None
    assert manager._running.get(SESSION) is running
    found = context.state.session(SESSION)
    assert found is not None
    assert found.state == "idle"
    assert unit_names.UNIT_PREFIX + SESSION not in fake_system.stopped
    manager.stop(SESSION, "stopped")
    assert unit_names.UNIT_PREFIX + SESSION in fake_system.stopped
