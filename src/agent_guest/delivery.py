"""Prompt delivery into the Claude Code TUI and the TUI-ready signal (05-runner.md §6.1 steps 5-6, §6.2, §6.3, §7).

The platform's writers to a session pane are this module's ``Delivery.deliver`` (registered prompts) and
``Delivery.interrupt`` (``Escape``); both go through the root tmux server (``/run/agent-guest/tmux.sock``) and hold
the session's pane lock, so keystrokes of two writers never interleave. Typing straight into the pane is no longer
forbidden (KONZEPT E-52; the UserPromptSubmit hook accepts such text as a turn without author, ``prompts``); while
``deliver`` writes a registered prompt (``Delivery.writing``, ``delivering``) the hook refuses other text, so a
delivery mixed with text the TUI put back is typed again instead of run, and it refuses the text of a prompt whose
delivery was just refused (``Delivery.withdrawn``, ``withdrawn``).

Delivery of one registered prompt (``POST /v1/sessions/{id}/prompts`` after ``PromptRegistry.register``):

1. Wait until the session can take input: state ``prompt_delivering`` or ``idle`` and the input box visible in the
   pane. A ``working`` session is waited for without limit (the turn ends with the Stop hook); every other live
   state (``sandbox_ready``, ``agent_starting``, ``suspended``: a start or resume in progress) at most
   ``WAIT_SECONDS``. A session whose orchestrator was just imported takes no input either until its agent ran again
   and listed the orchestrator's tools (``orchestrator.Orchestrator.awaits_tools``, ADR-320 section 4). A session that
   ends (``stopping``, ``stopped``, ``failed``) refuses the prompt. The runner hands
   the next prompt of a working main session over at once (2026-12-02, ``agent_guest.waiting`` tells the agent):
   after an ``interrupt`` ended that turn the prompt waits ``INTERRUPT_SETTLE_SECONDS`` once more, and when the
   session was suspended meanwhile (a credit or model pause interrupts and suspends it) and is still suspended at
   the end of the wait, the unused registration is withdrawn (``_drop``): a prompt without a turn without a refusal,
   and the runner hands it over again with the resume; a continuation (a row that holds a turn) is refused
   ``delivery_failed``, settled ``held`` by the runner and handed over anew by the hub's next listing. Such a prompt
   waits for a resume that is starting (``sandbox_ready``, ``agent_starting``) without limit, as for ``working``: the
   resumed agent gets it once it is ready.
2. Empty the input: capture the pane and send ``C-e C-u`` (three times per round; each removes one visual line of the
   input) until the input box reads empty, at most ``CLEAR_ROUNDS`` rounds (text that two rounds do not change is no
   input, for example a hint, and is left to the check of step 3). Claude Code puts an interrupted prompt and
   a prompt the UserPromptSubmit hook blocked back into its input box, possibly after the session is ``idle`` again
   (the interrupt marks it ``idle`` when it sent ``Escape``); such text must never be submitted together with the
   next prompt. An input that cannot be emptied (or no input box) refuses the prompt before anything is written.
   Text of at most 200 characters on one line is typed with
   ``send-keys -l --`` in 40-character chunks 40 ms apart; everything else is pasted as bracketed paste
   (``load-buffer`` from stdin into a buffer of its own, ``paste-buffer -p -d``; the buffer is deleted if the paste
   fails). Typing would let a leading ``!``, ``#``, ``/``, ``?`` or ``&`` switch the TUI into another input mode and a
   tab or ``@`` open a completion: such texts are pasted as well. Text that is never written (``deliverable``) is
   refused at once: control characters other than newline and tab (``ESC`` could end a bracketed paste early and
   inject keys), text that is no valid UTF-8 (a lone surrogate reaches tmux as a raw byte), and text Claude Code would
   run as a bash or slash command (``!…``, ``/name …``), which might never reach the UserPromptSubmit hook.
3. Wait 300 ms, then check (polling for one second) that the input box shows the text and nothing else (``shows``);
   otherwise (text put back by the TUI in the meantime) start again at step 1. ``Enter``. The delivery is verified
   when the hook accepted the prompt (its registry row is used) or the input box no longer shows the first 30
   characters of the text (white space ignored: the TUI wraps long lines, also inside words) nor the paste placeholder
   (``[Pasted text``); each check polls for one second, ``Enter`` is retried up to three times. A prompt that is not
   delivered in the end is emptied from the input and refused.
4. A prompt verified by the pane must still be accepted by the hook within ``ACCEPT_SECONDS``; otherwise it is
   refused (the hook is authoritative). Only then the next prompt of the session is taken, so it sees the session
   ``working`` and waits for ``idle``.

A hook refusal (``prompt_refused unregistered`` of the session journaled after the ``Enter``) while the prompt's own
registration is unused is not final: the submitted text was not the registered one (text the TUI put back was mixed
in), so the delivery starts again at step 1, at most ``RETRIES`` times; then the prompt is refused. A registration
that holds a turn which is no longer the session's count (the hub's continuation of an early stop after a newer turn,
``prompts.withdraw_stale``, #2335) is withdrawn under the pane lock before anything is written, and the delivery ends;
so does one the acceptance of that newer turn withdrew already (Review 2 of #2335, finding 2).

Refusal: journal ``session.state prompt_refused {prompt_id, reason: "delivery_failed"}`` and withdraw the unused
registry row in the same transaction, so text left in the TUI can never be accepted later as that prompt; if the hook
accepted the prompt in the meantime nothing is refused. Its text is also refused as typed text for
``WITHDRAWN_SECONDS`` (``Delivery.withdrawn``), so a late hook of Claude Code never runs the failed prompt as a turn of
no platform prompt after the runner was told it failed. Prompts of a session are delivered one at a time in arrival
order by one worker thread; the same ``prompt_id`` is queued only once. A prompt registered with ``first`` (the hub's
priority-1 order "fix merge conflicts", ADR-1088 section 6) goes behind the prompt the worker is delivering now and
behind earlier ``first`` prompts, ahead of every other waiting one; the prompt in delivery is never interrupted.

Notices that wait together share a turn (ADR-5761, ``bundles``): when the prompt to type is registered ``shared``, the
``shared`` ones directly behind it go with it as one text (``_together``), formed under the pane lock right before the
text is typed. The first prompt that is not ``shared`` ends the group, so every prompt keeps its place; at most
``bundles.MEMBERS`` waiting prompts are looked at. Nothing waits for company: a notice alone is typed as it is, the
group is fixed when its text is typed, and a notice that arrives after that comes with the next turn, so the text goes
in as soon as it is verified. The hook accepts all notices of a common text or none, never another prompt of the same
text; the reference in its head line (``prompts.joined``) tells it, whenever it is submitted, from text a person types.
A common text that is not accepted in the end refuses nobody: it is emptied from the input (``_apart``), and each of its
notices is delivered alone, so one bad text never holds the others back.

The journal keeps the state of a common text and each notice until it is settled (``prompts`` module docstring), and the
delivery moves it on in two steps: ``prompts.prepare`` before the text is typed and ``prompts.submitted`` right before
``Enter``. Each checks in its own transaction that nothing was settled meanwhile; otherwise the input is emptied and the
attempt starts again without what was settled. So a late hook of an earlier text is accepted until the moment the next
one is submitted, and refused from then on. The queue of this process is only a copy of what the journal keeps:
``recover`` puts every notice that is kept and waits in no queue back at its place by the order of arrival
(``resubmit``). It runs when the control process starts, when a resumed agent is ready, and after every refusal of the
hook's ``prompt.check``, and needs nothing the hook hands in.

Ready for a prompt (05 §6.1 step 6; Claude Code 2.1.330 sends no ``SessionStart`` hook, ADR-029): when a session
reaches ``agent_starting`` (``SESSION_EVENTS`` of ``control_routes/prompts.py``) a watcher polls until the input box
appears in the pane **and** the agent listed the platform tools (``toolsready.ready``, HOT-09: Claude Code connects its
MCP servers in the background and would run a turn without them), then moves ``agent_starting`` ->
``prompt_delivering`` in one transaction with the state check. It polls every 50 ms for ``READY_SECONDS``, then once
a second, and ends when the state changes. Then the session's initial prompt (``sessions.deferred_prompt``: it never
goes on the command line) is queued; the runner sends no follow-up before the first prompt is accepted. The same holds
for every start of the agent: a new session, a resume, a restart.

Tools missing: when the agent has not listed the tools ``tools_seconds`` (``AGENT_GUEST_TOOLS_SECONDS``, default 25)
after the watcher began, the watcher journals ``guest.error tools_unavailable`` for the session (the runner shows it in
the task as ``session.error``) and starts the agent again (``sessions.restart_session``: new run, new token, the
prompt keeps waiting), at most ``TOOLS_RESTARTS`` times per session and control process; then - or when the run
cannot be restarted - the session ends ``failed`` with ``agent_start_failed`` and its waiting prompt is refused. A
prompt is never delivered to an agent without the tools.

Input box: the last line of the pane that starts with the prompt marker (U+276F) below a horizontal rule (``─``); it
reaches to the next rule. ``input_box(screen)`` returns its text (marker removed) or ``None``.

Interface: ``Pane`` (protocol), ``TmuxPane``, ``Delivery``, ``manager(context)``, ``install(context, delivery)``,
``recover``, ``input_box``, ``shows``, ``typed``, ``deliverable``, ``literal_chunks``.
"""

