"""Update one platform runner device to a release commit (docs/platform/runbooks/platform-release.md).

Runs as root on the device (`sudo -n <python> - <phase> --commit <sha>`; the release command pipes this file of the
release commit in). Standard library only: it runs before the release's own environment exists. Every runner step runs
as the runner account named in the installed LaunchDaemon, with the daemon's environment from that plist.

Layout below `RELEASE_BASE` (the runner account's): `repo.git` (a bare clone), `releases/<sha>/` (a worktree of the
commit with its own `.venv`, complete once `.release-prepared` exists), `current`, a link to the active release, and
`previous`, a link to the release before it (the way back by hand: switch `current` to it and restart). The
LaunchDaemon starts `<RELEASE_BASE>/current/.venv/bin/python -m agent_runner run` (installed once from that path,
runbook "Switch-over"), so a release is one atomic switch of `current`.

Phases (`all` runs them in this order; each prints `release.<phase> … seconds=<n>`):

- `preflight`: configuration, plist, `current`, free space, `agent-runner status` (a hub connection) and `doctor`
  (no `fail`).
- `prepare`: fetch the commit, worktree, venv, `pip install -e .[<EXTRAS>]`, Chromium of the login extra, `--version`.
  The running daemon is not touched; a release directory without its marker is removed and prepared again, except the
  one `current` points to (`current_not_prepared`).
- `switch`: drain the operations (`agent-runner operations drain`, when the running release has it; a `busy` drain
  still switches, and what still executes ends with `timeout` as before), stop the daemon and its PostgreSQL, clone
  the store (APFS `cp -c`), switch `current`, start the daemon, wait for a new hub connection (`HEALTH_TIMEOUT_S`, the
  window of `install/update.py`), then end the drain and point `previous` at the old release. The drain lasts across
  the restart: the new daemon executes nothing before it is healthy.
  Red before the clone is done (drain, stop, store): the old release runs on, started again if needed, its drain ended;
  exit 1 (3 when the daemon did not stop or cannot be started again). Red after it (link, start, health): the way back
  - old store, old `current`, start, health, drain ended - and exit 2; a failed way back exits 3. A switch to the
  commit `current` already names is green only when the daemon runs with a hub connection (it then ends a drain left
  behind); otherwise exit 3 (`current_not_running`). From the store clone until it ended green or went back, a switch
  keeps `SWITCH_PENDING`; while that exists every switch is exit 3 (`switch_unfinished`).
- `images`: `agent-runner image build` and `agent-runner workvm image build` (`IMAGES`) with the new release, only when
  `images/`, `src/agent_guest/` or `contracts/` changed since the previous release (`--previous`, else the link
  `previous`; neither, or one without its `.release-images`: built), only for the commit `current` names (`not_switched`). The daemon serves with the ready
  golden meanwhile; a failed build keeps it (exit 4).
- `cleanup`: release directories other than `current`, `previous`, `--previous` and `--commit` go.

One run at a time on a device (`LOCK_PATH`): another run while one goes on is red `busy` (exit 1) and changes nothing.
Exit codes: 0 green, 1 red before the switch (nothing changed), 2 red after the switch (previous release runs again),
3 the way back failed or the state is not known (look at the device; also any unexpected fault during a switch), 4 an
image build failed (new runner runs on the previous golden), or in `all` a step after a green switch failed (the new
runner runs), 64 usage.
Run as a program it ignores SIGHUP and writes every line to `/var/log/agent-runner-release.log` as well: when the SSH
connection of the release command drops, the step runs to its end and the log says how it ended.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

CONF = "/usr/local/etc/agent-runner-release.conf"
LOG_PATH = Path("/var/log/agent-runner-release.log")
LOCK_PATH = Path("/var/run/agent-runner-release.lock")
"""One run at a time on a device (`lock`): a run started while one still goes on (after a dropped SSH connection) is
red with `busy` instead of switching, cleaning up or restoring beside it."""
PLIST = "/Library/LaunchDaemons/swiss.dfx.agent-runner.plist"
LABEL = "swiss.dfx.agent-runner"
REPO_URL = "https://github.com/DFXswiss/agent.git"
IMAGE_INPUTS = ("images", "src/agent_guest", "contracts")
IMAGE_COMMANDS = {"golden": ("image", "build"), "workvm": ("workvm", "image", "build")}
MARKER = ".release-prepared"
IMAGES_MARKER = ".release-images"
STORE_CLONE = "pg.before-release"
SWITCH_PENDING = ".switch-pending"
"""Below the base: a switch moved (or was about to move) `current` and has not ended green or gone back. While it
exists every switch is red `switch_unfinished` (exit 3): the store may still carry the old daemon's hub connection, so
no health check can tell whether the new runner ever connected (runbook, faults)."""
MIN_FREE_GIB = 5
MAX_DRAIN_S = 1200
"""How long a drain marker holds (`agent_runner/operations/drain.py` `MAX_DRAIN_S`; this script runs before the
release's own environment exists and cannot import it)."""
MAX_DRAIN_WAIT_S = 900
"""The largest `--wait` of `agent-runner operations drain` (`operations/cli.py` `MAX_WAIT_S`)."""
STOP_S = 30
"""How long `stop` waits for the daemon (a window of this script: the daemon ends within 10 s of SIGTERM)."""
PG_STOP_S = 30
"""How long `pg_ctl stop` waits for the cluster (`-t`; a window of this script)."""
MARGIN_S = 60
"""Clone, link, start and one health probe (a window of this script). `DRAIN_WAIT_S` + `STOP_S` + `PG_STOP_S` +
`HEALTH_TIMEOUT_S` + this stay below `MAX_DRAIN_S` (`load_conf`), and the health check of a switch also ends early
enough for the way back - `STOP_S` + `PG_STOP_S` + this - to stop the new daemon before the marker expires
(`switch`)."""
SHA = re.compile(r"^[0-9a-f]{40}$")
EXIT_OK, EXIT_RED, EXIT_ROLLED_BACK, EXIT_BROKEN, EXIT_IMAGES, EXIT_USAGE = 0, 1, 2, 3, 4, 64
DEFAULTS = {
    "REPO_URL": REPO_URL,
    "EXTRAS": "platform,login",
    "IMAGES": "golden workvm",
    "HEALTH_TIMEOUT_S": "600",  # the window of `install/update.py` `HEALTH_TIMEOUT_S`
    "DRAIN_WAIT_S": "300",  # the drain's default wait, `operations/cli.py` `WAIT_S` (needed for the marker budget)
}


class Red(Exception):
    """A step failed; `code` is the exit code, `reason` a short code for the line."""

    def __init__(self, reason: str, code: int = EXIT_RED) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code


@dataclass
class Done:
    returncode: int
    stdout: str = ""
    stderr: str = ""


def _run(argv: Sequence[str]) -> Done:
    found = subprocess.run(list(argv), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    return Done(found.returncode, found.stdout, found.stderr)


def _out(line: str) -> None:
    """A line to the device's release log (`LOG_PATH`) and to the caller. A caller that went away (the SSH connection
    of the release command dropped) costs nothing: the step goes on and its lines stay in the log."""
    with contextlib.suppress(OSError), LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    with contextlib.suppress(OSError):
        print(line, flush=True)


_HELD: list[int] = []
"""The descriptor of the lock this run holds: the lock lasts until the process ends."""


def lock() -> None:
    """Take `LOCK_PATH` exclusively for this run; held by another run: red `busy`."""
    try:
        handle = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        raise Red("lock_failed") from None
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(handle)
        raise Red("busy") from None
    _HELD.append(handle)


def detach() -> None:
    """Run on when the caller's session ends: a switch stopped between `bootout` and `bootstrap` would leave the device
    without a runner."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)


@dataclass
class System:
    """What the script does to the device; tests replace every member."""

    run: Callable[[Sequence[str]], Done] = _run
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    free_gib: Callable[[Path], float] = lambda path: shutil.disk_usage(path).free / 1024**3
    out: Callable[[str], None] = _out
    lock: Callable[[], None] = lock


@dataclass
class Conf:
    base: Path
    python: str
    repo_url: str
    extras: str
    images: list[str]
    health_timeout_s: int
    drain_wait_s: int


CONF_LINE = re.compile(r"""([A-Z_][A-Z0-9_]*)=(?:"([^"$`\\]*)"|([^\s"'$`\\;&|<>()~]*))""")
"""A settings line: the subset of `KEY=VALUE` a POSIX shell reads the same way (no space around `=`, a value with
spaces in double quotes, no expansion, tilde or quoting characters), so the file means the same here and to a shell
that sources it. Lines end at `\\n` only, and a control character anywhere is refused (`CONTROL`)."""
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
NUMBER = re.compile(r"[0-9]+")


def load_conf(path: Path) -> Conf:
    """`KEY=VALUE` lines (`CONF_LINE`, `#` comments); `RELEASE_BASE` and `PYTHON` are required, the rest has
    `DEFAULTS`."""
    try:
        with path.open(encoding="utf-8", newline="") as handle:  # no newline translation: a CR stays as a shell sees it
            text = handle.read()
    except OSError:
        raise Red("conf_missing") from None
    except UnicodeDecodeError:
        raise Red("conf_invalid") from None
    values = dict(DEFAULTS)
    for raw in text.split("\n"):
        if CONTROL.search(raw):
            raise Red("conf_invalid")  # a CR of a CRLF file would end up in the value of a shell
        line = raw.strip(" \t")
        if not line or line.startswith("#"):
            continue
        found = CONF_LINE.fullmatch(line)
        if not found:
            raise Red("conf_invalid")
        key, quoted, plain = found.groups()
        values[key] = quoted if quoted is not None else plain
    for key in ("RELEASE_BASE", "PYTHON"):
        if not values.get(key):
            raise Red("conf_invalid")
    images = values["IMAGES"].split()
    numbers = (values["HEALTH_TIMEOUT_S"], values["DRAIN_WAIT_S"])
    if any(name not in IMAGE_COMMANDS for name in images) or not all(NUMBER.fullmatch(n) for n in numbers):
        raise Red("conf_invalid")
    health, wait = int(values["HEALTH_TIMEOUT_S"]), int(values["DRAIN_WAIT_S"])
    if wait > MAX_DRAIN_WAIT_S or wait + STOP_S + PG_STOP_S + health + MARGIN_S >= MAX_DRAIN_S:
        raise Red("conf_invalid")  # the marker must still hold while the new runner is checked (`drain.py`)
    return Conf(
        base=Path(values["RELEASE_BASE"]),
        python=values["PYTHON"],
        repo_url=values["REPO_URL"],
        extras=values["EXTRAS"],
        images=images,
        health_timeout_s=health,
        drain_wait_s=wait,
    )


@dataclass
class Device:
    """The installed runner: its account, the daemon's environment and the release layout."""

    system: System
    conf: Conf
    user: str
    env: dict[str, str]
    plist: Path
    facts: dict[str, str] = field(default_factory=dict)

    @property
    def current(self) -> Path:
        return self.conf.base / "current"

    @property
    def repo(self) -> Path:
        return self.conf.base / "repo.git"

    def release(self, sha: str) -> Path:
        return self.conf.base / "releases" / sha

    @property
    def store(self) -> Path:
        return Path(self.env["AGENT_RUNNER_HOME"]) / "pg"

    def say(self, phase: str, started: float, **fields: object) -> None:
        text = " ".join(f"{key}={value}" for key, value in fields.items())
        seconds = int(self.system.clock() - started)
        self.system.out(f"release.{phase} {text}{' ' if text else ''}seconds={seconds}")

    def as_user(self, argv: Sequence[str]) -> list[str]:
        return ["sudo", "-u", self.user, "-H", "--", *argv]

    def must(self, argv: Sequence[str], reason: str, code: int = EXIT_RED) -> Done:
        done = self.system.run(argv)
        if done.returncode != 0:
            raise Red(reason, code)
        return done

    def with_env(self, argv: Sequence[str]) -> list[str]:
        """`argv` as the runner account with the daemon's environment only (its `PATH` finds PostgreSQL and Lima)."""
        assignments = [f"{key}={value}" for key, value in sorted(self.env.items())]
        return self.as_user(["/usr/bin/env", "-i", *assignments, *argv])

    def runner(self, release: Path, args: Sequence[str]) -> Done:
        """`agent-runner <args>` of `release` as the runner account with the daemon's environment."""
        return self.system.run(self.with_env([str(release / ".venv/bin/python"), "-m", "agent_runner", *args]))

    def document(self, release: Path, args: Sequence[str]) -> dict[str, object]:
        """The JSON document of a runner command. Red when it printed none (`unreadable`) or the command was refused
        (`failed`: the document carries an `error`, `agent_runner/cli.py` `Output.finish`); a document with `ok`
        false but without an `error` is a result (a failed doctor check, a busy drain)."""
        done = self.runner(release, [*args, "--json"])
        lines = done.stdout.strip().splitlines()
        try:
            found = json.loads(lines[-1]) if lines else None
        except ValueError:
            found = None
        if not isinstance(found, dict) or not isinstance(found.get("facts"), list):
            raise Red(f"runner_{args[0]}_unreadable")
        if found.get("error") is not None:
            raise Red(f"runner_{args[0]}_failed")
        return found


