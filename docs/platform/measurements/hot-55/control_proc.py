"""HOT-55 reproduction: the real control process (ControlService of agent_guest) with simulated session churn.

Usage: python3 control_proc.py <src dir> <work dir>   (configuration through AGENT_GUEST_* like production)

What runs here per session is what the real control process runs per session: the capture (workspace scanner thread
and transcript follower) over a checkout of many text files, a transcript the "agent" appends to (assistant texts,
tool uses and results of 5 to 200 KB, prompts) and edits in the workspace. The session manager needs Linux users,
systemd units and tmux; its answers to the hook ops are stubbed. The driver sends hook calls and model requests
through the real API process for the same sessions (``sessions.json``: IDs and tokens of the active sessions).

Env REPRO_*: ACTIVE (concurrent sessions), LIFE_MIN/LIFE_MAX (seconds), TOTAL (sessions over the run), FILES (files per
checkout), DROP_AT (seconds; then ACTIVE_LATER sessions), TRACE=1 (tracemalloc; SIGUSR1 writes the largest live
allocations to <work dir>/trace-control-<time>.txt).
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import re
import shutil
import signal
import sys
import threading
import time
import tracemalloc
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

SRC, WORK = sys.argv[1], Path(sys.argv[2])
sys.path.insert(0, SRC)

if os.environ.get("REPRO_TRACE") == "1":
    tracemalloc.start(8)

from agent_guest import control, sessions  # noqa: E402
from agent_guest import tmux as tmux_mod  # noqa: E402
from agent_guest.apisock import token_sha256  # noqa: E402
from agent_guest.clock import iso_ms, uuid7  # noqa: E402
from agent_guest.config import load_config  # noqa: E402
from agent_guest.control_routes import capture as capture_mod  # noqa: E402
from agent_guest.control_routes import hooks as hooks_mod  # noqa: E402
from agent_guest.control_routes import turns as turns_mod  # noqa: E402
from agent_guest.driver import ClaudeCodeDriver  # noqa: E402
from agent_guest.state import Session  # noqa: E402

ACTIVE = int(os.environ.get("REPRO_ACTIVE", "14"))
LIFE_MIN = float(os.environ.get("REPRO_LIFE_MIN", "120"))
LIFE_MAX = float(os.environ.get("REPRO_LIFE_MAX", "600"))
TOTAL = int(os.environ.get("REPRO_TOTAL", "1000000"))
FILES = int(os.environ.get("REPRO_FILES", "1500"))
DROP_AT = float(os.environ.get("REPRO_DROP_AT", "1e12"))
ACTIVE_LATER = int(os.environ.get("REPRO_ACTIVE_LATER", "2"))
WORKING = int(os.environ.get("REPRO_WORKING", "1000000"))
RATE = float(os.environ.get("REPRO_RATE", "1"))
CHECKOUT = os.environ.get("REPRO_CHECKOUT", "")
WATCH = os.environ.get("REPRO_WATCH") == "1"
TMUX_SOCKET = str(WORK / "tmux.sock")
SESSIONS_FILE = WORK / "sessions.json"
BEGIN = time.monotonic()
rng = random.Random(7)


def target() -> int:
    return ACTIVE if time.monotonic() - BEGIN < DROP_AT else ACTIVE_LATER


class FakeTmux:
    def has_session(self, name: str) -> bool:
        return True


MANAGERS: dict[str, Any] = {}
"""The one session manager of the harness's watchers (``start_watcher``)."""


def start_watcher(context: control.ControlContext, sid: str) -> None:
    """The watcher of one running agent, as the session manager runs it (the real manager with the real intervals and
    a tmux server of the harness with one ``sleep`` session per session; a status file that never appears). Older code
    has a thread per watcher (``_watch``), newer one job on a shared thread (``_start_watch``)."""
    if "manager" not in MANAGERS:
        launch = WORK / "launch"
        launch.mkdir(exist_ok=True)
        MANAGERS["manager"] = sessions.SessionManager(
            context,
            system=None,  # type: ignore[arg-type]
            tmux=tmux_mod.Tmux(socket=TMUX_SOCKET, scope=False),
            driver=ClaudeCodeDriver("2.1.330"),
            paths=sessions.Paths(sessions_root=str(WORK / "sessions"), launch_dir=str(launch)),
        )
    manager = MANAGERS["manager"]
    manager.tmux._call(manager.tmux.argv("new-session", "-d", "-s", tmux_mod.session_name(sid), "--", "sleep", "1d"))
    running = sessions._Running(status_file=str(WORK / "launch" / f"{sid}.0000.status"), started=time.monotonic())
    if hasattr(manager, "_start_watch"):
        manager._start_watch(sid, running)
    else:
        threading.Thread(target=manager._watch, args=(sid, running), name="agent-guest-session", daemon=True).start()