from __future__ import annotations

import collections
import contextlib
import itertools
import re
import subprocess
import sys
import threading
import traceback
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol

from agent_guest import bundles, orchestrator, sessions, tmux, toolsready
from agent_guest.clock import iso_ms
from agent_guest.control import ControlContext
from agent_guest.journal import JournalError
from agent_guest.prompts import (
    attempt_of,
    drop,
    held,
    part,
    prepare,
    prompt_digest,
    prompt_record,
    submitted,
    withdraw,
    withdraw_stale,
)
from agent_guest.state import Session

TYPED_MAX = 200
CHUNK = 40
CHUNK_PAUSE = 0.04
CLEARS = 3
CLEAR_ROUNDS = 20
CLEAR_PAUSE = 0.1
ENTER_PAUSE = 0.3
RETRIES = 3
CHECK_SECONDS = 1.0
POLL_SECONDS = 0.05
WAIT_SECONDS = 120.0
ACCEPT_SECONDS = 10.0
READY_SECONDS = 30.0
READY_SLOW_POLL = 1.0
WORKING_POLL_SECONDS = 1.0
"""The longest wait between two looks of a prompt queued while its session works: the wait doubles from ``poll`` while
the session stays ``working`` (HOT-55: a turn can last many minutes; the prompt goes in at most a second after it)."""
INTERRUPT_SETTLE_SECONDS = 1.5
"""How long a prompt held for a working session waits after an ``interrupt`` ended the turn before it is typed: a
credit or model pause interrupts and then suspends the session (``agent_runner.billing.pause``,
``agent_runner.model.fallback``), and its suspend comes within this time; a person's interrupt delays the prompt by
it."""
WITHDRAWN_SECONDS = 600.0
"""How long the text of a prompt whose delivery was refused is not taken as typed text (``Delivery.withdrawn``): a
hook that Claude Code calls late for text left in the TUI must not run the failed prompt as a turn of no platform
prompt (E-52) after the runner was told ``delivery_failed``."""
TOOLS_SECONDS = 25.0
TOOLS_RESTARTS = 2
TOOLS_UNAVAILABLE = "tools_unavailable"
READY, ENDED, RESTARTED = "ready", "ended", "restarted"
MARKER_LENGTH = 30
PASTE_PLACEHOLDER = "[Pasted text"
# One collapsed paste and nothing else (Claude Code 2.1.330: ``[Pasted text #<n>]``, ``[Pasted text #<n> +<k> lines]``).
_PLACEHOLDER_RE = re.compile(r"\[Pasted text[^\[\]]*\]")
PROMPT_MARK = "\u276f"
RULE = "─" * 8
# Characters that switch Claude Code's input mode when typed into an empty input (bash, memory, slash command,
# shortcuts, background) or open a completion (``@`` files, tab): such prompts are pasted, never typed.
MODE_CHARS = frozenset("!#/?&")
COMPLETION_CHARS = frozenset("@\t")
# Claude Code decides bash mode (``!``) and slash commands from the submitted text, and such input may never reach
# the UserPromptSubmit hook: a prompt that looks like one is never written to the pane.
_COMMAND_RE = re.compile(r"(?:!|/[A-Za-z0-9_:-]+(?:\s|$))")
READY_STATES = frozenset({"prompt_delivering", "idle"})
STARTING_STATES = frozenset({"sandbox_ready", "agent_starting", "suspended"})
RESUME_STATES = STARTING_STATES - {"suspended"}
"""The start of a resumed agent: a prompt held for a working session waits for it without limit (step 1)."""
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SPACE_RE = re.compile(r"\s+")