def facts(document: dict[str, object], name: str) -> list[dict[str, object]]:
    found = document["facts"]
    assert isinstance(found, list)
    return [fact for fact in found if isinstance(fact, dict) and fact.get("fact") == f"runner.{name}"]


def load_device(system: System, conf: Conf, plist: Path) -> Device:
    """The runner account and environment of the installed LaunchDaemon; it must start the `current` release."""
    try:
        with plist.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException):
        raise Red("plist_missing") from None
    user, env, program = data.get("UserName"), data.get("EnvironmentVariables"), data.get("ProgramArguments")
    if not isinstance(user, str) or not isinstance(env, dict) or not isinstance(program, list) or not program:
        raise Red("plist_invalid")
    if "AGENT_RUNNER_HOME" not in env:
        raise Red("plist_invalid")
    if program[0] != str(conf.base / "current/.venv/bin/python"):
        raise Red("not_switched_over")  # the one-time switch-over of the runbook is missing
    return Device(system, conf, user, {str(k): str(v) for k, v in env.items()}, plist)


def active(device: Device) -> str:
    """The commit `current` points to."""
    try:
        target = os.readlink(device.current)
    except OSError:
        raise Red("current_missing") from None
    name = Path(target).name
    if not SHA.fullmatch(name):
        raise Red("current_invalid")
    return name


