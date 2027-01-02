"""Session sandboxes of the control process (05-runner.md sections 4.3, 4.4, 6.1 steps 4-5, 6.3, 7; ADR-008, ADR-025).

``POST /v1/sessions`` (``control_routes/sessions.py``) calls ``SessionManager.create``:

* user ``unit.user_name(id)`` (``s-`` and 30 hex digits of the ID) with the lowest free UID of 20000-29999 (neither a
  user nor a group ID), its own group with the same ID, shell ``/usr/sbin/nologin``, no home created by ``useradd``
* ``/srv/sessions/<id>/{work,home,home/.claude}`` owned by the session user, 0700, and a pre-seeded
  ``home/.claude/.claude.json`` (onboarding done, ``work`` trusted); ``/srv/sessions/<id>`` itself stays root's.
  A session created from a context archive is shown to its program under the session directory its conversation was
  written with (``agent_guest.shown``, ``conversation-root`` in the session directory): the directory on disk and
  ``Session.workspace`` stay the session's own, the unit binds it under both names (``_spec``), and ``work`` is
  trusted under the shown one
  (0711), so the session cannot swap ``work``/``home`` for links that root code (transcript, scanner) would follow
* the session token: 32 random bytes b64u; only its SHA-256 goes into the journal database and the session cache
  (``State.save_session``); the token itself stays in memory until the unit gets it as environment (through the
  root-only launch file and ``systemd-run``'s environment, never on a command line)
* no login of Claude Code's own: every create, resume and restore removes ``home/.claude/.credentials.json``
  (``forget_logins``, HOT-26) - the model access is the gateway's (``ANTHROPIC_AUTH_TOKEN`` = session token), and an
  old login file kept in a resumed or restored sandbox would win over it ("OAuth access token has expired")
* the organization's skills of ``harness.skills`` at ``/srv/sessions/<id>/skills``, root's alone, replacing any earlier
  set at every create, resume and restore of every agent program (``skills.py``, ADR-433)
* the harness file ``/run/agent-guest/harness/<id>.md`` (``harness.py``; the start's ``profile`` decides
  which rules and topics it holds, ADR-2944)
* journal ``session.state sandbox_ready`` with ``harness_version``

The agent starts (``SessionManager.start``, 05 section 6.1 step 5) once the runner provisioned the model credential:
``PUT /v1/sessions/{id}/credential`` (GST-04) calls ``credential_provisioned(context, id)``; a start before the
credential exists would make the first model request fail. The start registers the initial prompt (with its sender
line, ADR-083) with GST-03's ``PromptRegistry``, journals
``session.state agent_starting`` and opens the tmux session ``s-<id>`` (160x48) whose pane runs ``systemd-run --pty``
with the unit properties of ``sandbox/unit.py`` around the Landlock launcher and the command line of ``driver.py``.
The initial prompt never goes on the command line (HOT-09: Claude Code would start the turn while its MCP servers still
connect): it waits in ``deferred_prompt`` until the TUI is up and the agent listed the platform tools, and is then
typed or pasted like every prompt (``delivery.py``).

An explicit Codex selection is accepted only when the root-owned build manifest attests the pinned capability. It
uses the same transient systemd/Landlock unit in pipe mode, a fixed root-owned provider configuration and only the
peer-bound session token. Its worker serializes registered prompts into one app-server thread and journals protocol
records directly; it does not use tmux delivery, Claude hooks/transcripts or provider credentials. Its session has the
tmux session ``s-<id>`` from its start like the first program's (``terminal_pane``): a person who attaches sees the
program's own terminal client on the running conversation, and what they type becomes a prompt of the same worker
(``_typed``). The second program
runs every session kind of the first one (the owner's decision of 2026-12-14, ADR-1027): a subagent, a session with a
rights profile (its platform tools narrowed like the first program's ``--disallowedTools``,
``codex_runtime.enabled_tools``), the claimed main orchestrator (the second MCP server in its configuration, rewritten
before every launch, ``_write_codex_config``; ``reload`` runs it again on its thread, or on a new one while that thread
has had no turn; its worker holds a prompt until the program listed an imported orchestrator's tools,
``_orchestrator_listed``) and a resume or restore: the thread ID the program answered is the session's
``claude_session_id`` (``_codex_thread``), its rollout is the conversation of a checkpoint (``contexts``),
and a start with ``resume`` continues that thread (``thread/resume``) and hands the pending session notice to the
model with the first prompt (``_codex_turn``). It is suspended like the first program's (``suspend_piped``), and a turn
the program itself ended as failed leaves the session ``idle`` with the error's class (``stop_error``), so the platform
waits, moves the session or continues it as for the first program; only a program that ended or broke its protocol
fails the session. Each completed or failed turn is journaled as ``session.hook`` ``Stop`` or ``StopFailure``, the
records of the first program's hooks the runner reads a subagent's turn end from. Its own subagents, command execution
and sandbox stay off (``codex_runtime.DISABLED_FEATURES``). Only the third program still refuses what it does not run
yet (``further_limit``).
The piped programs get the platform tools from the guest's MCP server like Claude Code, and the worker delivers no
prompt before the program listed them with its run's token (``_piped_tools``, HOT-09; else ``guest.error
tools_unavailable`` and the start fails ``agent_start_failed``). The third program's permission requests and the
second program's file changes are decided by the session's policy with the rights profile's write right
(``antigravity_runtime.path_check``; for the second program ADR-1027 amendment of 2026-12-13, point 5).

``restart`` (HOT-09) starts the agent of a session that is still ``agent_starting`` again: the run is stopped like
``stop`` does (unit, tmux session), the session gets a new token (so the tools mark of the old run no longer counts,
``toolsready.py``) and the same command line runs in a new tmux session; the registered, undelivered initial prompt
stays waiting. ``agent_ended`` of the old run and ``agent_starting`` of the new one are emitted, the state stays
``agent_starting`` (nothing is journaled for it).

``reload`` (05-runner.md section 17.5) does the same for an ``idle`` session with a conversation: the agent runs again
with ``--resume`` of its conversation and further MCP configurations (the main orchestrator's second server once its
agent tool claimed), and the session notice of the resumed conversation carries the given sentence once. Every other
launch of the claimed orchestrator's session - a resume after a pause in this VM above all - carries that second server
as well (``orchestrator.launch_configs``): the claim outlives the suspend, and nothing else would reload the agent.

A watcher per started session - a job on the one watchers' thread of the process (``ticker.py``, HOT-55), woken when
the launch directory changes - reads the exit status of the pane command (``tmux.py``, one status file per run), and
every ``TMUX_CHECK_SECONDS`` looks whether the pane is still there (one ``tmux list-sessions`` for all sessions, at
most once every half check):
status 126 (the launcher) fails the session with ``sandbox_failed``, any other end within ``START_WINDOW_SECONDS``
with ``agent_start_failed``, a later one with ``agent_exited`` - unless the session is being stopped or suspended; a
failed session's unit is stopped as well.

``stop`` (``POST /v1/sessions/{id}/control {"action":"stop"}``): ``systemctl stop agent-session-<id>`` (SIGTERM, 10 s,
SIGKILL: ``TimeoutStopSec=10s``), close the tmux session, ``stopping`` then ``stopped``. Directories, user and harness
file of an ended session are removed by the cleanup job (``cleanup``, every minute, ADR-539) once the host holds its
final state (an export after its end, ``saved``; a subagent whose runner ordered no final archive at its end):
``SAVED_GRACE_SECONDS`` (1 h) after that, under disk pressure (``DISK_PRESSURE_FREE_FRACTION``) already
``PRESSURE_SETTLE_SECONDS`` after it, oldest first; ``RETENTION_SECONDS`` (7 days) after its end in any case. A
subagent started with ``final_archive`` (ADR-5806 step 4, guest change SUBAGENT-FINAL-ARCHIVE) leaves with the next
cleanup run once the runner released it (control action ``release``, ``release``: its archive is sealed on the host, or
none is taken for a recorded reason), and by its export alone never before ``RETENTION_SECONDS``. ``purge``
(control action ``purge``, ADR-776)
removes the same at once when the runner wipes the session's closed task. ``stop(..., final=
"suspended")`` is the building block of GST-06's suspend; the session keeps its state (``idle``) until the stop ended,
so the suspend is recorded in the session's root-only meta file (``"suspending": true``) until then, and a restarted
control process finishes it as ``suspended`` (``reattach``; KOR-09, AUD-02 NA-03).

A request with ``restore {claude_session_id, object_id}`` (ADR-072 section 7) creates the sandbox from the context
staged before with ``POST /v1/contexts/{id}/stage`` (``contexts.py``): without a staging of this session ID whose
``context.json`` names the same Claude session the request is ``state_conflict`` and nothing is created. The stage
already prepared the transcript (left as it is where the new sandbox can be shown under the directory the conversation
names, rewritten for the directory its program will name otherwise) and wrote the record keys of the restored
transcript; the create only moves the staged transcript, workspace, ``transcript-baseline.json`` and the record of the
shown directory into the new directories and
hands them to the session user (``contexts.restore``, KOR-33 review no. 9: no heavy work under the manager's lock or
inside the runner's create timeout) - before ``sandbox_ready``, so the workspace scanner takes the restored files as
its baseline and the transcript follower does not journal the earlier turns again -, removes the staging and starts
the agent with ``--resume <claude_session_id>``. A ``suspended`` session of this ID (it ran here before, moved to
another VM and comes back, review no. 14) is resumed the same way: its conversation files and workspace are replaced
by the staged ones first; a staging that names another directory than that sandbox is shown under is
``state_conflict`` (``_same_path``). ``restore`` and ``resume_claude_session_id`` together are ``request_invalid``.

A ``suspended`` session is started again by a new ``POST /v1/sessions`` with the same ID (resume, normally with
``resume_claude_session_id``): same user and directories, a new token and harness file. It continues the conversation
the guest itself recorded last; the one the request names counts only when the guest recorded none.

The session notice (KOR-33, ADR-072 section 7): Claude Code keeps the system prompt of a conversation in its
transcript and ignores ``--append-system-prompt-file`` on ``--resume``, so the harness file reaches the model only
when a conversation starts fresh. The meta file therefore records the fact lines the conversation knows (``facts``,
``harness.fact_lines``) and a pending notice (``notice {sentences, facts}``), see ``notice_keys``: a fresh start
knows the current facts; a restore (or a resume into a new sandbox) knows nothing certain - its notice carries the
runner's ``restore.note`` (or ``CONTINUED_SENTENCE``) and every current fact line; a resume of this sandbox's own
conversation keeps what it knows and gets ``RESUMED_SENTENCE`` with the changed lines only when a fact changed. The
organization's skills (ADR-433 section 4) are told the same way: the meta file keeps one digest per skill the
conversation knows (``skills``), and a start whose set differs puts what changed into the notice (``notice.skills``):
the new and changed skills with their descriptions and the removed ones by name, or the whole set when what the
conversation knows is unknown. The session reads the skills themselves with ``read_skill``. A conversation that began
under other session rules gets the current ones the same way, in parts (``rules_notice.py``, ADR-3132).
``hand_notice`` (api.sock op ``session.notice``, ``hook_addons/notice.py``) hands the notice out once - the first
decorated hook answer after the start - and what does not fit one answer (``harness.NOTICE_CHARS``) with the next
ones. One rule holds for all of it: the meta file says what the conversation was last told, renewed with every text
handed out. So a resume goes on with what is still untold (``notice.pieces``: the pieces told of a long line), and a
fact that differs from what was last told is told, also one that returned to an older value; when a new start comes
between two texts, unchanged facts of the older one may be told once more. The meta file is root-only and replaced
atomically, so a restart of the control process neither loses nor repeats a text. Repeating the request of an
active session answers again (the runner may retry; a pending start lost with a restart of the control process is
prepared again when the request arrives before the start-up hook ended the session, see ``reattach``); a different
request, or a resume with another task, parent or depth, is ``id_conflict``; a ``stopped`` or ``failed`` session is
``state_conflict``.

Extension points (modules of ``control_routes/``, ADR-027 section 4, discovered at call time):

* ``SESSION_EVENTS``: mapping event -> ``callback(context, session_id)`` for ``sandbox_ready``, ``agent_starting``
  (the tmux session exists) and ``agent_ended`` (the pane command ended, for whatever reason): the attachment points
  of transcript and scanner (GST-05). A failing callback is logged and never changes the session.
* ``CONTROL_ACTIONS``: mapping action -> ``handler(context, session_id)`` for the control actions other than
  ``stop`` (GST-06: ``interrupt``, ``suspend``); see ``control_routes/sessions.py``.

A guest decision ends a live session with ``SessionManager.fail_running`` (``hook_unavailable``, ADR-064).

Interface: ``SessionManager``, ``manager(context)``, ``install(context, manager)``, ``credential_provisioned``,
``stop_session``, ``restart_session``, ``reload_session``, ``deferred_prompt``, ``hand_notice``, ``notice_told``,
``notice_keys``, ``free_uid``, ``disk_space``, ``Paths``, ``System``, ``LinuxSystem``.
"""

from __future__ import annotations

import base64
import contextlib
import grp
import hashlib
import json
import os
import pwd
import queue
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, Literal, Protocol

from agent_guest import (
    antigravity_runtime,
    codex_runtime,
    contexts,
    early_stop,
    files,
    fscrypt,
    harness,
    journalseal,
    moved_target,
    orchestrator,
    profiles,
    prompts,
    questions,
    registry,
    relay,
    rules_notice,
    screenshots,
    shown,
    skills,
    terminal_pane,
    tmux,
    toolsready,
    turn_rules,
)
from agent_guest.clock import iso_ms
from agent_guest.codex_stdio import MAX_PROMPT, CodexStdioSession, FailureCode, ThreadConfig, prompt_size
from agent_guest.codex_terminal import Tap, Typed
from agent_guest.control import ControlContext
from agent_guest.driver import AgentDriver, ClaudeCodeDriver, DriverError, Launch
from agent_guest.journal import JournalError, canonical
from agent_guest.policy import Policy
from agent_guest.prompts import PromptRegistry, normalise
from agent_guest.sandbox import unit
from agent_guest.state import Session, StateError
from agent_guest.ticker import Ticker
from agent_guest.transcript import Record

UID_RANGE = range(20000, 30000)
NOLOGIN = "/usr/sbin/nologin"
LAUNCH_DIR = "/run/agent-guest/launch"
META_DIR = "/var/lib/agent-guest/sessions"
RETENTION_SECONDS = 7 * 24 * 3600
"""The latest an ended session leaves the guest, saved on the host or not (the rule before ADR-539)."""
SAVED_GRACE_SECONDS = 3600
"""An ended session whose final state the host holds leaves the guest this long after that (ADR-539)."""
PRESSURE_SETTLE_SECONDS = 900
"""... and under disk pressure already this long after it: the runner seals and caches an export it received within
seconds, and a checkpoint that failed after the export is taken again within the runner's whole retry window (8
attempts, 5 s doubling: the last about 635 s after the first, `agent_runner.contexts.checkpoint`)."""
DISK_PRESSURE_FREE_FRACTION = 0.3
"""Below this share of its size free (what a session may still write), the file system of the sessions is short of
disk: saved ended sessions leave already after `PRESSURE_SETTLE_SECONDS`, oldest first, until it is not short any more.
6 GiB of 20 writable are about 7 GiB free as the runner measures it (root's 5 % included), above its default
`VM_DISK_FREE_MIN_MIB` of 5 GiB: the guest frees space before the placement closes the VM."""
CLEANUP_INTERVAL_SECONDS = 60.0
START_WINDOW_SECONDS = 10.0
WATCH_INTERVAL_SECONDS = 0.25
PIPED_TOOLS_SECONDS = 25.0
"""The time a piped program has to list the platform tools; ``manager`` takes the guest's ``tools_seconds``
(``AGENT_GUEST_TOOLS_SECONDS``, default 25, the same bound as Claude Code's in ``delivery``)."""
PIPED_END_LOOKS = 4
"""How often, ``WATCH_INTERVAL_SECONDS`` apart, the exit status of a piped program that broke off is looked for."""
UNUSED_THREAD = "unused_thread"
"""The key of a session's meta file for the second program's thread that has no turn on record yet
(``_codex_unused``)."""
TOOLS_UNAVAILABLE = "tools_unavailable"
TMUX_CHECK_SECONDS = 2.0
LEAVE_SECONDS = 10.0
"""How long a program whose terminal the person left may take to end with its pipes before its unit is stopped."""
PANE_DOUBLINGS = 5
"""A pane that cannot be opened is tried again after a pause that doubles at most this often: about a minute."""
STOP_TIMEOUT = "10s"
UNBOUNDED_RUNTIME = "RuntimeMaxSec=infinity"
"""The unit property of the hosted orchestrator's main session (`unit_runtime`): no lifetime, ADR-320 section 4."""
SANDBOX_EXIT = 126
BASE_MODE = 0o711
DEFERRED_FILE = ".deferred-prompt"
"""The deferred initial prompt in the root-owned session directory (`_deferred_file`, encrypted with the folder)."""
TURN_FILE = ".running-turn"
"""The text of the second program's running turn, kept like `DEFERRED_FILE` (`_turn_file`)."""
KEPT_START = ("kind", "model_id", "access", "limits", "harness_version", "mcp_configs", "profile", "tools")
"""What the meta file keeps of the second program's start for a restarted control process: no token and no prompt."""
SECRET_ENV = frozenset({"PLATFORM_SESSION_TOKEN", "ANTHROPIC_AUTH_TOKEN", "GEMINI_API_KEY"})
TOKEN_BYTES = 32
# States in which the unit may run (the watcher owns the end); suspended/stopped/failed sessions have no unit.
ENDED_STATES = frozenset({"suspended", "stopped", "failed"})
FINAL_STATES = frozenset({"stopped", "failed"})
EVENTS = ("sandbox_ready", "agent_starting", "agent_ended")
SYSTEM_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
CGROUP_ROOT = "/sys/fs/cgroup"
UNIT_SLICE = "system.slice"
OOM_RESULT = "oom-kill"
# States of a session whose agent runs (the watcher owns its end); re-attached after a restart of the control process.
RUNNING_STATES = frozenset({"agent_starting", "prompt_delivering", "working", "idle"})
RESUMED_SENTENCE = (
    "Your session was paused and runs again on the same VM; your conversation and workspace are as you left them."
)
RESTARTED_SENTENCE = (
    "The platform's service in this VM was restarted and ended your running turn. Continue that work now, and first "
    "check what is already done, so that no step with an effect runs twice."
)
"""Continues the turn of the second program that a restart of the control process ended (`_resume_piped`)."""
CONTINUED_SENTENCE = "Your conversation continues in a new sandbox of the platform."
"""The sentence of a restore without the runner's ``restore.note`` and of a resume into a new sandbox."""

AgentRuntime = Literal["claude", "codex", "agy"]
"""The program a session runs (ADR-1027): ``claude-code`` in its terminal pane, ``codex-app-server`` and
``antigravity-cli`` as piped protocol servers driven by one worker each (``_codex_worker``)."""
PROGRAM_RUNTIMES: dict[str, AgentRuntime] = {
    relay.CLAUDE_CODE: "claude",
    relay.CODEX_APP_SERVER: "codex",
    relay.ANTIGRAVITY_CLI: "agy",
}
PANE_RUNTIMES = frozenset({"claude", "codex"})
"""The programs whose sessions have a terminal pane (``s-<id>``)."""
PipedSession = CodexStdioSession | antigravity_runtime.AcpSession
SessionKind = Literal["main", "subagent"]
UnitMode = Literal["pty", "pipe"]