class Pane(Protocol):
    """Writes to and reads from the pane of the tmux session ``name`` (raises on failure)."""

    def send_keys(self, name: str, *keys: str, literal: bool = False) -> None: ...

    def capture(self, name: str) -> str: ...

    def paste(self, name: str, text: str) -> None: ...


class TmuxPane:
    """``Pane`` on the root tmux server of ``tmux.Tmux``; buffers are loaded from stdin (never a command line)."""

    def __init__(self, server: tmux.Tmux, run: tmux.Runner = subprocess.run) -> None:
        self.server = server
        self._run = run

    def leave_mode(self, name: str) -> None:
        """End a mode a person's terminal left the pane in (copy mode after scrolling, KONZEPT E-56): in a mode the
        platform's keys would go to the mode's key table, not to Claude Code (``Escape`` would only end the mode)."""
        self.server.command("if-shell", "-F", "-t", f"={name}:", "#{pane_in_mode}", f"send-keys -X -t ={name}: cancel")

    def send_keys(self, name: str, *keys: str, literal: bool = False) -> None:
        self.leave_mode(name)
        self.server.send_keys(name, *keys, literal=literal)

    def capture(self, name: str) -> str:
        return self.server.capture(name)

    def paste(self, name: str, text: str) -> None:
        self.leave_mode(name)
        buffer = f"p-{name[2:]}"
        loaded = self._run(
            self.server.argv("load-buffer", "-b", buffer, "-"),
            input=text,
            capture_output=True,
            text=True,
            timeout=tmux.TIMEOUT,
            check=False,
            env=tmux.CLIENT_ENV,
        )
        if loaded.returncode != 0:
            raise tmux.TmuxError(f"tmux load-buffer failed with status {loaded.returncode}")
        pasted = self._run(
            self.server.argv("paste-buffer", "-p", "-d", "-b", buffer, "-t", f"={name}:"),
            capture_output=True,
            text=True,
            timeout=tmux.TIMEOUT,
            check=False,
            env=tmux.CLIENT_ENV,
            stdin=subprocess.DEVNULL,
        )
        if pasted.returncode != 0:
            # The text must not stay in the root server's memory.
            self._run(
                self.server.argv("delete-buffer", "-b", buffer),
                capture_output=True,
                text=True,
                timeout=tmux.TIMEOUT,
                check=False,
                env=tmux.CLIENT_ENV,
                stdin=subprocess.DEVNULL,
            )
            raise tmux.TmuxError(f"tmux paste-buffer failed with status {pasted.returncode}")


def input_box(screen: str) -> str | None:
    """Text of the TUI's input box (without the prompt marker), ``None`` when no input box is visible."""
    lines = screen.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        stripped = lines[index].lstrip()
        if not stripped.startswith(PROMPT_MARK):
            continue
        if not any(RULE in line for line in lines[:index]):
            return None
        box = [stripped[len(PROMPT_MARK) :]]
        for line in lines[index + 1 :]:
            if RULE in line:
                break
            box.append(line)
        return " ".join(part.strip() for part in box).strip()
    return None


def _squeezed(text: str) -> str:
    return _SPACE_RE.sub("", text)


def shows(box: str, text: str, pasted: bool) -> bool:
    """``True`` when the input box holds the inserted ``text`` and nothing else: one paste placeholder alone (only for a
    pasted text), or the text itself compared without white space (the TUI wraps long lines, also inside words).
    Nothing may stand before the text and the box may not hold more characters than the text (the pane may render
    fewer, never more)."""
    if pasted and _PLACEHOLDER_RE.fullmatch(box):
        return True
    shown = _squeezed(box)
    return shown.startswith(_squeezed(marker(text))) and len(shown) <= len(_squeezed(text))


def deliverable(text: str) -> bool:
    """``False`` for text that is never written to a pane: control characters other than newline and tab, text that
    is no valid UTF-8 (a lone surrogate would reach tmux as a raw byte, for example a C1 control), and text that
    Claude Code would take as a bash or slash command (``!…``, ``/name …``, judged on the stripped text)."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return _CONTROL_RE.search(text) is None and _COMMAND_RE.match(text.strip()) is None


def typed(text: str) -> bool:
    """``True`` when the text is typed (short, one line, no tab or ``@``, no mode character first), else pasted."""
    return (
        len(text) <= TYPED_MAX
        and "\n" not in text
        and not COMPLETION_CHARS & set(text)
        and text.lstrip()[:1] not in MODE_CHARS
    )


def literal_chunks(text: str, size: int = CHUNK) -> list[str]:
    """``text`` in ``size``-character chunks as ``send-keys -l`` arguments: tmux ends a command at an argument that
    ends with ``;`` unless the semicolon is escaped, so a trailing ``;`` becomes ``\\;``."""
    chunks = []
    for start in range(0, len(text), size):
        chunk = text[start : start + size]
        if chunk.endswith(";"):
            chunk = chunk[:-1] + "\\;"
        chunks.append(chunk)
    return chunks


def marker(text: str) -> str:
    """The first 30 characters of the prompt's first non-blank line, whitespace collapsed (the verification probe)."""
    first = text.strip().split("\n", 1)[0]
    return _SPACE_RE.sub(" ", first[:MARKER_LENGTH]).strip()