def last_connect(device: Device, release: Path) -> str:
    document = device.document(release, ["status"])
    if document.get("ok") is not True:
        raise Red("runner_status_failed")
    hub = next(iter(facts(document, "status.hub")), {})
    return str(hub.get("last_connect", "never"))


def preflight(device: Device) -> None:
    started = device.system.clock()
    commit = active(device)
    current = device.release(commit)
    if device.system.free_gib(device.conf.base) < MIN_FREE_GIB:
        raise Red("disk_low")
    if last_connect(device, current) == "never":
        raise Red("hub_never_connected")
    doctor = device.document(current, ["doctor"])
    results = [str(fact.get("result")) for fact in facts(doctor, "doctor.check")]
    failed = [str(fact.get("name")) for fact in facts(doctor, "doctor.check") if fact.get("result") == "fail"]
    if failed:
        device.system.out(f"release.preflight doctor_fail={','.join(failed)}")
        raise Red("doctor_failed")
    device.say("preflight", started, active=commit[:12], doctor_warn=results.count("warn"))


def prepare(device: Device, sha: str) -> None:
    started = device.system.clock()
    target = device.release(sha)
    if (target / MARKER).is_file():
        device.say("prepare", started, commit=sha[:12], state="ready")
        return
    try:
        running = active(device)
    except Red:
        running = None
    if running == sha:
        raise Red("current_not_prepared")  # never remove the release the daemon runs from (runbook switch-over)
    git = ["git", "-C", str(device.repo)]
    if not device.repo.is_dir():
        clone = ["git", "clone", "--bare", "--quiet", device.conf.repo_url, str(device.repo)]
        device.must(device.as_user(clone), "clone")
    device.must(device.as_user([*git, "fetch", "--quiet", "origin", sha]), "fetch")
    device.must(device.as_user([*git, "cat-file", "-e", f"{sha}^{{commit}}"]), "commit_unknown")
    # whatever an earlier prepare left (a worktree without its marker) goes; nothing there is no failure
    device.system.run(device.as_user([*git, "worktree", "remove", "--force", str(target)]))
    device.must(device.as_user(["/bin/rm", "-rf", str(target)]), "stale_release")
    device.must(device.as_user([*git, "worktree", "prune"]), "worktree")
    device.must(device.as_user([*git, "worktree", "add", "--detach", "--quiet", str(target), sha]), "worktree")
    venv = target / ".venv"
    device.must(device.as_user([device.conf.python, "-m", "venv", str(venv)]), "venv")
    python = str(venv / "bin/python")
    spec = f"{target}[{device.conf.extras}]" if device.conf.extras else str(target)
    device.must(device.as_user([python, "-m", "pip", "install", "--quiet", "-e", spec]), "pip")
    if "login" in device.conf.extras.split(","):
        browsers = Path(device.env["AGENT_RUNNER_HOME"]) / "ms-playwright"
        install = ["/usr/bin/env", f"PLAYWRIGHT_BROWSERS_PATH={browsers}", python, "-m", "playwright", "install"]
        device.must(device.as_user([*install, "chromium"]), "chromium")
    device.must(device.as_user([python, "-m", "agent_runner", "--version"]), "version")
    device.must(device.as_user(["/usr/bin/touch", str(target / MARKER)]), "marker")
    device.say("prepare", started, commit=sha[:12], state="prepared")


