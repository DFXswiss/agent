"""An orchestrator of the user inside a session (ADR-082 sections 6 and 9.7; 05-runner.md section 17).

An orchestrator of the user - its agent tool with the agent's own key - may run in one main session of this VM (one
per VM, for its single state directory; the user may have any number of orchestrators elsewhere, ADR-432). The
control process (root) never holds the key: it runs the tool under the system account ``agent-orch`` (created by
``images/provision/install.sh``), whose state directory ``/var/lib/agent-orch`` is ``0700`` of that account, so the
session users (and Claude Code) can neither read the key nor start the tool.

* ``keys(session_id, data)`` (``POST /v1/sessions/{id}/orchestrator/keys``): only for an active main session in a
  running state (``working``/``idle``, or resumed and waiting in its terminal, ``WAITING_STATE``) while no other
  session of the VM is the orchestrator (``state_conflict``). The tool draws the keys (``agent-platform pair
  --session``) and the public part ``{pairing_id, pub, pop, fp}`` is recorded (``guest_meta`` key ``orchestrator``)
  and returned; a repeat for the same session before the handover draws
  fresh keys that replace the pending pairing (the runner asks only while the hub has no live pairing of the session:
  an expired one, or a handover not claimed in time).
* ``handover(session_id, data)`` (``POST /v1/sessions/{id}/orchestrator/handover``): the handover the runner checked
  under the task owner's key, for the recorded pairing (another pairing, or no keys: ``state_conflict``; a repeat of
  the same handover is accepted, a different one after it is ``state_conflict``). In the background the tool claims
  (``agent-platform pair --session --handover``, its hub requests go through ``relay``); on success the tool's MCP
  server starts (``agent-platform mcp --socket``, unit ``agent-orch-mcp``) and, once the session is ``idle``, its
  agent runs again with ``--resume`` and the second MCP configuration (``sessions.reload_session``). A failed claim
  ends the phase ``failed`` (the runner may ask for new keys).
* ``relay(args)`` (op ``relay`` on ``orch.sock``, ``root:agent-orch 0660``): a signed hub request of the tool,
  journaled as the pending call ``relay`` (``hub.relay``) of the orchestrator session while the handover or the claim
  is recorded; waits ``RELAY_WAIT_SECONDS`` for the runner's answer (``POST /v1/relay/{id}/answer``) and returns it,
  or the runner's refusal (``refused``, ``hub_unreachable``, ``too_large``) or ``timeout`` as the error code.
* ``stream_open(args)``, ``stream_send(args)``, ``stream_recv(args)`` (ops ``stream.open``, ``stream.send``,
  ``stream.recv`` on ``orch.sock``; 05-runner.md section 17.2a, ADR-5546): a WebSocket of the tool at the hub - the
  tunnel of a screen. Its signed upgrade request is journaled as a relay with ``upgrade`` while the claim is recorded;
  the runner opens the socket at the hub and answers the hub's status, ``101`` for an open stream. The messages then
  pass through ``relaystream.Streams`` in memory (``POST /v1/relay/{id}/stream/down`` and ``.../stream/up`` are the
  runner's side), never through the journal. A stream is named by its pending call, which only the tool that opened
  it learns; it ends with the orchestrator.
* ``mcp_socket(session_id)`` (op ``orchestrator.mcp`` on ``api.sock``): the tool's MCP socket for the session that is
  the claimed orchestrator while it starts or runs (``SERVED_STATES``), ``not_found`` for every other session.
* ``launch_configs(context, session_id)``: every launch of the claimed orchestrator's session carries the second MCP
  configuration, also the resume after a pause in this VM, whose control process keeps running (a billing, model or
  golden pause suspends only the agent's unit; the claim stays, ``ended``).
* ``telegram(session_id, text, prompt_id)`` (``POST /v1/sessions/{id}/orchestrator/telegram``): a text the runner
  received over Telegram from the user's linked account, with the ID its prompt event takes. Only for the session that
  is the claimed orchestrator of this VM in a running state (``not_found`` for every other session,
  ``state_conflict`` for the orchestrator's session while it is not claimed or not running, or while the guest does
  not know its task). The tool (``agent-platform telegram-prompt
  --session``, the guest's own command that the session's agent cannot run) reads the text on stdin with the session and
  its task, checks at the hub that this session is the user's hosted orchestrator of that task in a phase whose main
  session runs (running, connecting or paused) and signs the text as a prompt of the task with ``channel: "telegram"``;
  its answer ``{event_id, scope_seq, session_id}`` is returned. The text is the user's content: never on a command line,
  in a log or in the journal (its relayed hub request carries the sealed event only). The tool runs outside the lock, as
  its hub requests go through ``relay``. A refusal of the tool keeps its code as ``cause``: ``not_orchestrator`` (also
  for an orchestrator the hub reports ended, stopping or closed) and ``orchestrator_starting`` (the hub reports it
  starting or waiting: the runner keeps the text) are ``state_conflict``, like the guest's own refusal of a session that
  is not running, ``invalid_argument`` is ``request_invalid`` (no prompt was sent) and ``prompt_taken`` (the hub holds a
  prompt with that ID: the Telegram message was handed over before, by this device after a lost answer or by another
  device that served the bot) is ``id_conflict``; anything else is
  ``unavailable``, whose outcome the runner treats as unknown.
* ``telegram_voice(session_id, audio, prompt_id)`` (``POST /v1/sessions/{id}/orchestrator/telegram/voice``, ADR-835): a
  voice message of the user's linked account. The same checks as a text, then the guest transcribes the audio
  (``transcribe``: offline, in a sandboxed unit of its own, never as ``agent-orch``) and hands the transcript, after the
  fixed first line, to the tool exactly as a text. No transcript from this audio is ``request_invalid`` with the cause
  ``untranscribable`` or ``voice_too_long`` (nothing was sent); a failed call of the transcription (its unit could not
  be run, did not start, a child of it was killed or could not be run, the engine could not load its model, it ended
  with any other status, or the call's own wait ran out) is
  ``unavailable`` with the cause ``transcriber_unavailable``
  (nothing sent, nothing kept; the runner holds the voice message). One transcription runs at a time: while one runs,
  another voice message is ``state_conflict`` with the cause ``transcriber_busy`` (the runner holds it). The audio and
  the transcript are the user's content: never on a command line, in a log or in the journal.
* ``telegram_file(session_id, data, described, prompt_id)`` (``POST /v1/sessions/{id}/orchestrator/telegram/file``,
  ADR-908): a picture or a file of the user's linked account with its name, media type, caption and album. The same
  checks as a text, then the tool attaches the file to a prompt of the orchestrator's task (sealed under the key of its
  workgroup, ADR-109) whose text is a fixed first line and the caption; refusals as for a text. The tool's run is bound
  by ``FILE_TOOL_TIMEOUT_SECONDS``. The file and the caption are the user's content: never on a command line, a disk
  of the guest, in a log or in the journal.
* the end (``Tool.stop``: the unit stopped, the state directory's content deleted, keys included; the record removed):
  when the session's agent run ends because the session is stopped or failed (``agent_ended`` with the session
  ``stopping``, ``stopped``, ``failed`` or unknown; never for a suspend or the orchestrator's own reload: the hub keeps
  a suspended session's orchestrator, and the runner never suspends it when idle), when the runner ends it
  (``end_pairing``, ``POST /v1/sessions/{id}/orchestrator/end``: revoked at the hub, or the session ended while it was
  suspended), and when a control process starts while the recorded session no longer runs.
* a pause (ADR-320 section 4): a control process that starts while the claimed orchestrator's session is
  ``suspended`` or ``resuming`` (the VM was stopped and started again, its disk kept) keeps it and serves the tool
  again once the session runs (``check``); the hub keeps the hosted orchestrator of a suspended session. A pause whose
  VM keeps running keeps the record and the tool's server, and the resumed agent starts with the second server
  (``launch_configs``).
* the move to another VM (ADR-320 section 4): ``export(session_id)`` (``POST /v1/sessions/{id}/orchestrator/export``)
  gives the runner the claimed orchestrator's state directory as ``{pairing_id, files}`` (``state_conflict`` unless
  claimed for that session); ``import_state(session_id, data)``
  (``POST /v1/sessions/{id}/orchestrator/import``) writes it into this VM's state directory for the running main
  session, serves the tool and reloads the agent once between turns (the same orchestrator again: unchanged). The
  runner seals the exported state under the task owner's credential key and keeps it only on its device. A wake without
  input (``terminal_wake``, ``telegram_wake``, ``platform_wake``) leaves the resumed session waiting in its terminal
  (``prompt_delivering``; the runner reports it ``idle``): such a main session counts as running for the import, the
  keys and the handover, the reload, the MCP socket and a Telegram text (``WAITING_STATE``), so the first Telegram text
  after the wake can reach it.
  The import creates the state directory when a fresh VM has none yet (``LinuxTool.import_state``). It also takes a
  main session whose new conversation still waits for its first prompt (``_fresh``: a move without a checkpoint of the
  conversation), because the runner holds that prompt until the import. The import answers before the agent runs again,
  so ``delivery`` types no prompt, and the worker of a piped program runs none, until the new run listed the
  orchestrator's tools (``awaits_tools``, ``tools_listed``), at most ``AGENT_GUEST_TOOLS_SECONDS`` after the reload.
  The wait has an end from the import on (``_hold``), and only a living worker of the reload moves it while a turn
  runs, so a worker that fails keeps no prompt. A worker that cannot start fails the import, which takes the claim
  back; one whose reload fails tries again, and the same import again starts a reload that was given up.

``Tool`` is the boundary to the operating system (``LinuxTool``: ``runuser``, ``systemd-run``, ``systemctl``); the
tests replace it.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_guest import relaystream, transcribe
from agent_guest.journal import JournalError, canonical
from agent_guest.state import INACTIVE_STATES

ACCOUNT = "agent-orch"
TOOL = "/opt/agent-orch/bin/agent-platform"
STATE_DIR = "/var/lib/agent-orch/state"
MCP_UNIT = "agent-orch-mcp"
MCP_CONFIG = "/opt/agent-guest/mcp-orchestrator.json"
META_KEY = "orchestrator"
RUNNING_STATES = frozenset({"working", "idle"})
ENDING_STATES = frozenset({"stopping", "stopped", "failed"})
PAUSED_STATES = frozenset({"suspended", "resuming"})
"""States of a paused session whose claimed orchestrator stays (ADR-320 section 4)."""
WAITING_STATE = "prompt_delivering"
"""The state of a session whose agent is up and waits in its terminal for a prompt. A main session that resumed its
conversation and waits there without a prompt of its own (``sessions.SessionManager.waits_resumed``: a wake without
input - ``terminal_wake``, ``telegram_wake``, ``platform_wake`` -, also after a move to another VM) is between turns
like an ``idle`` one and counts as running (``Orchestrator._runs``: keys, handover, import, reload, MCP socket,
Telegram); a true start waiting for its first prompt never does."""
SERVED_STATES = RUNNING_STATES | {"agent_starting"}
"""States in which the claimed orchestrator's session reaches the tool's MCP server (``mcp_socket``): its agent connects
its MCP servers while it starts, so a launch with the second server after a resume in this VM (``launch_configs``)
finds it; a resumed session waiting in its terminal (``WAITING_STATE``) as well."""
RESTARTING_STATES = frozenset({"sandbox_ready", "agent_starting", WAITING_STATE})
"""The start of a paused session's agent again (``_serve_when_running``): the wait for it to run goes on through them
(a resumed session with a prompt of its own passes ``WAITING_STATE`` on its way to ``working``)."""
PHASES = ("keys", "handover", "claimed", "failed")
RELAY_PHASES = frozenset({"handover", "claimed"})
RELAY_ERRORS = frozenset({"refused", "hub_unreachable", "too_large"})
RELAY_WAIT_SECONDS = 40.0
STREAM_OPEN_STATUS = 101
"""The status of a relay answer that opened a stream: the hub switched protocols (``stream_open``)."""
TOOL_TIMEOUT_SECONDS = 120.0
FILE_TOOL_TIMEOUT_SECONDS = 600.0
"""The bound of the tool's run for a Telegram picture or file (``telegram_file``, ADR-908): it seals the file and
uploads it in up to 20 chunks and the commit through the relay (each relayed request waits up to
``RELAY_WAIT_SECONDS``) before the prompt. The runner's ``guestlink.client.FILE_TOOL_TIMEOUT_S`` repeats it (a test
keeps the two equal)."""
RELOAD_POLL_SECONDS = 1.0
RELOAD_MAX_SECONDS = 24 * 3600.0
SYSTEM_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
TELEGRAM_COMMAND = ("telegram-prompt", "--session")
TELEGRAM_ANSWER = "guest/orchestrator-telegram.response.json"
TELEGRAM_VOICE_ANSWER = "guest/orchestrator-telegram-voice.response.json"
"""The contracts of the answer of a Telegram text and of a voice message (ADR-835): the same fields."""
TELEGRAM_FILE_ANSWER = "guest/orchestrator-telegram-file.response.json"
"""The contract of the answer of a Telegram picture or file (ADR-908): the same fields."""
FILE_FIELDS = ("name", "type", "caption", "album")
"""What the tool gets with a file's bytes (``telegram_file``)."""
TRANSCRIPTS_MAX = 8
"""The most transcripts the control process keeps in its memory for a repeat of their voice message (a count of entries,
bounding the process's memory; ``telegram_voice``): the runner
hands over one update at a time per owner, so a few cover every voice message still waiting; each is kept as the
prompt's text, already cut to ``transcribe.PROMPT_MAX`` (64 Ki characters), so at most that many characters each."""
TRANSCRIPT_KEEP_MAX_S = 3600.0
"""How long a kept transcript is used for a repeat of its voice message (``telegram_voice``): the runner hands a voice
message over again after its hand-over at least 30 s apart plus the time of each hand-over, for at most 81 passes in
all (its ``MAX_VOICE_HOLDS``); a later repeat is transcribed again (the hub still refuses its second prompt). The
bound is checked at every voice message's lookup and keep (``_expire_transcripts``): then every kept transcript older
than it is dropped, whichever voice message it belongs to. Between two voice messages nothing runs, so an expired
transcript stays in memory until the next one (at most ``TRANSCRIPTS_MAX`` of them); the end of the orchestrator, or an
import that replaces its record, drops them all (``_forget_transcripts``)."""
TRANSCRIBER_BUSY = "transcriber_busy"
"""``detail.cause`` of the ``state_conflict`` for a voice message that would be transcribed while another one is
(``telegram_voice``: one transcription at a time - two would share the VM's CPU and memory with the orchestrator)."""
VOICE_IN_PROGRESS = "voice_in_progress"
"""``detail.cause`` of the ``state_conflict`` for a voice message whose hand-over runs already (``telegram_voice``)."""
SETTLING_REFUSALS = frozenset({"id_conflict", "request_invalid"})
"""Refusals after which the voice message never comes again (the hub holds its prompt, or its text is refused): its
transcript is dropped. Every other refusal may be followed by a repeat, which reuses it."""
TELEGRAM_REFUSALS = {
    "not_orchestrator": "state_conflict",
    "orchestrator_starting": "state_conflict",
    "invalid_argument": "request_invalid",
    "prompt_taken": "id_conflict",
}
"""Tool codes that mean no prompt was sent, with the guest's code; every other failure is ``unavailable``."""
CAUSE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
"""``common.json#/$defs/error_code``: a tool code that does not fit is named ``tool_failed``."""
SENTENCE = (
    "You are now an orchestrator of the user: the tools of the MCP server orchestrator (search and run) act for the "
    "user on agent.dfx.swiss, every call a signed request of the user's agent. Read its guide first: run with args "
    '["guide"].'
)