@dataclass
class _Tries:
    """The attempts of one delivery (``Delivery.deliver``)."""

    count: int = 0
    together: list[str] = field(default_factory=list)
    """The IDs of the prompts whose text the last attempt typed: several for a common text (``Delivery._apart``)."""
    shared: bool = False
    """They are notices that may share a turn, kept in the journal until each is settled (``prompts.prepare``)."""


@dataclass
class Delivery:
    """Prompt delivery, interrupt and TUI-ready watcher of one control process (thread-safe)."""

    context: ControlContext
    pane: Pane
    sleep: Callable[[float], None] | None = None
    spawn: Callable[[Callable[[], object]], None] | None = None
    poll: float = POLL_SECONDS
    wait_seconds: float = WAIT_SECONDS
    accept_seconds: float = ACCEPT_SECONDS
    ready_seconds: float = READY_SECONDS
    tools_seconds: float = TOOLS_SECONDS
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _closed: threading.Event = field(default_factory=threading.Event, init=False)
    _queues: dict[str, collections.deque[tuple[str, str]]] = field(default_factory=dict, init=False)
    _queued: set[tuple[str, str]] = field(default_factory=set, init=False)
    _firsts: set[tuple[str, str]] = field(default_factory=set, init=False)
    """``(session_id, prompt_id)`` of the queued prompts registered with ``first`` (``submit``)."""
    _shared: set[tuple[str, str]] = field(default_factory=set, init=False)
    """``(session_id, prompt_id)`` of the queued notices that may share a turn (``submit``, ``_together``)."""
    _pane_locks: dict[str, threading.Lock] = field(default_factory=dict, init=False)
    _restarts: dict[str, int] = field(default_factory=dict, init=False)
    _interrupted: dict[str, float] = field(default_factory=dict, init=False)
    _writing: set[str] = field(default_factory=set, init=False)
    """Sessions whose pane this delivery is writing a registered prompt into, until the hook decided on it."""
    _withdrawn: dict[tuple[str, str], float] = field(default_factory=dict, init=False)
    """``(session_id, sha256)`` of a prompt whose delivery was refused -> when the hook takes its text again
    (``WITHDRAWN_SECONDS``)."""
    _threads: list[threading.Thread] = field(default_factory=list, init=False)

    # -- plumbing -----------------------------------------------------------------------------------------------

    def _pause(self, seconds: float) -> bool:
        """Sleep ``seconds``; ``False`` once the delivery is closed (control process shutting down)."""
        if self.sleep is not None:
            self.sleep(seconds)
        else:
            self._closed.wait(seconds)
        return not self._closed.is_set()

    def _start(self, work: Callable[[], object]) -> None:
        if self.spawn is not None:
            self.spawn(work)
            return
        with self._lock:
            if self._closed.is_set():
                return  # the control process stops: the prompt stays registered for a restarted process
            thread = threading.Thread(target=work, name="agent-guest-delivery", daemon=True)
            self._threads = [running for running in self._threads if running.is_alive()]
            self._threads.append(thread)
            thread.start()

    def pane_lock(self, session_id: str) -> threading.Lock:
        with self._lock:
            return self._pane_locks.setdefault(session_id, threading.Lock())

    def writing(self, session_id: str) -> bool:
        """This delivery writes a registered prompt into the session's pane now (from typing it until the hook
        decided); the hook then refuses other text, which would be that prompt mixed with what the TUI put back."""
        with self._lock:
            return session_id in self._writing

    def withdrawn(self, session_id: str, prompt: str | None) -> bool:
        """``prompt`` is the text of a prompt of the session whose delivery was refused less than
        ``WITHDRAWN_SECONDS`` ago; the hook then refuses it, so the failed prompt never runs as typed text."""
        if prompt is None:
            return False
        now = self.context.journal.clock.now()
        digest = prompt_digest(self.context.journal, session_id, prompt)  # as the registry kept it
        with self._lock:
            for key in [key for key, until in self._withdrawn.items() if until <= now]:
                del self._withdrawn[key]
            return (session_id, digest) in self._withdrawn

    def _mark(self, session_id: str, on: bool) -> None:
        with self._lock:
            if on:
                self._writing.add(session_id)
            else:
                self._writing.discard(session_id)

    def close(self) -> None:
        """End the workers (their next pause returns ``False``) and wait for them; the control process stops."""
        with self._lock:
            self._closed.set()
            threads, self._threads = self._threads, []
        for thread in threads:
            thread.join(5)

    def _session(self, session_id: str) -> Session | None:
        return self.context.state.session(session_id)

    def _box(self, session_id: str) -> str | None:
        try:
            return input_box(self.pane.capture(tmux.session_name(session_id)))
        except (tmux.TmuxError, OSError, subprocess.SubprocessError):
            return None

    # -- queue ----------------------------------------------------------------------------------------------------

    def submit(self, session_id: str, prompt_id: str, text: str, first: bool = False, shared: bool = False) -> None:
        """Queue a registered prompt; one worker per session delivers in arrival order - a ``first`` prompt behind the
        one in delivery and the earlier ``first`` ones, ahead of the others (module docstring). ``shared``: a notice
        that may share its turn with the ones beside it (``_together``)."""
        with self._lock:
            if (session_id, prompt_id) in self._queued:
                return
            self._queued.add((session_id, prompt_id))
            if first:
                self._firsts.add((session_id, prompt_id))
            if shared:
                self._shared.add((session_id, prompt_id))
            queue = self._queues.get(session_id)
            if queue is not None:
                at = len(queue) if not first else self._behind_firsts(session_id, queue)
                queue.insert(at, (prompt_id, text))
                return
            self._queues[session_id] = collections.deque([(prompt_id, text)])
        self._start(lambda: self._work(session_id))

    def _behind_firsts(self, session_id: str, queue: collections.deque[tuple[str, str]]) -> int:
        """Where a ``first`` prompt goes: behind the head (in delivery) and the ``first`` prompts that follow it."""
        at = 1
        while at < len(queue) and (session_id, queue[at][0]) in self._firsts:
            at += 1
        return at

    def resubmit(self, session_id: str, notices: Sequence[tuple[str, str, bool]], order: Sequence[str]) -> None:
        """Queue the kept notices ``(prompt_id, text, alone)`` that wait in no queue (``recover``), each at its place
        in ``order``, the order in which the unused registrations arrived: behind the prompt in delivery, the ``first``
        ones and every earlier arrival, ahead of every later one. All of them wait before the worker looks."""
        place = {prompt_id: index for index, prompt_id in enumerate(order)}
        with self._lock:
            running = self._queues.get(session_id)
            queue: collections.deque[tuple[str, str]] = collections.deque() if running is None else running
            for prompt_id, text, alone in notices:
                if (session_id, prompt_id) in self._queued:
                    continue
                self._queued.add((session_id, prompt_id))
                if not alone:
                    self._shared.add((session_id, prompt_id))
                queue.insert(self._behind_earlier(session_id, queue, place, place[prompt_id]), (prompt_id, text))
            if running is not None or not queue:
                return
            self._queues[session_id] = queue
        self._start(lambda: self._work(session_id))

    def _behind_earlier(
        self, session_id: str, queue: collections.deque[tuple[str, str]], place: Mapping[str, int], own: int
    ) -> int:
        """Where the prompt that arrived at ``own`` goes (``resubmit``). A prompt without a place was settled meanwhile
        or arrived after the look: nothing goes behind it."""
        at = self._behind_firsts(session_id, queue)
        for index in range(at, len(queue)):
            if place.get(queue[index][0], own) < own:
                at = index + 1
        return at

    def _work(self, session_id: str) -> None:
        while True:
            with self._lock:
                queue = self._queues[session_id]
                if not queue or self._closed.is_set():
                    del self._queues[session_id]
                    return
                prompt_id, text = queue[0]
            try:
                self.deliver(session_id, prompt_id, text)
            except JournalError:
                pass  # the control process is shutting down: nothing can be journaled any more
            except Exception:
                sys.stderr.write("agent-guest-control: prompt delivery failed\n")
                traceback.print_exc(file=sys.stderr)
                try:
                    self._refuse(session_id, prompt_id)
                except Exception:
                    traceback.print_exc(file=sys.stderr)
            with self._lock:
                queue.popleft()  # the head stays the head: a `first` prompt goes behind it (`submit`)
                self._queued.discard((session_id, prompt_id))
                self._firsts.discard((session_id, prompt_id))
                self._shared.discard((session_id, prompt_id))

    def _together(self, session_id: str, prompt_id: str, text: str) -> list[tuple[str, str]]:
        """The notices to type now: ``prompt_id``, in delivery, and the ``shared`` ones directly behind it that are
        still to be delivered (module docstring); ``prompt_id`` alone when it is no such notice. At most
        ``bundles.MEMBERS`` prompts of the queue are looked at, however long it is."""
        waiting = [(prompt_id, text)]
        with self._lock:
            front = itertools.islice(self._queues.get(session_id, ()), bundles.MEMBERS)
            near = list(itertools.takewhile(lambda queued: (session_id, queued[0]) in self._shared, front))
        if not near or near[0][0] != prompt_id:
            return waiting
        for other, notice in near[1:]:
            if not deliverable(notice):
                break
            if self._used(session_id, other) is False:
                waiting.append((other, notice))
        return bundles.fit(waiting)

    # -- delivery ---------------------------------------------------------------------------------------------

    def deliver(self, session_id: str, prompt_id: str, text: str) -> bool:
        """Deliver one registered prompt (steps 1-4 of the module text); ``True`` when accepted."""
        if self._used(session_id, prompt_id) is not False:
            return True  # accepted before (the initial prompt, a repeated request) or withdrawn
        if not deliverable(text):
            self._refuse(session_id, prompt_id)
            return False
        name = tmux.session_name(session_id)
        tries = _Tries()
        seen: set[str] = set()
        while True:
            if not self._wait_ready(session_id, seen):
                if self._closed.is_set():
                    return False
                if "working" in seen and self._state(session_id) == "suspended":
                    self._drop(session_id, prompt_id)
                else:
                    self._refuse(session_id, prompt_id)
                return False
            if self._settle(session_id):
                continue  # an interrupt ended the turn just now: look at the state again (a pause suspends it)
            ready, outcome = self._write(name, session_id, prompt_id, text, tries)
            if not ready:
                continue  # suspended or stopped between the check and the lock: wait again
            again = self._again(name, session_id, prompt_id, outcome, tries)
            if again is None:
                return True
            if not again:
                break
        # Not verified, or the text left the input but the hook never took it (changed by a completion, blocked).
        if not self._closed.is_set():
            self._give_up(name, session_id, prompt_id)
        return False

    def _again(self, name: str, session_id: str, prompt_id: str, outcome: bool | None, tries: _Tries) -> bool | None:
        """After one attempt: ``None`` when the prompt is accepted (now, or meanwhile by a late answer of the hook),
        ``True`` to try again (the TUI showed or submitted other text than the prompt, attempts left: empty it, start
        again; or it was a common text and the prompt goes alone now, ``_apart``), ``False`` to give up (not written,
        not verified, or no attempts left)."""
        if outcome or (outcome is None and self._used(session_id, prompt_id) is not False):
            return None
        if outcome is None and tries.count < RETRIES:
            tries.count += 1
            return True
        if self._closed.is_set() or not self._apart(name, session_id, prompt_id, tries.together):
            return False
        tries.count = 0
        return True

    def _write(self, name: str, session_id: str, prompt_id: str, text: str, tries: _Tries) -> tuple[bool, bool | None]:
        """One attempt of steps 2-4 under the pane lock, marked as `writing` until the hook decided: ``(False, None)``
        when the session left the ready states before the lock, else ``(True, outcome)`` of ``_await_acceptance``
        (``False`` when the text could not be written; ``True`` as well for a stale registration it withdrew). The
        notices that wait with this one are typed with it (``_together``); the hook accepts all of them or none, so the
        outcome of ``prompt_id`` is that of all."""
        self._mark(session_id, True)
        try:
            with self.pane_lock(session_id):
                session = self._session(session_id)
                if session is None or session.state not in READY_STATES:
                    return False, None
                if withdraw_stale(self.context.journal, session_id, prompt_id):
                    # a newer turn came after its registration: withdrawn and journaled, never typed (`prompts`); the
                    # delivery is over, also on its last attempt (no `delivery_failed` after the refusal)
                    return True, True
                prepared = self._prepare(session_id, prompt_id, text, tries)
                if prepared is None:
                    # withdrawn meanwhile (the acceptance of a newer turn, `prompts`) or accepted: nothing is typed
                    return True, True
                try:
                    written, mark = self._type(name, session_id, prompt_id, prepared, tries)
                except (tmux.TmuxError, OSError, subprocess.SubprocessError):
                    written, mark = False, 0
            return True, (self._await_acceptance(session_id, prompt_id, mark) if written else written)
        finally:
            self._mark(session_id, False)

    def _prepare(self, session_id: str, prompt_id: str, text: str, tries: _Tries) -> str | None:
        """The text to type now (``prompts.prepare``); ``None`` when ``prompt_id`` was settled. One that waits with it
        may be settled between the look and the transaction: the group is then formed again, without it."""
        with self._lock:
            tries.shared = (session_id, prompt_id) in self._shared
        while self._used(session_id, prompt_id) is False:
            together = self._together(session_id, prompt_id, text)
            tries.together = [member for member, _text in together]
            prepared = prepare(self.context.journal, session_id, together, shared=tries.shared)
            if prepared is not None:
                return prepared
        return None

    def _apart(self, name: str, session_id: str, prompt_id: str, together: list[str]) -> bool:
        """The attempts with the common text of ``together`` are used up: nothing of it stays in the input, and its
        notices share no turn any more, so each is delivered alone, also after a restart (``prompts.part``). A late
        submission of it counts until one of them is submitted alone (``prompts.submitted``), and then no more.
        ``False`` when the prompt was typed alone (or the common text was accepted meanwhile): there is nothing to
        part."""
        if len(together) == 1 or self._used(session_id, prompt_id) is not False:
            return False
        part(self.context.journal, session_id, together)
        with self._lock:
            self._shared -= {(session_id, member) for member in together}
        with self.pane_lock(session_id), contextlib.suppress(tmux.TmuxError, OSError, subprocess.SubprocessError):
            self._empty(name, session_id)  # a pane that is gone keeps nothing
        return True

    def _give_up(self, name: str, session_id: str, prompt_id: str) -> None:
        """Nothing of the prompt may stay in the input, and it is refused, so the runner learns the outcome and the row
        can never be matched by a later prompt (unless the hook accepted it meanwhile)."""
        if self._used(session_id, prompt_id) is False:
            with self.pane_lock(session_id), contextlib.suppress(tmux.TmuxError, OSError, subprocess.SubprocessError):
                self._empty(name, session_id)  # a pane that is gone keeps nothing
        self._refuse(session_id, prompt_id)

    def _state(self, session_id: str) -> str | None:
        session = self._session(session_id)
        return None if session is None else session.state

    def _drop(self, session_id: str, prompt_id: str) -> None:
        """The prompt was held for a working session that was suspended meanwhile (a credit or model pause interrupts
        and suspends it) and is still suspended at the end of the wait: ``prompts.drop``, so the runner hands it over
        again with the resume. A resume that is still starting is waited for without limit (``_wait_ready``), so this
        worker types it once the resumed agent is ready."""
        with self._lock:
            self._queued.discard((session_id, prompt_id))
        drop(self.context.journal, session_id, prompt_id)

    def _settle(self, session_id: str) -> bool:
        """After an ``interrupt`` of the session: wait the rest of ``INTERRUPT_SETTLE_SECONDS`` once; True when it
        waited (the caller looks at the state again)."""
        with self._lock:
            at = self._interrupted.pop(session_id, None)
        if at is None:
            return False
        left = INTERRUPT_SETTLE_SECONDS - (self.context.journal.clock.now() - at)
        if left <= 0:
            return False
        self._pause(left)
        return True

    def _wait_ready(self, session_id: str, seen: set[str] | None = None) -> bool:
        """Wait until the session takes input (step 1 of the module text); ``seen`` collects the states looked at."""
        waited = 0.0
        interval = self.poll
        while True:
            session = self._session(session_id)
            if session is not None and seen is not None:
                seen.add(session.state)
            if session is None or session.state not in READY_STATES | STARTING_STATES | {"working"}:
                return False
            if (
                session.state in READY_STATES
                and self._box(session_id) is not None
                and not orchestrator.orchestrator(self.context).awaits_tools(session_id)
            ):
                return True
            resumed = seen is not None and "working" in seen and session.state in RESUME_STATES
            if session.state != "working" and not resumed:
                interval = self.poll
                if waited >= self.wait_seconds:
                    return False
                waited += self.poll
            elif resumed:
                interval = self.poll  # held for a working session that a pause suspended: its resume is waited for
            if not self._pause(interval):
                return False
            if session.state == "working":
                interval = min(interval * 2, max(WORKING_POLL_SECONDS, self.poll))

    def _clear(self, name: str) -> None:
        for _ in range(CLEARS):
            self.pane.send_keys(name, "C-e", "C-u")

    def _empty(self, name: str, session_id: str) -> bool:
        """Clear the input until the input box reads empty, at most ``CLEAR_ROUNDS`` rounds ``CLEAR_PAUSE`` apart.
        ``True`` when it reads empty, or when its text stayed the same over two rounds of clearing: that is no input
        (a hint the TUI may show in an empty box), and the check before ``Enter`` still refuses anything the box shows
        besides the prompt. ``False`` when no input box is visible or the text keeps changing without becoming empty."""
        previous: list[str | None] = []
        for _ in range(CLEAR_ROUNDS):
            box = self._box(session_id)
            if box == "" or (box is not None and previous[-2:] == [box, box]):
                return True
            previous.append(box)
            if box is not None:
                self._clear(name)
            if not self._pause(CLEAR_PAUSE):
                return False
        return self._box(session_id) == ""

    def _type(self, name: str, session_id: str, prompt_id: str, text: str, tries: _Tries) -> tuple[bool | None, int]:
        """One attempt: ``(True, mark)`` verified, ``(False, mark)`` failed, ``(None, mark)`` start again (the input
        showed other text, the hook refused what was submitted, or one of the prompts was settled before ``Enter``);
        ``mark`` is the journal head before ``Enter``."""
        if not self._empty(name, session_id):
            return False, 0
        if typed(text):
            for chunk in literal_chunks(text):
                self.pane.send_keys(name, chunk, literal=True)
                self._pause(CHUNK_PAUSE)
        else:
            self.pane.paste(name, text)
        self._pause(ENTER_PAUSE)
        if not self._may_enter(name, session_id, text, tries):
            return (False if self._closed.is_set() else None), 0
        mark = self._head()
        probe = _squeezed(marker(text))
        for _ in range(RETRIES + 1):
            if self._closed.is_set():
                return False, mark
            self.pane.send_keys(name, "Enter")
            outcome = self._check(session_id, prompt_id, probe, mark)
            if outcome is not False:
                return outcome, mark
        return False, mark

    def _may_enter(self, name: str, session_id: str, text: str, tries: _Tries) -> bool:
        """The input shows the text and nothing else, and the journal marks it as submitted (``prompts.submitted``): only
        then ``Enter`` follows. A text with a prompt that was settled first, by a late hook or a withdrawal, is never
        submitted and leaves the input."""
        if not self._shows(session_id, text, not typed(text)) or self._closed.is_set():
            return False
        if submitted(self.context.journal, session_id, text, tries.together, shared=tries.shared):
            return True
        self._empty(name, session_id)
        return False

    def _shows(self, session_id: str, text: str, pasted: bool) -> bool:
        """Poll for ``CHECK_SECONDS``: the input box shows the text and nothing else."""
        polls = max(1, round(CHECK_SECONDS / self.poll))
        for _ in range(polls):
            box = self._box(session_id)
            if box is not None and shows(box, text, pasted):
                return True
            if not self._pause(self.poll):
                return False
        return False

    def _check(self, session_id: str, prompt_id: str, probe: str, mark: int) -> bool | None:
        """Poll for ``CHECK_SECONDS``: accepted by the hook or the text left the input box (``True``), the hook
        refused a submission (``None``)."""
        polls = max(1, round(CHECK_SECONDS / self.poll))
        for _ in range(polls):
            if self._used(session_id, prompt_id) is not False:
                return True
            if self._refused_since(session_id, mark):
                return None
            box = self._box(session_id)
            if box is not None and PASTE_PLACEHOLDER not in box and probe not in _squeezed(box):
                return True
            if not self._pause(self.poll):
                return False
        return False

    def _await_acceptance(self, session_id: str, prompt_id: str, mark: int) -> bool | None:
        """``True`` accepted, ``None`` the hook refused a submission since ``mark``, ``False`` neither in time."""
        waited = 0.0
        while self._used(session_id, prompt_id) is False:
            if self._refused_since(session_id, mark):
                return None
            if waited >= self.accept_seconds or not self._pause(self.poll):
                return False
            waited += self.poll
        return True

    def _head(self) -> int:
        with self.context.journal.transaction() as db:
            row = db.execute("SELECT COALESCE(MAX(seq), 0) FROM journal").fetchone()
        return int(row[0])

    def _refused_since(self, session_id: str, mark: int) -> bool:
        """The hook refused a submission of the session (``prompt_refused unregistered``) after journal seq ``mark``."""
        with self.context.journal.transaction() as db:
            row = db.execute(
                "SELECT 1 FROM journal WHERE seq > ? AND session_id = ? AND kind = 'session.state'"
                " AND json_extract(body, '$.state') = 'prompt_refused'"
                " AND json_extract(body, '$.reason') = 'unregistered' LIMIT 1",
                (mark, session_id),
            ).fetchone()
        return row is not None

    def _used(self, session_id: str, prompt_id: str) -> bool | None:
        """``True`` accepted, ``False`` registered and unused, ``None`` no such registration."""
        with self.context.journal.transaction() as db:
            row = db.execute(
                "SELECT used_at FROM prompt_registry WHERE session_id = ? AND prompt_id = ?", (session_id, prompt_id)
            ).fetchone()
        return None if row is None else row[0] is not None

    def _refuse(self, session_id: str, prompt_id: str) -> None:
        """``prompt_refused delivery_failed`` and the registration withdrawn, only when its unused row was still there
        (``prompts.withdraw``): a row the hook accepted, or one that is gone - withdrawn by the acceptance of a newer
        turn, refused or dropped before, its outcome journaled then - is never refused (again) (Review 2 of #2335 at
        80407f6, finding 2). Its text is then refused by the hook for ``WITHDRAWN_SECONDS`` (``withdrawn``)."""
        now = self.context.journal.clock.now()
        at = iso_ms(now)
        with self._lock:
            # A runner retry after this refusal registers the prompt again and must be queued again.
            self._queued.discard((session_id, prompt_id))
        with self.context.journal.transaction() as db:
            row = db.execute(
                "SELECT sha256 FROM prompt_registry WHERE session_id = ? AND prompt_id = ? AND used_at IS NULL",
                (session_id, prompt_id),
            ).fetchone()
            attempt = attempt_of(db, session_id, prompt_id)  # named in its refusal (`prompts`, #2335)
            if row is None or not withdraw(db, session_id, prompt_id):
                return
            with self._lock:
                self._withdrawn[(session_id, str(row[0]))] = now + WITHDRAWN_SECONDS
            body = prompt_record("prompt_refused", prompt_id, at, attempt, "delivery_failed")
            self.context.journal.insert(db, "session.state", body, session_id)

    # -- interrupt ----------------------------------------------------------------------------------------------

    def interrupt(self, session_id: str) -> None:
        """``Escape`` into the pane (raises ``tmux.TmuxError`` when the pane is gone); a held prompt then waits
        ``INTERRUPT_SETTLE_SECONDS`` before it is typed (``_settle``)."""
        with self.pane_lock(session_id):
            self.pane.send_keys(tmux.session_name(session_id), "Escape")
        with self._lock:
            self._interrupted[session_id] = self.context.journal.clock.now()

    # -- TUI ready ----------------------------------------------------------------------------------------------

    def agent_starting(self, session_id: str) -> None:
        """``SESSION_EVENTS["agent_starting"]``: watch for the TUI in the background."""
        self._start(lambda: self.watch_ready(session_id))

    def watch_ready(self, session_id: str) -> bool:
        """Poll while the session is ``agent_starting`` until the input box appears and the agent listed the platform
        tools, then move it to ``prompt_delivering``; ``True`` when that happened. Polls every ``poll`` seconds for
        ``ready_seconds``, then every ``READY_SLOW_POLL`` seconds; it ends when the state changes (failed, stopped) or
        the delivery closes. Then the initial prompt is queued - unless the agent was started again (its run's watcher
        takes over), see the module docstring for missing tools."""
        outcome = self._watch(session_id)
        if outcome == RESTARTED:
            return False
        with self._lock:
            self._restarts.pop(session_id, None)
        deferred = sessions.deferred_prompt(self.context, session_id)
        if deferred is not None:
            self.submit(session_id, *deferred)
        if outcome == READY:
            recover(self.context, session_id)
        return outcome == READY

    def _watch(self, session_id: str) -> str:
        waited = 0.0
        while True:
            session = self._session(session_id)
            if session is None or session.state != "agent_starting":
                return ENDED
            tools = toolsready.ready(self.context, session_id)
            if tools and self._box(session_id) is not None:
                return READY if self._delivering(session_id) else ENDED
            if not tools and waited >= self.tools_seconds:
                return self._tools_missing(session_id)
            interval = self.poll if waited < self.ready_seconds else READY_SLOW_POLL
            if not self._pause(interval):
                return ENDED
            waited += interval

    def _tools_missing(self, session_id: str) -> str:
        """The agent did not list the tools in time: ``guest.error tools_unavailable``, then a restart of the agent or,
        after ``TOOLS_RESTARTS`` of them (or when it cannot be restarted), the session ends ``agent_start_failed``."""
        with contextlib.suppress(JournalError):
            self.context.journal.append("guest.error", {"code": TOOLS_UNAVAILABLE}, session_id)
        with self._lock:
            attempt = self._restarts.get(session_id, 0)
            self._restarts[session_id] = attempt + 1
        try:
            if attempt < TOOLS_RESTARTS and sessions.restart_session(self.context, session_id):
                return RESTARTED
            sessions.manager(self.context).fail_running(session_id, "agent_start_failed")
        except JournalError:
            pass  # the control process is shutting down: its restart finishes or fails the start (``reattach``)
        return ENDED

    def _delivering(self, session_id: str) -> bool:
        at = iso_ms(self.context.journal.clock.now())
        with self.context.journal.transaction() as db:
            session = self._session(session_id)
            if session is None or session.state != "agent_starting":
                return False
            self.context.state.save_session(replace(session, state="prompt_delivering"), db)
            body: dict[str, str] = {"state": "prompt_delivering", "at": at}
            if session.claude_session_id is not None:
                body["claude_session_id"] = session.claude_session_id
            self.context.journal.insert(db, "session.state", body, session_id)
        return True