def drain_supported(device: Device, release: Path) -> bool:
    """Whether `release` has `agent-runner operations drain` (a release before it has not)."""
    return device.runner(release, ["operations", "--help"]).returncode == 0


def drain(device: Device, release: Path) -> str:
    """Drain the operations of the running daemon with its own release: `drained` or `busy`."""
    document = device.document(release, ["operations", "drain", "--wait", str(device.conf.drain_wait_s)])
    found = next(iter(facts(document, "operations.drain")), {})
    state = str(found.get("state", "unknown"))
    if state not in ("drained", "busy"):
        raise Red("runner_operations_failed")  # no drain that answered: the marker is unknown, `keep_old` ends it
    if state == "busy":
        device.system.out(f"release.drain busy executing={found.get('executing')} types={found.get('types')}")
    return state


def link(device: Device, sha: str, name: str = "current") -> Done:
    """Point the link `name` below the base at release `sha` atomically (a new link renamed over the old one), as the
    runner account."""
    script = "import os,sys; os.symlink(sys.argv[1], sys.argv[2]); os.replace(sys.argv[2], sys.argv[3])"
    fresh = str(device.conf.base / f".{name}.new")
    device.system.run(device.as_user(["/bin/rm", "-f", fresh]))
    python = str(device.release(sha) / ".venv/bin/python")
    return device.system.run(
        device.as_user([python, "-c", script, str(device.release(sha)), fresh, str(device.conf.base / name)])
    )