def dump_threads(signum: int, frame: object) -> None:
    """``<work>/threads-control.json``: native thread ID -> thread name (``measure.py`` groups by name)."""
    names = {str(thread.native_id): thread.name for thread in threading.enumerate()}
    temporary = WORK / "threads-control.tmp"
    temporary.write_text(json.dumps(names), encoding="utf-8")
    os.replace(temporary, WORK / "threads-control.json")


sessions.credential_provisioned = lambda context, session_id: True
hooks_mod.session_profile = lambda context, session_id: None
hooks_mod.session_depth = lambda context, session_id: 1
hooks_mod.session_access = lambda context, session_id: None
turns_mod.API_OPS["turn.check"] = lambda context, args: {"confirmed": True}


def text_block(size: int) -> str:
    words = ("alpha", "beta", "gamma", "delta", "lorem", "ipsum", "def", "return", "class", "import", "self")
    out, total = [], 0
    while total < size:
        line = " ".join(rng.choice(words) for _ in range(12)) + "\n"
        out.append(line)
        total += len(line)
    return "".join(out)


TEXT = text_block(512 * 1024)


def piece(size: int) -> str:
    start = rng.randrange(0, len(TEXT) - size - 1)
    return TEXT[start : start + size]


def make_checkout(work: Path) -> None:
    for index in range(FILES):
        directory = work / "repos" / "o" / "r" / f"d{index % 40}"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"f{index}.py").write_text(piece(rng.choice((2000, 8000, 20000, 60000))), encoding="utf-8")


