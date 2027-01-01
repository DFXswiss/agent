"""A hub that refuses the n-th write of a command, for `test_refusal_guard.py` (ADR-4749, 11-agent-access.md section
8.4: no command answers success when a part of its effect was refused).

- `Wire` answers every request of the tool in the process, with the routes of the hub fake (`hubfake.py`): no socket and
  no signature, because neither is under test here. It counts the writes of a run and refuses the one its `Fault` names,
  and from then on every request with the same method and path: a command that only tries again gets no further, and one
  that goes on without the refused part has to say so. With `alone` it refuses this one request, so the further items of
  a loop on the same path succeed: the one that was refused has to be named all the same.
- `World` is the account the commands run on: a person's paired agent with a private organization and an organization
  with a workgroup, a second member, a device, tasks and what the commands name. `World.run` runs one command on the
  world as it was built: the fake's state and the computer's files are put back before every run, so no command changes
  what the next one finds, and a wait costs no time (`Clock`). A command that needs more than this account names, such
  as an owed rotation, gets it from its preparation (`World.prepared`, `refusal_preparations.py`).
"""

from __future__ import annotations

import collections
import contextlib
import copy
import dataclasses
import io
import json
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import pytest

from agent_platform import claude, cli, coordinatorfigures, hub, state
from agent_platform.errors import PlatformError
from agent_runner.sync.codes import HUB_ERROR_CODES
from agent_runner.sync.http import encode_body

from .conftest import Tool, make_tool, pair_user
from .hubfake import HubFake, User
from .teams import grant_platform_access

Json = dict[str, Any]
READS = ("GET", "HEAD")
LOOKUPS = ("/v1/invites/lookup",)
"""A `POST` that only reads: it carries a code in its body instead of its path and changes nothing at the hub."""
REASON = "refused_by_the_guard"
CONFLICT = 409


class Fault(NamedTuple):
    """The refusal of the `number`-th write of a run; `alone`: of this request only, so the other items of a loop
    succeed, and a repetition with the same body is refused again."""

    number: int
    status: int = 403
    code: str = "forbidden"
    alone: bool = False


class Wire:
    """The tool's requests, answered in the process (module docstring)."""

    def __init__(self, fake: HubFake) -> None:
        self.fake = fake
        self.fault: Fault | None = None
        self.writes: list[tuple[str, str]] = []
        self.refused: tuple[str, str] | None = None
        self.missing: list[tuple[str, str]] = []
        """The requests the fake has no route for."""

    def begin(self, fault: Fault | None) -> None:
        self.fault, self.writes, self.refused, self.missing = fault, [], None, []
        self.body: object = None

    def _faulted(self, method: str, path: str, body: object) -> bool:
        if method in READS or path in LOOKUPS:
            return False
        self.writes.append((method, path))
        if self.fault is None:
            return False
        if self.refused is None and len(self.writes) == self.fault.number:
            self.refused, self.body = (method, path), copy.deepcopy(body)
        return self.refused == (method, path) and (not self.fault.alone or body == self.body)

    def answer(self, agent: str | None, method: str, target: str, body: object | None) -> Json:
        path = urlsplit(target).path
        if self._faulted(method, path, body):
            assert self.fault is not None
            raise hub.refused(self.fault.code, self.fault.status, None, {"reason": REASON})
        headers = {} if agent is None else {"Agent-Key": agent, "Agent-Nonce": "", "Agent-Time": ""}
        raw = b"" if body is None else encode_body(body)
        status, answer, *_rest = self.fake.handle(method, target, headers, raw)
        if status == 404 and answer == {"error": "not_found"}:
            self.missing.append((method, path))
        if status >= 400:
            code = answer.get("error") if isinstance(answer, dict) else None
            if code in ("key_revoked", "key_unknown"):
                raise PlatformError("agent_revoked" if code == "key_revoked" else "not_paired")
            if code not in HUB_ERROR_CODES:
                raise PlatformError("hub_refused", reason="response_invalid", status=status)
            raise hub.refused(str(code), status, None, answer.get("detail"))
        found: Json = json.loads(json.dumps(answer))  # the tool never holds an object of the fake
        return found