# -- process-wide access ------------------------------------------------------------------------------------------

_DELIVERY = "_prompt_delivery"
_delivery_lock = threading.Lock()


def install(context: ControlContext, created: Delivery) -> Delivery:
    """Attach ``created`` to ``context`` (tests and ``manager``); it closes with the control process."""
    vars(context)[_DELIVERY] = created
    context.on_close(created.close)
    return created


def delivering(context: ControlContext, session_id: str) -> bool:
    """The delivery of this control process writes a registered prompt into the session's pane now
    (``Delivery.writing``); ``False`` while no delivery was created."""
    existing = vars(context).get(_DELIVERY)
    return isinstance(existing, Delivery) and existing.writing(session_id)


def withdrawn(context: ControlContext, session_id: str, prompt: str | None) -> bool:
    """``prompt`` is the text of a prompt of the session whose delivery was refused just now
    (``Delivery.withdrawn``); ``False`` while no delivery was created."""
    existing = vars(context).get(_DELIVERY)
    return isinstance(existing, Delivery) and existing.withdrawn(session_id, prompt)


def recover(context: ControlContext, session_id: str) -> None:
    """Every notice of the session the journal keeps, registered and unused, is delivered by this control process
    (module docstring): those that wait in no queue are queued again (``Delivery.resubmit``), so none is stranded by a
    restart, which loses the queue. It changes nothing while they all wait, and costs one look without any."""
    notices, order = held(context.journal, session_id)
    if notices:
        manager(context).resubmit(session_id, notices, order)


def manager(context: ControlContext) -> Delivery:
    """The delivery of this control process, on the session manager's tmux server (created on first use)."""
    with _delivery_lock:
        existing = vars(context).get(_DELIVERY)
        if isinstance(existing, Delivery):
            return existing
        pane = TmuxPane(sessions.manager(context).tmux)
        return install(context, Delivery(context, pane, tools_seconds=float(context.config.tools_seconds)))