def switch_link(device: Device, sha: str) -> None:
    if link(device, sha).returncode != 0:
        raise Red("link")


def recorded_previous(device: Device) -> str | None:
    """The release before `current` (the link `previous`, written by a successful switch)."""
    try:
        name = Path(os.readlink(device.conf.base / "previous")).name
    except OSError:
        return None
    return name if SHA.fullmatch(name) else None


def stop(device: Device) -> None:
    device.system.run(["launchctl", "bootout", f"system/{LABEL}"])
    for _ in range(STOP_S):  # the daemon ends within 10 s of SIGTERM (05-runner.md section 1.1)
        if device.system.run(["launchctl", "print", f"system/{LABEL}"]).returncode != 0:
            return
        device.system.sleep(1)
    # the bootout was sent: launchd may still unload the daemon later, so the state is not known (exit 3)
    raise Red("daemon_did_not_stop", EXIT_BROKEN)


def loaded(device: Device) -> bool:
    return device.system.run(["launchctl", "print", f"system/{LABEL}"]).returncode == 0


def start(device: Device) -> None:
    device.must(["launchctl", "bootstrap", "system", str(device.plist)], "bootstrap")


def stop_store(device: Device) -> None:
    """Stop the runner's PostgreSQL before its files are copied or replaced: it can outlive the daemon
    (`store/cluster.py` `restart_inherited`). Pattern of `install/update.py` `stop_store_argv`; its failure is ignored
    (a stopped cluster makes `pg_ctl` fail) and `postmaster.pid` decides."""
    data = device.store / "data"
    device.system.run(device.with_env(["pg_ctl", "-D", str(data), "-m", "fast", "-w", "-t", str(PG_STOP_S), "stop"]))
    try:
        (data / "postmaster.pid").stat()
    except FileNotFoundError:
        return
    except OSError:
        pass  # unreadable: not known to be stopped
    raise Red("store_running")