class Clock:
    """Time that a wait moves by itself: a command that waits for a device or for a person ends at its own limit."""

    def __init__(self) -> None:
        self.ahead = 0.0
        self.real, self.real_wall = time.monotonic, time.time

    def sleep(self, seconds: float) -> None:
        self.ahead += max(seconds, 0.001)

    def monotonic(self) -> float:
        return self.real() + self.ahead

    def time(self) -> float:
        return self.real_wall() + self.ahead


CONTAINERS = (dict, list, set, collections.deque)
FAKES = HubFake.__module__.rpartition(".")[0] + "."
"""The package of the hub fake, whose name depends on how pytest imports it."""


class Snapshot:
    """The state of the hub fake at one moment, put back in place: every container and every object of the fake that is
    reachable from it keeps its identity (the routes of `fakes/` hold some of them in closures), only its content is
    set back. Values that never change (keys, texts, verified logs) are shared."""

    def __init__(self, root: object) -> None:
        self.held: list[tuple[Any, Any]] = []
        seen: set[int] = set()
        todo: list[object] = [root]
        while todo:
            found = todo.pop()
            if id(found) in seen or isinstance(found, threading.Thread | type):
                continue
            seen.add(id(found))
            if isinstance(found, CONTAINERS):
                self.held.append((found, found.copy()))
                todo += [*found.keys(), *found.values()] if isinstance(found, dict) else list(found)
            elif callable(found) and hasattr(found, "__closure__"):
                todo += [getattr(found, "__self__", None), *(cell.cell_contents for cell in found.__closure__ or ())]
            elif isinstance(found, tuple):
                todo += list(found)
            elif type(found).__module__.startswith(FAKES) and hasattr(found, "__dict__"):
                self.held.append((found.__dict__, dict(found.__dict__)))
                todo += list(found.__dict__.values())

    def restore(self) -> None:
        for found, content in self.held:
            found.clear()
            if isinstance(found, dict | set):
                found.update(content)
            else:
                found.extend(content)


class Start(NamedTuple):
    """The state a run starts from: the fake's, and the files of both computers below `files`."""

    snapshot: Snapshot
    files: Path


class Terminal(io.StringIO):
    """A standard input on which a person answers."""

    def isatty(self) -> bool:
        return True


@dataclasses.dataclass
class Run:
    code: int
    document: Json
    writes: list[tuple[str, str]]
    refused: tuple[str, str] | None
    missing: list[tuple[str, str]]