class OrchestratorError(Exception):
    """A refusal with a control-protocol code (``state_conflict``, ``not_found``, ``unavailable``, ...) and, for a
    refusal of the tool, the tool's code as ``cause``."""

    def __init__(self, code: str, cause: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.cause = cause


class ToolFailed(Exception):
    """The tool ended without ``{"ok": true, ...}`` (``code``: its error code or ``tool_failed``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Record:
    """The orchestrator of this VM (``guest_meta`` key ``orchestrator``)."""

    session_id: str
    phase: str
    keys: dict[str, Any]
    handover_sha256: str | None = None

    @property
    def pairing_id(self) -> str:
        return str(self.keys["pairing_id"])

    def to_json(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "phase": self.phase,
            "keys": self.keys,
            "handover_sha256": self.handover_sha256,
        }


def parse_record(text: str) -> Record | None:
    """The record of the meta row; None for anything malformed (treated as no orchestrator)."""
    try:
        value = json.loads(text)
        record = Record(
            session_id=value["session_id"],
            phase=value["phase"],
            keys=value["keys"],
            handover_sha256=value["handover_sha256"],
        )
    except (ValueError, KeyError, TypeError):
        return None
    if record.phase not in PHASES or not isinstance(record.keys, dict) or "pairing_id" not in record.keys:
        return None
    return record


class Tool(Protocol):
    def run(self, args: list[str], stdin: Mapping[str, Any]) -> dict[str, Any]: ...

    def serve(self) -> None: ...

    def stop(self) -> None: ...

    def export_state(self) -> dict[str, str]: ...

    def import_state(self, files: Mapping[str, str]) -> None: ...


FOLDER_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
"""How a directory of the tool's state is opened (``LinuxTool``): never through a link."""
STATE_MAX_FILES = 64
STATE_MAX_BYTES = 1024 * 1024
"""Bounds of the tool's state the guest exports or imports (its keys, pinned keys and a few small records)."""


def state_files(root: Path) -> dict[str, str]:
    """Every regular file below ``root`` as ``{relative path: b64u content}`` (``ToolFailed("state_too_large")`` beyond
    the bounds; symlinks and other kinds are left out)."""
    found: dict[str, str] = {}
    total = 0
    for path in sorted(root.rglob("*")) if root.is_dir() else []:
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        total += len(data)
        if len(found) >= STATE_MAX_FILES or total > STATE_MAX_BYTES:
            raise ToolFailed("state_too_large")
        found[path.relative_to(root).as_posix()] = b64u_encode(data)
    return found


def safe_relative(name: str) -> bool:
    """A relative path of plain segments (no absolute path, no ``..``, no empty or hidden-dot-only segment)."""
    parts = name.split("/")
    return bool(name) and not name.startswith("/") and all(part not in ("", ".", "..") for part in parts)


def b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def account_ids(name: str) -> tuple[int, int]:
    """User and group ID of the system account ``name``."""
    entry = pwd.getpwnam(name)
    return entry.pw_uid, entry.pw_gid


def tool_output(code: int, stdout: str) -> dict[str, Any]:
    """The result object of one tool command (``ToolFailed`` with the tool's error code otherwise)."""
    try:
        document = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else None
    except ValueError:
        document = None
    if not isinstance(document, dict):
        raise ToolFailed("tool_failed")
    if code != 0 or document.get("ok") is not True:
        error = document.get("error")
        raise ToolFailed(error if isinstance(error, str) else "tool_failed")
    return document


@dataclass
class LinuxTool:
    """The agent tool as the account ``agent-orch``; nothing of the control process's environment is inherited."""

    relay_socket: str
    mcp_socket: str
    tool: str = TOOL
    state_dir: str = STATE_DIR
    account: str = ACCOUNT
    run_command: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    owner: Callable[[str], tuple[int, int]] = account_ids
    chown: Callable[[int, tuple[int, int]], None] = field(default=lambda descriptor, ids: os.fchown(descriptor, *ids))
    """Hand an opened directory or file of the state to the account (``os.fchown``: never by path)."""

    def _env(self) -> dict[str, str]:
        return {**SYSTEM_ENV, "AGENT_PLATFORM_HOME": self.state_dir, "AGENT_PLATFORM_RELAY": self.relay_socket}

    def run(self, args: list[str], stdin: Mapping[str, Any]) -> dict[str, Any]:
        env = self._env()
        argv = [
            "runuser",
            "-u",
            self.account,
            "--",
            "env",
            "-i",
            *(f"{k}={v}" for k, v in env.items()),
            self.tool,
            *args,
        ]
        # a Telegram file (``telegram_file``) is uploaded in chunks through the relay before its prompt: a longer bound
        timeout = FILE_TOOL_TIMEOUT_SECONDS if "file" in stdin else TOOL_TIMEOUT_SECONDS
        try:
            done = self.run_command(
                argv,
                input=json.dumps(dict(stdin)),
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
                env=SYSTEM_ENV,
            )
        except (OSError, subprocess.SubprocessError):
            raise ToolFailed("tool_failed") from None
        return tool_output(done.returncode, done.stdout)

    def serve(self) -> None:
        env = [f"--setenv={key}={value}" for key, value in self._env().items()]
        argv = [
            "systemd-run",
            "--quiet",
            "--collect",
            f"--unit={MCP_UNIT}",
            f"--uid={self.account}",
            f"--gid={self.account}",
            "--property=NoNewPrivileges=yes",
            "--property=UMask=0077",
            "--property=Restart=on-failure",
            *env,
            "--",
            self.tool,
            "mcp",
            "--socket",
            self.mcp_socket,
        ]
        self._call(["systemctl", "stop", f"{MCP_UNIT}.service"])
        if self._call(argv) != 0:
            raise ToolFailed("serve_failed")

    def stop(self) -> None:
        """Stop the tool's server and empty the state directory through its opened descriptor: the account owns the
        directory and its parent and could swap a link in at any time, so nothing is followed by path. A link or
        another kind where the directory belongs is removed, never emptied."""
        self._call(["systemctl", "stop", f"{MCP_UNIT}.service"])
        root = Path(self.state_dir)
        try:
            folder = os.open(root, FOLDER_FLAGS)
        except FileNotFoundError:
            return
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(root)
            return
        try:
            with os.scandir(folder) as entries:
                names = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]
            for name, is_folder in names:
                if is_folder:
                    shutil.rmtree(name, ignore_errors=True, dir_fd=folder)
                else:
                    with contextlib.suppress(OSError):
                        os.unlink(name, dir_fd=folder)
        finally:
            os.close(folder)

    def _call(self, argv: list[str]) -> int:
        try:
            done = self.run_command(argv, capture_output=True, text=True, check=False, env=SYSTEM_ENV)
        except (OSError, subprocess.SubprocessError):
            return -1
        return done.returncode

    def export_state(self) -> dict[str, str]:
        return state_files(Path(self.state_dir))

    def import_state(self, files: Mapping[str, str]) -> None:
        """Write ``files`` into the emptied state directory, owned by the account, ``0700``/``0600``. The state
        directory itself is created when it is missing - a fresh VM has the account's directory ``/var/lib/agent-orch``
        (``images/files/etc/tmpfiles.d/agent-guest.conf``) but no ``state`` below it until the tool's first pairing,
        and an import replaces that pairing -, never its parent.

        The account owns these directories and could swap a link in at any moment, so every step works on opened
        descriptors (``dir_fd``, ``O_NOFOLLOW`` on each segment, ``fchmod``/``fchown``): no path is resolved twice and
        no link is followed. A link or another kind where a directory belongs, and a file that is no regular file of
        one link (a hard link to a file elsewhere), fail the import (``ToolFailed("state_invalid")``) before anything
        is truncated or written there."""
        self.stop()
        root = Path(self.state_dir)
        owner = self.owner(self.account)
        parent = os.open(root.parent, FOLDER_FLAGS)
        try:
            top = self._folder(parent, root.name, owner)
        finally:
            os.close(parent)
        try:
            for name, content in sorted(files.items()):
                *folders, leaf = name.split("/")
                current = os.dup(top)
                try:
                    for segment in folders:
                        below = self._folder(current, segment, owner)
                        os.close(current)
                        current = below
                    self._write(current, leaf, b64u_decode(content), owner)
                finally:
                    os.close(current)
        finally:
            os.close(top)

    def _folder(self, parent: int, name: str, owner: tuple[int, int]) -> int:
        """The opened directory ``name`` below the opened ``parent``, the account's and ``0700`` (created when
        missing); a link or another kind there is ``ToolFailed("state_invalid")``."""
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=parent)
        try:
            folder = os.open(name, FOLDER_FLAGS, dir_fd=parent)
        except OSError:
            raise ToolFailed("state_invalid") from None
        try:
            os.fchmod(folder, 0o700)
            self.chown(folder, owner)
        except BaseException:
            os.close(folder)
            raise
        return folder

    def _write(self, parent: int, name: str, data: bytes, owner: tuple[int, int]) -> None:
        """The file ``name`` below the opened ``parent`` with ``data``, the account's and ``0600``: opened without
        following a link and checked (a regular file of one link) before it is truncated."""
        try:
            handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
        except OSError as failed:
            if failed.errno in (errno.ELOOP, errno.EISDIR, errno.ENXIO):
                raise ToolFailed("state_invalid") from None  # a link, a directory or a pipe without a reader
            raise
        with os.fdopen(handle, "wb") as file:
            found = os.fstat(handle)
            if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1:
                raise ToolFailed("state_invalid")
            os.ftruncate(handle, 0)
            os.fchmod(handle, 0o600)
            self.chown(handle, owner)
            file.write(data)