def resume(device: Device, release: Path, drained: str) -> None:
    """End the drain with `release`. A failure is reported and the release goes on: the runner then executes the held
    operations once the marker expires (`MAX_DRAIN_S` after the drain began)."""
    if drained != "unsupported" and device.runner(release, ["operations", "resume"]).returncode != 0:
        device.system.out(f"release.drain resume_failed release={release.name[:12]} expires_s={MAX_DRAIN_S}")


def healthy(device: Device, sha: str, before: str, until: float | None = None) -> bool:
    """The daemon runs and reports a hub connection newer than `before` within `HEALTH_TIMEOUT_S` (the rule and the
    window of `install/update.py` `wait_healthy`, ADR-074 section 6), and not after `until` (clock time)."""
    deadline = device.system.clock() + device.conf.health_timeout_s
    if until is not None:
        deadline = min(deadline, until)
    while True:
        state = device.system.run(["launchctl", "print", f"system/{LABEL}"])
        if state.returncode == 0 and "state = running" in state.stdout:
            try:
                if last_connect(device, device.release(sha)) not in ("never", before):
                    return True
            except Red:
                pass
        if device.system.clock() >= deadline:
            return False
        device.system.sleep(5)


def switch(device: Device, sha: str) -> None:
    started = device.system.clock()
    if not (device.release(sha) / MARKER).is_file():
        raise Red("not_prepared")
    pending = device.conf.base / SWITCH_PENDING
    if pending.exists():
        raise Red("switch_unfinished", EXIT_BROKEN)
    previous = active(device)
    if previous == sha:
        # a run after one that ended with exit 3 may find the link switched but the daemon stopped, unhealthy or
        # still drained: green only for a running, connected daemon, and the drain is ended
        if not loaded(device) or not healthy(device, sha, "never"):
            raise Red("current_not_running", EXIT_BROKEN)
        resume(device, device.release(sha), "unknown")
        device.say("switch", started, commit=sha[:12], state="current")
        return
    old = device.release(previous)
    before = "never"
    clone = device.store.with_name(STORE_CLONE)
    # `unknown` until the drain answered: a drain whose answer is unreadable may have set its marker, so it is ended
    drained = "unknown" if drain_supported(device, old) else "unsupported"
    # the marker holds MAX_DRAIN_S from here: the health check ends in time for the way back to stop the new daemon
    until = None if drained == "unsupported" else device.system.clock() + MAX_DRAIN_S - STOP_S - PG_STOP_S - MARGIN_S
    try:
        if drained == "unknown":
            drained = drain(device, old)
        # the hub connection of the old daemon right before its stop: one during the drain (after the hub's own
        # switch) is no sign of the new runner (pattern of `install/update.py` `check`)
        before = last_connect(device, old)
        stop(device)
        stop_store(device)
        device.must(device.as_user(["/bin/rm", "-rf", str(clone)]), "store_clone")
        device.must(device.as_user(["/bin/cp", "-cpR", str(device.store), str(clone)]), "store_clone")
        device.must(device.as_user(["/usr/bin/touch", str(pending)]), "switch_record")
    except Red as red:
        keep_old(device, old, drained, red)
    reason = "unhealthy"
    try:
        switch_link(device, sha)
        start(device)
        ok = healthy(device, sha, before, until)
    except Red as red:
        ok, reason = False, red.reason
    if ok:
        resume(device, device.release(sha), drained)  # only now: nothing ran twice if the way back had come
        device.system.run(device.as_user(["/bin/rm", "-rf", str(clone)]))
        link(device, previous, "previous")  # kept by `cleanup`; a failure here costs only that
        # a record left behind makes the next switch red `switch_unfinished` (runbook): never a wrong green
        device.system.run(device.as_user(["/bin/rm", "-f", str(pending)]))
        device.facts["previous"] = previous
        device.say("switch", started, commit=sha[:12], previous=previous[:12], drain=drained, state="running")
        return
    device.system.out(f"release.switch commit={sha[:12]} state={reason} way_back={previous[:12]}")
    rollback(device, previous, clone, before)
    resume(device, old, drained)
    device.system.run(device.as_user(["/bin/rm", "-f", str(pending)]))  # the way back is complete
    raise Red(reason, EXIT_ROLLED_BACK)