class World:
    """The account the commands run on (module docstring)."""

    def __init__(self, root: Path, fake: HubFake) -> None:
        self.fake, self.wire, self.clock = fake, Wire(fake), Clock()
        self.tool: Tool = make_tool(root / "ada")
        self.ada: User = fake.add_user(anchor="certify")
        pair_user(self.tool, fake, self.ada)
        # both pairings wait for a real server, so they are over before `installed` puts the waits on the clock
        self.second_tool = make_tool(root / "bob")
        self.bob: User = fake.add_user(display_name="Bob", anchor="certify")
        pair_user(self.second_tool, fake, self.bob)
        self.kept = root / "kept"
        self.values: dict[str, str] = {}
        self.terminal = False
        """The standard input of the runs says that it is a terminal."""

    def keep(self) -> None:
        """The world is built: from here on every run starts from this state."""
        self.start = self._start("built")
        assert any(found is self.fake.__dict__ for found, _content in self.start.snapshot.held), FAKES

    def _start(self, name: str) -> Start:
        """The state of now as the start of the next runs."""
        files = self.kept / name
        for tool in (self.tool, self.second_tool):
            shutil.copytree(tool.root, files / tool.root.name)
        return Start(Snapshot(self.fake), files)

    def _put_back(self) -> None:
        self.start.snapshot.restore()
        for tool in (self.tool, self.second_tool):
            shutil.rmtree(tool.root)
            shutil.copytree(self.start.files / tool.root.name, tool.root)
        self.clock.ahead = 0.0

    @contextlib.contextmanager
    def prepared(self, preparation: Callable[[World], dict[str, str]] | None) -> Iterator[None]:
        """The runs within start from the world with what `preparation` adds to it, whose answer joins `values`; the
        world is as it was built afterwards."""
        if preparation is None:
            yield
            return
        built, values = self.start, self.values
        self._put_back()
        self.wire.begin(None)
        try:
            self.values = {**values, **preparation(self)}
            self.start = self._start("prepared")
            yield
        finally:
            self.start, self.values, self.terminal = built, values, False
            shutil.rmtree(self.kept / "prepared", ignore_errors=True)
            self._put_back()

    def run(self, argv: list[str], stdin: str = "", fault: Fault | None = None) -> Run:
        self._put_back()
        self.wire.begin(fault)
        with pytest.MonkeyPatch.context() as patch:
            if self.terminal:
                patch.setattr(io, "StringIO", Terminal)
            code, document = self.tool.run(*argv, stdin=stdin)
        return Run(code, document, self.wire.writes, self.wire.refused, self.wire.missing)

    def refusals(self, argv: list[str], stdin: str = "", status: int = 403, code: str = "forbidden") -> Iterator[Run]:
        """The runs of one command with its first, its second, … write refused, until every write was refused once.
        Where a run sends several writes to one path, each of them is refused alone as well, as `403 forbidden`: after
        a conflict a success may be the same write, built again."""
        number = 1
        while (found := self.run(argv, stdin, Fault(number, status, code))).refused is not None:
            yield found
            number += 1
        if status == CONFLICT:
            return
        for place, write in enumerate(found.writes, start=1):
            if found.writes.count(write) > 1:
                yield self.run(argv, stdin, Fault(place, status, code, alone=True))


def ran(tool: Tool, *argv: str, stdin: str = "") -> Json:
    code, document = tool.run(*argv, stdin=stdin)
    assert code == 0, (argv, document)
    return document