class Sim:
    def __init__(self, context: control.ControlContext) -> None:
        self.context = context
        self.active: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.created = 0

    def publish(self) -> None:
        with self.lock:
            value = {
                sid: {"token": meta["token"], "workspace": meta["workspace"], "working": meta["working"]}
                for sid, meta in self.active.items()
            }
        temporary = SESSIONS_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps({"active": value, "created": self.created}), encoding="utf-8")
        os.replace(temporary, SESSIONS_FILE)

    def start_session(self) -> str:
        sid = uuid7(time.time())
        base = WORK / "sessions" / sid
        work = base / "work"
        if CHECKOUT:
            work.parent.mkdir(parents=True)
            shutil.copytree(CHECKOUT, work, symlinks=True)
        else:
            work.mkdir(parents=True)
            make_checkout(work)
        token = f"tok-{sid}"
        # the first WORKING sessions work (transcript, edits, hooks), the others wait for a prompt
        working = self.created < WORKING
        state = "working" if working else "idle"
        session = Session(sid, 0, token_sha256(token), state, str(work), None, iso_ms(time.time()))
        self.context.state.save_session(session)
        events = capture_mod.SESSION_EVENTS
        events["sandbox_ready"](self.context, sid)
        events["agent_starting"](self.context, sid)
        claude = str(uuid.uuid4())
        project = base / "home" / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(work))
        project.mkdir(parents=True)
        transcript = project / f"{claude}.jsonl"
        stop = threading.Event()
        meta = {"token": token, "workspace": str(work), "stop": stop, "session": session, "working": working}
        thread = threading.Thread(
            target=self.agent,
            args=(sid, work, transcript, claude, stop),
            kwargs={"working": working},
            name="repro-agent",
        )
        thread.daemon = True
        meta["thread"] = thread
        with self.lock:
            self.active[sid] = meta
            self.created += 1
        thread.start()
        if WATCH:
            start_watcher(self.context, sid)
        self.publish()
        return sid

    def agent(
        self, sid: str, work: Path, transcript: Path, claude: str, stop: threading.Event, *, working: bool = True
    ) -> None:
        """A working agent appends a round (prompt, text, tool use, tool result) every 0.5 to 1.5 s (REPRO_RATE
        scales the rounds per second) and edits files; a waiting one wrote its first round and then waits."""
        local = random.Random(sid)
        n = 0
        with open(transcript, "a", encoding="utf-8") as handle:
            while not stop.is_set():
                if not working and n:
                    stop.wait()
                    break
                n += 1
                stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
                entries = []
                if n % 15 == 1:
                    entries.append(
                        {
                            "type": "user",
                            "uuid": f"u{n}-{sid}",
                            "sessionId": claude,
                            "timestamp": stamp,
                            "message": {"role": "user", "content": "Please continue with the task."},
                        }
                    )
                mid = f"msg_{n}_{sid[:8]}"
                text = piece(local.choice((200, 2000, 8000)))
                entries.append(
                    {
                        "type": "assistant",
                        "uuid": f"a{n}-{sid}",
                        "sessionId": claude,
                        "timestamp": stamp,
                        "message": {"id": mid, "role": "assistant", "content": [{"type": "text", "text": text}]},
                    }
                )
                tool_id = f"toolu_{n}_{sid[:8]}"
                path = f"{work}/repos/o/r/d{n % 40}/f{n % FILES}.py"
                entries.append(
                    {
                        "type": "assistant",
                        "uuid": f"t{n}-{sid}",
                        "sessionId": claude,
                        "timestamp": stamp,
                        "message": {
                            "id": mid,
                            "role": "assistant",
                            "content": [
                                {"type": "tool_use", "id": tool_id, "name": "Read", "input": {"file_path": path}}
                            ],
                        },
                    }
                )
                entries.append(
                    {
                        "type": "user",
                        "uuid": f"r{n}-{sid}",
                        "sessionId": claude,
                        "timestamp": stamp,
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": tool_id,
                                    "content": piece(local.choice((5000, 40000, 200000))),
                                }
                            ],
                        },
                    }
                )
                for entry in entries:
                    handle.write(json.dumps(entry) + "\n")
                handle.flush()
                if n % 3 == 0:
                    edited = work / "repos" / "o" / "r" / f"d{n % 40}" / f"f{local.randrange(FILES)}.py"
                    with contextlib.suppress(OSError):
                        edited.write_text(edited.read_text() + piece(300), encoding="utf-8")
                if n % 10 == 0:
                    (work / f"new{n}.txt").write_text(piece(5000), encoding="utf-8")
                stop.wait(local.uniform(0.5, 1.5) / RATE)

    def end_session(self, sid: str) -> None:
        with self.lock:
            meta = self.active.pop(sid)
        meta["stop"].set()
        meta["thread"].join(5)
        self.context.state.save_session(replace(meta["session"], state="stopped"))
        capture_mod.SESSION_EVENTS["agent_ended"](self.context, sid)
        self.publish()
        shutil.rmtree(WORK / "sessions" / sid, ignore_errors=True)

    def run(self) -> None:
        deadlines: dict[str, float] = {}
        while True:
            now = time.monotonic()
            for sid, deadline in list(deadlines.items()):
                if now >= deadline or (len(deadlines) > target() and now - BEGIN >= DROP_AT):
                    del deadlines[sid]
                    try:
                        self.end_session(sid)
                    except Exception as error:
                        sys.stderr.write(f"repro: end failed {error!r}\n")
            while len(deadlines) < target() and self.created < TOTAL:
                try:
                    sid = self.start_session()
                except Exception as error:
                    sys.stderr.write(f"repro: start failed {error!r}\n")
                    break
                deadlines[sid] = time.monotonic() + rng.uniform(LIFE_MIN, LIFE_MAX)
            time.sleep(1)


def dump_trace(signum: int, frame: object) -> None:
    if not tracemalloc.is_tracing():
        return
    snapshot = tracemalloc.take_snapshot()
    current, peak = tracemalloc.get_traced_memory()
    lines = [f"traced current={current} peak={peak}"]
    for stat in snapshot.statistics("traceback")[:25]:
        lines.append(f"{stat.size} B in {stat.count} blocks")
        lines.extend("    " + line for line in stat.traceback.format()[-6:])
    (WORK / f"trace-control-{int(time.time())}.txt").write_text("\n".join(lines), encoding="utf-8")


def install_capture(context: control.ControlContext) -> None:
    """The real capture with a tmux stand-in (no tmux sessions exist here)."""
    tmux: Any = FakeTmux()
    capture_mod.install(context, capture_mod.Capture(context, tmux))


def main() -> int:
    if os.environ.get("REPRO_SWITCH"):
        # the interpreter's switch interval (default 5 ms): how long a thread that wants the GIL waits for one that
        # computes; REPRO_SWITCH=0.001 tries a shorter one
        sys.setswitchinterval(float(os.environ["REPRO_SWITCH"]))
    stop = threading.Event()
    service = control.ControlService(load_config())
    service.startup = [("repro_capture", install_capture)]
    context = service.start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda signum, frame: stop.set())
    signal.signal(signal.SIGUSR1, dump_trace)
    signal.signal(signal.SIGUSR2, dump_threads)
    (WORK / "control.pid").write_text(str(os.getpid()))
    threading.Thread(target=Sim(context).run, name="repro-sim", daemon=True).start()
    stop.wait()
    service.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