class SessionError(Exception):
    """A request the manager refuses; ``code`` is a guest error code (``guest/error.response.json``) and ``cause`` its
    ``detail.cause`` (for ``combination_unavailable`` the detail of ADR-1027, for example ``relay``)."""

    def __init__(self, code: str, cause: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.cause = cause


@dataclass(frozen=True)
class Paths:
    """Every path of the session machinery; the defaults are those of the golden image."""

    sessions_root: str = unit.SESSIONS_ROOT
    harness_dir: str = unit.HARNESS_DIR
    rules_file: str = harness.RULES_FILE
    launch_dir: str = LAUNCH_DIR
    meta_dir: str = META_DIR
    claude: str = unit.CLAUDE_BINARY
    codex: str = codex_runtime.BINARY
    agy: str = antigravity_runtime.BINARY
    launcher: str = unit.LAUNCHER
    mcp_config: str = "/opt/agent-guest/mcp.json"
    exec_paths_file: str = unit.EXEC_PATHS_FILE
    build_file: str = unit.BUILD_FILE
    python: str = "/usr/bin/python3"
    helper: str = tmux.HELPER
    helper_python: str = sys.executable
    terminal_sockets: str = unit.TERMINAL_SOCKETS

    def session_dir(self, session_id: str) -> str:
        return f"{self.sessions_root}/{session_id}"

    def harness_file(self, session_id: str) -> str:
        return f"{self.harness_dir}/{session_id}.md"


class System(Protocol):
    """The root-only operating-system calls (injected; ``LinuxSystem`` in the guest)."""

    def used_ids(self) -> set[int]: ...

    def user_uid(self, name: str) -> int | None: ...

    def add_user(self, name: str, uid: int, home: str) -> None: ...

    def remove_user(self, name: str) -> bool: ...

    def chown(self, path: str, uid: int, dir_fd: int | None = None) -> None:
        """``path`` (a name below the open directory ``dir_fd`` when given) to ``uid``, never through a link."""

    def stop_unit(self, name: str) -> None: ...

    def unit_active(self, name: str) -> bool:
        """Whether unit ``name`` runs and is not ending."""
        ...

    def oom_killed(self, name: str, since: float | None = None) -> bool: ...

    def vm_out_of_memory(self, name: str, since: float | None = None) -> bool: ...

    def unit_end(self, name: str, since: float | None = None) -> dict[str, str | bool]:
        """systemd's own account of how unit ``name`` ended (``unit_end_facts``); empty when it has none."""
        ...


UNIT_END_LINE = re.compile(
    r"Main process exited, code=(?P<code>[a-z]{1,16}),"
    r" status=(?P<status>[0-9]{1,3}(?:/(?:n/a|[A-Z][A-Z0-9_+]{0,31}))?)"
    r"|Failed with result '(?P<result>[a-z-]{1,32})'"
    r"|(?P<limit>Service reached runtime time limit)(?:\. Stopping)?"
)
"""The three lines systemd (PID 1) writes about a service that ended: how its main process ended, the unit's result,
and that ``RuntimeMaxSec`` ended it. Each holds only values systemd itself writes, never text of the session. systemd
names the status after the slash - a signal (``15/TERM``, ``37/RTMIN+3``) or an exit status (``1/FAILURE``, the
sandbox steps' ``227/NO_NEW_PRIVILEGES`` or ``238/STATE_DIRECTORY``, up to ``CONFIGURATION_DIRECTORY``) - or writes
``n/a`` for one it has no name for (``143/n/a``: ``unit_log_process_exit`` of ``src/core/unit.c``)."""


def unit_end_facts(lines: str, name: str) -> dict[str, str | bool]:
    """The facts of systemd's lines about unit ``name`` (``UNIT_END_LINE``), the newest of each kind:
    ``main_exit`` (``<code> <status>``, for example ``killed 15/TERM``), ``unit_result`` (systemd's ``Result``, for
    example ``timeout`` or ``oom-kill``) and ``runtime_limit`` (true when ``RuntimeMaxSec`` ended the unit). A line of
    another unit is skipped: each must start with ``<name>.service: ``."""
    facts: dict[str, str | bool] = {}
    prefix = f"{name}.service: "
    for line in lines.splitlines():
        if not line.startswith(prefix):
            continue
        found = UNIT_END_LINE.fullmatch(line[len(prefix) :].rstrip(". "))
        if found is None:
            continue
        if found["code"] is not None:
            facts["main_exit"] = f"{found['code']} {found['status']}"
        elif found["result"] is not None:
            facts["unit_result"] = found["result"]
        else:
            facts["runtime_limit"] = True
    return facts


def rest_ordered(limits: Mapping[str, Any]) -> bool:
    """The start's limits name ``rest_at_limit`` (guest change RUNTIME-LIMIT-RESTS): the hub's order for a main session,
    which the runner passes on (``agent_runner.sessions.lifetime``); kept in the session's meta for each run."""
    return limits.get("rest_at_limit") is True


ARCHIVE_FIELD = "final_archive"
"""The field of a start's request and of the session's meta file that orders a subagent's final archive
(``archive_ordered``)."""


def archive_ordered(data: Mapping[str, Any]) -> bool:
    """The start names ``final_archive`` (guest change SUBAGENT-FINAL-ARCHIVE, ADR-5806 step 4): the runner takes the
    final export of this subagent after its end or releases it, so its directories stay until then (``released_at``);
    kept in the session's meta for each run. A runner before the change names nothing, and the subagent leaves as
    before."""
    return data.get(ARCHIVE_FIELD) is True


def rests_at_limit(details: Mapping[str, Any], ordered: bool) -> bool:
    """Whether the hub's order ``rest_at_limit`` of the session's start (``ordered``, ``rest_ordered``) applies to an
    agent that ended by itself: systemd says ``RuntimeMaxSec`` ended the unit (``runtime_limit``).

    The bound (``RuntimeMaxSec=8h``, 05-runner.md section 4.3) counts from the unit's start, not from a turn's: every
    suspend and resume starts a new unit. A main session that waits between its turns for its subagents for hours is
    never suspended by the idle rule and reached it on 2026-12-22 four times (task 01a29fc0): ``failed``
    ``agent_exited`` stopped its subagents and deleted its task's work VM. The hub orders for such a session that,
    ended while it rests (``idle``), it ends ``suspended`` - its conversation is on disk, as after a suspend - and
    ``_ended`` carries that out; ended within a turn, it fails as before and the hub repeats the turn
    (``agent_hub.sessions.recovery``). Without the order (a subagent, an older runner) it fails as before."""
    return ordered and details.get("runtime_limit") is True


class LinuxSystem:
    """``groupadd``/``useradd``/``userdel``, ``chown`` and ``systemctl`` as root."""

    def __init__(self, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> None:
        self._run = run

    def _call(self, argv: list[str]) -> int:
        try:
            result = self._run(argv, capture_output=True, text=True, check=False, env=SYSTEM_ENV, timeout=60)
        except subprocess.TimeoutExpired:
            return -1
        return result.returncode

    def used_ids(self) -> set[int]:
        return {entry.pw_uid for entry in pwd.getpwall()} | {entry.gr_gid for entry in grp.getgrall()}

    def user_uid(self, name: str) -> int | None:
        try:
            return pwd.getpwnam(name).pw_uid
        except KeyError:
            return None

    def add_user(self, name: str, uid: int, home: str) -> None:
        if self._call(["groupadd", "--gid", str(uid), name]) != 0:
            raise OSError(f"groupadd {name} failed")
        useradd = ["useradd", "--uid", str(uid), "--gid", str(uid), "--no-create-home", "--home-dir", home]
        if self._call([*useradd, *NO_SUBORDINATE_IDS, "--shell", NOLOGIN, name]) != 0:
            self._call(["groupdel", name])
            raise OSError(f"useradd {name} failed")

    def remove_user(self, name: str) -> bool:
        removed = self._call(["userdel", name]) == 0
        self._call(["groupdel", name])
        return removed

    def chown(self, path: str, uid: int, dir_fd: int | None = None) -> None:
        os.chown(path, uid, uid, dir_fd=dir_fd, follow_symlinks=False)

    def stop_unit(self, name: str) -> None:
        self._call(["systemctl", "stop", name])

    def unit_active(self, name: str) -> bool:
        return self._call(["systemctl", "is-active", "--quiet", name]) == 0

    def oom_killed(self, name: str, since: float | None = None) -> bool:
        """The kernel's OOM killer killed a process of unit ``name`` (since the wall time ``since``): ``oom_kill`` of
        its cgroup's ``memory.events`` while the cgroup exists, else the result ``oom-kill`` that systemd itself
        (``_PID=1``, field ``UNIT``) logged for the unit - the unit is collected with ``--collect`` once it ended, and
        messages the session writes to the journal cannot claim to come from PID 1."""
        try:
            events = Path(f"{CGROUP_ROOT}/{UNIT_SLICE}/{name}.service/memory.events").read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError):
            events = ""
        for line in events.splitlines():
            key, _, value = line.partition(" ")
            if key == "oom_kill" and value.strip().isdigit() and int(value) > 0:
                return True
        argv = ["journalctl", "_PID=1", f"UNIT={name}.service", "--output", "cat", "--no-pager", "--quiet"]
        if since is not None:
            argv.append(f"--since=@{int(since)}")
        try:
            result = self._run(argv, capture_output=True, text=True, check=False, env=SYSTEM_ENV, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0 and OOM_RESULT in result.stdout

    def vm_out_of_memory(self, name: str, since: float | None = None) -> bool:
        """The OOM kill of unit ``name`` came from a shortage of the whole VM, not from the unit's own ``MemoryMax``:
        while the cgroup exists its ``memory.events`` show kills (``oom_kill``) without the unit ever reaching its
        limit (``oom`` 0); once it is collected, the newest of the kernel's messages of a kill in the unit
        (``_TRANSPORT=kernel``) has ``,global_oom,`` right before the unit as ``task_memcg`` - a part the kernel writes
        itself; the only text of the session in the line, the process name, comes after it."""
        try:
            events = Path(f"{CGROUP_ROOT}/{UNIT_SLICE}/{name}.service/memory.events").read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError):
            events = ""
        counts: dict[str, int] = {}
        for line in events.splitlines():
            key, _, value = line.partition(" ")
            if value.strip().isdigit():
                counts[key] = int(value)
        if counts.get("oom_kill", 0) > 0:
            return counts.get("oom", 0) == 0
        argv = ["journalctl", "_TRANSPORT=kernel", "--grep", "oom-kill:", "--output", "cat", "--no-pager", "--quiet"]
        if since is not None:
            argv.append(f"--since=@{int(since)}")
        try:
            result = self._run(argv, capture_output=True, text=True, check=False, env=SYSTEM_ENV, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False
        if result.returncode != 0:
            return False
        # The kernel writes `...,global_oom,task_memcg=<path>,task=<comm>,...` (or `,oom_memcg=<path>` instead of
        # `,global_oom`); only <comm> comes from the process, at most 15 characters and after the part matched here.
        # The newest kill of the unit decides.
        victim = f"task_memcg=/{UNIT_SLICE}/{name}.service,task="
        kills = [line for line in result.stdout.splitlines() if line.startswith("oom-kill:") and victim in line]
        return bool(kills) and f",global_oom,{victim}" in kills[-1]

    def unit_end(self, name: str, since: float | None = None) -> dict[str, str | bool]:
        """systemd's own lines (``_PID=1``, field ``UNIT``, as ``oom_killed`` reads them) about how unit ``name``
        ended since the wall time ``since`` (``unit_end_facts``); empty when the journal cannot be read."""
        argv = ["journalctl", "_PID=1", f"UNIT={name}.service", "--output", "cat", "--no-pager", "--quiet"]
        if since is not None:
            argv.append(f"--since=@{int(since)}")
        try:
            result = self._run(argv, capture_output=True, text=True, check=False, env=SYSTEM_ENV, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return {}
        return unit_end_facts(result.stdout, name) if result.returncode == 0 else {}


# useradd gives every new user a range of subordinate UIDs and GIDs (/etc/subuid, /etc/subgid; login.defs
# SUB_UID_COUNT 65536 on Ubuntu 24.04). Session users never need them (no user namespaces), and the ranges ran out
# after a handful of sessions, failing every further session with `sandbox_failed` (attack suite ATS-01).
NO_SUBORDINATE_IDS = ("-K", "SUB_UID_COUNT=0", "-K", "SUB_GID_COUNT=0")


def free_uid(used: set[int]) -> int:
    """Lowest UID of 20000-29999 that is neither a user nor a group ID."""
    for candidate in UID_RANGE:
        if candidate not in used:
            return candidate
    raise SessionError("sandbox_failed")


def new_token() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(TOKEN_BYTES)).rstrip(b"=").decode("ascii")


def claude_json(work: str) -> str:
    """The pre-seeded Claude Code state: onboarding done and the workspace trusted (no dialogs at start)."""
    value = {"hasCompletedOnboarding": True, "theme": "dark", "projects": {work: {"hasTrustDialogAccepted": True}}}
    return json.dumps(value, indent=1) + "\n"


LOGIN_FILES = (".credentials.json",)
"""Claude Code's own login store below ``CLAUDE_CONFIG_DIR`` (HOT-26): the session's model access is the gateway's
alone (``ANTHROPIC_AUTH_TOKEN`` is the session token), so a login file is never kept - an old one would win over the
current access and fail with "OAuth access token has expired"."""


def forget_logins(base: str) -> None:
    """Remove Claude Code's login files of the session at every start, resume and restore (HOT-26). The Claude
    directory is opened without following a link (the session user owns ``home``); a missing one is nothing to do."""
    try:
        directory = os.open(f"{base}/home/.claude", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        for name in LOGIN_FILES:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                continue
            except OSError:
                # a directory of that name (Linux: EISDIR, macOS: EPERM); anything else is a failed sandbox
                if not stat.S_ISDIR(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
                    raise
                shutil.rmtree(f"{base}/home/.claude/{name}")
    finally:
        os.close(directory)


@dataclass
class _Start:
    """What the start needs from the request; the token and prompt never leave memory."""

    token: str
    agent: AgentRuntime
    kind: SessionKind
    model_id: str | None
    model_env: dict[str, str]
    access: str
    limits: dict[str, int]
    resume: str | None
    prompt: tuple[str, str] | None
    harness_version: str
    speaker: str | None = None
    """The sender line of the initial prompt (ADR-083 section 1), stored with its registration."""
    mcp_configs: tuple[str, ...] = ()
    """Further MCP configurations of the agent (the orchestrator's second server after the claim, 05 section 17.5)."""
    profile: Mapping[str, Any] | None = None
    """The session's rights profile (ADR-094 section 3), None without."""
    tools: Mapping[str, Any] | None = None
    """The hub's tool lists of a further program's session (``tools`` of the request, rule E-76), None for the first."""
    since: float | None = None
    """When the run began (``monotonic``, systemd's clock too) that this start continues after a restart of the control
    process: its unit gets only the rest of the runtime limit. None for a run of its own."""


@dataclass(frozen=True)
class _End:
    """How an agent that ended by itself ended (``_how_ended``)."""

    details: dict[str, Any]
    reason: str | None
    """The failure the unit's end itself names; None: only that the agent ended."""
    rests: bool
    """Whether an ``idle`` session rests instead of failing (``rests_at_limit``)."""
    early: bool
    """The agent ended within ``START_WINDOW_SECONDS``."""

    def cause(self, starting: bool = False) -> str:
        """The reason of the failure, the same for every program: what the unit's end names, else a start that failed
        for an early end or one while the session was still ``starting``."""
        return self.reason or ("agent_start_failed" if self.early or starting else "agent_exited")


@dataclass(eq=False)
class _Running:
    status_file: str
    started: float
    checked: float = 0.0
    """When the watcher last asked tmux whether the pane is still there (``monotonic``)."""
    started_at: float | None = None
    """Wall time of the run's start (``journalctl --since``); ``None`` when unknown."""
    stopped: bool = False
    """``stop`` ended this run: its watcher may see the pane end only after a resume and must not fail the session."""
    start: _Start | None = None
    """What ``restart`` needs to run the agent again (its token blanked: a restart makes a new one)."""


def disk_space(path: str) -> tuple[int, int]:
    """Free bytes a session may still write (``f_bavail``: without the blocks reserved for root) and the size of the
    file system holding ``path``."""
    found = os.statvfs(path)
    return found.f_bavail * found.f_frsize, found.f_blocks * found.f_frsize


def _put_first(prompts: queue.Queue[tuple[str, str] | Typed | None], prompt: tuple[str, str]) -> None:
    """``prompt`` in front of the unbounded queue ``prompts``, as ``put`` does at its end."""
    with prompts.mutex:
        prompts.queue.appendleft(prompt)
        prompts.unfinished_tasks += 1
        prompts.not_empty.notify()


def _drain_and_end(prompts: queue.Queue[tuple[str, str] | Typed | None]) -> list[tuple[str, str]]:
    """Every prompt waiting in the unbounded queue ``prompts``, in its order, out and the end mark ``None`` in - one
    step under the queue's own mutex, as ``_put_first`` does: the stopped worker's ``get`` takes either the old head
    before the drain or the end mark after it, never a prompt from between two steps of it, so the order of the
    prompts stays (Review 2 of #1138 at d882cd2a). An end mark already waiting is dropped, as the drain never hands
    one over. What a person typed is refused in the terminal it came from (``SessionManager._refuse_typed``)."""
    with prompts.mutex:
        waiting = [prompt for prompt in prompts.queue if isinstance(prompt, tuple)]
        prompts.queue.clear()
        prompts.queue.append(None)
        prompts.unfinished_tasks += 1
        prompts.not_empty.notify()
    return waiting


@dataclass
class _CodexRunning:
    """One trusted pipe-mode unit and its serialized protocol worker."""

    start: _Start
    command: list[str]
    env: dict[str, str]
    started: float = 0.0
    started_at: float | None = None
    """Monotonic and wall time of the launch, as ``_Running`` has them."""
    terminal: terminal_pane.SessionTerminal | None = None
    """The pane a person opens the session with; None for the third program."""
    left: bool = False
    """A look found the terminal's client ended with status 0 while the unit ran (``_terminal_pass``)."""
    left_after: float | None = None
    """Seconds after the launch at which the person had left the terminal (``_terminal_left``)."""
    unopened: int = 0
    """How often in a row the pane could not be opened or served, at most ``PANE_DOUBLINGS`` (``_terminal_pass``)."""
    prompts: queue.Queue[tuple[str, str] | Typed | None] = field(default_factory=queue.Queue)
    queued: set[str] = field(default_factory=set)
    """The registered prompts handed to this worker that are not decided yet (``_codex_turn``)."""
    typed: list[Typed] | None = field(default_factory=list)
    """(Under the manager's lock.) What a person asked for in the terminal and has no answer to yet, in the queue or
    taken by the worker; no other copy of it exists. None once this worker takes nothing more (``_refuse_typed``)."""
    settle_until: float | None = None
    """(Under the manager's lock, ``monotonic``.) A control ``interrupt`` was sent: the next registered prompt is held
    until then, counted from the end of the interrupted turn (``_settle``), because a credit or model pause interrupts
    and then suspends the session. None without one, and again once a prompt was accepted."""
    begin: threading.Event = field(default_factory=threading.Event)
    stop: threading.Event = field(default_factory=threading.Event)
    unit_process: codex_runtime.RunningProcess | None = None
    protocol: PipedSession | None = None
    thread: threading.Thread | None = None
    handed: list[tuple[str, str]] = field(default_factory=list)
    """Registered prompts this worker did not run because a reload told it to stop: for the next worker
    (``_hand_over``)."""
    interrupted: str | None = None
    """The text that goes on with the turn a restart of the control process ended, before every prompt
    (``_resume_piped``)."""
    adopted: bool = False
    """It stands for the worker of the former control process (``_adopt``), not for one of this process."""


@dataclass
class SessionManager:
    """Sessions of one control process; thread-safe (one lock for transitions, OS calls of ``stop`` outside it)."""

    context: ControlContext
    system: System
    tmux: tmux.Tmux
    driver: AgentDriver
    paths: Paths = field(default_factory=Paths)
    interpreter: tuple[str, str] | None = None
    exec_paths: tuple[str, ...] | None = None
    codex_capability: codex_runtime.Capability | None = None
    codex_launcher: codex_runtime.Launcher = codex_runtime.launch
    agy_capability: antigravity_runtime.Capability | None = None
    monotonic: Callable[[], float] = time.monotonic
    watch_interval: float = WATCH_INTERVAL_SECONDS
    tools_seconds: float = PIPED_TOOLS_SECONDS
    """How long a piped program may take to list the platform tools after its start (``_piped_tools``)."""
    tmux_check: float = TMUX_CHECK_SECONDS
    leave_seconds: float = LEAVE_SECONDS
    disk: Callable[[str], tuple[int, int]] = field(default=disk_space)
    """Free and total bytes of the file system holding a path (``disk_space``; tests replace it)."""
    encrypted: Callable[[str], bool] = field(default=fscrypt.encrypted)
    """Whether a session directory has an fscrypt policy (``fscrypt.encrypted``; tests replace it)."""
    sealer: journalseal.Sealer = field(init=False)
    """The sessions' journal keys (``journalseal``, ADR-776 section 4), installed on the journal by ``install``."""
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False)
    _saved: dict[str, float] = field(default_factory=dict, init=False)
    """When the host got the final state of an ended session (``saved``), also when the meta file could not take it."""
    _stopped: dict[str, float] = field(default_factory=dict, init=False)
    """The end of a session whose meta file could not take it (a full disk), or that the cleanup found ended without
    one: from then on (``end_time``)."""
    _released: dict[str, float] = field(default_factory=dict, init=False)
    """When the runner released an ended subagent (``release``), also when the meta file could not take it."""
    _closed: threading.Event = field(default_factory=threading.Event, init=False)
    _cleanup: threading.Thread | None = field(default=None, init=False)
    _watcher: Ticker | None = field(default=None, init=False)
    _ending: list[threading.Thread] = field(default_factory=list, init=False)
    _listed: frozenset[str] | None = field(default=None, init=False)
    _listed_at: float = field(default=float("-inf"), init=False)
    _starts: dict[str, _Start] = field(default_factory=dict, init=False)
    _running: dict[str, _Running] = field(default_factory=dict, init=False)
    _codex: dict[str, _CodexRunning] = field(default_factory=dict, init=False)
    _reloading: dict[str, _CodexRunning] = field(default_factory=dict, init=False)
    """The worker a reload is replacing, until the next one is there: it keeps the prompts of that time (``handed``).
    After a restart of the control process it stands for the worker of the former process (``_adopt``)."""
    _found: set[str] = field(default_factory=set, init=False)
    """The sessions that ran when this control process started and that ``reattach`` has not reached yet."""
    _stopping: set[str] = field(default_factory=set, init=False)
    _rerunning: set[str] = field(default_factory=set, init=False)
    """The sessions of the first program whose agent ``_rerun`` is replacing."""
    _deferred: dict[str, tuple[str, str]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self.sealer = journalseal.Sealer(self.paths.session_dir, self.encrypted, marks=self.paths.meta_dir)
        self._found = {session.id for session in self.context.state.sessions() if session.state in RUNNING_STATES}

    # -- creation ---------------------------------------------------------------------------------------------

    def create(self, data: Mapping[str, Any]) -> None:
        """``POST /v1/sessions`` after schema validation; raises ``SessionError``."""
        session_id: str = data["session_id"]
        self._check(data)
        digest = hashlib.sha256(canonical(dict(data)).encode("utf-8", "surrogatepass")).hexdigest()
        with self._lock:
            existing = self.context.state.session(session_id)
            if existing is None:
                self._create(session_id, data, digest, self._staged(session_id, data))
                return
            if existing.state in FINAL_STATES:
                raise SessionError("state_conflict")
            meta = self._meta(session_id)
            if meta.get("identity") != _identity(data):
                raise SessionError("id_conflict")
            if self.agent_kind(session_id) != _agent(data):
                raise SessionError("id_conflict")
            if existing.state == "suspended":
                self._resume(existing, data, digest, restarted=True, staged=self._staged(session_id, data))
                return
            if meta.get("request_sha256") != digest:
                raise SessionError("id_conflict")
            if existing.state == "sandbox_ready" and session_id not in self._starts:
                # The pending start was lost with a restart of the control process: prepare it again.
                self._resume(existing, data, digest, restarted=data.get("resume_claude_session_id") is not None)

    def _staged(self, session_id: str, data: Mapping[str, Any]) -> contexts.Staged | None:
        """The staged context a ``restore`` request needs (``state_conflict`` without it); None without ``restore``."""
        restore = data.get("restore")
        if restore is None:
            return None
        found = contexts.staged(self.paths.sessions_root, session_id)
        if found is None or found.context["claude_session_id"] != restore["claude_session_id"]:
            raise SessionError("state_conflict")
        return found

    def _same_path(self, session_id: str, staged: contexts.Staged | None) -> None:
        """``state_conflict`` for a staged context whose conversation names another session directory than the
        existing sandbox of ``session_id`` is shown under (``contexts.keeps_path``): a sandbox keeps the text its
        program was started with, and ``contexts.stage`` writes a staging for it while the sandbox exists - only a
        staging from before the sandbox can differ. Nothing is moved then."""
        if staged is not None and not contexts.keeps_path(staged, self.paths.session_dir(session_id)):
            raise SessionError("state_conflict")

    def _further_check(self, data: Mapping[str, Any], agent: AgentRuntime) -> None:
        """The checks of a start of a further program (ADR-1027): what it does not run yet (``further_limit``,
        section 13: the hub refuses it before, by the detail of its order - a start that comes all the same is the
        same visible failure, never ``request_invalid``), no model environment, the hub's tool lists (rule E-76:
        none is chosen here, ``decision_missing`` without them), and the program attested by the golden."""
        limited = further_limit(data)
        if limited is not None:
            raise SessionError(relay.UNAVAILABLE, limited)
        if data["model"]["env"]:
            raise SessionError("request_invalid")
        if data.get("tools") is None:
            raise SessionError("decision_missing")
        if self._capability(agent) is None:
            # ADR-1027: the golden does not attest the program; nothing else runs instead
            raise SessionError(relay.UNAVAILABLE, relay.DETAIL_DEVICE_RUNTIME)

    def _check(self, data: Mapping[str, Any]) -> None:
        if (data["depth"] == 0) != (data["parent_session_id"] is None):
            raise SessionError("request_invalid")
        if runtime_unbounded(data["limits"]) and data["depth"] != 0:
            # only the hosted orchestrator's main session runs without a lifetime (`runtime_unbounded`)
            raise SessionError("request_invalid")
        if rest_ordered(data["limits"]) and data["depth"] != 0:
            # the hub orders the rest at the unit's lifetime for a main session only (`rests_at_limit`)
            raise SessionError("request_invalid")
        if archive_ordered(data) and data["depth"] == 0:
            # the final archive is ordered for a subagent only: a main session is kept until its export in any case
            raise SessionError("request_invalid")
        if data.get("restore") is not None and data.get("resume_claude_session_id") is not None:
            raise SessionError("request_invalid")
        program_check(data)
        model = data["model"]
        agent = _agent(data)
        if agent != "claude":
            self._further_check(data, agent)
        else:
            try:
                self.driver.model_env(model["access"], model["env"])
            except DriverError:
                raise SessionError("request_invalid") from None
        context = data["harness"]["context_markdown"]
        rules = data["harness"].get("personal_rules")
        prompt = data.get("initial_prompt")
        texts = [context] if prompt is None else [context, prompt["text"]]
        if rules is not None:
            texts.append(rules)
        if not context.strip() or (rules is not None and not rules.strip()):
            raise SessionError("request_invalid")
        if any("\x00" in text or not _encodable(text) for text in texts):
            raise SessionError("request_invalid")
        try:
            skills.check(data["harness"].get("skills"))
        except ValueError:
            raise SessionError("request_invalid") from None

    def _facts(self, data: Mapping[str, Any], restarted: bool) -> harness.SessionFacts:
        limits = data["limits"]
        audience = harness.Audience.of(data["depth"], data.get("profile"))
        return harness.SessionFacts(
            session_id=data["session_id"],
            task_id=data["task_id"],
            parent_session_id=data["parent_session_id"],
            depth=data["depth"],
            model_id=data["model"]["model_id"],
            memory_max=limits["memory_max"],
            cpu_quota=limits["cpu_quota"],
            tasks_max=limits["tasks_max"],
            runtime_max_sec=limits["runtime_max_sec"],
            runtime_unbounded=runtime_unbounded(limits),
            restarted=restarted,
            profile_name=audience.profile_name,
            brief=audience.brief,
            operations=audience.operations,
            withheld=audience.withheld,
        )

    def _fact_lines(self, data: Mapping[str, Any]) -> list[str]:
        return harness.fact_lines(self._facts(data, restarted=False), data["harness"]["context_markdown"])

    def _prepare(self, data: Mapping[str, Any], restarted: bool, resume: str | None) -> tuple[_Start, str, str]:
        """Token, harness text, its rules alone and a checked unit definition; ``sandbox_failed`` when the image is
        incomplete."""
        try:
            rules = harness.load_rules(self.paths.rules_file)
        except harness.HarnessError:
            raise SessionError("sandbox_failed") from None
        facts, switches = self._facts(data, restarted), frozenset(data["harness"].get("rule_switches", ()))
        text = harness.render(
            rules,
            facts,
            data["harness"]["context_markdown"],
            data["harness"].get("personal_rules"),
            skills.listed(skills.check(data["harness"].get("skills"))),
            switches=switches,
        )
        model, prompt = data["model"], data.get("initial_prompt")
        agent = _agent(data)
        if agent != "claude" and self._capability(agent) is None:
            raise SessionError("sandbox_failed")
        start = _Start(
            token=new_token(),
            agent=agent,
            kind="main" if data["depth"] == 0 else "subagent",
            model_id=model["model_id"],
            model_env=dict(model["env"]),
            access=model["access"],
            limits=dict(data["limits"]),
            resume=resume,
            prompt=None if prompt is None else (prompt["prompt_id"], prompt["text"]),
            harness_version=rules.version,
            speaker=None if prompt is None else prompt.get("speaker"),
            profile=data.get("profile"),
            tools=data.get("tools"),
        )
        try:
            self._command(data["session_id"], start)
        except DriverError:
            raise SessionError("request_invalid") from None
        except (unit.UnitError, OSError, ValueError):
            raise SessionError("sandbox_failed") from None
        return start, text, harness.rules_text(rules, facts.audience, switches)

    def _create(
        self, session_id: str, data: Mapping[str, Any], digest: str, staged: contexts.Staged | None = None
    ) -> None:
        resume = data.get("resume_claude_session_id")
        if staged is not None:
            resume = data["restore"]["claude_session_id"]
        try:
            start, text, rules = self._prepare(data, restarted=resume is not None, resume=resume)
        except SessionError as error:
            if staged is not None:
                contexts.discard(staged)
            if error.code == "sandbox_failed":
                self._fail_new(session_id)
            raise
        name = unit.user_name(session_id)
        base = self.paths.session_dir(session_id)
        undo: list[Callable[[], object]] = []
        try:
            if self.system.user_uid(name) is not None:
                raise SessionError("sandbox_failed")
            uid = free_uid(self.system.used_ids())
            self.system.add_user(name, uid, f"{base}/home")
            undo.append(lambda: self.system.remove_user(name))
            os.makedirs(self.paths.sessions_root, mode=0o755, exist_ok=True)
            # The base stays root's (0711): a session cannot replace work/ or home/ by links that root code follows.
            os.mkdir(base, BASE_MODE)
            undo.append(partial(self._drop_folder, session_id, base))
            os.chmod(base, BASE_MODE)
            folder_key = self._encrypt(session_id, base, data)
            self._layout(base, uid, start, data, staged)
            harness.write(self.paths.harness_file(session_id), text)
            undo.append(lambda: Path(self.paths.harness_file(session_id)).unlink(missing_ok=True))
            start_kind = "fresh" if resume is None else "replaced"
            keys = notice_keys(
                {},
                self._fact_lines(data),
                start=start_kind,
                sentence=_note(data),
                skill_set=skills.check(data["harness"].get("skills")),
            )
            meta = {
                "request_sha256": digest,
                **({} if folder_key is None else {"folder_key": folder_key}),
                "identity": _identity(data),
                "rest_at_limit": rest_ordered(data["limits"]),
                ARCHIVE_FIELD: archive_ordered(data),
                "access": data["model"]["access"],
                "program": relay.program_of(data.get("agent_program")).name,
                "profile": data.get("profile"),
                # the switches the rules of this start were read with: `get_reference` reads with the same
                "rule_switches": data["harness"].get("rule_switches", []),
                # the hub's moved-target rule of this start (ADR-1316 D-5), applied at each turn's end
                moved_target.FIELD: data.get(moved_target.FIELD),
                # the hub's question rule of this start (ADR-2194): only an older runner checks by it
                questions.FIELD: data.get(questions.FIELD),
                # the hub's early-stop rule of this start (#2194), applied to each accepted prompt and turn end
                early_stop.FIELD: data.get(early_stop.FIELD),
                "stopped_at": None,
                **keys,
                **rules_notice.keys({}, rules, start=start_kind),
            }
            self._write_meta(session_id, meta)
        except (OSError, SessionError):
            for step in reversed(undo):
                step()
            self._fail_new(session_id)
            raise SessionError("sandbox_failed") from None
        finally:
            if staged is not None:
                contexts.discard(staged)
        now = self.context.journal.clock.now()
        session = Session(
            id=session_id,
            uid=uid,
            token_sha256=_token_sha256(start.token),
            state="sandbox_ready",
            workspace=f"{base}/work",
            claude_session_id=start.resume,
            created_at=iso_ms(now),
        )
        self._ready(session, start, data)

    def _layout(
        self, base: str, uid: int, start: _Start, data: Mapping[str, Any], staged: contexts.Staged | None
    ) -> None:
        """The directories of a new session in its base, owned by its account: `work/`, `home/` and the runtime's own
        (`home/.claude` for Claude Code, the Codex state directory, the third program's settings directory;
        `_seed_runtime`), the restored workspace, for Claude Code the forgotten logins, and the organization's skills,
        which stay root's."""
        runtime = {"claude": ("home/.claude",), "codex": (unit.CODEX_STATE_DIR,)}.get(
            start.agent, ("home/.gemini", unit.AGY_STATE_DIR)
        )
        for sub in ("work", "home", *runtime):
            os.mkdir(f"{base}/{sub}", 0o700)
        owned = [f"{base}/work", f"{base}/home"]
        # a restored conversation names the session directory as its archive did (`agent_guest.shown`)
        seen = base if staged is None else contexts.staged_base(staged, base)
        self._seed_runtime(base, start.agent, owned, start.model_id, start.profile, work=f"{seen}/work")
        for path in owned:
            self.system.chown(path, uid)
        if staged is not None:
            contexts.restore(staged, base, lambda parent, name: self.system.chown(name, uid, dir_fd=parent))
        if start.agent == "claude":
            forget_logins(base)
        skills.install(base, data["harness"].get("skills"))

    @staticmethod
    def _seed_runtime(
        base: str,
        agent: AgentRuntime,
        owned: list[str],
        model_id: str | None = None,
        profile: Mapping[str, Any] | None = None,
        *,
        work: str | None = None,
    ) -> None:
        """The runtime's own files of a new session. ``work``: the work directory as the program will name it (None:
        ``<base>/work``), the one Claude Code is told to trust."""
        if agent == "claude":
            seeded = f"{base}/home/.claude/.claude.json"
            Path(seeded).write_text(claude_json(work or f"{base}/work"), encoding="utf-8")
            os.chmod(seeded, 0o600)
            owned.extend((f"{base}/home/.claude", seeded))
            return
        if agent == "agy":
            # The settings directory is session-owned (the program keeps its conversations and logs there); its
            # settings file is the root-owned source mounted read-only over a root-owned placeholder (`unit.py`).
            state = f"{base}/{unit.AGY_STATE_DIR}"
            source = f"{base}/{unit.AGY_SETTINGS_SOURCE}"
            target = f"{state}/{unit.AGY_SETTINGS_TARGET}"
            Path(source).write_text(antigravity_runtime.settings_text(), encoding="utf-8")
            Path(target).touch(mode=0o444, exist_ok=False)
            for path in (source, target):
                os.chmod(path, 0o444)
            owned.extend((f"{base}/home/.gemini", state))
            return
        state = f"{base}/{unit.CODEX_STATE_DIR}"
        source = f"{base}/{unit.CODEX_CONFIG_SOURCE}"
        target = f"{state}/{unit.CODEX_CONFIG_TARGET}"
        catalog_source = f"{base}/{unit.CODEX_CATALOG_SOURCE}"
        catalog_target = f"{state}/{unit.CODEX_CATALOG_TARGET}"
        # State is session-owned; the root-owned sources are mounted read-only over these ordinary root-owned
        # targets. The catalog names the hub's model (`codex_runtime.catalog_text`); a start without one gets an
        # empty catalog the configuration does not name (the program then offers no file edit).
        catalog = None if model_id is None else catalog_target
        Path(source).write_text(codex_runtime.config_text(catalog, model_id, profile=profile), encoding="utf-8")
        listed = '{"models": []}\n' if model_id is None else codex_runtime.catalog_text(model_id)
        Path(catalog_source).write_text(listed, encoding="utf-8")
        for placeholder in (target, catalog_target):
            Path(placeholder).touch(mode=0o444, exist_ok=False)
        os.chmod(state, 0o700)
        for path in (source, target, catalog_source, catalog_target):
            os.chmod(path, 0o444)
        owned.append(state)

    def _fail_new(self, session_id: str) -> None:
        """A session whose sandbox could not be created: recorded as ``failed`` so the ID is not reused."""
        now = self.context.journal.clock.now()
        session = Session(
            id=session_id,
            uid=-1,
            token_sha256=_token_sha256(new_token()),
            state="failed",
            workspace=f"{self.paths.session_dir(session_id)}/work",
            claude_session_id=None,
            created_at=iso_ms(now),
        )
        with self.context.journal.transaction() as db:
            self.context.state.save_session(session, db)
            body = {"state": "failed", "reason": "sandbox_failed", "at": iso_ms(now)}
            self.context.journal.insert(db, "session.state", body, session_id)

    def _resume(
        self,
        existing: Session,
        data: Mapping[str, Any],
        digest: str,
        restarted: bool,
        staged: contexts.Staged | None = None,
    ) -> None:
        """A suspended session (or one whose pending start was lost) gets a new token and harness file; with a
        ``restore`` (``staged``) its conversation files and workspace are first replaced by the staged ones."""
        try:
            self._resume_prepared(existing, data, digest, restarted, staged)
        finally:
            if staged is not None:
                contexts.discard(staged)

    def _resume_prepared(
        self,
        existing: Session,
        data: Mapping[str, Any],
        digest: str,
        restarted: bool,
        staged: contexts.Staged | None,
    ) -> None:
        folder_key = self._unlock(data) or self._meta(existing.id).get("folder_key")
        self._same_path(existing.id, staged)
        if data.get("fs_key") is not None:
            try:
                # the journal key again (its file opens again with the folder key; a lost one is written anew)
                self.sealer.put(existing.id, fscrypt.decode_key(data["fs_key"]))
            except OSError:
                raise SessionError("sandbox_failed") from None
        # the sandbox's own conversation first: the request names the one the runner read last, which is older when the
        # person began a new one just before the suspend
        resume = existing.claude_session_id or data.get("resume_claude_session_id")
        if staged is not None:
            resume = data["restore"]["claude_session_id"]
        elif _agent(data) == "codex" and not self._codex_resumes(replace(existing, claude_session_id=resume)):
            resume = None  # suspended before its first turn: nothing to resume, it starts a new thread as `reload` does
        start, text, rules = self._prepare(data, restarted=restarted, resume=resume)
        name = unit.user_name(existing.id)
        if self.system.user_uid(name) != existing.uid:
            raise SessionError("sandbox_failed")
        if resume is None:
            start_kind, sentence = "fresh", None
        elif staged is not None:
            start_kind, sentence = "replaced", _note(data)
        else:
            # this sandbox's own conversation; a start lost with a restart of the control process adds no sentence
            start_kind, sentence = "kept", RESUMED_SENTENCE if existing.state == "suspended" else None
        previous = self._meta(existing.id)
        keys = notice_keys(
            previous,
            self._fact_lines(data),
            start=start_kind,
            sentence=sentence,
            skill_set=skills.check(data["harness"].get("skills")),
        )
        try:
            base = self.paths.session_dir(existing.id)
            if staged is not None:
                contexts.restore(
                    staged, base, lambda parent, name: self.system.chown(name, existing.uid, dir_fd=parent)
                )
            if start.agent == "claude":
                forget_logins(base)
            skills.install(base, data["harness"].get("skills"))
            harness.write(self.paths.harness_file(existing.id), text)
            meta = {
                "request_sha256": digest,
                **({} if folder_key is None else {"folder_key": folder_key}),
                "identity": _identity(data),
                "rest_at_limit": rest_ordered(data["limits"]),
                ARCHIVE_FIELD: archive_ordered(data),
                "access": data["model"]["access"],
                "program": relay.program_of(data.get("agent_program")).name,
                "profile": data.get("profile"),
                # the switches the rules of this start were read with: `get_reference` reads with the same
                "rule_switches": data["harness"].get("rule_switches", []),
                # the hub's moved-target rule of this start (ADR-1316 D-5), applied at each turn's end
                moved_target.FIELD: data.get(moved_target.FIELD),
                # the hub's question rule of this start (ADR-2194): only an older runner checks by it
                questions.FIELD: data.get(questions.FIELD),
                # the hub's early-stop rule of this start (#2194), applied to each accepted prompt and turn end
                early_stop.FIELD: data.get(early_stop.FIELD),
                "stopped_at": None,
                **keys,
                **rules_notice.keys(previous, rules, start=start_kind),
            }
            self._write_meta(existing.id, meta)
        except OSError:
            raise SessionError("sandbox_failed") from None
        session = Session(
            id=existing.id,
            uid=existing.uid,
            token_sha256=_token_sha256(start.token),
            state="sandbox_ready",
            workspace=existing.workspace,
            claude_session_id=resume,
            created_at=existing.created_at,
        )
        self._ready(session, start, data)

    def _ready(self, session: Session, start: _Start, data: Mapping[str, Any]) -> None:
        """The accepted start: the session saved and journaled `sandbox_ready`. For a main session the record names the
        question rule this very start handed (`question_rule`, null for none; guest change `WORK-THROUGH-ACCEPTED`),
        so the runner checks the session by the start its guest accepted, not by the start it prepared last (#2310).
        The repositories with an open pull request of the task the start names (`pull_repos`, guest change
        `PULL-REPOS`) become known pull requests of the task in the same transaction (`draftpr.seed`)."""
        from agent_guest import draftpr  # noqa: PLC0415 - draftpr imports this module

        repos = list(data.get("pull_repos") or ())
        with self.context.journal.transaction() as db:
            self.context.state.save_session(session, db)
            body: dict[str, Any] = {
                "state": "sandbox_ready",
                "harness_version": start.harness_version,
                "at": self._at(),
            }
            if data["depth"] == 0:
                body[questions.FIELD] = data.get(questions.FIELD)
                if questions.ATTEMPT in data:
                    body[questions.ATTEMPT] = data[questions.ATTEMPT]
            if type(data.get(prompts.TURNS)) is int:
                prompts.started(db, session.id, data[prompts.TURNS])
            early_stop.started(db, session.id, data)
            self.context.journal.insert(db, "session.state", body, session.id)
            if repos:
                draftpr.seed(db, data["task_id"], repos)
        if repos:
            draftpr.known(self.context, data["task_id"], repos)
        self._starts[session.id] = start
        # a worker that a reload or the start-up hook was still replacing when the session was suspended: this start
        # has a worker of its own, and a prompt that waited with the old one would never run (`submit_codex`)
        self._reloading.pop(session.id, None)
        self._emit("sandbox_ready", session.id)

    # -- start --------------------------------------------------------------------------------------------

    def _spec(self, session_id: str, start: _Start) -> unit.SessionSpec:
        if self.interpreter is None:
            self.interpreter = unit.interpreter_paths(self.paths.python)
        if self.exec_paths is None:
            self.exec_paths = unit.load_exec_paths(self.paths.exec_paths_file, self.paths.build_file)
        python, lib_dynload = self.interpreter
        return unit.SessionSpec(
            session_id=session_id,
            token=start.token,
            python=python,
            lib_dynload=lib_dynload,
            exec_paths=self.exec_paths,
            kind="main" if start.kind == "main" else "subagent",
            model_env=start.model_env,
            agent=start.agent,
            claude=self.paths.claude,
            codex=self.paths.codex,
            agy=self.paths.agy,
            launcher=self.paths.launcher,
            # the name a restored conversation's paths carry (`agent_guest.shown`); None: the session's own
            shown_as=shown.read_root(self.paths.session_dir(session_id)),
        )

    def _command(self, session_id: str, start: _Start) -> tuple[list[str], dict[str, str]]:
        """The pane command (``systemd-run --pty`` with the session properties, launcher and agent command line) and
        the environment that carries the token: ``--setenv=NAME`` without value takes it from ``systemd-run``'s own
        environment, so the token never appears on a command line (``/proc/<pid>/cmdline`` is world-readable)."""
        spec = self._spec(session_id, start)
        limits = start.limits
        extra = [
            f"MemoryMax={limits['memory_max']}",
            unit.SWAP_MAX,
            f"CPUQuota={limits['cpu_quota']}%",
            f"TasksMax={limits['tasks_max']}",
            unit_runtime(limits, start.kind, 0 if start.since is None else self.monotonic() - start.since),
            f"TimeoutStopSec={STOP_TIMEOUT}",
        ]
        mode: UnitMode
        if start.agent == "codex":
            capability = self.codex_capability
            if capability != codex_runtime.Capability() or capability.binary != self.paths.codex:
                raise unit.UnitError("Codex capability is not available")
            command = unit.launcher_command(spec, [capability.binary, "app-server"])
            mode = "pipe"
        elif start.agent == "agy":
            found = self.agy_capability
            if found != antigravity_runtime.Capability() or found.binary != self.paths.agy:
                raise unit.UnitError("the third program's capability is not available")
            command = unit.launcher_command(spec, antigravity_runtime.argv(found.binary))
            mode = "pipe"
        else:
            launch = Launch(
                session_id=session_id,
                harness_file=self.paths.harness_file(session_id),
                resume_claude_session_id=start.resume,
                model_id=start.model_id,
                access=start.access,
                # the orchestrator's second server also on a resume after a pause in this VM
                # (`orchestrator.launch_configs`)
                mcp_configs=start.mcp_configs or orchestrator.launch_configs(self.context, session_id),
                disallowed=profiles.disallowed_tools(start.profile),
            )
            command = unit.launcher_command(spec, self.driver.argv(launch))
            mode = "pty"
        argv = unit.systemd_run(
            spec, command, unit_name=unit.UNIT_PREFIX + session_id, mode=mode, extra_properties=extra
        )
        env: dict[str, str] = {}
        for index, arg in enumerate(argv[: argv.index("--")]):
            name, _, value = arg.removeprefix("--setenv=").partition("=")
            if arg.startswith("--setenv=") and name in SECRET_ENV:
                argv[index] = f"--setenv={name}"
                env[name] = value
        return argv, env

    def start(self, session_id: str) -> bool:
        """Step 5 of 05 section 6.1; ``False`` when there is nothing to start (already started, ended)."""
        try:
            with self._lock:
                session = self.context.state.session(session_id)
                if session is None:
                    raise SessionError("not_found")
                start = self._starts.get(session_id)
                if session.state != "sandbox_ready" or start is None:
                    return False
                del self._starts[session_id]
                self._register_prompt(session_id, start)
                if start.agent != "claude":
                    launched = self._launch_codex(session, start)
                else:
                    launched = self._launch(session, start, first=True)
                if not launched:
                    return False
        except BaseException:
            self._not_replaced(session_id)  # one that is `agent_starting` already has no agent and no watcher
            raise
        self._emit("agent_starting", session_id)
        if start.agent != "claude":
            with self._lock:
                running = self._codex.get(session_id)
                if running is not None:
                    running.begin.set()
        return True

    def _write_codex_config(self, session_id: str, start: _Start) -> None:
        """The second program's configuration and model catalog of this launch (``codex_runtime.config_text``): the
        start's rights profile and model and, while the session is the claimed main orchestrator of this VM (or the
        start names further MCP configurations, ``reload``), the second MCP server - the same decision as the first
        program's ``mcp_configs`` (``_command``). The root-owned sources are replaced; the unit binds them read-only at
        its start (``unit._read_only_binds``), so the running program never sees a half-written file. Nothing for the
        other programs."""
        if start.agent != "codex":
            return
        base = self.paths.session_dir(session_id)
        catalog = None if start.model_id is None else f"{base}/{unit.CODEX_STATE_DIR}/{unit.CODEX_CATALOG_TARGET}"
        second = bool(start.mcp_configs or orchestrator.launch_configs(self.context, session_id))
        config = codex_runtime.config_text(catalog, start.model_id, profile=start.profile, orchestrator=second)
        texts = (
            (unit.CODEX_CONFIG_SOURCE, config),
            (
                unit.CODEX_CATALOG_SOURCE,
                '{"models": []}\n' if start.model_id is None else codex_runtime.catalog_text(start.model_id),
            ),
        )
        for name, text in texts:
            source = f"{base}/{name}"
            temporary = f"{source}.new"
            Path(temporary).write_text(text, encoding="utf-8")
            os.chmod(temporary, 0o444)
            os.replace(temporary, source)

    def _launch_codex(self, session: Session, start: _Start, *, first: bool = True) -> bool:
        """Start a pipe-mode unit; the worker owns initialization and every turn. The second program's configuration
        is written for this launch first (``_write_codex_config``). The first launch of a start journals
        ``agent_starting``; a reload (``first`` false) keeps the session's state."""
        try:
            self._write_codex_config(session.id, start)
            command, env = self._command(session.id, start)
        except (unit.UnitError, OSError, ValueError):
            self._fail(session, "sandbox_failed")
            return False
        if first:
            self._starting(session, start)
        running = _CodexRunning(
            replace(start, token=""),
            command,
            env,
            started=self.monotonic() if start.since is None else start.since,
            started_at=self.context.journal.clock.now(),
        )
        if start.agent == "codex":
            self._remember_piped(session.id, start, running.started)
            running.terminal = self._open_terminal(session, running)
        if start.prompt is not None:
            running.queued.add(start.prompt[0])
        self._codex[session.id] = running
        try:
            if running.terminal is not None:
                # only now: the first look comes at once, and one that does not find this launch ends the watch for good
                self._watch_in(running.terminal, partial(self._terminal_pass, session.id, running.terminal))
            running.thread = threading.Thread(
                target=self._codex_worker, args=(session.id, running), name="agent-guest-codex", daemon=True
            )
            running.thread.start()
        except BaseException:
            del self._codex[session.id]  # no worker runs: the caller ends the session (`_not_replaced`, `_give_up`)
            raise
        return True

    def _open_terminal(self, session: Session, running: _CodexRunning) -> terminal_pane.SessionTerminal:
        """The pane of this launch, there from the start like the first program's; ``_launch_codex`` has it watched."""
        terminal = terminal_pane.SessionTerminal(
            session_id=session.id,
            base=self.paths.session_dir(session.id),
            uid=session.uid,
            spec=self._spec(session.id, running.start),
            server=self.tmux,
            launch_dir=self.paths.launch_dir,
            sockets=self.paths.terminal_sockets,
            helper=(self.paths.helper_python, self.paths.helper),
            chown=self.system.chown,
            queue=partial(self._queue_typed, running),
        )
        terminal.open_pane()
        return terminal

    def _queue_typed(self, running: _CodexRunning, typed: Typed) -> bool:
        """Queue what a person asked for in the terminal; ``False`` when the worker takes nothing more. The check and
        the queueing are one step under the lock a suspend, a stop and a reload tell the worker to stop under, so
        nothing is queued behind them. It counts as open until its answer (``_CodexRunning.typed``)."""

        def done(answer: dict[str, Any] | None) -> None:
            with self._lock:
                self._answered(running, tracked)
            typed.done(answer)

        tracked = Typed(typed.kind, typed.text, done)
        with self._lock:
            if running.stop.is_set() or running.typed is None:
                return False
            running.typed.append(tracked)
            running.prompts.put(tracked)
        return True

    @staticmethod
    def _answered(running: _CodexRunning, typed: Typed) -> None:
        """(Under the lock.) ``typed`` is open no more."""
        if running.typed is not None and typed in running.typed:
            running.typed.remove(typed)

    def _refuse_typed(self, running: _CodexRunning) -> None:
        """The worker ``running`` takes nothing more from the terminal, and the terminal is told of everything still
        open that it was not taken. Called before the terminal closes."""
        with self._lock:
            waiting, running.typed = running.typed or [], None
            for typed in waiting:
                typed.done(None)

    def _terminal_pass(self, session_id: str, terminal: terminal_pane.SessionTerminal) -> float | None:
        """One look at the pane of a session of the second program: a client the person left ends the session as the
        first program's does, a pane that vanished (its tmux server ended) is opened again, and a socket or a launch
        file that could not be made is tried again (``SessionTerminal.ready``), after a growing pause both.

        systemd stops the client together with the session's unit and its ``systemd-run`` then answers 0 as well. So
        the client counts as left only while that unit and its program run, on two looks in a row: a unit that is being
        stopped is still active for the moment in which systemd stops its client first. An ended unit is the worker's,
        which reports how it ended (``_piped_end``) or lets the session rest."""
        running = self._codex.get(session_id)
        if self._closed.is_set() or running is None or running.terminal is not terminal or running.stop.is_set():
            return None
        if terminal.left():
            process = running.unit_process
            runs = process is not None and process.poll() is None
            if not runs or not self.system.unit_active(unit.UNIT_PREFIX + session_id):
                return self.watch_interval
            if not running.left:
                running.left = True
                return self.watch_interval
            ending = threading.Thread(
                target=self._terminal_left, args=(session_id, running), name="agent-guest-session-end", daemon=True
            )
            with self._lock:
                self._ending = [thread for thread in self._ending if thread.is_alive()]
                self._ending.append(ending)
            ending.start()
            return None
        pause = max(self.tmux_check, self.watch_interval)
        if (self._pane_alive(terminal.name) or terminal.left() or terminal.open_pane()) and terminal.ready():
            running.unopened = 0
            return pause
        running.unopened = min(running.unopened + 1, PANE_DOUBLINGS)
        return pause * float(2**running.unopened)

    def _terminal_left(self, session_id: str, running: _CodexRunning) -> None:
        """The person left: the program ends with its pipes, and its worker reports that end like every other one
        (``_finish_codex_worker``): with systemd's account of the unit and, within ``START_WINDOW_SECONDS``, the reason
        of a start that failed, as the end of the first program's pane. A program that does not end is stopped."""
        elapsed = running.left_after = self.monotonic() - running.started
        if running.protocol is not None:
            running.protocol.teardown()
        if running.thread is not None:
            running.thread.join(self.leave_seconds)
        if self._codex.get(session_id) is running:
            how = self._how_ended(session_id, running.started_at, 0, elapsed)
            self.fail_running(session_id, how.cause(), how.details)

    def _codex_worker(self, session_id: str, running: _CodexRunning) -> None:
        failed = False
        try:
            failed = self._run_codex_worker(session_id, running)
        except (OSError, subprocess.SubprocessError, ValueError):
            failed = True
        finally:
            self._finish_codex_worker(session_id, running, failed)

    def _run_codex_worker(self, session_id: str, running: _CodexRunning) -> bool:
        """Run initialization and the prompt loop; return whether the process failed."""
        running.begin.wait()
        if running.stop.is_set():
            return False
        process = self.codex_launcher(running.command, running.env)
        running.unit_process = process
        session = self.context.state.session(session_id)
        if session is None or running.stop.is_set():
            return False
        model_id = running.start.model_id
        instructions = Path(self.paths.harness_file(session_id)).read_text(encoding="utf-8")
        protocol: PipedSession
        tap: Tap | None = None
        # the rights profile's write right decides the file changes of both further programs
        writes = profiles.writes_files(self.profile(session_id))
        # the work directory as the program names it, which for a restored session is not the text on disk
        seen = shown.work(session.workspace)
        rules = Policy(session.workspace, self.paths.harness_file(session_id), writes=writes, shown=seen)
        if running.start.agent == "agy":
            tools = running.start.tools or {}
            protocol = antigravity_runtime.session(
                process.transport,
                seen,
                running.env["PLATFORM_SESSION_TOKEN"],
                model_id=model_id,
                access=running.start.access,
                paths=antigravity_runtime.path_check(rules),
                instructions=instructions,
                tools=antigravity_runtime.ToolLists(
                    permitted_kinds=frozenset(tools.get("permitted_kinds", ())),
                    disabled_tools=tuple(tools.get("disabled_tools", ())),
                ),
            )
        else:
            # every session of the second program: the hub's model (none only from a hub without the family's named
            # default: then the program's own), and every file change decided by the session's policy, as the third
            # program's permission requests (ADR-1027 amendment of 2026-12-13)
            tap = Tap(process.transport)
            protocol = CodexStdioSession(
                tap,
                # a resume names its thread only: the program finds the rollout in its state directory
                ThreadConfig(model_id, seen, instructions, resume_thread_id=running.start.resume),
                turn_timeout=float(running.start.limits["runtime_max_sec"]),
                paths=antigravity_runtime.path_check(rules),
            )
        running.protocol = protocol
        opened = protocol.start()
        if opened.failure is not None:
            return True
        if running.start.agent == "codex":
            self._codex_thread(session_id, opened.thread_id)
        if not self._piped_tools(session_id, running):
            return not running.stop.is_set()
        if running.terminal is not None and tap is not None and isinstance(protocol, CodexStdioSession):
            # one that cannot be served now is tried again with the looks at its pane (`_terminal_pass`)
            running.terminal.serve(protocol, tap, str(opened.thread_id))
        if running.interrupted is not None:
            self._codex_run(session_id, protocol, f"again-{secrets.token_hex(16)}", running.interrupted, running)
        with self._lock:
            if running.stop.is_set():
                return False  # the next worker takes the initial prompt
            initial = self._deferred.pop(session_id, None)  # its file stays until the prompt is decided (`_codex_turn`)
            if initial is not None:
                running.prompts.put(initial)  # under the lock: a reload either finds it here or in `_deferred`
        if initial is None:
            self._codex_ready(session_id, running.start)
        return self._codex_prompt_loop(session_id, running, process, protocol)

    def _codex_prompt_loop(
        self,
        session_id: str,
        running: _CodexRunning,
        process: codex_runtime.RunningProcess,
        protocol: PipedSession,
    ) -> bool:
        while not running.stop.is_set():
            try:
                prompt = running.prompts.get(timeout=self.watch_interval)
            except queue.Empty:
                if process.poll() is not None:
                    return True
                continue
            if prompt is None:
                return False
            try:
                if self._orchestrator_listed(session_id, running, process):
                    self._codex_take(session_id, protocol, prompt, running)
                elif isinstance(prompt, Typed):
                    prompt.done(None)  # the program ended before it got it
            finally:
                self._taken(running, prompt)
            if running.stop.is_set():
                return False
            current_session = self.context.state.session(session_id)
            if current_session is None or current_session.state in ENDED_STATES:
                return False
            if process.poll() is not None:
                return True
        return False

    def _codex_take(
        self, session_id: str, protocol: PipedSession, prompt: tuple[str, str] | Typed, running: _CodexRunning
    ) -> None:
        """Run what the worker took. One told to stop meanwhile hands the prompt on under the lock (``_codex_turn``,
        ``_hand_over``)."""
        if isinstance(prompt, Typed):
            self._typed(session_id, protocol, prompt, running)
        else:
            self._settle(running)
            self._codex_turn(session_id, protocol, prompt, running)

    def _taken(self, running: _CodexRunning, prompt: tuple[str, str] | Typed) -> None:
        """What the worker took waits no more."""
        with self._lock:
            if isinstance(prompt, Typed):
                self._answered(running, prompt)
            else:
                running.queued.discard(prompt[0])

    def _orchestrator_listed(
        self, session_id: str, running: _CodexRunning, process: codex_runtime.RunningProcess
    ) -> bool:
        """Hold a taken prompt while the session's imported orchestrator has not reached the program
        (``orchestrator.Orchestrator.awaits_tools``, which bounds the wait), as ``delivery`` holds it for the first
        program; ``False`` when the process ended meanwhile (the loop then ends with it). The wait holds no lock and the
        session stays between its turns, so the reload it waits for goes on: it tells this worker to stop, and
        ``_codex_turn`` hands the prompt to the next worker."""
        tools = orchestrator.orchestrator(self.context)
        while tools.awaits_tools(session_id) and not running.stop.wait(self.watch_interval):
            if process.poll() is not None:
                return running.stop.is_set()
        return True

    def _settle(self, running: _CodexRunning) -> None:
        """Hold a taken registered prompt while an ``interrupt`` settles (``settle_until``), as ``delivery`` holds it
        for the first program: a suspend that follows withdraws it (``suspend_piped``) and tells this worker to stop,
        which ends the wait. The wait holds no lock."""
        while True:
            with self._lock:
                left = 0.0 if running.settle_until is None else running.settle_until - self.monotonic()
            if left <= 0 or running.stop.wait(min(left, self.watch_interval)):
                return

    def _settled_at(self) -> float:
        """Until when an ``interrupt`` that ends a turn now holds the next registered prompt: as long as the first
        program's (``delivery``)."""
        from agent_guest import delivery  # noqa: PLC0415 - delivery imports this module

        return self.monotonic() + delivery.INTERRUPT_SETTLE_SECONDS

    def _typed(self, session_id: str, protocol: PipedSession, typed: Typed, running: _CodexRunning) -> None:
        """What a person asked for in the terminal of the second program: a text runs as a turn like the first
        program's typed one (``_codex_turn``), a shorter or a new conversation as the program's own exchange between
        two turns. ``typed.done`` is always called unless the session ends with it. A conversation that was shortened is
        journaled as the first program's hooks journal it: the hub then leaves a session alone whose last turn was
        refused as too long (``agent_hub.sessions.overflow``)."""
        if typed.kind == "prompt":
            self._codex_turn(session_id, protocol, (f"typed-{secrets.token_hex(16)}", typed.text), running, typed)
            return
        if running.stop.is_set() or not isinstance(protocol, CodexStdioSession):
            typed.done(None)
            return
        if typed.kind == "compact":
            self._hooked(session_id, "PreCompact")
            result = protocol.compact(f"compact-{secrets.token_hex(16)}", typed.done)
            code = None if result.failure is None else result.failure.code
            if code is None:
                self._hooked(session_id, "PostCompact")
                self.compacted(session_id)
            elif code == FailureCode.RESPONSE_FAILED and result.turn_id is None:
                typed.done(None)  # refused; with a turn it was answered already, and the failure ended the protocol
            elif code not in (FailureCode.INTERRUPTED, FailureCode.TURN_FAILED):
                raise OSError("the conversation was not shortened")
            return
        opened = protocol.renew()
        if opened.failure is not None or opened.thread_id is None:
            raise OSError("no new conversation")
        self._codex_thread(session_id, opened.thread_id, renewed=True)
        if running.terminal is not None:
            running.terminal.follow(opened.thread_id)
        typed.done(protocol.opened)

    def _hooked(self, session_id: str, event: str) -> None:
        """Journal an event of the second program, which has no hooks, as the first program's hook does."""
        with contextlib.suppress(JournalError):
            self.context.journal.append("session.hook", {"event": event, "decision": "none"}, session_id)

    def _piped_end(self, session_id: str, running: _CodexRunning) -> _End:
        """``_how_ended`` of a piped program that ended or broke its protocol. The end of its output comes a moment
        before the end of its process, so its exit status is waited for shortly; -1 without one."""
        code: int | None = None
        for _ in range(PIPED_END_LOOKS):
            code = None if running.unit_process is None else running.unit_process.poll()
            if code is not None or running.unit_process is None or running.stop.wait(self.watch_interval):
                break
        elapsed = self.monotonic() - running.started
        if running.left_after is not None:
            code, elapsed = 0, running.left_after  # what the terminal the person left ended with, and when
        return self._how_ended(session_id, running.started_at, -1 if code is None else code, elapsed)

    def _finish_codex_worker(self, session_id: str, running: _CodexRunning, failed: bool) -> None:
        told = running.stop.is_set() or session_id in self._stopping
        # outside the lock, as the first program's (`_ended`): the journal lookup may take a moment
        how = self._piped_end(session_id, running) if failed and not told else None
        self._refuse_typed(running)
        if running.protocol is not None:
            running.protocol.teardown()  # closes the terminal's connections too
        if running.terminal is not None:
            running.terminal.close()
        ended = False
        with self._lock:
            current_running = self._codex.get(session_id)
            stopped = running.stop.is_set() or session_id in self._stopping
            if current_running is running:
                del self._codex[session_id]
                ended = True
            session = self.context.state.session(session_id)
            if how is not None and not stopped and session is not None and session.state not in ENDED_STATES:
                if session.state == "idle" and how.rests:
                    self._rest(session)
                else:
                    self._fail(session, how.cause(session.state == "agent_starting"), how.details)
        if failed and not running.stop.is_set():
            # a worker that was told to stop (a stop, or a reload whose next unit has the same name) leaves the unit
            # to the one that stopped it
            self.system.stop_unit(unit.UNIT_PREFIX + session_id)
        if ended:
            self._emit("agent_ended", session_id)

    def _piped_tools(self, session_id: str, running: _CodexRunning) -> bool:
        """Wait until the program listed the platform tools of the guest's MCP server with its run's token
        (``toolsready.ready``, HOT-09: as for Claude Code, a prompt is never delivered to an agent without the tools);
        ``False`` when the run was stopped meanwhile or ``tools_seconds`` passed - then ``guest.error
        tools_unavailable`` is journaled and the start fails ``agent_start_failed``."""
        deadline = self.monotonic() + self.tools_seconds
        while not toolsready.ready(self.context, session_id):
            if self.monotonic() >= deadline:
                with contextlib.suppress(JournalError):
                    self.context.journal.append("guest.error", {"code": TOOLS_UNAVAILABLE}, session_id)
                return False
            if running.stop.wait(self.watch_interval):
                return False
        return True

    def _codex_thread(self, session_id: str, thread_id: str | None, *, renewed: bool = False) -> None:
        """Record the thread the second program answered as the session's conversation (``claude_session_id``): the
        checkpoint exports its rollout (``contexts``), a resume continues it, and the next ``session.state`` names it
        (``_codex_ready``, ``_codex_idle``) as the first program's states name its conversation. A session that is past
        its start, and one whose person began the conversation (``renewed``), journals its current state again with the
        ID in the same transaction (decisions/GST-05.md no. 8, as ``transcript.tui_up``): the next state may be
        ``suspended``, which names none, and the runner would go on with the former conversation. A thread ID that is
        no UUID - the form every conversation ID of the platform has (``guest/objects.json``) - is not recorded: such a
        session runs, but has nothing a checkpoint could save."""
        if thread_id is None or not contexts.CONVERSATION_ID_RE.fullmatch(thread_id):
            return
        with self._lock:
            session = self.context.state.session(session_id)
            if session is None or session.claude_session_id == thread_id:
                return
            self._codex_unused(session_id, thread_id)  # a new thread: a resumed one is the session's already
            session = replace(session, claude_session_id=thread_id)
            with self.context.journal.transaction() as db:
                self.context.state.save_session(session, db)
                if session.state in RUNNING_STATES and (renewed or session.state != "agent_starting"):
                    body = self._codex_state_body(session, session.state)
                    self.context.journal.insert(db, "session.state", body, session_id)

    def _codex_state_body(self, session: Session, state: str) -> dict[str, Any]:
        """The ``session.state`` body of a transition of a piped program: the thread the second program runs on."""
        body: dict[str, Any] = {"state": state, "at": self._at()}
        if session.claude_session_id is not None:
            body["claude_session_id"] = session.claude_session_id
        return body

    def _codex_ready(self, session_id: str, start: _Start) -> None:
        """A start without an initial prompt: a new conversation of the second program waits in its terminal for the
        first one (``prompt_delivering``), as the first program's does; a resumed one rests (``idle``), as the runner
        reports the first program's, and so does the third program, which has no terminal."""
        state = "prompt_delivering" if start.agent == "codex" and start.resume is None else "idle"
        with self._lock:
            session = self.context.state.session(session_id)
            if session is not None and session.state == "agent_starting":
                body = self._codex_state_body(session, state)
                with self.context.journal.transaction() as db:
                    self.context.state.save_session(_with_state(session, state), db)
                    self.context.journal.insert(db, "session.state", body, session_id)

    def _codex_turn(
        self,
        session_id: str,
        protocol: PipedSession,
        prompt: tuple[str, str],
        running: _CodexRunning | None = None,
        typed: Typed | None = None,
    ) -> None:
        """One registered prompt as a turn. The first accepted prompt of a run that continues a thread (``resume``:
        a resume or a restore) or of a reload carries the pending session notice first (``take_notice``: the runner's
        restore note and the current facts, or the reload's sentence, and all of the current rules, which wait for the
        next prompt when the program would refuse the text as too long) - the piped program has no hook that would hand
        it over, as the first program's ``notice`` hook does. The check that the worker still serves the session and
        the prompt's acceptance (which makes the session ``working``) happen under the lock, so a ``reload`` either sees
        the session ``working`` and refuses, or has told this worker to stop before: then the prompt goes to the
        session's next worker (``_hand_over``) instead of a turn on a protocol the reload tears down.

        ``typed``: the text comes from the session's terminal, so it is no registered prompt but a typed one, decided
        as the first program's (``PromptRegistry.decide`` without an ID); the terminal gets the program's answer."""
        prompt_id, text = prompt
        with self._lock:
            if running is not None and running.stop.is_set():
                if typed is None:
                    self._hand_over(session_id, prompt, running)
                else:
                    typed.done(None)
                return
            registry = PromptRegistry(self.context.journal, self.context.state)

            def stage(sender: str | None) -> None:
                # before the acceptance, with its sender line: an accepted text is never lost and never without it;
                # a typed text may be the one of a registration, whose sender it then has
                self._turn_file_write(session_id, _with_sender(text, sender), None)

            try:
                accepted, speaker = registry.decide(
                    session_id,
                    text,
                    # exactly its own unused registration, never typed text: a row a newer turn withdrew does not run
                    prompt_id=prompt_id if typed is None else None,
                    stage=stage if isinstance(protocol, CodexStdioSession) else None,
                )
            except StateError:
                accepted, speaker = False, None
            if running is not None:
                running.queued.discard(prompt_id)  # decided: it waits no more (`suspend_piped`)
                if accepted:
                    running.settle_until = None
            kept = self._deferred_file_read(session_id)
            if kept is not None and kept[0] == prompt_id:
                Path(self._deferred_file(session_id)).unlink(missing_ok=True)  # decided: no later process runs it
        if not accepted:
            Path(self._turn_file(session_id)).unlink(missing_ok=True)
            if typed is not None:
                typed.done(None)
            return
        submitted = normalise(text)
        # the scope of a person's instruction for the early-stop rule, as the first program's hook sets it (#2194)
        turn_rules.prompt_accepted(self.context, self._meta(session_id), session_id, submitted, speaker)
        submitted = self._with_notice(session_id, _with_sender(text, speaker), running)
        self._codex_run(session_id, protocol, prompt_id, submitted, running, typed=typed)

    def _codex_run(
        self,
        session_id: str,
        protocol: PipedSession,
        prompt_id: str,
        submitted: str,
        running: _CodexRunning | None = None,
        *,
        typed: Typed | None = None,
    ) -> None:
        """Run ``submitted``, a text the session accepted, as a turn and report its end. The turn file names it until
        then, with the length of the conversation before it (``_unrecorded_turn``). The turn's output and the end of the
        turn are journaled together: a restart finds a turn that still runs or one that is over, never its output with
        a session that is still ``working``. A failure that names its error class (``ProtocolFailure.stop_error``) is
        the end of a turn the program can follow with the next one; every other failure but an interrupt ends the
        session."""
        if isinstance(protocol, CodexStdioSession):
            session = self.context.state.session(session_id)
            self._turn_file_write(session_id, submitted, None if session is None else contexts.rollout_length(session))
            result = protocol.turn(prompt_id, submitted, on_started=None if typed is None else typed.done)
        else:
            result = protocol.turn(prompt_id, submitted)
        stop_error = None if result.failure is None else result.failure.stop_error
        if result.failure is not None and stop_error is None and result.failure.code != FailureCode.INTERRUPTED:
            if result.record is not None:
                self.context.journal.append(result.record.kind, result.record.body, session_id)
            # the worker's end says how the program ended (`_finish_codex_worker`)
            raise OSError("Codex turn failed")
        moved: int | None = None
        early: dict[str, Any] | None = None
        checked: tuple[int, str | None] | None = None
        if result.failure is None:  # an interrupted or failed turn has no final text to read
            # a successful turn's final text against the hub's rules, as the first program's `Stop` reads it, only for
            # a session whose start carried the early-stop rule: without it the turn ends as before #2194
            meta, final = self._meta(session_id), _final_text(result)
            moved, early = turn_rules.piped_turn_ended(self.context, meta, session_id, final)
            checked = turn_rules.checked(self.context, meta, session_id, final, (moved, early))
        ended: str | None = None
        if isinstance(protocol, CodexStdioSession):
            self._codex_used(session_id, completed=result.failure is None)
            if result.failure is None or stop_error is not None:  # an interrupt ends a turn without a hook
                ended = "Stop" if stop_error is None else "StopFailure"
        with self._lock:  # a next worker starts after both: it never loses its own turn file here
            if running is not None and running.settle_until is not None:
                running.settle_until = self._settled_at()  # counted from the turn's end
            self._codex_idle(
                session_id, moved, early, checked=checked, record=result.record, ended=ended, stop_error=stop_error
            )
            with contextlib.suppress(OSError):  # the state says that no turn runs: nothing reads it any more
                Path(self._turn_file(session_id)).unlink(missing_ok=True)

    def _with_notice(self, session_id: str, submitted: str, running: _CodexRunning | None) -> str:
        """``submitted`` behind the pending session notice (``_codex_turn``). Only a reload names further MCP
        configurations: its sentence is told on a new thread as well."""
        if running is None or (running.start.resume is None and not running.start.mcp_configs):
            return submitted
        # a byte of the notice takes at most six in the program's line and the two line ends four
        notice = self.take_notice(session_id, room=(MAX_PROMPT - prompt_size(submitted) - 4) // 6)
        return f"{notice}\n\n{submitted}" if notice else submitted

    def _hand_over(self, session_id: str, prompt: tuple[str, str], running: _CodexRunning) -> None:
        """(Under the lock.) A registered prompt that the stopped worker ``running`` had taken but did not run: in
        front of the queue of the session's current worker when a reload has started it, else in front of the prompts
        kept with ``running`` (``handed``) until the reload moves them there. The reload drained the prompts the worker
        had not taken yet when it told the worker to stop, so this one came before every one of them: the queue's
        order stays (Review 2 of #1138)."""
        current = self._codex.get(session_id)
        if current is None or current is running:
            running.handed.insert(0, prompt)
            return
        if prompt[0] not in current.queued:
            current.queued.add(prompt[0])
            _put_first(current.prompts, prompt)

    def _codex_idle(
        self,
        session_id: str,
        moved: int | None = None,
        early: dict[str, Any] | None = None,
        *,
        checked: tuple[int, str | None] | None = None,
        record: Record | None = None,
        ended: str | None = None,
        stop_error: str | None = None,
    ) -> None:
        """``working`` -> ``idle`` after a turn of a piped program, with the version of the moved-target rule its final
        text matched (``moved_target``), the early stop it ended with (``early_stop``), the version of the rule that
        found none with the turn's scope (``early_stop_checked``, ``early_stop_scope``) and the error class of a failed
        turn (``stop_error``), as ``control.mark_idle`` names them for the first program. ``record``: the turn's output,
        and ``ended``: the event of its turn end (``session.hook``), journaled in the same transaction, also when the
        session is no longer ``working``."""
        with self.context.journal.transaction() as db:
            if record is not None:
                self.context.journal.insert(db, record.kind, record.body, session_id)
            if ended is not None:
                self.context.journal.insert(db, "session.hook", {"event": ended, "decision": "none"}, session_id)
            session = self.context.state.session(session_id)
            if session is None or session.state != "working":
                return
            self.context.state.save_session(_with_state(session, "idle"), db)
            body = self._codex_state_body(session, "idle")
            if stop_error is not None:
                body["stop_error"] = stop_error
            if moved is not None:
                body["moved_target"] = moved
            if early is not None:
                body["early_stop"] = early
            if checked is not None:
                body.update(early_stop.proof(checked))
            self.context.journal.insert(db, "session.state", body, session_id)

    def submit_codex(self, session_id: str, prompt_id: str, text: str) -> bool:
        """Queue one already-registered prompt for the selected Codex session. While a reload replaces the worker, the
        prompt waits with the old one behind those it left (``handed``) and goes to the next one with them; a session
        that is being stopped or suspended refuses it: its worker takes none any more."""
        with self._lock:
            if self.agent_kind(session_id) == "claude":
                return False
            if session_id in self._stopping:
                raise SessionError("state_conflict")
            running = self._codex.get(session_id)
            replaced = running is None
            session = self.context.state.session(session_id)
            if replaced:
                running = self._reloading.get(session_id)
                if running is None and session is not None and session_id in self._found:
                    running = self._adopt(session)  # a prompt right after a restart of the control process
            if running is None or session is None or session.state in ENDED_STATES:
                raise SessionError("state_conflict")
            if prompt_id in running.queued or any(prompt_id == waiting for waiting, _text in running.handed):
                return True
            running.queued.add(prompt_id)
            if replaced:
                running.handed.append((prompt_id, text))
            else:
                running.prompts.put((prompt_id, text))
            return True

    def interrupt_codex(self, session_id: str) -> None:
        """End the running turn of a piped program. The worker of one that can be suspended (``suspend_piped``) then
        holds the next registered prompt for a moment (``_settle``), noted before the program is asked because the turn
        may end at once; the third program's goes on at once, as no suspend can follow."""
        with self._lock:
            running = self._codex.get(session_id)
            if running is None or running.protocol is None:
                raise SessionError("state_conflict")
            protocol, before = running.protocol, running.settle_until
            if self.agent_kind(session_id) in PANE_RUNTIMES:
                running.settle_until = self._settled_at()
        if protocol.interrupt().failure is not None:
            with self._lock:
                running.settle_until = before
            raise SessionError("state_conflict")

    def suspend_piped(self, session_id: str) -> None:
        """``suspend`` of the second program (``control_routes/control.py``): from ``idle`` or ``prompt_delivering``, by
        a worker of this process; everything else is ``state_conflict``, and so is the third program, which cannot
        continue a conversation. The check and the begin of the stop are one step under the lock the worker accepts
        (``_codex_turn``) and the routes and the terminal queue (``submit_codex``, ``_queue_typed``) a prompt under, so
        no turn begins in between and nothing is queued behind the stop.

        A prompt that waits with the worker becomes the next turn, so the suspend is refused, also while the worker
        holds what a person typed before its turn (``_CodexRunning.typed``); a reload, a stop and an initial prompt
        nobody decided yet (the runner hands that one over only once) refuse it as well. Only while an ``interrupt``
        settles (``settle_until``: a credit or model pause) the pause comes first, as for the first program: each
        waiting registration is dropped (``prompts.drop``) and the runner hands it over again with the resume. A text
        typed in the terminal has no such copy: the terminal is told that it was not taken (``_refuse_typed``)."""
        with self._lock:
            session = self.context.state.session(session_id)
            running = self._codex.get(session_id)
            if (
                session is None
                or session.state not in ("idle", "prompt_delivering")
                or self.agent_kind(session_id) not in PANE_RUNTIMES
                or running is None
                or session_id in self._stopping
                or session_id in self._deferred
                or self._deferred_file_read(session_id) is not None
            ):
                raise SessionError("state_conflict")
            settling = running.settle_until is not None and self.monotonic() < running.settle_until
            if not settling and (running.queued or running.typed):
                raise SessionError("state_conflict")
            for prompt_id in sorted(running.queued):
                prompts.drop(self.context.journal, session_id, prompt_id)
            prepared = self._prepare_stop(session_id, "suspended")
        if prepared is not None:
            self._finish_stop(session_id, "suspended", *prepared)

    def _launch(self, session: Session, start: _Start, *, first: bool) -> bool:
        """Write the launch file, open the tmux session and watch the run (under the lock); the first launch of a start
        journals ``agent_starting``. ``False`` when the session failed instead."""
        session_id = session.id
        launch_file = f"{self.paths.launch_dir}/{session_id}.json"
        # One status file per run: a watcher of an earlier run never reads the status of a later one.
        status_file = f"{self.paths.launch_dir}/{session_id}.{secrets.token_hex(4)}.status"
        try:
            command, env = self._command(session_id, start)
            tmux.write_launch(launch_file, command, status_file, env)
        except (unit.UnitError, DriverError, OSError, ValueError):
            self._fail(session, "sandbox_failed")
            return False
        if first:
            self._starting(session, start)
        name = tmux.session_name(session_id)
        try:
            self.tmux.new_session(name, [self.paths.helper_python, "-I", self.paths.helper, "exec", launch_file])
        except (tmux.TmuxError, OSError, subprocess.SubprocessError):
            Path(launch_file).unlink(missing_ok=True)
            self._fail(self.context.state.session(session_id) or session, "agent_start_failed")
            return False
        running = _Running(status_file=status_file, started=self.monotonic(), start=replace(start, token=""))
        self._running[session_id] = running
        self._remember_run(
            session_id, status_file, deferred=self._deferred.get(session_id), resumed=start.resume is not None
        )
        running.started_at = self.context.journal.clock.now()
        self._start_watch(session_id, running)
        return True

    def waits_resumed(self, session_id: str) -> bool:
        """The session's agent resumed an existing conversation and waits in its terminal without a prompt: state
        ``prompt_delivering``, its current run started with ``--resume`` (``run.resumed`` of the meta file, also
        after a restart of the control process) and without an initial prompt (``run.deferred_prompt_id``), first
        program only. Such a session is between turns like an ``idle`` one: a wake without input (``terminal_wake``,
        ``telegram_wake``, ``platform_wake``, ADR-1495 section 7), whose runner marks it ``idle``, leaves it there
        until a prompt comes. A true start (no ``--resume``) and a resume with a prompt of its own are never it."""
        session = self.context.state.session(session_id)
        if session is None or session.state != "prompt_delivering" or session.claude_session_id is None:
            return False
        run = self._meta(session_id).get("run")
        if not isinstance(run, dict) or run.get("resumed") is not True or run.get("deferred_prompt_id") is not None:
            return False
        try:
            return self.agent_kind(session_id) == "claude"
        except relay.RelayError:
            return False

    def waits_fresh(self, session_id: str) -> bool:
        """The session's agent started a new conversation and waits in its terminal for a first prompt it does not have:
        state ``prompt_delivering``, its current run without ``--resume`` and without an initial prompt
        (``run.deferred_prompt_id``; the second program's run: ``_CodexRunning.start``). A moved hosted orchestrator
        waits like this while its runner holds the first prompt until the import of its state
        (``orchestrator.Orchestrator.import_state``)."""
        session = self.context.state.session(session_id)
        if session is None or session.state != "prompt_delivering":
            return False
        piped = self._codex.get(session_id)
        if piped is not None:
            # only `_codex_ready` makes a piped session wait like this; its first prompt makes it `working`
            return piped.start.agent == "codex"
        run = self._meta(session_id).get("run")
        if not isinstance(run, dict) or run.get("resumed") is not False or run.get("deferred_prompt_id") is not None:
            return False
        try:
            return self.agent_kind(session_id) == "claude"
        except relay.RelayError:
            return False

    def restart(self, session_id: str) -> bool:
        """Run the agent of a session that is still ``agent_starting`` again (module docstring); ``False`` when the
        session is not starting any more (accepted, stopped, failed, being stopped) or its run is unknown (a run
        re-attached after a restart of the control process: its command line is not known)."""
        return self._rerun(session_id, "agent_starting", lambda start, session: start)

    def reload(self, session_id: str, mcp_configs: tuple[str, ...], sentence: str) -> bool:
        """Run the agent of an ``idle`` session - or of one that resumed its conversation and waits in its terminal
        without a prompt (``waits_resumed``: between turns as well) - again with ``--resume`` and the further MCP
        configurations ``mcp_configs`` (the main orchestrator's second server after its claim, 05-runner.md section
        17.5); the session notice of the resumed conversation carries ``sentence`` once. ``False`` when the session is
        in neither state, has no conversation yet, is being stopped or its run is unknown. Like ``restart``: a new
        token, the state stays (nothing journaled), ``agent_ended`` and ``agent_starting`` are emitted. A session whose
        new conversation still waits for its first prompt (``waits_fresh``) has nothing to resume: its agent runs again
        as it started, with ``mcp_configs``. Only the imported orchestrator's reload meets one."""
        if self.agent_kind(session_id) == "codex":
            return self._reload_codex(session_id, mcp_configs, sentence)
        fresh = self.waits_fresh(session_id)

        def change(start: _Start, session: Session) -> _Start:
            return replace(start, resume=None if fresh else session.claude_session_id, mcp_configs=mcp_configs)

        state = "prompt_delivering" if fresh or self.waits_resumed(session_id) else "idle"
        return self._rerun(session_id, state, change, sentence=sentence, fresh=fresh)

    def _reload_codex(self, session_id: str, mcp_configs: tuple[str, ...], sentence: str) -> bool:
        """``reload`` of the second program: its worker and unit end, and a new unit runs on the same thread
        (``thread/resume``) with the configuration of this launch (``_write_codex_config``: the orchestrator's second
        server); the first prompt carries the notice with ``sentence``. Like the first program's: a new token, the
        state stays (nothing journaled), ``agent_ended`` and ``agent_starting`` are emitted. ``False`` when the session
        is neither idle nor waits for its first prompt (``waits_fresh``), has no thread yet, is being stopped or its
        worker is unknown. What a person typed and no turn has yet is refused in the terminal, which closes. A thread
        that has had no turn has no rollout, and the program refuses to resume it (a moved orchestrator, whose prompt
        the runner holds until the import): the new unit then starts a new thread, whose ID replaces the old one
        (``_codex_thread``)."""
        with self._lock:
            session = self.context.state.session(session_id)
            running = self._codex.get(session_id)
            if (
                session is None
                or not (session.state == "idle" or self.waits_fresh(session_id))
                or session_id in self._stopping
                or running is None
                or session.claude_session_id is None
            ):
                return False
            state = session.state
            # first, as the first program's (`_rerun`): an error here leaves the session with its worker
            start = replace(
                running.start,
                token=new_token(),
                resume=session.claude_session_id if self._codex_resumes(session) else None,
                mcp_configs=mcp_configs,
                prompt=None,
                since=None,
            )
            # its worker's end is no exit of the agent and emits nothing: it is no longer the session's worker
            del self._codex[session_id]
            self._reloading[session_id] = running
            running.stop.set()
            running.begin.set()
            # the prompts it has not taken yet go to the next worker (`_hand_over`), never lost with the old one
            running.handed.extend(_drain_and_end(running.prompts))
            self._refuse_typed(running)
            protocol = running.protocol
        try:
            if protocol is not None:
                protocol.teardown()
            if running.terminal is not None:
                running.terminal.close()  # before the next launch opens a pane of the same name
            self.system.stop_unit(unit.UNIT_PREFIX + session_id)
            if running.thread is not None:
                # a prompt it held (`_orchestrator_listed`) is handed back before the next worker takes a later one
                running.thread.join(5)
            self._emit("agent_ended", session_id)
            launched = self._launch_next(session_id, state, running, start, sentence=sentence)
        except BaseException:
            self._not_replaced(session_id, running)
            raise
        if not launched:
            self._not_replaced(session_id, running)
        return launched

    def _retire(self, session_id: str, replaced: _CodexRunning) -> bool:
        """(Under the lock.) ``replaced`` stands in ``_reloading`` no longer; ``False`` when it did not any more."""
        if self._reloading.get(session_id) is not replaced:
            return False
        del self._reloading[session_id]
        return True

    def _launch_next(
        self,
        session_id: str,
        state: str,
        replaced: _CodexRunning,
        start: _Start,
        *,
        sentence: str | None = None,
        interrupted: str | None = None,
    ) -> bool:
        """The worker and unit that follow ``replaced`` (``_reloading``) on the session's thread, with the prompts it
        left; ``False`` when the session left ``state``, is being stopped or got another worker meanwhile."""
        with self._lock:
            if not self._retire(session_id, replaced) or session_id in self._codex:
                return False
            session = self.context.state.session(session_id)
            if session is None or session.state != state or session_id in self._stopping:
                return False
            if sentence is not None:
                self._add_notice(session_id, sentence)
            renewed = replace(session, token_sha256=_token_sha256(start.token))
            with self.context.journal.transaction() as db:
                self.context.state.save_session(renewed, db)
            if not self._launch_codex(renewed, start, first=False):
                return False
            # in their order: a prompt the old worker had taken first (`_hand_over`), then the drained queue, then what
            # came during the reload (`submit_codex`). No ID can be there already or twice: the new worker was made
            # under this lock without one of them, and `submit_codex` took each ID once while the old worker kept it in
            # `queued` or `handed`
            handed, replaced.handed = list(replaced.handed), []
            current = self._codex[session_id]
            current.interrupted = interrupted
            for waiting in handed:
                current.queued.add(waiting[0])
                current.prompts.put(waiting)
        self._emit("agent_starting", session_id)
        with self._lock:
            started = self._codex.get(session_id)
            if started is not None:
                started.begin.set()
        return True

    def _codex_resumes(self, session: Session) -> bool:
        """Whether the thread of ``session`` is resumed. Only one known to have had no turn (``UNUSED_THREAD``) and
        without a rollout is replaced by a new one. A thread whose rollout is missing although it had turns is resumed
        and the start fails, as the first program's does: its context is never dropped without a word."""
        unused = self._meta(session.id).get(UNUSED_THREAD)
        known = session.claude_session_id is not None and session.claude_session_id != unused
        return known or self._codex_has_rollout(session)

    def _codex_used(self, session_id: str, *, completed: bool) -> None:
        """After a turn: the thread has one on record when the turn was ``completed`` or its rollout is there. The
        program's answer to the turn is no evidence: it comes before the record, and a thread that a restart ended
        between the two cannot be resumed (``_codex_resumes`` then starts a new one, on which the text runs again)."""
        with self._lock:
            session = self.context.state.session(session_id)
            if completed or (session is not None and contexts.rollout_length(session)):
                self._codex_unused(session_id, None)

    def _codex_unused(self, session_id: str, thread_id: str | None) -> None:
        """(Under the lock.) Keep in the meta file that ``thread_id`` has no turn on record yet, None once it has one
        (``_codex_used``). A file that cannot be written ends nothing: without the mark the thread counts as one with
        turns."""
        meta = self._meta(session_id)
        if meta.get(UNUSED_THREAD) == thread_id:
            return
        try:
            self._write_meta(session_id, {**meta, UNUSED_THREAD: thread_id})
        except OSError:
            sys.stderr.write(f"agent-guest-control: conversation of session {session_id} not marked\n")

    def _codex_has_rollout(self, session: Session) -> bool:
        """Whether the thread of ``session`` was recorded: its rollout is on disk (``contexts.rollout``, ``strict``).
        Any error of the search - the session's, the state or a dated directory, the file itself - counts as one with
        it, so a conversation is never dropped for a read error."""
        try:
            base = os.open(self.paths.session_dir(session.id), files.DIR_FLAGS)
            try:
                return contexts.rollout(base, str(session.claude_session_id), session.uid, strict=True) is not None
            finally:
                os.close(base)
        except (files.FilesError, OSError):
            return True

    def _rerun(
        self,
        session_id: str,
        state: str,
        change: Callable[[_Start, Session], _Start],
        *,
        sentence: str | None = None,
        fresh: bool = False,
    ) -> bool:
        with self._lock:
            session = self.context.state.session(session_id)
            running = self._running.get(session_id)
            if (
                session is None
                or session.state != state
                or session_id in self._stopping
                or running is None
                or running.start is None
                or (state != "agent_starting" and not fresh and session.claude_session_id is None)
            ):
                return False
            start = replace(change(running.start, session), token=new_token())
            running.stopped = True  # its watcher must not report the end as an exit of the agent
            del self._running[session_id]
            # last: an error above leaves no mark; the start-up hook leaves the session alone meanwhile (`_handled`)
            self._rerunning.add(session_id)
        launched = False
        try:
            self.system.stop_unit(unit.UNIT_PREFIX + session_id)
            self.tmux.kill_session(tmux.session_name(session_id))
            self._emit("agent_ended", session_id)
            with self._lock:
                session = self.context.state.session(session_id)
                if session is None or session.state != state or session_id in self._stopping:
                    return False
                if sentence is not None:
                    self._add_notice(session_id, sentence)
                renewed = replace(session, token_sha256=_token_sha256(start.token))
                with self.context.journal.transaction() as db:
                    self.context.state.save_session(renewed, db)
                launched = self._launch(renewed, start, first=False)
                if launched:
                    self._rerunning.discard(session_id)  # with the new run: its end is its own watcher's from now on
        finally:
            if not launched:
                self._not_replaced(session_id)
        if launched:
            self._emit("agent_starting", session_id)
        return launched

    def _not_replaced(self, session_id: str, replaced: _CodexRunning | None = None) -> None:
        """The agent ended for a next run (``_rerun``, ``_reload_codex``, ``_resume_piped``: ``replaced`` is the worker
        it had) that did not come, or its first run did not (``start``), so no prompt is taken for one. A session that
        still counts as running has no agent and nobody who watches it: it ends ``agent_exited`` - unless this control
        process ends itself, whose next one finds the session (``reattach``)."""
        with self._lock:
            self._rerunning.discard(session_id)
            if replaced is not None:
                self._retire(session_id, replaced)
            session = self.context.state.session(session_id)
            left = session is not None and session.state in RUNNING_STATES and not self._handled(session_id)
        if left and not self._closed.is_set():
            self._give_up(session_id)
            self._emit("agent_ended", session_id)

    def _add_notice(self, session_id: str, sentence: str) -> None:
        """Add ``sentence`` to the pending session notice (one without changed facts when there is none yet)."""
        meta = self._meta(session_id)
        pending = meta.get("notice")
        if not isinstance(pending, dict):
            pending = {"sentences": [], "facts": _lines(meta.get("facts")) or []}
        pending["sentences"] = [*(_lines(pending.get("sentences")) or []), sentence]
        meta["notice"] = pending
        self._write_meta(session_id, meta)

    def _register_prompt(self, session_id: str, start: _Start) -> None:
        """Register the initial prompt through the prompt registry of GST-03 (05 §6.1 step 5, §4.6 no. 7) with its
        sender line (ADR-083 section 1); a prompt the registry refuses (its ``prompt_id`` was accepted before, or
        names another text) is not delivered."""
        if start.prompt is None:
            return
        prompt_id, text = start.prompt
        try:
            PromptRegistry(self.context.journal, self.context.state).register(
                session_id, prompt_id, text, start.speaker
            )
        except StateError:
            start.prompt = None
            return
        self._deferred[session_id] = start.prompt

    def _starting(self, session: Session, start: _Start) -> None:
        now = self._at()
        with self.context.journal.transaction() as db:
            self.context.state.save_session(_with_state(session, "agent_starting"), db)
            body: dict[str, Any] = {"state": "agent_starting", "harness_version": start.harness_version, "at": now}
            if session.claude_session_id is not None:
                body["claude_session_id"] = session.claude_session_id
            self.context.journal.insert(db, "session.state", body, session.id)

    def deferred_prompt(self, session_id: str) -> tuple[str, str] | None:
        """The initial prompt that did not fit on the command line (``(prompt_id, text)``), handed out once."""
        with self._lock:
            Path(self._deferred_file(session_id)).unlink(missing_ok=True)
            return self._deferred.pop(session_id, None)

    def take_notice(self, session_id: str, room: int | None = None) -> str | None:
        """The next text of the pending session notice for a reader that gets it for certain (``hand_notice``)."""
        text, mark = self.hand_notice(session_id, room)
        if mark is not None:
            self.notice_told(session_id, mark)
        return text

    def hand_notice(self, session_id: str, room: int | None = None) -> tuple[str | None, str | None]:
        """The next text of the pending session notice, each handed out once: the facts and skills (``_take_facts``),
        then the rules that changed (``rules_notice.take``), part by part. For a prompt with ``room`` bytes left it is
        all of the facts and, when they fit, all of the rules. With it the mark for ``notice_told`` when rules are in
        it: they go out again unless their delivery is confirmed."""
        with self._lock:
            meta = self._meta(session_id)
            told = _take_facts(meta)
            while room is not None and (more := _take_facts(meta)) is not None:
                told = f"{told}\n\n{more}"
            text, mark = (told, None) if isinstance(meta.get("notice"), dict) else rules_notice.take(meta, told, room)
            if text is not None:
                self._write_meta(session_id, meta)
            return text, mark

    def notice_told(self, session_id: str, mark: str) -> None:
        """The answer with the rules of ``mark`` went out (``rules_notice.told``)."""
        with self._lock:
            meta = self._meta(session_id)
            if rules_notice.told(meta, mark):
                self._write_meta(session_id, meta)

    def compacted(self, session_id: str) -> None:
        """The session's conversation was compacted (hook ``PostCompact``): one that runs on an old system prompt gets
        the current rules again (``rules_notice.compacted``)."""
        with self._lock:
            meta = self._meta(session_id)
            if rules_notice.compacted(meta):
                self._write_meta(session_id, meta)

    # -- end of the agent ---------------------------------------------------------------------------------

    def _start_watch(self, session_id: str, running: _Running) -> None:
        """Watch a running agent (``_watch_pass``). One that cannot be watched is not kept as the session's agent, so
        the caller ends the session (``_not_replaced``, ``_give_up``)."""
        running.checked = self.monotonic()
        try:
            self._watch_in(running, partial(self._watch_pass, session_id, running))
        except BaseException:
            running.stopped = True  # a look that still comes reports nothing (`_ended`)
            self._running.pop(session_id, None)
            raise

    def _watch_in(self, key: object, look: Callable[[], float | None]) -> None:
        """Run ``look`` as a job on the one watchers' thread of the process (``ticker.py``, HOT-55), woken whenever a
        file of the launch directory changes (the status file of an ended run is moved there)."""
        with self._lock:
            if self._watcher is None:
                self._watcher = Ticker("agent-guest-session")
            watcher = self._watcher
        watcher.schedule(key, look)
        watcher.watch(key, self.paths.launch_dir)

    def _watch_pass(self, session_id: str, running: _Running) -> float | None:
        """One look at a running agent: its status file, and every ``tmux_check`` seconds whether its pane is still
        there (``_pane_alive``). The next look comes after ``tmux_check`` seconds when the launch directory is watched
        (a status file wakes the job at once), else after ``watch_interval``; ``None`` once the run ended."""
        if self._closed.is_set():
            return None
        code = tmux.read_status(running.status_file)
        if code is None and self.monotonic() - running.checked >= self.tmux_check:
            running.checked = self.monotonic()
            if not self._pane_alive(tmux.session_name(session_id)):
                code = tmux.read_status(running.status_file)
                code = -1 if code is None else code
        if code is None:
            assert self._watcher is not None
            watched = self._watcher.watching(running)
            return max(self.tmux_check, self.watch_interval) if watched else self.watch_interval
        # The end in a thread of its own: stopping the unit, the capture's last read and scan take seconds, and the
        # watchers of the other sessions must not wait for them.
        ending = threading.Thread(
            target=self._ended,
            args=(session_id, running, code, self.monotonic() - running.started),
            name="agent-guest-session-end",
            daemon=True,
        )
        with self._lock:
            self._ending = [thread for thread in self._ending if thread.is_alive()]
            self._ending.append(ending)
        ending.start()
        return None

    def _pane_alive(self, name: str) -> bool:
        """Whether the tmux session ``name`` is still there. One ``list-sessions`` answers for every running agent for
        half of ``tmux_check`` (one tmux call instead of one per session); a name it does not list - or a listing that
        failed - is asked once more on its own (``has-session``), so only tmux itself decides that a pane is gone."""
        now = self.monotonic()
        # reused for half a check at most: a pane that ends without a status file is seen within 1.5 checks
        if now - self._listed_at >= self.tmux_check / 2:
            self._listed, self._listed_at = self.tmux.list_sessions(), now
        listed = self._listed
        return (listed is not None and name in listed) or self.tmux.has_session(name)

    def _ended(self, session_id: str, running: _Running, code: int, elapsed: float) -> None:
        ended = False
        # outside the lock: the journal lookup may take a moment; a stop of the session needs no answer
        told = running.stopped or session_id in self._stopping
        how = None if told else self._how_ended(session_id, running.started_at, code, elapsed)
        with self._lock:
            if running.status_file:
                Path(running.status_file).unlink(missing_ok=True)
            if self._running.get(session_id) is not running:
                return  # an earlier run of a resumed session
            del self._running[session_id]
            session = self.context.state.session(session_id)
            stopped = running.stopped or session_id in self._stopping
            if how is not None and session is not None and not stopped and session.state not in ENDED_STATES:
                if session.state == "idle" and how.rests:
                    self._rest(session)
                else:
                    self._fail(session, how.cause(), how.details)
                ended = True
        if ended:
            # The pane ended; the unit may outlive it (a killed tmux server): stop it, close what is left.
            self.system.stop_unit(unit.UNIT_PREFIX + session_id)
            self.tmux.kill_session(tmux.session_name(session_id))
        self._emit("agent_ended", session_id)

    def _how_ended(self, session_id: str, started_at: float | None, code: int, elapsed: float) -> _End:
        """How the agent of a session ended by itself, the same for every program: ``code`` its exit status."""
        name = unit.UNIT_PREFIX + session_id
        oom = code != SANDBOX_EXIT and self.system.oom_killed(name, started_at)
        # a kill for a shortage of the whole VM is the platform's, not the session's own work: `agent_exited`, which
        # the hub answers with a new attempt of the interrupted instruction (`agent_hub.sessions.recovery.CAUSES`)
        vm_short = oom and self.system.vm_out_of_memory(name, started_at)
        if vm_short:
            sys.stderr.write(f"agent-guest-control: session {session_id} ended by the VM's out-of-memory killer\n")
        details = self._end_details(session_id, started_at, code, elapsed)
        # the bound of a main session's unit, not an end of its agent's work (`rests_at_limit`)
        rests = (
            code != SANDBOX_EXIT
            and not oom
            and rests_at_limit(details, self._meta(session_id).get("rest_at_limit") is True)
        )
        reason: str | None = None
        if code == SANDBOX_EXIT:
            reason = "sandbox_failed"
        elif oom:
            # a short VM also within the start window: the start did not fail, so the checkpoint is not to blame
            # (`agent_start_failed` marks a restored checkpoint as a start failure)
            reason = "agent_exited" if vm_short else "oom"
        return _End(details, reason, rests, elapsed < START_WINDOW_SECONDS)

    def _rest(self, session: Session) -> None:
        """(Under the lock.) No turn ran when the unit reached its lifetime: the session rests as after the runner's
        idle suspend (`suspend`), with its conversation and workspace; the next wake resumes it in a new unit (task
        01a29fc0)."""
        sys.stderr.write(f"agent-guest-control: session {session.id} rests at its unit's runtime limit\n")
        self._transition(session, "suspended")
        self._mark_stopped(session.id)

    def _end_details(self, session_id: str, started_at: float | None, code: int, elapsed: float) -> dict[str, Any]:
        """The ``details`` of the ``failed`` record of an agent that ended by itself: ``exit_status`` (the status the
        pane's command ended with, ``tmux.read_status``; -1 when the pane vanished without one), ``run_seconds`` (how
        long this run of the agent lasted) and systemd's own account of the unit (``System.unit_end``: ``main_exit``,
        ``unit_result``, ``runtime_limit``). No output of the agent: its pane holds the conversation."""
        details: dict[str, Any] = {"exit_status": code, "run_seconds": max(int(elapsed), 0)}
        details.update(self.system.unit_end(unit.UNIT_PREFIX + session_id, started_at))
        return details

    def fail_running(self, session_id: str, reason: str, details: Mapping[str, Any] | None = None) -> bool:
        """End a live session ``failed`` with ``reason`` (the guest's own decision, e.g. ``hook_unavailable``): unit
        stopped, pane closed. False when the session is unknown, has ended or is being stopped."""
        with self._lock:
            session = self.context.state.session(session_id)
            if session is None or session.state in ENDED_STATES or session_id in self._stopping:
                return False
            running = self._running.get(session_id)
            if running is not None:
                running.stopped = True  # the watcher must not report the end it sees as an exit of the agent
            codex = self._codex.get(session_id)
            if codex is not None:
                codex.stop.set()
                codex.begin.set()
                codex.prompts.put(None)
                if codex.protocol is not None:
                    codex.protocol.teardown()
            self._fail(session, reason, details)
        self.system.stop_unit(unit.UNIT_PREFIX + session_id)
        if self.agent_kind(session_id) in PANE_RUNTIMES:
            self.tmux.kill_session(tmux.session_name(session_id))
        return True

    def _fail(self, session: Session, reason: str, details: Mapping[str, Any] | None = None) -> None:
        with self.context.journal.transaction() as db:
            self.context.state.save_session(_with_state(session, "failed"), db)
            body: dict[str, Any] = {"state": "failed", "reason": reason, "at": self._at()}
            if session.claude_session_id is not None:
                body["claude_session_id"] = session.claude_session_id
            if details:
                body["details"] = dict(details)
            self.context.journal.insert(db, "session.state", body, session.id)
        self._starts.pop(session.id, None)
        self._mark_stopped(session.id)

    # -- stop ---------------------------------------------------------------------------------------------

    def stop(self, session_id: str, final: str = "stopped") -> None:
        """Stop the unit and close the tmux session; the session ends ``stopped`` (or ``suspended``, GST-06)."""
        if final not in ("stopped", "suspended"):
            raise ValueError(final)
        prepared = self._prepare_stop(session_id, final)
        if prepared is not None:
            self._finish_stop(session_id, final, *prepared)

    def _finish_stop(self, session_id: str, final: str, session: Session, codex: _CodexRunning | None) -> None:
        """The system's part of a stop ``_prepare_stop`` began, outside the lock, and the session's end."""
        try:
            self.system.stop_unit(unit.UNIT_PREFIX + session_id)
            if self.agent_kind(session_id) in PANE_RUNTIMES:
                self.tmux.kill_session(tmux.session_name(session_id))
            # A unit registered by systemd-run between the first stop and the closed window is stopped as well.
            self.system.stop_unit(unit.UNIT_PREFIX + session_id)
        finally:
            if codex is not None and codex.thread is not None and codex.thread is not threading.current_thread():
                codex.thread.join(5)
            with self._lock:
                self._transition(self.context.state.session(session_id) or session, final)
                self._mark_stopped(session_id)
                if final == "suspended":
                    self._set_suspending(session_id, False)
                self._stopping.discard(session_id)

    def _prepare_stop(self, session_id: str, final: str) -> tuple[Session, _CodexRunning | None] | None:
        """Close the manager-owned stop window and signal its known run."""
        with self._lock:
            session = self.context.state.session(session_id)
            if session is None:
                raise SessionError("not_found")
            if session.state in FINAL_STATES or session.state == final or session_id in self._stopping:
                return None
            if final == "suspended" and session.state == "sandbox_ready":
                raise SessionError("state_conflict")
            self._stopping.add(session_id)
            running = self._running.get(session_id)
            if running is not None:
                running.stopped = True
            codex = self._codex.get(session_id)
            if codex is not None:
                codex.stop.set()
                codex.begin.set()
                codex.prompts.put(None)
                self._refuse_typed(codex)
                if codex.protocol is not None:
                    codex.protocol.teardown()
            self._starts.pop(session_id, None)
            self._deferred.pop(session_id, None)
            Path(self._deferred_file(session_id)).unlink(missing_ok=True)
            if final == "stopped":
                self._transition(session, "stopping")
            else:
                self._set_suspending(session_id, True)
            return session, codex

    def _set_suspending(self, session_id: str, value: bool) -> None:
        """Record (or clear) a running suspend in the meta file: the session's state says nothing until it ended."""
        meta = self._meta(session_id)
        if value:
            meta["suspending"] = True
        else:
            meta.pop("suspending", None)
        try:
            self._write_meta(session_id, meta)
        except OSError:
            sys.stderr.write("agent-guest-control: suspend of a session not recorded\n")

    def _transition(self, session: Session, state: str) -> None:
        with self.context.journal.transaction() as db:
            self.context.state.save_session(_with_state(session, state), db)
            self.context.journal.insert(db, "session.state", {"state": state, "at": self._at()}, session.id)

    def _mark_stopped(self, session_id: str) -> None:
        """Record the end of the session in its meta file; a full disk that refuses it leaves the end in memory
        (``end_time``), so the cleanup still finds the session (ADR-539)."""
        meta = self._meta(session_id)
        if meta:
            now = self.context.journal.clock.now()
            meta["stopped_at"] = now
            try:
                self._write_meta(session_id, meta)
            except OSError:
                self._stopped[session_id] = now
                sys.stderr.write("agent-guest-control: end of a session not recorded\n")

    def end_time(self, session_id: str, meta: Mapping[str, Any]) -> float | None:
        """When the session ended: its meta file's ``stopped_at``, else what ``_mark_stopped`` or the cleanup kept in
        memory, None when unknown."""
        found = meta.get("stopped_at")
        return found if isinstance(found, int | float) else self._stopped.get(session_id)

    # -- restart of the control process ---------------------------------------------------------------

    def _remember_run(
        self, session_id: str, status_file: str, deferred: tuple[str, str] | None, *, resumed: bool = False
    ) -> None:
        """What a restarted control process needs to watch this run (meta file, root only; never the prompt text), and
        whether the run resumed an existing conversation (``resumed``, ``waits_resumed``)."""
        meta = self._meta(session_id)
        meta["run"] = {
            "status_file": status_file,
            "started_at": self.context.journal.clock.now(),
            "deferred_prompt_id": None if deferred is None else deferred[0],
            "resumed": resumed,
        }
        try:
            self._write_meta(session_id, meta)
            if deferred is not None:
                self._deferred_file_write(session_id, deferred)
        except OSError:
            sys.stderr.write("agent-guest-control: run of a session not recorded\n")

    def _remember_piped(self, session_id: str, start: _Start, since: float) -> None:
        """``_remember_run`` of the second program: its pipes end with the control process, so a restarted one needs
        what starts the unit again (``KEPT_START``) and ``since`` when the run counts against its runtime limit."""
        # one the replaced worker had taken and nobody decided yet is only in its file (`_codex_turn`)
        deferred = self._deferred.get(session_id) or self._deferred_file_read(session_id)
        meta = self._meta(session_id)
        meta["run"] = {
            "started_at": self.context.journal.clock.now(),
            "deferred_prompt_id": None if deferred is None else deferred[0],
            "since": since,
            "start": {name: getattr(start, name) for name in KEPT_START},
        }
        try:
            self._write_meta(session_id, meta)
            if deferred is not None:
                self._deferred_file_write(session_id, deferred)
        except OSError:
            sys.stderr.write("agent-guest-control: run of a session not recorded\n")

    def _turn_file(self, session_id: str) -> str:
        return f"{self.paths.session_dir(session_id)}/{TURN_FILE}"

    def _turn_file_write(self, session_id: str, text: str, after: int | None) -> None:
        """Keep the running turn's ``text`` and ``after``, the length of the conversation before the program got it
        (None: it did not get it yet, or that length is unknown). On a full disk the turn runs without it: only a
        restart before the program recorded it would then lose it."""
        path = self._turn_file(session_id)
        try:
            _write_json(path, ".turn-", {"text": text, "after": after})
        except OSError:
            Path(path).unlink(missing_ok=True)  # never an older turn's text
            sys.stderr.write("agent-guest-control: turn of a session not recorded\n")

    def _unrecorded_turn(self, session: Session) -> str | None:
        """The text of the running turn when the program did not record it in its conversation; None when it did.

        The program's own record decides, not its answer to the turn: it records a prompt after that answer and before
        the first step on it. So a prompt it recorded never runs again, and one it did not record runs again although
        it may have been answered. Where the record cannot be read the text runs again: a step done twice is seen in the
        conversation, a lost instruction is not."""
        try:
            value = json.loads(Path(self._turn_file(session.id)).read_text(encoding="utf-8"))
            text, after = str(value["text"]), value["after"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        recorded = isinstance(after, int) and contexts.rollout_holds(session, text, after)
        return None if recorded else text

    def _deferred_file(self, session_id: str) -> str:
        return f"{self.paths.session_dir(session_id)}/{DEFERRED_FILE}"

    def _deferred_file_write(self, session_id: str, prompt: tuple[str, str]) -> None:
        """The deferred initial prompt until it is handed out, for a piped program until it is accepted or refused
        (``_codex_turn``); root 0600 in the root-owned session directory, which the session's user cannot list:
        encrypted with the session's folder, ADR-776 section 4."""
        _write_json(self._deferred_file(session_id), ".prompt-", {"prompt_id": prompt[0], "text": prompt[1]})

    def _deferred_file_read(self, session_id: str) -> tuple[str, str] | None:
        try:
            value = json.loads(Path(self._deferred_file(session_id)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        prompt_id, text = (value.get("prompt_id"), value.get("text")) if isinstance(value, dict) else (None, None)
        return (prompt_id, text) if isinstance(prompt_id, str) and isinstance(text, str) else None

    def reattach(self) -> dict[str, str]:
        """The start-up hook of a restarted control process (05 section 6.1; AUD-01 A-05): ``{session_id: action}``.

        * a running agent (``RUNNING_STATES``) is watched again from the status file and start time of its run
          (meta file; without them only the tmux session's end is seen); a deferred initial prompt that was not
          handed out yet is restored from its root-only file, so the TUI-ready watcher still delivers it
        * a ``sandbox_ready`` session whose pending start (token, model, prompt) was lost cannot start any more: it
          fails with ``agent_start_failed`` (unless the runner already repeated the request)
        * a ``stopping`` session finishes its stop, and a running session whose suspend was recorded but not finished
          (meta ``suspending``) finishes it as ``suspended`` - not watched again, which would end it ``agent_exited``
        * a running session of the second program goes on in its state: the program reads its turns from pipes of the
          control process and ended with them, so a new unit continues the same thread (``_resume_piped``)
        * one of the third program, one whose start was not recorded and, after a boot of the VM, every one of the
          second program fails ``agent_exited``

        The control process serves requests already, so a session it started or runs again itself is left alone
        (``_handled``). Each session is on its own: an error is logged, ends that session (``_give_up``) and keeps no
        other one from going on.
        """
        actions: dict[str, str] = {}
        for listed in self.context.state.sessions():
            try:
                action = self._reattach(listed.id)
            except Exception:
                sys.stderr.write(f"agent-guest-control: session {listed.id} not attached again\n")
                traceback.print_exc(file=sys.stderr)
                action = self._give_up(listed.id)
            if action is not None:
                actions[listed.id] = action
        return actions

    def _handled(self, session_id: str) -> bool:
        """(Under the lock.) Whether this control process has the session's agent, its start, its stop or its reload in
        hand; a stand-in for the former process's worker (``_adopt``) is none of them."""
        replaced = self._reloading.get(session_id)
        return (
            (replaced is not None and not replaced.adopted)
            or session_id in self._running
            or session_id in self._codex
            or session_id in self._starts
            or session_id in self._stopping
            or session_id in self._rerunning
        )

    def _reattach(self, session_id: str) -> str | None:
        """``reattach`` of one session: its action, or the state it ended in meanwhile; None when there is nothing to do
        or a request took the session over."""
        action: str | None = None
        with self._lock:
            session = self.context.state.session(session_id)
            self._found.discard(session_id)  # no prompt adopts it after this look (`submit_codex`)
            if session is None or self._handled(session_id):
                return None
            # A recorded suspend is finished below, outside the lock (``stop`` takes it).
            suspending = session.state in RUNNING_STATES and self._meta(session_id).get("suspending") is True
            if session.state not in RUNNING_STATES or suspending:
                self._reloading.pop(session_id, None)  # a prompt adopted it and it ended before this start-up hook
            if session.state in RUNNING_STATES and not suspending:
                action = self._go_on(session)
            elif session.state == "sandbox_ready":
                self._fail(session, "agent_start_failed")
                action = "failed"
            adopted = self._reloading.get(session_id)
        if suspending:
            self.stop(session_id, "suspended")
            return "suspended"
        if session.state == "stopping":
            self.stop(session_id)
            return "stopped"
        if action == "resumed" and adopted is not None:
            if not self._resume_piped(session, adopted):
                left = self.context.state.session(session_id)
                action = left.state if left is not None and left.state in ENDED_STATES else None
        elif action == "failed":
            self._clear(session_id)
        return action

    def _go_on(self, session: Session) -> str:
        """(Under the lock.) What ``reattach`` does with a running session: its action."""
        if self.agent_kind(session.id) == "claude":
            self._watch_again(session)
            return "watched"
        if self._reloading.get(session.id) or self._adopt(session):  # adopted by a prompt before (`submit_codex`)
            return "resumed"
        self._fail(session, "agent_exited")
        return "failed"

    def _give_up(self, session_id: str) -> str | None:
        """``reattach`` or ``_not_replaced`` left the session without an agent: its stand-in goes, so no prompt waits
        for a worker that never comes, and the session ends ``agent_exited``, which the hub answers with a new attempt.
        The state it ended in, None when it did not."""
        with self._lock:
            replaced = self._reloading.get(session_id)
            if replaced is not None and replaced.adopted:
                del self._reloading[session_id]
            session = self.context.state.session(session_id)
            if session is None or self._handled(session_id):
                return None
            ended = session.state
            if ended not in ENDED_STATES:
                ended = "failed"
                try:
                    self._fail(session, "agent_exited")
                except Exception:  # the journal takes nothing: the other sessions still go on
                    sys.stderr.write(f"agent-guest-control: end of session {session_id} not journaled\n")
                    return None
        self._clear(session_id)
        return ended

    def _clear(self, session_id: str) -> None:
        """Stop the unit and close the pane of a session that ended, each also when the other one cannot be."""
        self._tried(session_id, partial(self.system.stop_unit, unit.UNIT_PREFIX + session_id))
        self._close_pane(session_id)

    def _close_pane(self, session_id: str) -> None:
        """Close the pane and remove its launch files. What stays never ends the session: the next launch writes the
        launch file anew and looks after its pane (``_terminal_pass``), and the session's work needs neither."""
        self._tried(session_id, partial(self.tmux.kill_session, tmux.session_name(session_id)))
        for path in Path(self.paths.launch_dir).glob(f"{session_id}.*"):
            self._tried(session_id, partial(path.unlink, missing_ok=True))

    def _tried(self, session_id: str, step: Callable[[], object]) -> None:
        """Run one step of a session's clean-up, once more when it fails; the second failure is logged."""
        for last in (False, True):
            try:
                step()
                return
            except (tmux.TmuxError, OSError, subprocess.SubprocessError):
                if last:
                    sys.stderr.write(f"agent-guest-control: clean-up of session {session_id} not finished\n")

    def _adopt(self, session: Session) -> _CodexRunning | None:
        """(Under the lock.) Stand in for the worker that the former control process had for a session of the second
        program: it takes the prompts until the next one is there. None when its start was not recorded, and after a
        boot of the VM, which leaves no harness file below ``/run``: the session ends then as the first program's, whose
        pane is gone. An initial prompt that was neither accepted nor refused is delivered again, also when another
        prompt ran before it."""
        run = self._meta(session.id).get("run")
        run = run if isinstance(run, dict) else {}
        kept, since = run.get("start"), run.get("since")
        if not isinstance(kept, dict) or set(kept) != set(KEPT_START):  # `_remember_piped` alone records one
            return None
        if not isinstance(since, int | float):
            return None
        if not os.path.isfile(self.paths.harness_file(session.id)):
            return None
        prompt = self._deferred_file_read(session.id)
        if prompt is not None and prompt[0] == run.get("deferred_prompt_id"):
            self._deferred[session.id] = prompt
        else:
            prompt = None
        start = _Start(
            token=new_token(),
            agent=self.agent_kind(session.id),
            model_env={},
            resume=None,  # decided once the former program is gone (`_resume_piped`)
            prompt=prompt,
            since=since,
            **{**kept, "mcp_configs": tuple(kept["mcp_configs"])},
        )
        adopted = _CodexRunning(start, [], {}, queued=set() if prompt is None else {prompt[0]}, adopted=True)
        self._reloading[session.id] = adopted
        return adopted

    def _stands_in(self, session_id: str, adopted: _CodexRunning) -> bool:
        """Whether ``adopted`` still stands for the session's worker; one that does not any more is retired."""
        with self._lock:
            if self._reloading.get(session_id) is adopted and not self._handled(session_id):
                return True
            self._retire(session_id, adopted)
            return False

    def _resume_piped(self, session: Session, adopted: _CodexRunning) -> bool:
        """Go on with a session of the second program after a restart of the control process, like ``_reload_codex``:
        a new token and unit on the same thread, the state stays and nothing is journaled; the unit gets the rest of the
        runtime limit (``_Start.since``), at least the second in which systemd ends it by that limit. A turn that ran is
        continued: with its own text when the conversation does not hold it (``_unrecorded_turn``), else with
        ``RESTARTED_SENTENCE``. A prompt that waited comes again from the runner, as for the first program.
        ``adopted`` is the stand-in of the former process's worker; once it is no longer the session's, a stop or a new
        start came in between, whose unit, pane and files are not touched. ``False`` when the session did not go on
        here."""
        if not self._stands_in(session.id, adopted):
            return False
        self.system.stop_unit(unit.UNIT_PREFIX + session.id)
        # both read once the program is gone: it records no more
        resume = session.claude_session_id if self._codex_resumes(session) else None
        interrupted = None
        if session.state == "working":
            interrupted = self._unrecorded_turn(session) or harness.notice([RESTARTED_SENTENCE], [], []).text
        with self._lock:  # with the look: a new start opens its pane and writes its turn under this lock
            if not self._stands_in(session.id, adopted):  # the stop of the unit may have taken long
                return False
            if interrupted is None:
                with contextlib.suppress(OSError):  # the next turn replaces it, and no other state reads it
                    Path(self._turn_file(session.id)).unlink(missing_ok=True)
            self._close_pane(session.id)  # what the former process kept for its pane: the next one must not open it
        self._emit("agent_ended", session.id)
        start = replace(adopted.start, resume=resume)
        if not self._launch_next(session.id, session.state, adopted, start, interrupted=interrupted):
            self._not_replaced(session.id, adopted)
            return False
        return True

    def _watch_again(self, session: Session) -> None:
        run = self._meta(session.id).get("run")
        run = run if isinstance(run, dict) else {}
        status_file, started_at, deferred = run.get("status_file"), run.get("started_at"), run.get("deferred_prompt_id")
        if not isinstance(status_file, str) or not status_file.startswith(f"{self.paths.launch_dir}/{session.id}."):
            status_file = ""  # unknown: the end is seen when the tmux session is gone
        now = self.context.journal.clock.now()
        elapsed = now - started_at if isinstance(started_at, int | float) and 0 <= started_at <= now else 0.0
        prompt = self._deferred_file_read(session.id)
        if isinstance(deferred, str) and prompt is not None and prompt[0] == deferred:
            self._deferred[session.id] = prompt
        started = started_at if isinstance(started_at, int | float) and elapsed else None
        running = _Running(status_file=status_file, started=self.monotonic() - elapsed, started_at=started)
        self._running[session.id] = running
        self._start_watch(session.id, running)

    # -- retention --------------------------------------------------------------------------------------

    def saved(self, session_id: str, began: float) -> None:
        """An export of the session that began at ``began`` was handed out to its last byte, or found nothing to save
        (``control_routes/context.py``). When the session had ended (``stopped``/``failed``) before it began, the host
        holds its final state and its directories may leave the guest (``cleanup``, ADR-539). Kept in memory and in
        the meta file; a meta file the full disk refuses is written again by a later export."""
        with self._lock:
            session = self.context.state.session(session_id)
            meta = self._meta(session_id)
            stopped_at = self.end_time(session_id, meta)
            if session is None or session.state not in FINAL_STATES or stopped_at is None:
                return
            if began < stopped_at:
                return
            now = self.context.journal.clock.now()
            self._saved[session_id] = now
            meta["saved_at"] = now
            try:
                self._write_meta(session_id, meta)
            except OSError:
                sys.stderr.write("agent-guest-control: saved state of a session not recorded\n")

    def release(self, session_id: str) -> None:
        """The runner settled the final archive of an ended subagent (control action ``release``, ADR-5806 step 4): it
        sealed the export on the host, or it takes none and recorded why. Nothing on the guest is needed of the
        session any more, and the next cleanup run removes it without a grace time (``let_go``). ``StateError``
        ``not_found`` for a session the guest does not know, ``state_conflict`` for one that has not ended or is no
        subagent: a main session leaves by its export alone (``saved``). Kept in memory and in the meta file, like
        ``saved``; a session released or removed before answers the same."""
        with self._lock:
            session = self.context.state.session(session_id)
            if session is None:
                raise StateError("not_found")
            if session.state not in FINAL_STATES:
                raise StateError("state_conflict")
            meta = self._meta(session_id)
            if not meta:
                return  # removed before (its row stays in the journal): nothing is left to free
            if not self._child(meta):
                raise StateError("state_conflict")
            if self.let_go(session_id, meta):
                return
            now = self.context.journal.clock.now()
            self._released[session_id] = now
            meta["released_at"] = now
            try:
                self._write_meta(session_id, meta)
            except OSError:
                sys.stderr.write("agent-guest-control: release of a session not recorded\n")

    def let_go(self, session_id: str, meta: Mapping[str, Any]) -> bool:
        """Whether the runner released the ended subagent (``release``): it leaves without a grace time."""
        return isinstance(self._released.get(session_id, meta.get("released_at")), int | float)

    @staticmethod
    def _child(meta: Mapping[str, Any]) -> bool:
        """Whether the meta file's identity names a subagent (``depth`` > 0)."""
        identity = meta.get("identity")
        depth = identity.get("depth") if isinstance(identity, dict) else None
        return type(depth) is int and depth > 0

    def released_at(self, session_id: str, meta: Mapping[str, Any], stopped_at: float) -> float | None:
        """Since when nothing on the guest is needed any more of an ended session (ADR-539), None while something is:

        * a subagent (``depth`` > 0) whose start ordered no final archive (``archive_ordered``: a runner before
          ADR-5806 step 4) at its end - that runner takes no export of a child, and the child's results reached the
          host through the journal while it ran;
        * a subagent the runner released (``release``) at that moment - and it leaves at once (``let_go``);
        * a main session once an export after its end was handed out (``saved``): the host's final checkpoint;
        * else never - a main session without that export (the runner's final checkpoint is still due, or the session
          is the main orchestrator's, which has none, 05-runner.md section 17.6) and a subagent with an ordered
          archive that is not released: the runner seals its export once and the release says it did, so a
          handed-out export alone is no proof that another copy exists (a host that stopped before it sealed it). Both
          stay until ``RETENTION_SECONDS``."""
        released = self._released.get(session_id, meta.get("released_at"))
        if self._child(meta):
            if isinstance(released, int | float):
                return released
            return None if meta.get(ARCHIVE_FIELD) is True else stopped_at
        found = self._saved.get(session_id, meta.get("saved_at"))
        return found if isinstance(found, int | float) else None

    def short_of_disk(self) -> bool:
        """Whether the file system of the sessions has less than ``DISK_PRESSURE_FREE_FRACTION`` free; an unreadable
        file system is not short (the rules by age still hold)."""
        try:
            free, total = self.disk(self.paths.sessions_root)
        except OSError:
            return False
        return free < total * DISK_PRESSURE_FREE_FRACTION

    def cleanup(self) -> list[str]:
        """Remove directories, harness file and user of ended sessions (``stopped``/``failed``; never one that is
        suspended or runs) and context stagings that were never used (``contexts.prune``), oldest end first (ADR-539):

        * ``SAVED_GRACE_SECONDS`` after the host got its final state (``released_at``);
        * at once when the runner released it (``let_go``: a subagent whose final archive is sealed on the host or is
          not taken for a recorded reason, ADR-5806 step 4);
        * while the disk is short (``short_of_disk``) already ``PRESSURE_SETTLE_SECONDS`` after that, measured again
          after every removal and ended once it is not short any more;
        * ``RETENTION_SECONDS`` after its end in any case.

        A session whose final state the host does not hold stays, also when the disk is short: the runner's placement
        then keeps new sessions away from the VM (``vm.room``) and the alert names it. An ended session without a known
        end (its meta file could not take it, or it has none) whose directory is still there counts as ended now; that
        end is written to its meta file when the disk takes it. A removed session keeps its row in the journal and has
        neither directory nor meta file: it is not seen again."""
        contexts.prune(self.paths.sessions_root, time.time())
        now = self.context.journal.clock.now()
        ended: list[tuple[float, str, Session, float | None, bool]] = []
        for session in self.context.state.sessions():
            if session.state not in FINAL_STATES:
                continue
            meta = self._meta(session.id)
            stopped_at = self.end_time(session.id, meta)
            if stopped_at is None:
                if not os.path.isdir(self.paths.session_dir(session.id)):
                    continue  # removed before (its row stays in the journal) or never created: nothing to free
                meta, stopped_at = self._end_now(session.id, now)
            released = self.released_at(session.id, meta, stopped_at)
            ended.append((stopped_at, session.id, session, released, self.let_go(session.id, meta)))
        short = self.short_of_disk()
        removed, kept = [], 0
        for stopped_at, _, session, released, at_once in sorted(ended, key=lambda item: item[:2]):
            if now - stopped_at < RETENTION_SECONDS and not at_once:
                if released is None:
                    kept += 1
                    continue
                if now - released < (PRESSURE_SETTLE_SECONDS if short else SAVED_GRACE_SECONDS):
                    continue
            if self._remove(session):
                removed.append(session.id)
                short = short and self.short_of_disk()
        if short:  # what is left is live or not saved on the host: the runner's placement keeps new sessions away
            sys.stderr.write(
                f"agent-guest-control: disk short after cleanup: removed={len(removed)} not_saved={kept}\n"
            )
        return removed

    def _end_now(self, session_id: str, now: float) -> tuple[dict[str, Any], float]:
        """The meta file and end of an ended session the cleanup found without a known end, read again under the lock:
        ``_mark_stopped`` (the end) and ``saved`` write the same file under it, so an end written meanwhile is kept, and
        else ``now`` becomes the end - in memory, and in the meta file when the disk takes it (``saved_at`` kept)."""
        with self._lock:
            meta = self._meta(session_id)
            found = self.end_time(session_id, meta)
            if found is not None:
                return meta, found
            self._stopped[session_id] = now
            with contextlib.suppress(OSError):
                self._write_meta(session_id, {**meta, "stopped_at": now})
            return meta, now

    def purge(self, session_id: str, task_id: str | None = None) -> str | None:
        """Remove what is left of the ended session at once (ADR-776: the runner wipes its closed task), whether or not
        the host holds its final state - the host closed the task and keeps what it holds: its directories, harness,
        meta and deferred files and user (``_remove``), then its rows in the journal database (``journal``,
        ``pending``, ``prompt_registry``, ``ping``, ``session``) with its journal mark (``journalseal.Sealer.unmark``),
        the record of its screenshot files (``guest_meta`` ``screenshots:<session>``, ``screenshots.forget``)
        and the draft pull-request state of its task (``guest_meta`` ``draft_pr:<task>``: ``task_id``, else the task of
        its meta file). ``StateError state_conflict`` for a session that has not ended, ``not_found`` for an unknown one
        (also once purged). None when everything went, else why the runner must ask again: ``journal_unacked`` while
        the runner has not acknowledged a journal record of the session (nothing is removed: the records still have to
        reach the host), ``user_left`` when its user could not be removed, ``key_left`` while the kernel keeps the
        folder key of its directory or staging (ADR-776 section 4: files still in use). A context staged for the session
        (``contexts.stage``, outside its directory) goes in the unknown and the purged case: the runner counts
        ``not_found`` as purged. The journal's freed pages are zeroed (``secure_delete``) and its WAL is emptied after
        the deletion (``Journal.truncate``), so nothing of the session is left in the database files."""
        session = self.context.state.session(session_id)
        if session is None:
            if not self._discard_staged(session_id):
                return "key_left"
            raise StateError("not_found")
        if session.state not in FINAL_STATES:
            raise StateError("state_conflict")
        journal = self.context.journal
        with journal.transaction() as db:
            unacked = db.execute(
                "SELECT 1 FROM journal WHERE session_id = ? AND acked_at IS NULL LIMIT 1", (session_id,)
            ).fetchone()
        if unacked is not None:
            return "journal_unacked"
        task_id = task_id or self.task_id(session_id)  # before `_remove` takes the meta file
        if not self._lock_folder(session_id):
            return "key_left"
        if not self._remove(session):
            return "user_left"
        with journal.transaction() as db:
            for table in ("journal", "pending", "prompt_registry", "ping"):
                db.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))
            screenshots.forget(db, session_id)
            prompts.forget(db, session_id)
            early_stop.forget(db, session_id)
            if task_id is not None:
                db.execute("DELETE FROM guest_meta WHERE key = ?", (f"draft_pr:{task_id}",))
            self.context.state.forget_session(session_id, db)
        self.sealer.unmark(session_id)  # its rows are gone: nothing of it is written any more
        journal.truncate()
        return None if self._discard_staged(session_id) else "key_left"

    def _discard_staged(self, session_id: str) -> bool:
        """Remove the context staged for ``session_id`` (also an unreadable one; the ID is a checked UUID) with its
        folder key (``contexts.drop_session``); False when the kernel kept the key."""
        return contexts.drop_session(self.paths.sessions_root, session_id)

    def _remove(self, session: Session) -> bool:
        """Remove what is left of the ended ``session``; False when its user could not be removed (retried by the next
        run; the metadata file keeps the end time)."""
        # Ended sessions never change again (a new request for them is state_conflict): no lock needed.
        if not self._lock_folder(session.id):
            return False
        shutil.rmtree(self.paths.session_dir(session.id), ignore_errors=True)
        Path(self.paths.harness_file(session.id)).unlink(missing_ok=True)
        name = unit.user_name(session.id)
        if session.uid >= 0 and self.system.user_uid(name) == session.uid and not self.system.remove_user(name):
            return False
        Path(self._meta_file(session.id)).unlink(missing_ok=True)
        Path(self._deferred_file(session.id)).unlink(missing_ok=True)
        toolsready.forget(self.context, session.id)
        with self._lock:
            self._saved.pop(session.id, None)
            self._stopped.pop(session.id, None)
            self._released.pop(session.id, None)
        return True

    def _drop_folder(self, session_id: str, base: str) -> None:
        """The undo of a new session's folder: the folder with its folder key, and the journal key it held."""
        fscrypt.drop(self.paths.sessions_root, base)
        self.sealer.forget(session_id)

    def _encrypt(self, session_id: str, base: str, data: Mapping[str, Any]) -> str | None:
        """Encrypt the new, empty session directory with the folder key of the request (`fs_key`, ADR-776 section 4):
        the key into the file system's keyring, the policy on the directory, then the session's journal key into it
        (`journalseal`: its records are sealed from now on); the key's identifier (hex), None without a key. A refusal
        of the kernel is `sandbox_failed` (the session's files are never written unencrypted when the runner sent a
        key); a journal key that cannot be written is an `OSError` (the caller's undo removes the directory)."""
        text = data.get("fs_key")
        if text is None:
            return None
        identifier = None
        try:
            key = fscrypt.decode_key(text)
            identifier = fscrypt.add_key(self.paths.sessions_root, key)
            fscrypt.set_policy(base, identifier)
        except (ValueError, fscrypt.FscryptError):
            if identifier is not None:  # the base has no policy yet: its undo cannot find the key
                with contextlib.suppress(fscrypt.FscryptError):
                    fscrypt.remove_key(self.paths.sessions_root, identifier)
            raise SessionError("sandbox_failed") from None
        self.sealer.put(session_id, key)
        return identifier.hex()

    def _unlock(self, data: Mapping[str, Any]) -> str | None:
        """The folder key of a resume into the file system's keyring again (a restart of the VM emptied it; the same key
        has the same identifier, and a key that is there already stays); its identifier (hex), None without a key."""
        text = data.get("fs_key")
        if text is None:
            return None
        try:
            return fscrypt.add_key(self.paths.sessions_root, fscrypt.decode_key(text)).hex()
        except (ValueError, fscrypt.FscryptError):
            raise SessionError("sandbox_failed") from None

    def _lock_folder(self, session_id: str) -> bool:
        """Remove the folder key of the session from the file system's keyring (its plaintext leaves the caches); True
        when it is gone or the session has none, False when the kernel refused or removed it only in part (files still
        in use: the next run asks again)."""
        self.sealer.forget(session_id)  # its journal key goes with the folder key (the file is unreadable after)
        found = self._meta(session_id).get("folder_key")
        if not isinstance(found, str):
            return True
        try:
            return fscrypt.remove_key(self.paths.sessions_root, bytes.fromhex(found))
        except (ValueError, fscrypt.FscryptError):
            return False

    def cleanup_loop(self, interval: float = CLEANUP_INTERVAL_SECONDS) -> None:
        while not self._closed.wait(interval):
            try:
                self.cleanup()
            except Exception:
                traceback.print_exc(file=sys.stderr)

    def close(self) -> None:
        """Stop the watchers' and the cleanup thread and wait for them (units and tmux sessions keep running)."""
        self._closed.set()
        with self._lock:
            watcher = self._watcher
        if watcher is not None:
            watcher.close()
        with self._lock:
            threads = list(self._ending)
            for running in self._codex.values():
                running.stop.set()
                running.begin.set()
                running.prompts.put(None)
                if running.protocol is not None:
                    running.protocol.teardown()
                if running.thread is not None:
                    threads.append(running.thread)
        if self._cleanup is not None:
            threads.append(self._cleanup)
        for thread in threads:
            thread.join(5)

    # -- helpers ----------------------------------------------------------------------------------------

    def task_id(self, session_id: str) -> str | None:
        """The task of a session (its recorded identity), None when unknown."""
        identity = self._meta(session_id).get("identity")
        task = identity.get("task_id") if isinstance(identity, dict) else None
        return task if isinstance(task, str) else None

    def _at(self) -> str:
        return iso_ms(self.context.journal.clock.now())

    def _meta_file(self, session_id: str) -> str:
        return f"{self.paths.meta_dir}/{session_id}.json"

    def access(self, session_id: str) -> str | None:
        """The model access of the session's current start (``subscription``, ``api_key``, ``platform``; recorded with
        every create or resume, it may change between resumes), None when unknown."""
        access = self._meta(session_id).get("access")
        return access if isinstance(access, str) else None

    def agent_kind(self, session_id: str) -> AgentRuntime:
        """The runtime of the program recorded at create time (``program`` of the meta file; nothing recorded: the
        first program). An unknown recorded name is no runtime of this guest: it raises ``relay.RelayError``, so it
        never runs as another program."""
        return PROGRAM_RUNTIMES[relay.program_of(self._meta(session_id).get("program")).name]

    def _capability(self, agent: AgentRuntime) -> object | None:
        """The attested capability of a piped program (``codex_capability``, ``agy_capability``)."""
        return self.codex_capability if agent == "codex" else self.agy_capability

    def profile(self, session_id: str) -> dict[str, Any] | None:
        """The rights profile of the session's current start (ADR-094 section 3), None without one."""
        found = self._meta(session_id).get("profile")
        return found if isinstance(found, dict) else None

    def depth(self, session_id: str) -> int | None:
        """The depth of the session's stored identity (0: the main session of its task), None when unknown."""
        identity = self._meta(session_id).get("identity")
        depth = identity.get("depth") if isinstance(identity, dict) else None
        return depth if type(depth) is int else None

    def rule_switches(self, session_id: str) -> frozenset[str]:
        """The switches the session's rules were read with at its current start (``harness.rule_switches`` of the
        request); empty for a start before the guest kept them."""
        found = self._meta(session_id).get("rule_switches")
        return frozenset(found) if isinstance(found, list) else frozenset()

    def _meta(self, session_id: str) -> dict[str, Any]:
        try:
            value = json.loads(Path(self._meta_file(session_id)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def _write_meta(self, session_id: str, value: dict[str, Any]) -> None:
        os.makedirs(self.paths.meta_dir, mode=0o700, exist_ok=True)
        _write_json(self._meta_file(session_id), ".meta-", value)

    def _emit(self, event: str, session_id: str) -> None:
        for callback in session_events().get(event, ()):
            try:
                callback(self.context, session_id)
            except Exception:
                sys.stderr.write(f"agent-guest-control: session event {event} failed\n")
                traceback.print_exc(file=sys.stderr)


def program_check(data: Mapping[str, Any]) -> relay.Program:
    """The agent program of a start request (``agent_program``, absent: the first program; ADR-1027). A start runs
    exactly this program or is refused - never another one: an unknown name is ``request_invalid``; a relay-only
    program with access kind ``subscription``, or while the gateway has no relay upstream (``relay.access_check``), is
    ``combination_unavailable`` with cause ``relay``, so the session fails visibly instead of running without its
    model access. Whether the golden attests the program (cause ``device_runtime``) is the manager's check
    (``SessionManager._check``)."""
    try:
        program = relay.program_of(data.get("agent_program"))
        relay.access_check(program, data["model"]["access"])
    except relay.RelayError as error:
        raise SessionError(error.code, error.detail) from None
    return program


FULL_PROGRAMS = frozenset({relay.CLAUDE_CODE, relay.CODEX_APP_SERVER})
"""The programs that run every session kind (the owner's decision of 2026-12-14, ADR-1027; the hub's
``combinations.FULL_PROGRAMS``): the first and the second."""


def further_limit(data: Mapping[str, Any]) -> str | None:
    """The ``combination_unavailable`` cause of a start the third program does not run yet (ADR-1027 section 13; the
    hub's ``combinations.limit``): a subagent (``subagents``), a session with a rights profile (``profile``), a resume
    or restore of a conversation (``restore``); None for every other start and every start of ``FULL_PROGRAMS``."""
    if relay.program_of(data.get("agent_program")).name in FULL_PROGRAMS:
        return None
    if data["depth"] != 0:
        return relay.DETAIL_SUBAGENTS
    if data.get("profile") is not None:
        return relay.DETAIL_PROFILE
    if data.get("resume_claude_session_id") is not None or data.get("restore") is not None:
        return relay.DETAIL_RESTORE
    return None


def _identity(data: Mapping[str, Any]) -> dict[str, Any]:
    """What a session is and stays: a resume or retry with other values is ``id_conflict``."""
    return {key: data[key] for key in ("task_id", "parent_session_id", "depth")}


def runtime_unbounded(limits: Mapping[str, Any]) -> bool:
    """The start's limits name ``runtime_unbounded`` (guest change ORCHESTRATOR-LIFETIME): the runner sends it only for
    the main session the hub marks ``orchestrator_kept``, the user's hosted orchestrator (ADR-320 section 4, owner
    decision of 2026-12-19: elapsed time never ends it). ``_check`` refuses it for a subagent."""
    return limits.get("runtime_unbounded") is True


def unit_runtime(limits: Mapping[str, Any], kind: str, ran: float = 0) -> str:
    """The ``RuntimeMaxSec`` property of a session's unit: ``infinity`` for a main session whose start names
    ``runtime_unbounded`` - the last ``RuntimeMaxSec`` of the property list wins over the kind's default of
    ``unit.properties`` -, else ``runtime_max_sec`` without the seconds the run already ``ran`` in a former unit
    (``_Start.since``); never 0, which systemd takes for no limit. The turn bound of the piped second program stays
    ``runtime_max_sec`` (``_run_codex_worker``); no other program has a turn bound of its own."""
    if kind == "main" and runtime_unbounded(limits):
        return UNBOUNDED_RUNTIME
    return f"RuntimeMaxSec={max(int(limits['runtime_max_sec'] - max(ran, 0)), 1)}"


def _agent(data: Mapping[str, Any]) -> AgentRuntime:
    """The runtime of a start's program (``program_check`` refused every unknown name before)."""
    return PROGRAM_RUNTIMES[relay.program_of(data.get("agent_program")).name]


def _lines(value: object) -> list[str] | None:
    """A list of texts from the meta file; None for anything else (unknown)."""
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    return None


def _note(data: Mapping[str, Any]) -> str:
    """The sentence of a restore (the runner's ``restore.note``) or of a resume into a new sandbox."""
    restore = data.get("restore")
    note = restore.get("note") if restore is not None else None
    return note if isinstance(note, str) else CONTINUED_SENTENCE


def notice_keys(
    previous: Mapping[str, Any],
    current: list[str],
    *,
    start: str,
    sentence: str | None,
    skill_set: skills.Decoded = (),
) -> dict[str, Any]:
    """The ``facts``, ``skills`` and ``notice`` keys of a session's new meta file (see the module docstring).

    ``start`` is ``fresh`` (no ``--resume``: the harness file reaches the model, which then knows ``current``),
    ``replaced`` (the conversation files came from elsewhere: what it knows is unknown, an earlier pending notice is
    void, ``sentence`` is always told) or ``kept`` (this sandbox's own conversation: the known facts and a pending
    notice of ``previous`` stay, ``sentence`` is told only when a fact line changed or is still untold; a long line
    goes on where it stopped when the facts are the same).

    ``skill_set`` is this start's set (``skills.check``; ADR-433 section 4). ``skills`` records the digest of every
    skill the conversation knows (``skills.digests``; null: unknown, as after a replace until its notice was handed
    out; ``_known_skills``); when this start's set differs, or the known one is unknown, the notice tells it
    (``notice.skills`` ``{digests, change}``), so a resumed conversation never keeps skills that were changed or
    removed."""
    digests = skills.digests(skill_set)
    if start == "fresh":
        return {"facts": current, "skills": digests}
    kept = start == "kept"
    known = _lines(previous.get("facts")) if kept else None
    known_skills = _known_skills(previous) if kept else None
    pending = previous.get("notice") if kept else None
    sentences = (_lines(pending.get("sentences")) if isinstance(pending, dict) else None) or []
    changed = known is None or any(line not in known for line in current)
    skills_changed = known_skills != digests
    if sentence is not None and sentence not in sentences and (not kept or changed or skills_changed):
        sentences.append(sentence)
    keys: dict[str, Any] = {} if known is None else {"facts": known}
    keys["skills"] = known_skills
    if sentences or changed or skills_changed:
        keys["notice"] = {"sentences": sentences, "facts": current}
        if isinstance(pending, dict) and "pieces" in pending and pending.get("facts") == current:
            keys["notice"]["pieces"] = pending["pieces"]
        if skills_changed:
            keys["notice"]["skills"] = {"digests": digests, "change": _skills_change(known_skills, digests, skill_set)}
    return keys


def _take_facts(meta: dict[str, Any]) -> str | None:
    """The next text of the pending facts and skills of a meta file (``harness.notice``), None for none. ``meta`` then
    says what the conversation was last told (see the module docstring): the skills, which the first text tells whole,
    and of the pending facts those told; a fact this start no longer has is not among them, so it is told again when a
    later start brings it back."""
    pending = meta.get("notice")
    if not isinstance(pending, dict):
        return None
    # each line once (``harness.fact_lines``), also from the meta file of an earlier guest
    current, pieces = list(dict.fromkeys(_lines(pending.get("facts")) or [])), pending.get("pieces")
    told = pending.get("skills")
    told = told if isinstance(told, dict) else None  # an earlier guest's text: unknown to the next start
    notice = harness.notice(
        _lines(pending.get("sentences")) or [],
        current,
        _lines(meta.get("facts")),
        None if told is None else harness.SkillsChange(**told["change"]),
        pieces if isinstance(pieces, int) else None,
    )
    if told is not None:
        meta["skills"] = told["digests"]
    meta["facts"] = [line for line in current if line not in notice.facts]
    if notice.sentences or notice.facts:
        meta["notice"] = {"sentences": notice.sentences, "facts": current, "pieces": notice.pieces}
    else:
        del meta["notice"]
    return notice.text


def _known_skills(previous: Mapping[str, Any]) -> dict[str, str] | None:
    """The digests of the skills a kept conversation knows by its meta file; None when they are unknown. A meta file
    without them is of a conversation from before the skills, which knows none. An earlier guest kept one digest of the
    whole block: that of no skills says none, every other one, and a block it was still handing over
    (``skills_parts``), is unknown."""
    if "skills_parts" in previous:
        return None
    found = previous.get("skills", {})
    if found == hashlib.sha256(b"").hexdigest():
        return {}
    return found if isinstance(found, dict) else None


def _skills_change(
    known: Mapping[str, str] | None, digests: Mapping[str, str], skill_set: skills.Decoded
) -> dict[str, Any]:
    """What a notice tells about the skills of this start (the fields of ``harness.SkillsChange``)."""
    found = {"present": bool(digests), "whole": known is None}
    changed = {name for name, digest in digests.items() if known is None or known.get(name) != digest}
    listed = [[name, text] for name, text in skills.listed(skill_set) if name in changed]
    return {**found, "listed": listed, "removed": [name for name in known or () if name not in digests]}


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _token_sha256(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _write_json(path: str, prefix: str, value: Mapping[str, Any]) -> None:
    """Replace the file ``path`` (0600) at once; a write that fails leaves the old file and no temporary one."""
    descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix=prefix)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _with_sender(text: str, speaker: str | None) -> str:
    """A prompt's text as a piped program gets it: normalised, with its sender line (ADR-083 section 1) behind it."""
    submitted = normalise(text)
    return submitted if speaker is None else f"{submitted}\n\n{speaker}"


def _with_state(session: Session, state: str) -> Session:
    return Session(
        id=session.id,
        uid=session.uid,
        token_sha256=session.token_sha256,
        state=state,
        workspace=session.workspace,
        claude_session_id=session.claude_session_id,
        created_at=session.created_at,
    )


def _final_text(result: Any) -> str | None:
    """The final text of a successful turn of a piped program: the text of its ``session.output`` record (the answer
    the program streamed, ``codex_stdio``, ``antigravity_runtime``); None without one."""
    record = result.record
    if record is None or record.kind != "session.output":
        return None
    text = record.body.get("text")
    return text if isinstance(text, str) else None


# -- extension points and process-wide access -----------------------------------------------------------------

EventCallback = Callable[[ControlContext, str], None]
ActionHandler = Callable[[ControlContext, str], None]


def _discovered(attribute: str) -> list[tuple[str, Mapping[str, Callable[[ControlContext, str], None]]]]:
    found = []
    for module in registry.modules(registry.CONTROL_ROUTES):
        value = getattr(module, attribute, None)
        if value is None:
            continue
        if not isinstance(value, Mapping) or not all(isinstance(k, str) and callable(v) for k, v in value.items()):
            raise registry.RegistryError("registry_invalid", f"{module.__name__}.{attribute}")
        found.append((module.__name__, value))
    return found


def session_events() -> dict[str, list[EventCallback]]:
    """``SESSION_EVENTS`` of every ``control_routes`` module, in module order; unknown events are refused."""
    events: dict[str, list[EventCallback]] = {}
    for name, mapping in _discovered("SESSION_EVENTS"):
        for event, callback in mapping.items():
            if event not in EVENTS:
                raise registry.RegistryError("registry_invalid", f"{name}.SESSION_EVENTS")
            events.setdefault(event, []).append(callback)
    return events


def control_actions() -> dict[str, ActionHandler]:
    """``CONTROL_ACTIONS`` of every ``control_routes`` module; ``stop`` and duplicates are refused."""
    actions: dict[str, ActionHandler] = {}
    for _, mapping in _discovered("CONTROL_ACTIONS"):
        for action, handler in mapping.items():
            if action == "stop" or action in actions:
                raise registry.RegistryError("registry_duplicate", action)
            actions[action] = handler
    return actions


_MANAGER = "_session_manager"
_manager_lock = threading.Lock()


def install(context: ControlContext, created: SessionManager) -> SessionManager:
    """Attach ``created`` to ``context`` (tests and ``manager``); it closes with the control process. The journal's
    keys of the sessions (``journalseal``) follow its session paths."""
    vars(context)[_MANAGER] = created
    context.journal.sealer = created.sealer
    context.on_close(created.close)
    return created


def paths_of(context: ControlContext) -> Paths:
    """The paths of the installed manager, else the golden image's defaults; never creates a manager."""
    existing = vars(context).get(_MANAGER)
    return existing.paths if isinstance(existing, SessionManager) else Paths()


def manager(context: ControlContext) -> SessionManager:
    """The manager of this control process, created on first use with the golden image's defaults."""
    with _manager_lock:
        existing = vars(context).get(_MANAGER)
        if isinstance(existing, SessionManager):
            return existing
        created = SessionManager(
            context=context,
            system=LinuxSystem(),
            tmux=tmux.Tmux(),
            driver=ClaudeCodeDriver(context.info.claude_version),
            codex_capability=codex_runtime.load_capability(context.config.build_file),
            agy_capability=antigravity_runtime.load_capability(context.config.build_file),
            tools_seconds=float(context.config.tools_seconds),
        )
        created._cleanup = threading.Thread(target=created.cleanup_loop, name="agent-guest-cleanup", daemon=True)
        created._cleanup.start()
        return install(context, created)


def session_program(context: ControlContext, session_id: str) -> relay.Program:
    """The recorded agent program of a session (``SessionManager.program``) without creating a manager: the meta
    file under the installed manager's paths (or the golden image's). Nothing recorded is the first program; an unknown
    recorded name raises ``relay.RelayError``."""
    try:
        value = json.loads(Path(f"{paths_of(context).meta_dir}/{session_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = {}
    return relay.program_of(value.get("program") if isinstance(value, dict) else None)


def credential_provisioned(context: ControlContext, session_id: str) -> bool:
    """Called by ``PUT /v1/sessions/{id}/credential`` (GST-04) after the credential is stored: starts the agent."""
    return manager(context).start(session_id)


def stop_session(context: ControlContext, session_id: str, final: str = "stopped") -> None:
    manager(context).stop(session_id, final)


def restart_session(context: ControlContext, session_id: str) -> bool:
    return manager(context).restart(session_id)


def reload_session(context: ControlContext, session_id: str, mcp_configs: tuple[str, ...], sentence: str) -> bool:
    return manager(context).reload(session_id, mcp_configs, sentence)


def deferred_prompt(context: ControlContext, session_id: str) -> tuple[str, str] | None:
    return manager(context).deferred_prompt(session_id)


def hand_notice(context: ControlContext, session_id: str) -> tuple[str | None, str | None]:
    return manager(context).hand_notice(session_id)


def notice_told(context: ControlContext, session_id: str, mark: str) -> None:
    manager(context).notice_told(session_id, mark)