def seeded(world: World) -> World:
    """What the commands name, made by the commands themselves where the tool has one."""
    fake, ada, bob = world.fake, world.tool, world.second_tool
    fake.features = dict.fromkeys(FEATURES, True)
    fake.add_route("PUT", r"/v1/workgroups/(?P<wg>[^/]+)/merge-constraints", lambda _request, _body, wg: (200, {}))
    private = next(org.id for org in fake.orgs.values() if org.private)
    org = str(ran(ada, "org", "create", "--session-vm-cpus", "4", "--name", "Acme")["org_id"])
    wg = str(ran(ada, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    grant_platform_access(fake, org)
    device, seq = fake.certify_device()
    fake.candidates[wg] = [{"device_id": device, "platform_seq": seq}]
    ran(ada, "device", "assign", "--wg", wg)
    created = ran(ada, "task", "create", "--wg", wg, "--text", "Fix the login bug")
    task, session = str(created["task_id"]), str(created["session_id"])
    captured = str(ran(ada, "task", "capture", "--wg", wg, "--title", "Build the app")["task_id"])
    invited = ran(ada, "org", "invite", "--org", org, "--role", "admin", "--wg", f"{wg}:write")
    ran(bob, "org", "join", stdin=str(invited["invite_link"]))
    other = str(ran(bob, "org", "create", "--session-vm-cpus", "4", "--name", "Other")["org_id"])
    open_one = ran(ada, "org", "invite", "--org", org)
    fake.candidates[fake.orgs[private].log.state.default_wg] = [{"device_id": device, "platform_seq": seq}]
    open_tasks = "status != completed"
    ran(ada, "task", "view", "save", "--org", org, "--name", "Security")
    ran(ada, "task", "filter", "save", "--org", org, "--name", "Open", "--query", open_tasks)
    topic = str(ran(ada, "topic", "create", "--org", org, "--name", "Payments")["topic_id"])
    ran(ada, "topic", "field", "add", "--org", org, "--topic", topic, "--name", "Severity", "--type", "integer")
    ran(ada, "label", "create", "--org", org, "--name", "security", "--color", "red")
    ran(ada, "repos", "allow", "--wg", wg, "--repo", "octo-org/demo")
    ran(ada, "repo", "watch", "add", "--org", org, "--wg", wg, "octo-org/demo")
    ran(ada, "wg", "support", "grant", "--wg", wg, "--access", "read")
    ran(ada, "pr", "link", "https://github.com/octo-org/Carol/pull/7", "--task", task)
    ran(ada, "mission", "repositories", "add", "--repo", "example-org/example-repo")
    release = ("--address", "example-address", "--api-url", "https://api.example.com/v1", "--release", wg)
    ran(ada, "credentials", "set-dfx-debug", *release, stdin="example-signature")
    entry = ran(ada, "whiteboard", "add", "--org", org, "--wg", wg, "--text", "A note")["entry_id"]
    mail = ("--imap-host", "imap.example.com", "--imap-user", "bot@example.com", "--email", "bot@example.com")
    mailbox = ran(ada, "mailbox", "add", "--name", "signup", *mail, stdin="example-password")["mailbox_id"]
    kept = ("--kind", "api_key", "--name", "tracker", "--wg", wg)
    item = ran(ada, "vault", "add", *kept, stdin=json.dumps({"key": "k" * 20}))["item_id"]
    world.values = {
        "topic": topic,
        "entry": str(entry),
        "mailbox": str(mailbox),
        "item": str(item),
        "session": session,
        "link": str(ran(bob, "org", "invite", "--org", other)["invite_link"]),
        "sha": "a" * 40,
        "run": "tr-" + "0" * 12,
        "account": "0123456789abcdef" * 2,
        "private_org": private,
        "private_wg": fake.orgs[private].log.state.default_wg,
        "org": org,
        "wg": wg,
        "default_wg": fake.orgs[org].log.state.default_wg,
        "task": task,
        "captured": captured,
        "device": device,
        "user": world.bob.id,
        "me": world.ada.id,
        "agent": str(ran(ada, "status")["agent_id"]),
        "invite": str(open_one["invite_id"]),
        "unknown": "01930000-0000-7000-8000-00000000abcd",
    }
    return world


FEATURES = (
    "work_management",
    "task_todos",
    "milestones",
    "merge_requests",
    "ci_start_action",
    "auto_fix_conflicts",
    "direct_messages",
    "repo_overview",
    "ai_value",
    "cost_monitoring",
    "person_acts",
    "task_handling",
    "device_retirement",
)


def installed(world: World, monkeypatch: pytest.MonkeyPatch) -> World:
    """`world` with the tool's requests on its `Wire`, its waits on its `Clock` and the command tree built once."""
    wire, clock = world.wire, world.clock

    def request(client: hub.AgentClient, method: str, path: str, body: object | None) -> Json:
        return wire.answer(client._made[1], method, path, body)

    def anonymous(origin: str, method: str, path: str, body: object | None) -> Json:
        return wire.answer(None, method, path, body)

    built = cli.build_parser()
    patched: tuple[tuple[object, str, object], ...] = (
        # the account is prepared before the first test, so before the fixture `mac_keychain`
        (state.keychain_available, "__defaults__", ("darwin",)),
        (claude.read_login, "__defaults__", ("darwin",)),
        (hub.AgentClient, "_request", request),
        (hub, "_anon_request", anonymous),
        (world.fake, "_authenticate", lambda _method, _target, headers, _raw: headers["Agent-Key"]),
        (cli, "build_parser", lambda: built),
        (time, "sleep", clock.sleep),
        (time, "monotonic", clock.monotonic),
        (time, "time", clock.time),
        (coordinatorfigures, "SLEEP", clock.sleep),  # bound at its import, before this patch
        (coordinatorfigures, "CLOCK", clock.monotonic),
    )
    for target, name, value in patched:
        monkeypatch.setattr(target, name, value)
    return world