def _spawn(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="agent-guest-orchestrator", daemon=True).start()


def _digest(data: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical(dict(data)).encode("utf-8")).hexdigest()


@dataclass
class Orchestrator:
    """The orchestrator of one control process (module docstring)."""

    context: Any
    tool: Tool
    spawn: Callable[[Callable[[], None]], None] = _spawn
    reload: Callable[[str], bool] | None = None
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    depth: Callable[[str], int | None] | None = None
    task: Callable[[str], str | None] | None = None
    waits_resumed: Callable[[str], bool] | None = None
    """Whether a session resumed its conversation and waits in its terminal without a prompt (None:
    ``sessions.SessionManager.waits_resumed``; the tests replace it)."""
    transcriber: transcribe.Transcriber | None = None
    """The transcription of a voice message (None: ``transcribe.LinuxTranscriber``; the tests replace it)."""
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False)
    _voices: set[str] = field(default_factory=set, init=False)
    """The ``prompt_id`` of every voice message being handed over now (``telegram_voice``)."""
    _transcribing: threading.Lock = field(default_factory=threading.Lock, init=False)
    """Held while a transcription runs: one at a time (``TRANSCRIBER_BUSY``)."""
    _transcripts: dict[str, tuple[str, str, float]] = field(default_factory=dict, init=False)
    """The kept transcripts by ``prompt_id``: the SHA-256 of their audio, the prompt's text made of the transcript
    (``transcribe.prompt_text``, at most ``transcribe.PROMPT_MAX`` characters) and when it was kept (``monotonic``;
    ``telegram_voice``)."""
    _ends: int = field(default=0, init=False)
    """How often the orchestrator's record ended or was replaced (``_forget_transcripts``): a transcription that ran
    across one of them keeps nothing (``_telegram_voice``)."""
    waits_fresh: Callable[[str], bool] | None = None
    """Whether a session waits in its terminal for its first prompt without one of its own (None:
    ``sessions.SessionManager.waits_fresh``; the tests replace it)."""
    streams: relaystream.Streams = field(default_factory=relaystream.Streams)
    """The WebSocket streams the tool opened through the relay (``stream_open``); they end with the orchestrator."""
    _reloading: set[str] = field(default_factory=set, init=False)
    _unlisted: dict[str, float] = field(default_factory=dict, init=False)
    """The sessions whose imported orchestrator's tools their agent has not listed yet (``awaits_tools``), with the
    ``monotonic`` time after which nobody waits for it any more: never without one, whatever becomes of the worker
    that reloads the agent."""
    _reloads: dict[str, bool] = field(default_factory=dict, init=False)
    """The imported pairings whose agent was not reloaded yet, and whether a worker still tries (``import_state`` starts
    one again when none does)."""

    # -- record -----------------------------------------------------------------------------------------------

    def record(self) -> Record | None:
        return stored_record(self.context)

    def _save(self, record: Record | None) -> None:
        with self.context.journal.transaction() as db:
            if record is None:
                db.execute("DELETE FROM guest_meta WHERE key = ?", (META_KEY,))
            else:
                db.execute(
                    "INSERT OR REPLACE INTO guest_meta (key, value) VALUES (?, ?)",
                    (META_KEY, canonical(record.to_json())),
                )

    def _session_state(self, session_id: str) -> str | None:
        session = self.context.state.session(session_id)
        return None if session is None else str(session.state)

    def _main(self, session_id: str) -> bool:
        depth = self.depth(session_id) if self.depth is not None else _depth(self.context, session_id)
        return depth == 0

    def _runs(self, session_id: str, state: str | None = None) -> bool:
        """The session's agent runs (``RUNNING_STATES``), or it resumed its conversation and waits in its terminal
        without a prompt (``WAITING_STATE``), or it waits there for its first prompt and is the claimed orchestrator
        (``_fresh``: its import came before that prompt); ``state`` is the session's state when the caller read it
        already."""
        if state is None:
            state = self._session_state(session_id)
        if state in RUNNING_STATES:
            return True
        if state != WAITING_STATE:
            return False
        waits = self.waits_resumed if self.waits_resumed is not None else _waits_resumed(self.context)
        if waits(session_id):
            return True
        record = self.record()
        claimed = record is not None and record.session_id == session_id and record.phase == "claimed"
        return claimed and self._fresh(session_id, state)

    def _fresh(self, session_id: str, state: str | None) -> bool:
        """The session's new conversation waits in its terminal for its first prompt and has none of its own: what a
        move without a checkpoint of the conversation leaves (a hosted orchestrator has none, 05-runner.md section
        17.7). Only an import takes such a session (``import_state``), never ``keys`` or ``handover``."""
        waits = self.waits_fresh if self.waits_fresh is not None else _waits_fresh(self.context)
        return state == WAITING_STATE and waits(session_id)

    # -- keys and handover (runner) -----------------------------------------------------------------------------

    def keys(self, session_id: str, data: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            state = self._session_state(session_id)
            if state is None or state in INACTIVE_STATES:
                raise OrchestratorError("not_found")
            if not self._main(session_id) or not self._runs(session_id, state):
                raise OrchestratorError("state_conflict")
            current = self.record()
            if current is not None and current.session_id != session_id:
                if self._runs(current.session_id):
                    raise OrchestratorError("state_conflict")
                self._end(current)
                current = None
            if current is not None and current.phase not in ("keys", "failed"):
                raise OrchestratorError("state_conflict")
            try:
                result = self.tool.run(["pair", "--session"], {"session_id": session_id, **data})
            except ToolFailed:
                raise OrchestratorError("unavailable") from None
            keys = {name: result.get(name) for name in ("pairing_id", "pub", "pop", "fp")}
            errors = self.context.schemas.errors("guest/orchestrator-keys.response.json", keys)
            if errors:
                raise OrchestratorError("unavailable")
            self._save(Record(session_id=session_id, phase="keys", keys=keys))
            return keys

    def handover(self, session_id: str, data: Mapping[str, Any]) -> None:
        with self._lock:
            current = self.record()
            if current is None or current.session_id != session_id or current.pairing_id != data["pairing_id"]:
                raise OrchestratorError("state_conflict")
            digest = _digest(data)
            if current.handover_sha256 is not None:
                if current.handover_sha256 != digest:
                    raise OrchestratorError("state_conflict")
                return
            if current.phase != "keys" or not self._runs(session_id):
                raise OrchestratorError("state_conflict")
            claiming = Record(session_id, "handover", current.keys, digest)
            self._save(claiming)
        payload = dict(data)
        self.spawn(lambda: self._claim(claiming, payload))

    def _claim(self, record: Record, data: Mapping[str, Any]) -> None:
        claimed = Record(record.session_id, "claimed", record.keys, record.handover_sha256)
        try:
            self.tool.run(["pair", "--session", "--handover"], data)
            with self._lock:
                if self.record() != record:
                    return  # the session ended meanwhile
                self.tool.serve()
                self._save(claimed)
        except ToolFailed as failed:
            sys.stderr.write(f"agent-guest-control: orchestrator claim failed {failed.code}\n")
            with self._lock:
                if self.record() == record:
                    self.tool.stop()
                    self._save(Record(record.session_id, "failed", record.keys, record.handover_sha256))
            return
        self._reload_when_idle(claimed)

    def _reload_when_idle(self, record: Record) -> None:
        """Run the session's agent again with the second MCP server once it is between turns: ``idle``, or resumed and
        waiting in its terminal without a prompt (``WAITING_STATE``, ``_runs``) - a wake without input brings no turn
        whose end would make it ``idle``. A ``working`` session is waited for, at most ``RELOAD_MAX_SECONDS``. However
        this ends, ``_reloads`` says whether the reload of an import is still missing."""
        over = False
        try:
            over = self._poll_reload(record)
        finally:
            with self._lock:
                if over:
                    self._reloads.pop(record.pairing_id, None)
                elif record.pairing_id in self._reloads:
                    self._reloads[record.pairing_id] = False

    def _poll_reload(self, record: Record) -> bool:
        """Whether nothing is left to reload: the agent ran again, or the session or its orchestrator ended. A look or a
        reload that fails (a journal that cannot be read) is logged once and tried again like one that was refused; it
        moves no prompt's wait, so that one ends in time."""
        deadline = self.monotonic() + RELOAD_MAX_SECONDS
        met = failing = False
        while self.monotonic() < deadline:
            try:
                between = self._between_turns(record, renew=not met)
                if between is None:
                    return True
                met = met or between  # before the reload: one that keeps failing never moves the wait again
                if between and self._reloaded(record.session_id):
                    return True
                failing = False
            except Exception as error:
                if not failing:
                    failed = type(error).__name__
                    sys.stderr.write(f"agent-guest-control: the orchestrator's reload failed {failed}, it repeats\n")
                failing = True
            self.sleep(RELOAD_POLL_SECONDS)
        with self._lock:
            # never between turns until the end: no reload follows any more, so no prompt waits for its listing
            if not met and self.record() == record:
                self._unlisted.pop(record.session_id, None)
        return False

    def _between_turns(self, record: Record, *, renew: bool) -> bool | None:
        """Whether the session of ``record`` is between turns now - its agent's end is then the reload's
        (``_reloading``) until ``_reloaded`` -, None when it or its orchestrator ended. With ``renew`` this look moves
        the end of a prompt's wait: while the turn runs past the next look, so the wait never ends before the reload
        had its chance, and at the first moment between turns for the last time before the reload."""
        session_id = record.session_id
        with self._lock:
            if self.record() != record:
                return None
            state = self._session_state(session_id)
            if not self._runs(session_id, state):
                self._unlisted.pop(session_id, None)
                return None
            between = state != "working"
            if renew:
                self._move_wait(session_id, 0.0 if between else RELOAD_POLL_SECONDS)
            if between:
                self._reloading.add(session_id)
            return between

    def _reloaded(self, session_id: str) -> bool:
        """Reload the agent between turns; a prompt then waits for the listing of the new run. A session that ended
        during the reload ends its orchestrator now: ``ended`` took that end for the reload's own."""
        try:
            if not self._reload(session_id):
                return False
            with self._lock:
                self._move_wait(session_id)
            return True
        finally:
            with self._lock:
                self._reloading.discard(session_id)
                self.ended(session_id)

    def _hold(self, record: Record) -> None:
        """(Under the lock.) Every prompt of the imported orchestrator's session waits from now on, and its agent's
        reload is still missing. The wait ends by itself (``_wait_until``), also when no worker ever runs."""
        self._unlisted[record.session_id] = self._wait_until()
        self._reloads[record.pairing_id] = True

    def _move_wait(self, session_id: str, more: float = 0.0) -> None:
        """(Under the lock.) A wait that has not ended yet gets its whole time again, and ``more``."""
        if session_id in self._unlisted:
            self._unlisted[session_id] = self._wait_until() + more

    def _wait_until(self) -> float:
        """The end of a wait that begins now: the control process's own limit for an agent to list its tools
        (``AGENT_GUEST_TOOLS_SECONDS``)."""
        limit: float = self.context.config.tools_seconds
        return self.monotonic() + limit

    def tools_listed(self, session_id: str, token_sha256: str) -> None:
        """The agent of ``session_id`` listed the orchestrator's tools with the token of ``token_sha256`` (op
        ``orchestrator.tools_listed``): a listing of its current run ends ``awaits_tools``, one of an earlier run
        changes nothing."""
        with self._lock:
            session = self.context.state.session(session_id)
            if session is not None and session.token_sha256 == token_sha256:
                self._unlisted.pop(session_id, None)

    def awaits_tools(self, session_id: str) -> bool:
        """Whether a prompt must still wait because the session's imported orchestrator (``import_state``) has not
        reached its agent: the agent runs again with the second MCP server only after the import answered, and connects
        it in the background. ``delivery`` asks before it types, the worker of a piped program before a turn. A
        listing that does not come in time ends the wait and is journaled ``guest.error tools_unavailable`` (the
        runner shows it in the task)."""
        if session_id not in self._unlisted:
            return False
        with self._lock:
            until = self._unlisted.get(session_id)
            if until is None:
                return False  # it ended meanwhile
            if self.monotonic() < until:
                return True
            del self._unlisted[session_id]
        sys.stderr.write("agent-guest-control: the agent did not list the orchestrator's tools\n")
        with contextlib.suppress(JournalError):
            self.context.journal.append("guest.error", {"code": "tools_unavailable"}, session_id)
        return False

    def _reload(self, session_id: str) -> bool:
        if self.reload is not None:
            return self.reload(session_id)
        from agent_guest import sessions  # noqa: PLC0415 - sessions imports the control routes, which import this

        return sessions.reload_session(self.context, session_id, (MCP_CONFIG,), SENTENCE)

    # -- relay and MCP (tool, API process) ------------------------------------------------------------------------

    def relay(self, args: Mapping[str, Any]) -> dict[str, Any]:
        record = self.record()
        if record is None or record.phase not in RELAY_PHASES:
            raise OrchestratorError("refused")
        session_id = record.session_id
        if self._session_state(session_id) in (None, *INACTIVE_STATES):
            raise OrchestratorError("refused")
        if set(args) != {"method", "target", "headers", "body"}:
            raise OrchestratorError("request_invalid")
        try:
            pending_id = self.context.pending.create(session_id, "relay", dict(args))
        except JournalError as failure:
            code = "unavailable" if failure.code == "unavailable" else "request_invalid"
            raise OrchestratorError(code) from None
        answer = self.context.pending.wait(pending_id, RELAY_WAIT_SECONDS, session_id)
        if answer is None:
            raise OrchestratorError("timeout")
        refused = answer.get("error")
        if refused is not None:
            raise OrchestratorError(refused if refused in RELAY_ERRORS else "unavailable")
        return dict(answer)

    def stream_open(self, args: Mapping[str, Any]) -> dict[str, Any]:
        """Op ``stream.open {target, headers}`` on ``orch.sock`` (module docstring): ``{status: 101, stream}`` once
        the hub upgraded the request, ``{status}`` with the hub's own status when it did not; the relay's error codes
        otherwise, and ``busy`` while ``relaystream.MAX_STREAMS`` are open."""
        record = self.record()
        if record is None or record.phase != "claimed":
            raise OrchestratorError("refused")
        session_id = record.session_id
        if self._session_state(session_id) in (None, *INACTIVE_STATES):
            raise OrchestratorError("refused")
        if set(args) != {"target", "headers"}:
            raise OrchestratorError("request_invalid")
        body = {
            "method": "GET",
            "target": args["target"],
            "headers": args["headers"],
            "body": "",
            "upgrade": "websocket",
        }
        try:
            stream_id = self.streams.create(session_id, lambda: self.context.pending.create(session_id, "relay", body))
        except relaystream.StreamError as failure:
            raise OrchestratorError(failure.code) from None
        except JournalError as failure:
            code = "unavailable" if failure.code == "unavailable" else "request_invalid"
            raise OrchestratorError(code) from None
        opened = False
        try:
            answer = self.context.pending.wait(stream_id, RELAY_WAIT_SECONDS, session_id)
            if answer is None:
                raise OrchestratorError("timeout")
            refused = answer.get("error")
            if refused is not None:
                raise OrchestratorError(refused if refused in RELAY_ERRORS else "unavailable")
            status = answer.get("status")
            opened = status == STREAM_OPEN_STATUS
            return {"status": status, "stream": stream_id} if opened else {"status": status}
        finally:
            if not opened:
                self.streams.drop(stream_id)

    def stream_send(self, args: Mapping[str, Any]) -> dict[str, Any]:
        """Op ``stream.send {stream, messages, end?}``: the tool's messages of a stream it opened, and its end."""
        stream_id, messages, end = args.get("stream"), args.get("messages"), args.get("end")
        if not set(args) <= {"stream", "messages", "end"} or not isinstance(stream_id, str):
            raise OrchestratorError("request_invalid")
        if not isinstance(messages, list) or end not in (None, "closed"):
            raise OrchestratorError("request_invalid")
        try:
            self.streams.send(stream_id, messages, end)
        except relaystream.StreamError as failure:
            raise OrchestratorError(failure.code) from None
        return {}

    def stream_recv(self, args: Mapping[str, Any]) -> dict[str, Any]:
        """Op ``stream.recv {stream, wait}``: ``{messages, end}``, the hub's next messages of a stream the tool opened
        (waiting up to ``wait`` seconds) and, after the last one, why it ended."""
        stream_id, wait = args.get("stream"), args.get("wait")
        if set(args) != {"stream", "wait"} or not isinstance(stream_id, str):
            raise OrchestratorError("request_invalid")
        if isinstance(wait, bool) or not isinstance(wait, int | float):
            raise OrchestratorError("request_invalid")
        try:
            return self.streams.recv(stream_id, float(wait))
        except relaystream.StreamError as failure:
            raise OrchestratorError(failure.code) from None

    def mcp_socket(self, session_id: str) -> str:
        record = self.record()
        if record is None or record.session_id != session_id or record.phase != "claimed":
            raise OrchestratorError("not_found")
        state = self._session_state(session_id)
        if state not in SERVED_STATES and not self._runs(session_id, state):
            raise OrchestratorError("not_found")
        return str(self.context.config.orch_mcp_socket)

    # -- Telegram (runner) ------------------------------------------------------------------------------------------

    def _telegram_task(self, session_id: str) -> tuple[str, int]:
        """The task of the claimed orchestrator's running session ``session_id`` (module docstring, ``telegram``) and
        the end counter (``_ends``) read under the same lock as the record: a voice message keeps its transcript only
        while that counter stands (``_keep_transcript``)."""
        with self._lock:
            record = self.record()
            if record is None or record.session_id != session_id:
                raise OrchestratorError("not_found")
            if record.phase != "claimed" or not self._runs(session_id):
                raise OrchestratorError("state_conflict")
            task_id = self.task(session_id) if self.task is not None else _task(self.context, session_id)
            if task_id is None:
                raise OrchestratorError("state_conflict")
            return task_id, self._ends

    def telegram(self, session_id: str, text: str, prompt_id: str) -> dict[str, Any]:
        """The text as a prompt of the orchestrator's own task, signed by its tool (module docstring)."""
        task_id, _ = self._telegram_task(session_id)
        return self._telegram_prompt(session_id, task_id, text, prompt_id)

    def telegram_file(
        self, session_id: str, data: bytes, described: Mapping[str, Any], prompt_id: str
    ) -> dict[str, Any]:
        """A picture or a file (ADR-908): the same checks as a text, then the tool (``telegram-prompt --session``, the
        guest's own command) gets the file's bytes with ``described`` (``FILE_FIELDS``: its name, media type, caption
        and album) on stdin, seals it as a prompt attachment of the orchestrator's own workgroup, uploads it and sends
        the prompt with the event ID ``prompt_id``; its text is a fixed first line and the caption (the tool's
        ``telegramprompt.file_text``). The file is never written to a disk of the guest, a command line, a log or the
        journal: the relayed upload requests carry its sealed chunks only. A repeat after a lost answer seals the file
        again under the same event ID, which the hub refuses (``prompt_taken``); the objects of such a repeat stay
        uncommitted or unnamed at the hub (E-66: the hub deletes nothing)."""
        task_id, _ = self._telegram_task(session_id)
        file = {name: described[name] for name in FILE_FIELDS}
        given = {
            "session_id": session_id,
            "task_id": task_id,
            "text": "",
            "prompt_id": prompt_id,
            "file": {**file, "data": b64u_encode(data)},
        }
        return self._run_telegram(given, TELEGRAM_FILE_ANSWER)

    def telegram_voice(self, session_id: str, audio: bytes, prompt_id: str) -> dict[str, Any]:
        """A voice message: its transcript (``transcribe``, outside the lock: it takes minutes) as the prompt's text
        after the fixed first line (``transcribe.prompt_text``), signed as a text is (module docstring). Audio without
        a transcript is ``request_invalid`` with the cause ``untranscribable`` or ``voice_too_long``: nothing was sent,
        and the runner answers the chat. A transcription whose call failed (``transcribe.UNAVAILABLE``: the unit could
        not be run, did not start, a child of it was killed or could not be run, the engine could not load its model,
        it ended with any other status, or the call's own wait ran out) is ``unavailable`` with that cause and keeps
        nothing: nothing is known about the audio, and the runner hands it over again later. One transcription runs at
        a time (``_transcribing``): a voice message that needs one while another runs is ``state_conflict`` with the
        cause ``transcriber_busy`` and transcribes nothing (a kept transcript needs no transcription and goes on). The
        session is checked before the transcription (nothing is transcribed for a session that cannot take it) and
        again after it (it may have ended meanwhile).

        The runner hands a voice message over again with the same ``prompt_id`` after an outcome it cannot know (a
        lost answer, a hold): the transcript is kept in this process's memory (``_transcripts``, never on a disk, at
        most ``TRANSCRIPTS_MAX``, the oldest dropped first, each used for at most ``TRANSCRIPT_KEEP_MAX_S``) for that
        ``prompt_id`` and the same audio, so such a repeat is not transcribed again - also after the prompt went out,
        whose answer may be the one that got lost: its repeat sends the kept text, the hub answers ``prompt_taken``
        (``id_conflict``) and only then is it dropped, as after ``request_invalid``; the end of the orchestrator or an
        import that replaces its record drops every kept transcript, and a transcription that ran across one keeps
        nothing (``state_conflict``); a restart of the control process forgets them.

        One hand-over of a ``prompt_id`` at a time: while one runs (a repeat the runner sent after it gave up waiting),
        another is ``state_conflict`` with the cause ``voice_in_progress`` - the runner keeps the update and hands it
        over again later, when the first one's transcript is kept or its prompt went out - so two transcriptions of
        the same voice message never run at once."""
        _, ends = self._telegram_task(session_id)
        with self._lock:
            if prompt_id in self._voices:
                raise OrchestratorError("state_conflict", VOICE_IN_PROGRESS)
            self._voices.add(prompt_id)
        try:
            return self._telegram_voice(session_id, audio, prompt_id, ends)
        finally:
            with self._lock:
                self._voices.discard(prompt_id)

    def _telegram_voice(self, session_id: str, audio: bytes, prompt_id: str, ends: int) -> dict[str, Any]:
        """`telegram_voice` while it holds its ``prompt_id``; ``ends`` is the end counter read with the first check of
        the record (``_telegram_task``), so an end at any time after that check keeps nothing."""
        digest = hashlib.sha256(audio).hexdigest()
        text = self._kept_transcript(prompt_id, digest)
        if text is None:
            text = self._transcribe(audio)
            self._keep_transcript(prompt_id, digest, text, ends)
        task_id, _ = self._telegram_task(session_id)
        try:
            return self._telegram_prompt(session_id, task_id, text, prompt_id, TELEGRAM_VOICE_ANSWER)
        except OrchestratorError as error:
            if error.code in SETTLING_REFUSALS:
                self._drop_transcript(prompt_id)
            raise

    def _transcribe(self, audio: bytes) -> str:
        """The prompt's text of ``audio`` (``transcribe.prompt_text``, cut to the prompt's bound, so a kept entry is
        never larger than a prompt), one transcription at a time (``TRANSCRIBER_BUSY``)."""
        if not self._transcribing.acquire(blocking=False):
            raise OrchestratorError("state_conflict", TRANSCRIBER_BUSY)
        try:
            try:
                transcript = self._transcriber().transcribe(audio)
            except transcribe.TranscribeFailed as failed:
                error = "unavailable" if failed.code == transcribe.UNAVAILABLE else "request_invalid"
                raise OrchestratorError(error, failed.code) from None
        finally:
            self._transcribing.release()
        return transcribe.prompt_text(transcript)

    def _transcriber(self) -> transcribe.Transcriber:
        return self.transcriber if self.transcriber is not None else transcribe.LinuxTranscriber()

    def stop_transcriptions(self) -> None:
        """Stop every transcription unit a former control process left (``transcribe.LinuxTranscriber.stop_leftovers``;
        the control process's start runs it in the background): under the bound of one transcription at a time
        (``_transcribing``), so it never stops a transcription of this process - a voice message meanwhile is
        ``TRANSCRIBER_BUSY`` and handed over again."""
        with self._transcribing:
            self._transcriber().stop_leftovers()

    def _kept_transcript(self, prompt_id: str, digest: str) -> str | None:
        """The kept prompt's text of ``prompt_id`` for the same audio; every kept transcript older than
        ``TRANSCRIPT_KEEP_MAX_S`` is dropped first (``_expire_transcripts``)."""
        with self._lock:
            self._expire_transcripts()
            kept = self._transcripts.get(prompt_id)
            return kept[1] if kept is not None and kept[0] == digest else None

    def _keep_transcript(self, prompt_id: str, digest: str, transcript: str, ends: int) -> None:
        """Keep the prompt's text of ``prompt_id`` as the newest; every one older than ``TRANSCRIPT_KEEP_MAX_S`` is
        dropped first, then the oldest beyond ``TRANSCRIPTS_MAX``. When the orchestrator ended or was replaced since
        the transcription began (``_ends`` is no longer ``ends``), nothing is kept: the transcript would outlive the
        orchestrator it was for, and the call is ``state_conflict``."""
        with self._lock:
            if self._ends != ends:
                raise OrchestratorError("state_conflict")
            self._expire_transcripts()
            self._transcripts.pop(prompt_id, None)
            self._transcripts[prompt_id] = (digest, transcript, self.monotonic())
            while len(self._transcripts) > TRANSCRIPTS_MAX:
                del self._transcripts[next(iter(self._transcripts))]

    def _expire_transcripts(self) -> None:
        """Drop every kept transcript older than ``TRANSCRIPT_KEEP_MAX_S`` (under the lock): the bound holds for all of
        them at each voice message's lookup and keep, not only for the ``prompt_id`` asked for."""
        now = self.monotonic()
        for prompt_id in [key for key, kept in self._transcripts.items() if now - kept[2] >= TRANSCRIPT_KEEP_MAX_S]:
            del self._transcripts[prompt_id]

    def _drop_transcript(self, prompt_id: str) -> None:
        with self._lock:
            self._transcripts.pop(prompt_id, None)

    def _telegram_prompt(
        self, session_id: str, task_id: str, text: str, prompt_id: str, answer_schema: str = TELEGRAM_ANSWER
    ) -> dict[str, Any]:
        given = {"session_id": session_id, "task_id": task_id, "text": text, "prompt_id": prompt_id}
        return self._run_telegram(given, answer_schema)

    def _run_telegram(self, given: Mapping[str, Any], answer_schema: str) -> dict[str, Any]:
        """The tool's run of ``telegram-prompt --session`` with ``given`` and its checked answer (``TELEGRAM_REFUSALS``:
        a refusal of the tool keeps its code as ``cause``)."""
        try:
            result = self.tool.run(list(TELEGRAM_COMMAND), given)
        except ToolFailed as failed:
            cause = failed.code if CAUSE_RE.fullmatch(failed.code) else "tool_failed"
            raise OrchestratorError(TELEGRAM_REFUSALS.get(cause, "unavailable"), cause) from None
        answer = {name: result.get(name) for name in ("event_id", "scope_seq", "session_id")}
        if self.context.schemas.errors(answer_schema, answer):
            raise OrchestratorError("unavailable", "tool_failed")
        return answer

    # -- end ------------------------------------------------------------------------------------------------------

    def ended(self, session_id: str) -> None:
        """The agent run of ``session_id`` ended: the orchestrator ends with it when the session is stopped or failed
        (module docstring), never for a suspend or its own reload."""
        with self._lock:
            if session_id in self._reloading or self._session_state(session_id) not in (None, *ENDING_STATES):
                return
            record = self.record()
            if record is not None and record.session_id == session_id:
                self._end(record)

    def end_pairing(self, session_id: str, pairing_id: str) -> None:
        """The runner ends the orchestrator of ``session_id`` when it is still ``pairing_id`` (else nothing)."""
        with self._lock:
            record = self.record()
            if record is not None and record.session_id == session_id and record.pairing_id == pairing_id:
                self._end(record)

    def check(self) -> None:
        """At the start of the control process: an orchestrator whose session ended (or is unknown) ends; a claimed one
        whose session is paused (``suspended``, ``resuming``: the VM was stopped and started again) is kept and serves
        again once its session runs (ADR-320 section 4); any other one whose session does not run ends."""
        with self._lock:
            record = self.record()
            if record is None:
                return
            state = self._session_state(record.session_id)
            if record.phase == "claimed" and state in PAUSED_STATES:
                kept: Record = record
                self.spawn(lambda: self._serve_when_running(kept))
                return
            if not self._runs(record.session_id, state):
                self._end(record)

    def _serve_when_running(self, record: Record) -> None:
        """Serve the tool's MCP server again once the paused session runs (``_runs``: also resumed and waiting in its
        terminal without a prompt, a wake without input), then reload its agent when between turns. The wait goes on
        through the start of its agent again (``RESTARTING_STATES``) and ends with any other state."""
        deadline = self.monotonic() + RELOAD_MAX_SECONDS
        while self.monotonic() < deadline:
            with self._lock:
                if self.record() != record:
                    return
                state = self._session_state(record.session_id)
                if self._runs(record.session_id, state):
                    try:
                        self.tool.serve()
                    except ToolFailed:
                        return
                    break
                if state not in PAUSED_STATES | RESTARTING_STATES:
                    return
            self.sleep(RELOAD_POLL_SECONDS)
        else:
            return
        self._reload_when_idle(record)

    # -- the move to another VM (runner, ADR-320 section 4) ---------------------------------------------------------

    def export(self, session_id: str) -> dict[str, Any]:
        """``{pairing_id, files}`` of the claimed orchestrator of ``session_id`` (``state_conflict`` otherwise)."""
        with self._lock:
            record = self.record()
            if record is None or record.session_id != session_id or record.phase != "claimed":
                raise OrchestratorError("state_conflict")
            try:
                files = self.tool.export_state()
            except (ToolFailed, OSError):
                raise OrchestratorError("unavailable") from None
            return {"pairing_id": record.pairing_id, "files": files}

    def import_state(self, session_id: str, data: Mapping[str, Any]) -> None:
        """Put the exported state of a claimed orchestrator into this VM for the running main ``session_id`` (``_runs``:
        also one that resumed and waits in its terminal without a prompt, the state a wake without input leaves after a
        move; ``_fresh``: or one whose new conversation waits there for its first prompt): the tool serves again and the
        session's agent is reloaded once between turns; until it listed the tools a prompt waits (``awaits_tools``). The
        same orchestrator again is accepted unchanged - only a reload that was given up starts again (``_reloads``) -;
        another orchestrator of a running session is ``state_conflict``, a path outside the state directory
        ``request_invalid``, and a reload that cannot start ``unavailable`` without a claim (``_start_reload``)."""
        pairing_id, files = str(data["pairing_id"]), data["files"]
        if not isinstance(files, Mapping) or not all(
            isinstance(name, str) and safe_relative(name) and isinstance(value, str) for name, value in files.items()
        ):
            raise OrchestratorError("request_invalid")
        with self._lock:
            state = self._session_state(session_id)
            if state is None or state in INACTIVE_STATES:
                raise OrchestratorError("not_found")
            if not self._main(session_id) or not (self._runs(session_id, state) or self._fresh(session_id, state)):
                raise OrchestratorError("state_conflict")
            current = self.record()
            if current is not None and current.session_id == session_id and current.pairing_id == pairing_id:
                if current.phase == "claimed" and self._reloads.get(pairing_id) is not False:
                    return
            elif current is not None and self._runs(current.session_id):
                raise OrchestratorError("state_conflict")
            claimed = Record(session_id, "claimed", {"pairing_id": pairing_id})
            if current == claimed:
                self._hold(claimed)  # its state is here and served: only the reload is missing
            else:
                self._take_state(claimed, files)
        self._start_reload(claimed)

    def _take_state(self, claimed: Record, files: Mapping[str, str]) -> None:
        """(Under the lock.) The state in this VM, served, its prompts held and its record saved; a failure leaves no
        orchestrator and no prompt waiting."""
        self._forget_transcripts()  # the record is replaced (or, on a failure below, removed)
        try:
            self.tool.import_state(files)
            self.tool.serve()
        except (ToolFailed, OSError, ValueError):
            self.tool.stop()
            self._save(None)
            raise OrchestratorError("unavailable") from None
        self._hold(claimed)  # before the answer: the runner may hand a prompt over right after it
        try:
            self._save(claimed)
        except BaseException:
            self._release(claimed)  # no reload follows, so no prompt waits for one
            raise

    def _start_reload(self, claimed: Record) -> None:
        """Start the worker of an import's reload. When none can start, the import fails (``unavailable``) and the claim
        is taken back, so the runner measures it as missing and the hub orders the restore again. The record goes first:
        when that fails as well the tool serves on, and the same import again starts the reload."""
        try:
            self.spawn(lambda: self._reload_when_idle(claimed))
        except Exception as error:
            failed = type(error).__name__
            sys.stderr.write(f"agent-guest-control: the orchestrator's reload did not start {failed}\n")
            with self._lock:
                self._unlisted.pop(claimed.session_id, None)
                self._reloads[claimed.pairing_id] = False
                if self.record() == claimed:
                    self._save(None)
                    self.tool.stop()
                self._release(claimed)
            raise OrchestratorError("unavailable") from None

    def _release(self, record: Record) -> None:
        """(Under the lock.) No reload of ``record`` is missing any more and no prompt waits for one."""
        self._unlisted.pop(record.session_id, None)
        self._reloads.pop(record.pairing_id, None)

    def _end(self, record: Record) -> None:
        """End the orchestrator (module docstring): its tool stopped, its record removed, and every kept transcript
        dropped - the user's content does not outlive the orchestrator it was for, also when stopping the tool or
        removing the record fails (the transcripts go first)."""
        self._forget_transcripts()
        self.streams.end_all()
        self._release(record)
        self.tool.stop()
        self._save(None)

    def _forget_transcripts(self) -> None:
        """Drop every kept transcript and count the end (``_ends``, under the lock): the record ended or is replaced,
        and a transcription still running keeps nothing (``_keep_transcript``)."""
        self._transcripts.clear()
        self._ends += 1


def stored_record(context: Any) -> Record | None:
    """The orchestrator of this VM as the journal's meta row names it (None without one or for a malformed row)."""
    with context.journal.transaction() as db:
        row = db.execute("SELECT value FROM guest_meta WHERE key = ?", (META_KEY,)).fetchone()
    return None if row is None else parse_record(row[0])


def launch_configs(context: Any, session_id: str) -> tuple[str, ...]:
    """The further MCP configurations of a launch of ``session_id``'s agent (``sessions.SessionManager._command``): the
    second server while the claimed orchestrator of this VM is that session, none otherwise. A pause in this VM (a
    billing, model or golden pause: the guest suspends the agent's unit and keeps the claim, ``ended``) is resumed by a
    new start of the agent with ``--resume``; without this the resumed agent ran without the orchestrator's tools, and
    nothing reloaded it (ADR-320 section 4)."""
    record = stored_record(context)
    if record is None or record.session_id != session_id or record.phase != "claimed":
        return ()
    return (MCP_CONFIG,)


def _depth(context: Any, session_id: str) -> int | None:
    from agent_guest import sessions  # noqa: PLC0415 - sessions imports the control routes, which import this

    return sessions.manager(context).depth(session_id)


def _task(context: Any, session_id: str) -> str | None:
    from agent_guest import sessions  # noqa: PLC0415 - sessions imports the control routes, which import this

    return sessions.manager(context).task_id(session_id)


def _waits_resumed(context: Any) -> Callable[[str], bool]:
    from agent_guest import sessions  # noqa: PLC0415 - sessions imports the control routes, which import this

    return sessions.manager(context).waits_resumed


def _waits_fresh(context: Any) -> Callable[[str], bool]:
    from agent_guest import sessions  # noqa: PLC0415 - sessions imports the control routes, which import this

    return sessions.manager(context).waits_fresh


_ATTRIBUTE = "_orchestrator"
_create_lock = threading.Lock()


def install(context: Any, created: Orchestrator) -> Orchestrator:
    """Attach ``created`` to ``context`` (tests and ``orchestrator``)."""
    vars(context)[_ATTRIBUTE] = created
    return created


def orchestrator(context: Any) -> Orchestrator:
    """The orchestrator of this control process, created on first use with the golden image's tool."""
    with _create_lock:
        existing = vars(context).get(_ATTRIBUTE)
        if isinstance(existing, Orchestrator):
            return existing
        config = context.config
        return install(context, Orchestrator(context, LinuxTool(config.orch_socket, config.orch_mcp_socket)))