def keep_old(device: Device, old: Path, drained: str, red: Red) -> NoReturn:
    """Red before anything was switched: the old release runs on (started again if the stop got that far) and executes
    again. Exit 1; exit 3 when the old daemon cannot be started again."""
    try:
        if not loaded(device):
            start(device)
    except Red as failed:
        raise Red(f"{red.reason}+{failed.reason}", EXIT_BROKEN) from None
    resume(device, old, drained)
    raise red


def rollback(device: Device, previous: str, clone: Path, before: str) -> None:
    """The way back after the switch: old store (the clone of the moment before), old `current`, start, health."""
    try:
        stop(device)
        stop_store(device)
        device.must(device.as_user(["/bin/rm", "-rf", str(device.store)]), "store_restore")
        device.must(device.as_user(["/bin/mv", str(clone), str(device.store)]), "store_restore")
        switch_link(device, previous)
        start(device)
    except Red as red:
        raise Red(red.reason, EXIT_BROKEN) from None
    if not healthy(device, previous, before):
        raise Red("way_back_unhealthy", EXIT_BROKEN)


def changed_inputs(device: Device, previous: str | None, sha: str) -> bool:
    """Whether `sha` needs its images: no previous release, the previous one did not finish its images (a failed build
    is built again by the next release), or the inputs changed since it."""
    if previous is None or not (device.release(previous) / IMAGES_MARKER).is_file():
        return True
    diff = ["git", "-C", str(device.repo), "diff", "--quiet", previous, sha, "--", *IMAGE_INPUTS]
    return device.system.run(device.as_user(diff)).returncode != 0


