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
  The running daemon is not touched; a release directory without its marker is removed and prepared again.
- `switch`: drain the operations (`agent-runner operations drain`, when the running release has it), stop the daemon,
  clone its store (APFS `cp -c`), switch `current`, start the daemon, wait for a new hub connection, then point
  `previous` at the old release. Red before the stop: the drain is resumed; after it: the way back (store clone,
  previous `current`, start) and exit 2; a failed way back exits 3.
- `images`: `agent-runner image build` and `agent-runner workvm image build` (`IMAGES`) with the new release, only when
  `images/`, `src/agent_guest/` or `contracts/` changed since the previous release (`--previous`, else the link
  `previous`; neither: built). The daemon serves with the ready golden meanwhile; a failed build keeps it (exit 4).
- `cleanup`: release directories other than `current` and `previous` (and `--previous`) go.

Exit codes: 0 green, 1 red before the switch (nothing changed), 2 red after the switch (previous release runs again),
3 the way back failed (look at the device), 4 an image build failed (new runner runs on the previous golden), 64 usage.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

CONF = "/usr/local/etc/agent-runner-release.conf"
PLIST = "/Library/LaunchDaemons/swiss.dfx.agent-runner.plist"
LABEL = "swiss.dfx.agent-runner"
REPO_URL = "https://github.com/DFXswiss/agent.git"
IMAGE_INPUTS = ("images", "src/agent_guest", "contracts")
IMAGE_COMMANDS = {"golden": ("image", "build"), "workvm": ("workvm", "image", "build")}
MARKER = ".release-prepared"
IMAGES_MARKER = ".release-images"
STORE_CLONE = "pg.before-release"
MIN_FREE_GIB = 5
SHA = re.compile(r"^[0-9a-f]{40}$")
EXIT_OK, EXIT_RED, EXIT_ROLLED_BACK, EXIT_BROKEN, EXIT_IMAGES, EXIT_USAGE = 0, 1, 2, 3, 4, 64
DEFAULTS = {
    "REPO_URL": REPO_URL,
    "EXTRAS": "platform,login",
    "IMAGES": "golden workvm",
    "HEALTH_TIMEOUT_S": "180",
    "DRAIN_WAIT_S": "300",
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


@dataclass
class System:
    """What the script does to the device; tests replace every member."""

    run: Callable[[Sequence[str]], Done] = _run
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    free_gib: Callable[[Path], float] = lambda path: shutil.disk_usage(path).free / 1024**3
    out: Callable[[str], None] = lambda line: print(line, flush=True)


@dataclass
class Conf:
    base: Path
    python: str
    repo_url: str
    extras: str
    images: list[str]
    health_timeout_s: int
    drain_wait_s: int


def load_conf(path: Path) -> Conf:
    """`KEY=VALUE` lines (`#` comments); `RELEASE_BASE` and `PYTHON` are required, the rest has `DEFAULTS`."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise Red("conf_missing") from None
    values = dict(DEFAULTS)
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"[A-Z_]+", key.strip()):
            raise Red("conf_invalid")
        values[key.strip()] = value.strip().strip('"')
    for key in ("RELEASE_BASE", "PYTHON"):
        if not values.get(key):
            raise Red("conf_invalid")
    images = values["IMAGES"].split()
    numbers = (values["HEALTH_TIMEOUT_S"], values["DRAIN_WAIT_S"])
    if any(name not in IMAGE_COMMANDS for name in images) or not all(n.isdigit() for n in numbers):
        raise Red("conf_invalid")
    return Conf(
        base=Path(values["RELEASE_BASE"]),
        python=values["PYTHON"],
        repo_url=values["REPO_URL"],
        extras=values["EXTRAS"],
        images=images,
        health_timeout_s=int(values["HEALTH_TIMEOUT_S"]),
        drain_wait_s=int(values["DRAIN_WAIT_S"]),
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

    def runner(self, release: Path, args: Sequence[str]) -> Done:
        """`agent-runner <args> --json` of `release` as the runner account with the daemon's environment."""
        assignments = [f"{key}={value}" for key, value in sorted(self.env.items())]
        python = str(release / ".venv/bin/python")
        return self.system.run(self.as_user(["/usr/bin/env", "-i", *assignments, python, "-m", "agent_runner", *args]))

    def document(self, release: Path, args: Sequence[str]) -> dict[str, object]:
        """The JSON document of a runner command; `None` facts when it printed none."""
        done = self.runner(release, [*args, "--json"])
        lines = done.stdout.strip().splitlines()
        try:
            found = json.loads(lines[-1]) if lines else None
        except ValueError:
            found = None
        if not isinstance(found, dict) or not isinstance(found.get("facts"), list):
            raise Red(f"runner_{args[0]}_unreadable")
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
    git = ["git", "-C", str(device.repo)]
    if not device.repo.is_dir():
        clone = ["git", "clone", "--bare", "--quiet", device.conf.repo_url, str(device.repo)]
        device.must(device.as_user(clone), "clone")
    device.must(device.as_user([*git, "fetch", "--quiet", "origin", sha]), "fetch")
    device.must(device.as_user([*git, "cat-file", "-e", f"{sha}^{{commit}}"]), "commit_unknown")
    if target.exists():  # an earlier prepare that did not finish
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


def drain(device: Device, release: Path) -> str:
    """Drain the operations of the running daemon with its own release; `unsupported` for a release before it."""
    if device.runner(release, ["operations", "--help"]).returncode != 0:
        return "unsupported"
    document = device.document(release, ["operations", "drain", "--wait", str(device.conf.drain_wait_s)])
    found = next(iter(facts(document, "operations.drain")), {})
    state = str(found.get("state", "unknown"))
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
        raise Red("link", EXIT_BROKEN)


def recorded_previous(device: Device) -> str | None:
    """The release before `current` (the link `previous`, written by a successful switch)."""
    try:
        name = Path(os.readlink(device.conf.base / "previous")).name
    except OSError:
        return None
    return name if SHA.fullmatch(name) else None


def stop(device: Device) -> None:
    device.system.run(["launchctl", "bootout", f"system/{LABEL}"])
    for _ in range(30):  # the daemon ends within 10 s of SIGTERM (05-runner.md section 1.1)
        if device.system.run(["launchctl", "print", f"system/{LABEL}"]).returncode != 0:
            return
        device.system.sleep(1)
    raise Red("daemon_did_not_stop")


def start(device: Device) -> None:
    device.must(["launchctl", "bootstrap", "system", str(device.plist)], "bootstrap", EXIT_BROKEN)


def healthy(device: Device, sha: str, before: str) -> bool:
    """The daemon runs and reports a hub connection newer than `before` (pattern of `install/update.py`)."""
    deadline = device.system.clock() + device.conf.health_timeout_s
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
    previous = active(device)
    if previous == sha:
        device.say("switch", started, commit=sha[:12], state="current")
        return
    old = device.release(previous)
    before = last_connect(device, old)
    drained = drain(device, old)
    clone = device.store.with_name(STORE_CLONE)
    try:
        stop(device)
    except Red:
        if drained != "unsupported":  # the old daemon goes on: it must execute again
            device.runner(old, ["operations", "resume"])
        raise
    try:
        device.must(device.as_user(["/bin/rm", "-rf", str(clone)]), "store_clone")
        device.must(device.as_user(["/bin/cp", "-cpR", str(device.store), str(clone)]), "store_clone")
    except Red:
        start(device)  # nothing switched: the old release goes on
        raise
    switch_link(device, sha)
    start(device)
    if healthy(device, sha, before):
        device.system.run(device.as_user(["/bin/rm", "-rf", str(clone)]))
        link(device, previous, "previous")  # kept by `cleanup`; a failure here costs only that
        device.facts["previous"] = previous
        device.say("switch", started, commit=sha[:12], previous=previous[:12], drain=drained, state="running")
        return
    device.system.out(f"release.switch commit={sha[:12]} state=unhealthy way_back={previous[:12]}")
    rollback(device, previous, clone, before)
    raise Red("unhealthy", EXIT_ROLLED_BACK)


def rollback(device: Device, previous: str, clone: Path, before: str) -> None:
    try:
        stop(device)
        device.must(device.as_user(["/bin/rm", "-rf", str(device.store)]), "store_restore", EXIT_BROKEN)
        device.must(device.as_user(["/bin/mv", str(clone), str(device.store)]), "store_restore", EXIT_BROKEN)
        switch_link(device, previous)
        start(device)
    except Red as red:
        raise Red(red.reason, EXIT_BROKEN) from None
    if not healthy(device, previous, before):
        raise Red("way_back_unhealthy", EXIT_BROKEN)


def changed_inputs(device: Device, previous: str | None, sha: str) -> bool:
    if previous is None:
        return True
    diff = ["git", "-C", str(device.repo), "diff", "--quiet", previous, sha, "--", *IMAGE_INPUTS]
    return device.system.run(device.as_user(diff)).returncode != 0


def images(device: Device, sha: str, previous: str | None) -> None:
    """Build the images of `sha` unless they are built (`IMAGES_MARKER`) or their inputs did not change since
    `previous`; the marker makes a repeated run of the same release build nothing twice."""
    started = device.system.clock()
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
    device.must(device.as_user(["/usr/bin/touch", str(marker)]), "marker")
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
    try:
        device = load_device(system, load_conf(Path(args.conf)), Path(args.plist))
        sha = args.commit
        if args.phase in ("preflight", "all"):
            preflight(device)
        if args.phase in ("prepare", "all"):
            prepare(device, sha)
        previous = args.previous or recorded_previous(device)
        if args.phase in ("switch", "all"):
            switch(device, sha)
            previous = device.facts.get("previous", previous)
        if args.phase in ("images", "all"):
            images(device, sha, previous)
        if args.phase in ("cleanup", "all"):
            cleanup(device, [name for name in (active(device), recorded_previous(device), previous) if name])
    except Red as red:
        system.out(f"release.red phase={args.phase} reason={red.reason} exit={red.code}")
        return red.code
    system.out(f"release.green phase={args.phase} seconds={int(system.clock() - started)}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