def images(device: Device, sha: str, previous: str | None) -> None:
    """Build the images of `sha` unless they are built (`IMAGES_MARKER`) or their inputs did not change since
    `previous`; the marker makes a repeated run of the same release build nothing twice."""
    started = device.system.clock()
    if active(device) != sha:
        raise Red("not_switched")  # a build now would go into the store the old runner serves from
    marker = device.release(sha) / IMAGES_MARKER
    if marker.is_file():
        device.say("images", started, commit=sha[:12], state="ready")
        return
    if changed_inputs(device, previous, sha):
        for name in device.conf.images:
            step = device.system.clock()
            done = device.runner(device.release(sha), list(IMAGE_COMMANDS[name]))
            state = "ready" if done.returncode == 0 else "failed"
            device.say(f"images.{name}", step, state=state)
            if done.returncode != 0:
                raise Red(f"image_{name}_failed", EXIT_IMAGES)
        state = "built"
    else:
        state = "unchanged"
    device.must(device.as_user(["/usr/bin/touch", str(marker)]), "marker", EXIT_IMAGES)
    device.say("images", started, commit=sha[:12], state=state)


def cleanup(device: Device, keep: Sequence[str]) -> None:
    started = device.system.clock()
    removed = 0
    releases = device.conf.base / "releases"
    for path in sorted(releases.iterdir()) if releases.is_dir() else []:
        if path.name in keep:
            continue
        git = ["git", "-C", str(device.repo), "worktree", "remove", "--force", str(path)]
        device.system.run(device.as_user(git))
        device.system.run(device.as_user(["/bin/rm", "-rf", str(path)]))
        removed += 1
    device.system.run(device.as_user(["git", "-C", str(device.repo), "worktree", "prune"]))
    device.say("cleanup", started, removed=removed)


PHASES = ("preflight", "prepare", "switch", "images", "cleanup", "all")


def parse(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="runner_update.py")
    parser.add_argument("phase", choices=PHASES)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--previous", help="the release before (default: the link `previous`; images, cleanup)")
    parser.add_argument("--conf", default=CONF)
    parser.add_argument("--plist", default=PLIST)
    args = parser.parse_args(argv)
    for value in (args.commit, args.previous):
        if value is not None and not SHA.fullmatch(value):
            parser.error("a commit is 40 lower-case hex digits")
    return args


def main(argv: Sequence[str], system: System | None = None) -> int:
    system = system or System()
    try:
        args = parse(argv)
    except SystemExit:
        return EXIT_USAGE
    started = system.clock()
    switching = switched = False
    try:
        conf = load_conf(Path(args.conf))
        system.lock()
        device = load_device(system, conf, Path(args.plist))
        sha = args.commit
        if args.phase in ("preflight", "all"):
            preflight(device)
        if args.phase in ("prepare", "all"):
            prepare(device, sha)
        previous = args.previous or recorded_previous(device)
        if args.phase in ("switch", "all"):
            switching = True
            switch(device, sha)
            switching, switched = False, True
            previous = device.facts.get("previous", previous)
        if args.phase in ("images", "all"):
            images(device, sha, previous)
        if args.phase in ("cleanup", "all"):
            keep = (sha, active(device), recorded_previous(device), previous)
            cleanup(device, [name for name in keep if name])
    except Red as red:
        # after a green switch (`all`) the new release runs: never exit 1, which says nothing changed
        code = EXIT_IMAGES if switched and red.code == EXIT_RED else red.code
        system.out(f"release.red phase={args.phase} reason={red.reason} exit={code}")
        return code
    except Exception as exc:  # a fault of the script or the device: during a switch the state is not known
        code = EXIT_BROKEN if switching else EXIT_IMAGES if switched else EXIT_RED
        system.out(f"release.red phase={args.phase} reason=unexpected_{type(exc).__name__} exit={code}")
        return code
    system.out(f"release.green phase={args.phase} seconds={int(system.clock() - started)}")
    return EXIT_OK


if __name__ == "__main__":
    detach()
    sys.exit(main(sys.argv[1:]))
