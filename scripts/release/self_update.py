"""The update service of a platform runner device: it installs exactly the release a person approved
(ADR-1821 section 14, the exception of KONZEPT E-96 for the platform's own runner software, 2026-12-25).

Runs as root from the LaunchDaemon `swiss.dfx.agent-runner.update` once a minute and does nothing without an order.
Standard library only, started with `-I` from the root-owned directory `Place.base`; `runner_update.py` installs it and
keeps it current (`update_service`). It updates the runner software and does nothing else (KONZEPT E-96).

**The order** (`order.json` below the runner's home) is written by the runner account from the hub's answer and is
untrusted input: `{device_id, request, commit, text, signatures}`. No field of it becomes an argument, a path or a URL,
except the commit once it is proven to be the approved one. **What this service trusts** is root-owned and was written
by an operator's release command: `config.json` with the fingerprints of the approval keys (`approvers`), the device's
own ID and where the runner keeps its order and its active release.

**The checks** (`check`), all before anything is installed; the first one that fails ends the order with its reason:

| Reason | What did not hold |
|---|---|
| `order_unreadable`, `order_invalid` | the file, its form or the release text (ADR-1821 section 3) |
| `other_device` | the order names another device |
| `already_run` | this request was installed or tried here before another order |
| `approval_future`, `approval_expired` | now lies outside the approval's `issued` and `not-after` |
| `signature_missing`, `signature_invalid` | no signature, or none that verifies over exactly this text |
| `key_not_allowed` | a signature of a key the operators did not name |
| `fetch_failed` | the commit did not come from GitHub |
| `commit_mismatch` | the commit is not the merge of exactly the approved base and head |
| `tree_mismatch` | its files are not the approved ones |
| `installed_unknown`, `older_than_installed` | the installed release is unreadable, or the commit does not contain it |
| `check_unanswered` | a command of the checks hung, was ended or could not answer |
| `start_failed` | the process of the update could not start |
| `busy` | another release run held the device |

Then `runner_update.py` of exactly that commit runs as `all --commit <commit> --exact --began <seconds> --floor <sha>`:
the runner ends on this commit, also when the release changes nothing it loads (the hub asks for exactly it). `--began`
is this service's own clock when the update began (`Place.began`), so every try shares one limit; `--floor` is the
release a release command noted when the order was checked (`Config.floor`), which the script compares under the
device's lock: another one since means that a person decided otherwise. It waits for the operations, keeps the running
VMs and sessions and goes back to the previous release by itself when the new one does not come up. The commit is the
floor of every later order from that moment on (`floor`), whatever becomes of the update; so is the last release a
release command started to install (`Place.floor`, written by `runner_update.py`).

Something that passes ends no order before its update began: a fetch that failed, a command that hung, a clock before
the approval, a fault of a file or an update whose process could not start (`Passing`). The next run looks again, for
`RETRY` in all; only then the order ends with the reason. An update that goes on without the service that started it is
not called interrupted (`interrupted`).

**What was checked may have changed since** (`ready`, `still`): right before every start of the update, after the last
file was written for it, the order, the approval's time and the service's own configuration are looked at again, and
one that changed starts nothing. While another release run works on the device, the update waits for it (`install`) and
goes through every check anew before each further try. The approval's time and the update's limit are asked once more
when nothing but the start of the process is left (`bounded`, `go`): no slow file lies between them and the start.

An order counts only while the runner confirms it with the hub (`FRESH`), so one the hub gave up changes nothing. The
runner takes the order away before it reports a failure, and the service looks at the order once more after it wrote
`started`: so either the runner sees the start or the service sees that the order is gone.

**The result** (`result.json`, root-owned, readable) names the order by its digest and, once it started, by its
request, so the runner reports only what belongs to its own order: `started`, `done` or `failed` with the reason and
the exit code, and the release the runner runs after a done update. An order that ended is never tried again; one the
service did not survive ends `interrupted`. An order it cannot read is said again at every run, so the time of the
result shows that it is about the order that lies there now. A service that cannot trust or read its own files does
nothing, and once that lasted for `READY` it leaves `not-ready` beside them, which the runner reports as
`service_not_ready`; the first run that can read them takes it away before anything else.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BASE = Path("/Library/Application Support/DFXAgentRunner/update")
REPO_URL = "https://github.com/DFXswiss/agent.git"
GIT = "/usr/bin/git"
SSH_KEYGEN = "/usr/bin/ssh-keygen"
UPDATE_SCRIPT = "scripts/release/runner_update.py"
MAX_ORDER = 256 * 1024
MAX_SIGNATURES = 20
MAX_SIGNATURE = 16384
COMMAND_S = 180
"""The longest all git and ssh-keygen commands of one round of checks may take together (`within`); one that hung ends
the run (`answered`)."""
RETRY = 6 * 60
"""How long an order is looked at again after something that passes stopped it before the update (`postponed`). The last
try ends before the hub gives the order up (`agent_hub.release.update.SERVE_MAX`), also when the order lay there two
minutes before the service looked, so the hub learns the reason. Seconds of a clock nobody sets (`Place.clock`)."""
READY = 3 * 60
"""How long the service must fail to read or trust its own files before it says so (`not-ready`): a report of that ends
the hub's update, so a fault that passes is not said."""
BUSY_TRIES = 20
BUSY_PAUSE_S = 60
"""How often and in which steps an update is started again while another release run works on the device."""
STORE_TRIES = 3
STORE_PAUSE_S = 5
TAKE_BACK_TRIES = 60
"""How often a start that never happened is taken back (`take_back`), five minutes in all: a start that stays written
down ends the order as interrupted, although nothing ran."""
INSTALL_S = 2 * 60 * 60
"""The longest an update may take with every wait and try (`Place.began`), well after the hub
(`agent_hub.release.update.END_MAX`) and the rollout gave it up: it is killed then, so a step that hangs never keeps the
service from every later order. `runner_update.py` begins no switch in the second half of that time (`SWITCH_BY_S` after
`--began`) and bounds every command of one (`STEP_S`); a runner that is stopped all the same is started again
(`start_runner`)."""
KILLED_S = 10
TIMED_OUT = 124
"""The return code of a command that hung or could not start (`command`)."""
LAUNCHCTL = "/bin/launchctl"
RUNNER = "swiss.dfx.agent-runner"
RUNNER_PLIST = Path("/Library/LaunchDaemons/swiss.dfx.agent-runner.plist")
SWITCH_PENDING = ".switch-pending"
"""Beside `current`: a switch moved it and neither ended nor went back, or the runner was stopped for a work VM
installation that did not end well (`runner_update.py` `stop_idle`)."""
UNCHANGED = 1
"""`runner_update.py` ends so when it changed nothing (`EXIT_RED`)."""
BROKEN = 3
"""`runner_update.py` ends so when the runner may be stopped (`EXIT_BROKEN`)."""
START_TRIES = 3
START_PAUSE_S = 20
LOCK = Path("/var/run/agent-runner-release.lock")
"""One release run at a time on a device (`runner_update.py` `LOCK_PATH`)."""
PS = ("/bin/ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "lstart=")
LOOK_S = 2
"""How often a running command's processes are noted (`descendants`), so one whose parent ended is still known."""
FRESH = timedelta(minutes=1)
"""How long ago the runner may have confirmed the order (its file's time); it does so every 15 seconds while the hub
names the update. A time that far ahead confirms nothing either: the clock was set back since."""
SHORT = (errno.EIO, errno.EINTR, errno.ENFILE, errno.EMFILE, errno.ENOMEM)
"""Faults of the device, which say nothing of the order's file."""
KEPT = "refs/release/approved"
"""The last fetched commit, so the next fetch loads only what is new."""
SKEW = timedelta(minutes=5)
"""How far the clock of this device may be behind the one that dated the approval."""
SHA = re.compile(r"[0-9a-f]{40}")
REQUEST = re.compile(r"[0-9a-f]{64}")
FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
DEVICE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
RED = re.compile(r"^release\.red .*\breason=([A-Za-z0-9_+]+) exit=[0-9]+$")

# the release text, as `agent_hub.release.text` parses it (the same vectors test both)
FIRST_LINE = "dfx-agent-release-v1"
ORDER = (
    "repository",
    "environment",
    "target",
    "pull",
    "branch",
    "base",
    "head-branch",
    "head",
    "tree",
    "artifact",
    "issued",
    "not-after",
    "nonce",
)
FIXED = {
    "repository": "DFXswiss/agent",
    "environment": "prd",
    "target": "agent-core/agent-hub",
    "branch": "main",
    "head-branch": "staging",
    "artifact": "source",
}
FORMS = {
    "pull": re.compile(r"[1-9][0-9]{0,9}"),
    "base": SHA,
    "head": SHA,
    "tree": SHA,
    "issued": re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"),
    "not-after": re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"),
    "nonce": re.compile(r"[0-9a-f]{32}"),
}
MAX_TEXT = 1024
MAX_VALIDITY = timedelta(hours=24)

# the approval passkey's signature, as `agent_hub.deploy.sshsig` verifies it (ADR-849 section 1)
NAMESPACE = "dfx-deploy-prd"
APPLICATION = "agent.dfx.swiss"
ARMOR_BEGIN, ARMOR_END = "-----BEGIN SSH SIGNATURE-----", "-----END SSH SIGNATURE-----"
KEY_TYPE = b"sk-ecdsa-sha2-nistp256@openssh.com"
SIGNATURE_TYPE = b"webauthn-sk-ecdsa-sha2-nistp256@openssh.com"
PRESENT, VERIFIED, ATTESTED, EXTENDED = 0x01, 0x04, 0x40, 0x80
HASHES = {b"sha512": hashlib.sha512, b"sha256": hashlib.sha256}


def uptime() -> float:
    """Seconds since the device started, also those it slept, which macOS leaves out of `time.monotonic`: the hub's
    limits go on meanwhile. The same for every process and untouched by a corrected time."""
    return time.clock_gettime(time.CLOCK_MONOTONIC_RAW)


class Refused(Exception):
    """The order is not carried out; `reason` is one of the module docstring's or `runner_update.py`'s."""

    def __init__(self, reason: str, code: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code


class Passing(Refused):
    """A refusal that says nothing of the order: a network, a command or a clock that may be right again in a minute."""


class NotStarted(Passing):
    """The process of the update never ran (`start_failed`)."""

    def __init__(self) -> None:
        super().__init__("start_failed")


@dataclass
class Place:
    """Where the service lives and what it reaches; tests replace the members."""

    base: Path = BASE
    repo_url: str = REPO_URL
    git: str = GIT
    ssh_keygen: str = SSH_KEYGEN
    launchctl: str = LAUNCHCTL
    lock: Path = LOCK
    owner: int = 0
    """The account every trusted file belongs to."""
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    clock: Callable[[], float] = uptime
    sleep: Callable[[float], None] = time.sleep
    limit: float | None = None
    """When the commands of this round of checks end (`within`)."""
    began: float = 0.0
    """When the update that runs now was started first (`clock`), before the hub could learn of it (`begin`)."""
    launched: bool = False
    """Whether that update had a process already (`attempts`)."""
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))

    @property
    def config(self) -> Path:
        return self.base / "config.json"

    @property
    def result(self) -> Path:
        return self.base / "result.json"

    @property
    def repo(self) -> Path:
        return self.base / "repo.git"

    @property
    def not_ready(self) -> Path:
        return self.base / "not-ready"

    @property
    def failing(self) -> Path:
        """Since when the service cannot read or trust its own files (`unready`)."""
        return self.base / "failing.json"

    @property
    def floor(self) -> Path:
        """The last release a release command started to install, written by `runner_update.py` as root."""
        return self.base / "floor"

    @property
    def owed(self) -> Path:
        """There while an update runs and until the service looked, under the release lock, whether it left the runner
        stopped (`start_runner`)."""
        return self.base / "runner-owed"

    @property
    def waiting(self) -> Path:
        """Since when the order that lies there now waits for something that passes (`postponed`)."""
        return self.base / "waiting.json"

    @property
    def script(self) -> Path:
        return self.base / "runner_update.py"


# --- files --------------------------------------------------------------------------------------------------------


OPEN = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def read_open(handle: int, owner: int, shared: int) -> bytes:
    """The content of an opened regular file of `owner` with none of the `shared` modes, at most `MAX_ORDER` bytes."""
    with os.fdopen(handle, "rb") as opened:
        found = os.fstat(opened.fileno())
        if not stat.S_ISREG(found.st_mode):
            raise OSError("not a regular file")
        if found.st_uid != owner or found.st_mode & shared:
            raise OSError("not a trusted file")
        content = opened.read(MAX_ORDER + 1)
    if len(content) > MAX_ORDER:
        raise OSError("too large")
    return content


def read_trusted(place: Place, path: Path) -> bytes:
    """A file of the service itself: never through a link, and nobody else can write it."""
    return read_open(os.open(path, OPEN), place.owner, 0o022)


def write_file(path: Path, content: bytes, mode: int) -> None:
    """Replace a trusted file in one step."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as opened:
            opened.write(content)
            opened.flush()
            os.fchmod(opened.fileno(), mode)
            os.fsync(opened.fileno())
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


@dataclass(frozen=True)
class Config:
    """The trusted configuration (module docstring)."""

    device_id: str
    approvers: frozenset[str]
    order: Path
    current: Path
    floor: str | None = None
    """The commit of `Place.floor`; None without that file."""


def load_config(place: Place) -> Config:
    """`config.json`; any other form is a `ValueError`: the service then does nothing at all."""
    found = json.loads(read_trusted(place, place.config))
    device, approvers = found["device_id"], found["approvers"]
    paths = [Path(found[name]) for name in ("order", "current")]
    if not DEVICE.fullmatch(device) or not approvers or not all(FINGERPRINT.fullmatch(item) for item in approvers):
        raise ValueError("config")
    if not all(path.is_absolute() for path in paths):
        raise ValueError("config")
    return Config(device, frozenset(approvers), paths[0], paths[1], load_floor(place))


def load_floor(place: Place) -> str | None:
    """The commit of `Place.floor`; None without the file, a `ValueError` when it holds anything else."""
    try:
        found = read_trusted(place, place.floor).decode("ascii")
    except FileNotFoundError:
        return None
    if not SHA.fullmatch(found):
        raise ValueError("floor")
    return found


def load_result(place: Place) -> dict[str, Any]:
    """The last result; empty when there is none."""
    try:
        found = json.loads(read_trusted(place, place.result))
    except FileNotFoundError:
        return {}
    if not isinstance(found, dict):
        raise ValueError("result")
    return found


def tried(place: Place, action: Callable[[], None], tries: int) -> None:
    """Do something with a file, in some tries `STORE_PAUSE_S` apart; the fault of the last one is raised."""
    for rest in reversed(range(tries)):
        try:
            return action()
        except OSError:
            if not rest:
                raise
            place.sleep(STORE_PAUSE_S)


def store_result(place: Place, result: Mapping[str, Any], tries: int = STORE_TRIES) -> None:
    """Write the result, in a few tries: what an update became is known only now."""
    content = json.dumps(result, sort_keys=True).encode("utf-8")
    tried(place, lambda: write_file(place.result, content, 0o644), tries)


# --- the order and its text ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Order:
    """An order of the right form; nothing in it is proven yet."""

    device_id: str
    request: str
    commit: str
    text: str
    signatures: tuple[str, ...]


@dataclass(frozen=True)
class Release:
    """The fields of the release text the checks need."""

    base: str
    head: str
    tree: str
    issued: datetime
    not_after: datetime


def parse_order(content: bytes) -> Order:
    """The order of `content`, exactly its five fields; else `order_invalid`."""
    try:
        found = json.loads(content)
        if not isinstance(found, dict) or set(found) != {"device_id", "request", "commit", "text", "signatures"}:
            raise ValueError("form")
        signatures = found["signatures"]
        texts = [found["device_id"], found["request"], found["commit"], found["text"], *signatures]
        if not isinstance(signatures, list) or len(signatures) > MAX_SIGNATURES:
            raise ValueError("signatures")
        if not all(isinstance(item, str) and item.isascii() for item in texts):
            raise ValueError("text")
    except (ValueError, TypeError, RecursionError):
        raise Refused("order_invalid") from None
    order = Order(found["device_id"], found["request"], found["commit"], found["text"], tuple(signatures))
    if not DEVICE.fullmatch(order.device_id) or not REQUEST.fullmatch(order.request) or not SHA.fullmatch(order.commit):
        raise Refused("order_invalid")
    if hashlib.sha256(order.text.encode("ascii")).hexdigest() != order.request:
        raise Refused("order_invalid")
    return order


def parse_release(text: str) -> Release:
    """The release of exactly `text` (ADR-1821 section 3); else `order_invalid`."""
    lines = text[:-1].split("\n")
    printable = all(char == "\n" or " " <= char <= "~" for char in text)
    if len(text) > MAX_TEXT or not text.endswith("\n") or not printable:
        raise Refused("order_invalid")
    if len(lines) != len(ORDER) + 1 or lines[0] != FIRST_LINE:
        raise Refused("order_invalid")
    values: dict[str, str] = {}
    for line, name in zip(lines[1:], ORDER, strict=True):
        found, _, value = line.partition(" ")
        fits = value == FIXED[name] if name in FIXED else FORMS[name].fullmatch(value) is not None
        if found != name or not fits:
            raise Refused("order_invalid")
        values[name] = value
    try:
        issued, not_after = (
            datetime.strptime(values[name], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            for name in ("issued", "not-after")
        )
    except ValueError:
        raise Refused("order_invalid") from None
    if values["base"] == values["head"] or not issued < not_after <= issued + MAX_VALIDITY:
        raise Refused("order_invalid")
    return Release(values["base"], values["head"], values["tree"], issued, not_after)


# --- the signature ------------------------------------------------------------------------------------------------


def _string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


class _Reader:
    """The length-prefixed fields of an SSH blob; a field past its end is a `ValueError`."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def take(self, count: int) -> bytes:
        if count > len(self.data):
            raise ValueError("short")
        found, self.data = self.data[:count], self.data[count:]
        return found

    def string(self) -> bytes:
        return self.take(struct.unpack(">I", self.take(4))[0])

    def end(self) -> None:
        if self.data:
            raise ValueError("trailing")


def signer(armored: str, text: str) -> tuple[bytes, str]:
    """The public key blob inside an approval and its fingerprint, once everything but the curve arithmetic holds: the
    namespace, a passkey of this platform, a present and verified person, and exactly this text at exactly this origin.
    Anything else is `signature_invalid`; `verified` proves the arithmetic."""
    try:
        lines = armored.strip("\n").split("\n")
        if len(armored) > MAX_SIGNATURE or lines[0] != ARMOR_BEGIN or lines[-1] != ARMOR_END:
            raise ValueError("armor")
        outer = _Reader(base64.b64decode("".join(lines[1:-1]), validate=True))
        if outer.take(6) != b"SSHSIG" or outer.take(4) != struct.pack(">I", 1):
            raise ValueError("version")
        key, namespace, reserved, algorithm, signature = (outer.string() for _ in range(5))
        outer.end()
        if namespace != NAMESPACE.encode("ascii") or reserved or algorithm not in HASHES:
            raise ValueError("namespace")
        parts = _Reader(key)
        kind, curve, point, application = (parts.string() for _ in range(4))
        parts.end()
        if (kind, curve, application) != (KEY_TYPE, b"nistp256", APPLICATION.encode("ascii")) or len(point) != 65:
            raise ValueError("key")
        inner = _Reader(signature)
        if inner.string() != SIGNATURE_TYPE:
            raise ValueError("type")
        inner.string()  # r and s
        flags = inner.take(1)[0]
        inner.take(4)  # the counter
        origin, client_data, extensions = (inner.string() for _ in range(3))
        inner.end()
        if not flags & PRESENT or not flags & VERIFIED or flags & (ATTESTED | EXTENDED) or extensions:
            raise ValueError("flags")
        digest = HASHES[algorithm](text.encode("ascii")).digest()
        signed = b"SSHSIG" + b"".join(_string(item) for item in (namespace, b"", algorithm, digest))
        challenge = base64.urlsafe_b64encode(signed).decode("ascii").rstrip("=")
        expected = f"https://{APPLICATION}"
        start = f'{{"type":"webauthn.get","challenge":"{challenge}","origin":"{expected}"'
        if origin != expected.encode("ascii") or not client_data.startswith(start.encode("ascii")):
            raise ValueError("client data")
        client = json.loads(client_data)
        if not isinstance(client, dict) or client.get("crossOrigin") is True:
            raise ValueError("client data")
    except (ValueError, IndexError, binascii.Error, RecursionError):
        raise Refused("signature_invalid") from None
    return key, "SHA256:" + base64.b64encode(hashlib.sha256(key).digest()).decode("ascii").rstrip("=")


def verified(place: Place, armored: str, text: str, key: bytes) -> bool:
    """Whether `ssh-keygen -Y verify` accepts the signature of exactly this key over exactly this text."""
    with tempfile.TemporaryDirectory(dir=place.base, prefix=".verify.") as folder:
        allowed, signature = Path(folder) / "allowed", Path(folder) / "signature"
        line = f'release namespaces="{NAMESPACE}" {KEY_TYPE.decode()} {base64.b64encode(key).decode()}\n'
        allowed.write_text(line, encoding="ascii")
        signature.write_text(armored, encoding="ascii")
        argv = [place.ssh_keygen, "-Y", "verify", "-f", str(allowed), "-I", "release", "-n", NAMESPACE]
        done = answered(command(place, [*argv, "-s", str(signature)], stdin=text.encode("ascii")))
    return done.returncode == 0


def check_signatures(place: Place, config: Config, order: Order) -> None:
    """One approval of an allowed key over exactly this text; else the reason of the last signature."""
    reason = "signature_missing"
    for armored in order.signatures:
        try:
            key, fingerprint = signer(armored, order.text)
        except Refused as refused:
            reason = refused.reason
            continue
        if fingerprint not in config.approvers:
            reason = "key_not_allowed"
        elif verified(place, armored, order.text, key):
            return
        else:
            reason = "signature_invalid"
    raise Refused(reason)


# --- the commit ---------------------------------------------------------------------------------------------------


def descendants(root: int, seen: Mapping[int, str]) -> dict[int, str]:
    """Every living process `root` started, directly or not, by its start time, also one in a session of its own (the
    health probes of `runner_update.py`). `seen` is the answer of the look before: a process noted there counts also
    after its parent ended, unless its number belongs to another one by now. None when the list cannot be read."""
    try:
        listed = subprocess.run(
            PS, capture_output=True, text=True, timeout=KILLED_S, check=False, env={"LC_ALL": "C"}
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    children: dict[int, list[int]] = {}
    began: dict[int, str] = {}
    for line in listed.splitlines():
        words = line.split()
        if len(words) > 2 and words[0].isdigit() and words[1].isdigit():
            children.setdefault(int(words[1]), []).append(int(words[0]))
            began[int(words[0])] = " ".join(words[2:])
    found: dict[int, str] = {}
    rest = [root, *(known for known, start in seen.items() if began.get(known) == start)]
    while rest:
        pid = rest.pop()
        if pid != root and pid in began:
            found[pid] = began[pid]
        rest += children.pop(pid, [])
    return found


def end(root: int, seen: Mapping[int, str]) -> None:
    """Kill the process group `root` leads and every process it started (`descendants`); stopped first, so it starts no
    other one and none ends by itself: only one that is still the same after its stop is killed, and a process that got
    the number of an ended one in between goes on. Each gets one deadly signal: first those outside the group, while
    everything is stopped, then the group as a whole, because a number is free for another process once its own was
    killed. macOS may refuse the signal (`PermissionError`) for a group whose processes all ended. When the processes
    cannot be listed, only the group is killed."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(root, signal.SIGSTOP)
    living = descendants(root, seen) or descendants(root, seen)  # a list that failed once is read again
    stopped: dict[int, str] = {}
    while new := {pid: start for pid, start in living.items() if stopped.get(pid) != start}:
        for pid in new:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGSTOP)
        stopped |= new
        living = descendants(root, stopped) or descendants(root, stopped)
    for pid, start in stopped.items():
        with contextlib.suppress(ProcessLookupError):
            if living.get(pid) != start:
                os.kill(pid, signal.SIGCONT)
            elif os.getpgid(pid) != root:
                os.kill(pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(root, signal.SIGKILL)


def bounded(
    argv: Sequence[str],
    env: Mapping[str, str],
    cwd: Path,
    seconds: float,
    stdin: bytes | Callable[[], None] = b"",
) -> subprocess.CompletedProcess[bytes] | None:
    """A command that ends within `seconds`, those the device sleeps meanwhile among them (`uptime`); one that does
    not is killed with every process it started (`end`): None. It reads `stdin` from a file: `communicate` does not go
    on with what a pipe did not take before a look. `NotStarted` when there never was a process; a fault of that file
    once there is one says nothing. In place of the input a check may be given: it is asked when only the start of the
    process is left, and what it raises starts nothing. The time counts from the call, with that start."""
    limit = uptime() + seconds
    given = None
    try:
        given = tempfile.TemporaryFile()  # noqa: SIM115 - closed below, whatever its close answers
        if callable(stdin):
            stdin()
        else:
            given.write(stdin)
            given.seek(0)
        process = subprocess.Popen(
            list(argv),
            env=env,
            cwd=cwd,
            stdin=given,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError:
        raise NotStarted from None
    finally:
        if given is not None:
            with contextlib.suppress(OSError):
                given.close()
    with process:
        seen: dict[int, str] = {}
        while True:
            with contextlib.suppress(subprocess.TimeoutExpired):
                stdout, stderr = process.communicate(timeout=max(0, min(LOOK_S, limit - uptime())))
                return subprocess.CompletedProcess(list(argv), process.returncode, stdout, stderr)
            if uptime() >= limit:
                break
            seen = descendants(process.pid, seen) or seen
        end(process.pid, seen)
        with contextlib.suppress(subprocess.TimeoutExpired):  # one nobody noted may hold the output
            process.communicate(timeout=KILLED_S)
    return None


@contextlib.contextmanager
def within(place: Place, seconds: float) -> Iterator[None]:
    """Every `command` inside ends within these seconds, all of them together."""
    place.limit = uptime() + seconds
    try:
        yield
    finally:
        place.limit = None


def command(place: Place, argv: Sequence[str], stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    """A command in the service's own directory with an environment of its own; one that hangs counts as failed."""
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(place.base),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }
    left = COMMAND_S if place.limit is None else min(COMMAND_S, max(0.0, place.limit - uptime()))
    try:
        done = bounded(argv, env, place.base, left, stdin)
    except (OSError, NotStarted):
        done = None
    return done or subprocess.CompletedProcess(list(argv), TIMED_OUT, b"", b"")


def answered(done: subprocess.CompletedProcess[bytes]) -> subprocess.CompletedProcess[bytes]:
    """A command that came to its own end; one that hung, did not start or was ended by a signal answered nothing."""
    if done.returncode == TIMED_OUT or done.returncode < 0:
        raise Passing("check_unanswered")
    return done


def git(place: Place, *args: str) -> subprocess.CompletedProcess[bytes]:
    return command(place, [place.git, "-c", "core.hooksPath=/dev/null", "--git-dir", str(place.repo), *args])


def make_repo(place: Place) -> None:
    """The service's empty clone, there in one step: one whose making was cut off is never used."""
    settings = {"url": place.repo_url, "promisor": "true", "partialclonefilter": "blob:none"}
    with tempfile.TemporaryDirectory(dir=place.base, prefix=".repo.") as folder:
        fresh = Path(folder) / "repo.git"
        steps = [
            ["init", "--quiet", "--bare"],
            *(["config", f"remote.origin.{key}", settings[key]] for key in settings),
        ]
        for step in steps:
            if command(place, [place.git, "--git-dir", str(fresh), *step]).returncode != 0:
                raise Passing("fetch_failed")
        fresh.rename(place.repo)


def drop_repo(place: Place) -> None:
    """Remove the service's clone, which may be damaged, so the next fetch starts a new one."""
    if place.repo.exists():
        with tempfile.TemporaryDirectory(dir=place.base, prefix=".repo.") as folder:
            place.repo.rename(Path(folder) / "repo.git")


def fetch(place: Place, commit: str) -> None:
    """The commit and its history (files only when asked for) from this repository at GitHub, in a clone of root's own;
    `fetch_failed` when it does not come: the next run tries again (`postponed`)."""
    if not place.repo.exists():
        make_repo(place)
    done = git(place, "fetch", "--quiet", "--no-tags", "--filter=blob:none", "origin", f"+{commit}:{KEPT}")
    if done.returncode != 0:
        raise Passing("fetch_failed")


def installed(config: Config) -> str:
    """The commit the runner's `current` names; `installed_unknown` when it names none, or cannot be read (that may
    pass)."""
    try:
        name = Path(os.readlink(config.current)).name
    except OSError:
        raise Passing("installed_unknown") from None
    if not SHA.fullmatch(name):
        raise Refused("installed_unknown")
    return name


def running(config: Config) -> str | None:
    """The commit `current` names after an update, for the record at the hub, which proves the update by itself."""
    try:
        return installed(config)
    except Refused:
        return None


def check_commit(place: Place, config: Config, order: Order, release: Release, floor: str | None) -> bytes:
    """That the commit is the approved merge and contains what is installed: the commit `current` names, and the last
    ones this service (`floor`) and a release command (`Config.floor`) started to install, which the runner account
    cannot change. The release's `runner_update.py`."""
    fetch(place, order.commit)
    found = answered(git(place, "show", "--no-patch", "--format=%T %P", order.commit))
    if found.returncode != 0:  # it was fetched just now, so the clone is damaged
        raise Passing("fetch_failed")
    tree, *parents = found.stdout.decode("ascii", "replace").split() or [""]
    if parents != [release.base, release.head]:
        raise Refused("commit_mismatch")
    if tree != release.tree:
        raise Refused("tree_mismatch")
    for known in {installed(config), floor or order.commit, config.floor or order.commit}:
        contained = answered(git(place, "merge-base", "--is-ancestor", known, order.commit)).returncode
        if contained == 1:  # the approved history does not hold it: it is a newer or a foreign one
            raise Refused("older_than_installed")
        if contained != 0:  # Git could not tell: the clone may be damaged, so a second time starts a new one
            raise Passing("fetch_failed")
    script = answered(git(place, "show", f"{order.commit}:{UPDATE_SCRIPT}"))  # git loads the file only now
    if script.returncode != 0 or not script.stdout:
        raise Passing("fetch_failed")
    return script.stdout


# --- one run ------------------------------------------------------------------------------------------------------


def in_time(place: Place, release: Release) -> None:
    """That the approval counts now; `ready` asks again right before the installation, after the download."""
    now = place.now()
    if release.issued > now + SKEW:  # a Mac that just started may set its clock only now
        raise Passing("approval_future")
    if now >= release.not_after:
        raise Refused("approval_expired")


def check(place: Place, config: Config, content: bytes, last: Mapping[str, Any]) -> tuple[Order, bytes]:
    """Every check of an order (module docstring); the order and the release's `runner_update.py`."""
    order = parse_order(content)
    if order.device_id != config.device_id:
        raise Refused("other_device")
    if order.request == last.get("ran"):
        raise Refused("already_run")
    release = parse_release(order.text)
    in_time(place, release)
    check_signatures(place, config, order)
    return order, check_commit(place, config, order, release, last.get("floor"))


@contextlib.contextmanager
def release_lock(place: Place) -> Iterator[bool]:
    """Hold the device's release lock (`runner_update.py` `lock`); False when another run holds it or it cannot be
    taken."""
    try:
        handle = os.open(place.lock, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError:
        yield False
        return
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            ours = True
        except OSError:
            ours = False
        yield ours
    finally:
        os.close(handle)


def start_runner(place: Place, config: Config) -> None:
    """Start the runner's LaunchDaemon when an update that was killed (by this service at its limit, or by any signal)
    or broke off (`BROKEN`) left it stopped. It looks
    `START_TRIES` times, because launchd may end a daemon it was told to stop only now; one that does not answer says
    nothing, so the start is tried: launchd refuses it for a loaded daemon. Not while a switch is unfinished
    (`SWITCH_PENDING`, also when that cannot be read): its store may be half moved, or a work VM may
    run that a runner would end, so a person looks first. Not while
    a release command runs (`release_lock`), which may have stopped the runner to copy the store; it need not start it
    again. `Place.owed` stays and the next run of the service looks again until the last look settled it: it had the
    lock and found an unfinished switch, a loaded runner or one that let itself be started."""
    settled = False
    for attempt in range(START_TRIES):
        if attempt:
            place.sleep(START_PAUSE_S)
        settled = False
        with release_lock(place) as ours:
            if not ours:
                continue
            try:
                config.current.with_name(SWITCH_PENDING).lstat()
                settled = True
                break
            except FileNotFoundError:
                pass
            except OSError:
                continue
            look = [place.launchctl, "print", f"system/{RUNNER}"]
            start = [place.launchctl, "bootstrap", "system", str(RUNNER_PLIST)]
            settled = command(place, look).returncode == 0 or command(place, start).returncode == 0
    if settled:
        place.owed.unlink(missing_ok=True)


def red(done: subprocess.CompletedProcess[bytes]) -> str:
    """The reason an update that ended red names."""
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    reasons = [found.group(1).lower().replace("+", "_")[:64] for found in map(RED.match, lines) if found]
    return reasons[-1] if reasons else "update_failed"


def ready(place: Place, content: bytes, last: Mapping[str, Any]) -> tuple[Order, bytes] | None:
    """What `check` answers for the order, with everything that may have changed during the checks looked at again;
    None when the hub gave the order up or changed it, or a release command changed the keys or the floor: the next look
    checks anew. Nothing starts without it, neither the first try nor a later one."""
    config = load_config(place)
    with within(place, COMMAND_S):
        order, script = check(place, config, content, last)
    if confirmed(place, config.order) != content or load_config(place) != config:
        return None
    in_time(place, parse_release(order.text))
    return order, script


def again(place: Place, config: Config, order: Order, last: Mapping[str, Any]) -> bool:
    """Whether an update that met another release run may be tried again now: `ready` for the order the runner confirms
    now, which may name other approvals. False when that cannot be told at the moment or the hub does not name the
    order; a `Refused` when it does not count any more, `busy` when the hub names another one or that release run
    started to install another release (`Config.floor`), so a person's way back is not undone."""
    try:
        content = confirmed(place, config.order)
        found = ready(place, content, last) if content else None
        floor = load_floor(place)
    except (Passing, OSError, ValueError, KeyError, TypeError):
        return False
    if found is None:
        return False
    named = (found[0].request, found[0].commit) == (order.request, order.commit)
    if not named or floor not in (config.floor, order.commit):
        raise Refused("busy", UNCHANGED)
    return True


def left(place: Place) -> float:
    """What is left of `INSTALL_S` since the update was started first."""
    return max(0.0, place.began + INSTALL_S - place.clock())


def attempts(
    place: Place, config: Config, order: Order, last: Mapping[str, Any]
) -> subprocess.CompletedProcess[bytes] | None:
    """Run `Place.script` for the commit of the order, and as long as another release run holds the device (`busy`)
    again, `BUSY_TRIES` times at most and each time only after `again`. All tries share the time from `Place.began`
    on: the script counts its own limit from there (`--began`), and None says that one was ended after `INSTALL_S`.
    None starts once the approval ran out or no time is left (`go`), a `Refused`: the last answer before a start."""
    release = parse_release(order.text)

    def go() -> None:
        in_time(place, release)
        if not left(place):
            raise Refused("update_timeout")

    env = {name: place.env[name] for name in ("PATH", "SUDO_USER") if name in place.env}
    argv = [sys.executable, "-I", str(place.script), "all", "--commit", order.commit, "--exact"]
    argv += ["--began", repr(place.began), *(["--floor", config.floor] if config.floor else [])]
    place.launched = False
    done = bounded(argv, env, Path("/"), left(place), go)
    place.launched = True
    for _ in range(BUSY_TRIES):
        if done is None or done.returncode != UNCHANGED or red(done) != "busy":
            break
        place.sleep(BUSY_PAUSE_S)
        if again(place, config, order, last):
            with contextlib.suppress(Passing):  # the last answer stays `busy`
                done = bounded(argv, env, Path("/"), left(place), go)
    return done


def settle(place: Place, before: bool) -> None:
    """No process of this update stopped the runner: nothing is owed for it, only what was owed `before`. A file that
    cannot be removed now costs one look at the runner in the next run (`start_runner`), nothing else."""
    if not before:
        with contextlib.suppress(OSError):
            place.owed.unlink(missing_ok=True)


def install(place: Place, config: Config, order: Order, last: Mapping[str, Any], before: bool) -> None:
    """Run the release's `runner_update.py` (`Place.script`) for exactly the approved commit, with no argument of the
    order, for at most `INSTALL_S` (`update_timeout`, `start_runner`). One that met another release run changed nothing
    (`busy`) and is started again (`attempts`); it compares the floor once more under the lock, so it never undoes that
    run. `Place.owed` lies there from before the update (`before`: also from an older one), so a look at the runner is
    also not lost when the service itself ends."""
    try:
        done = attempts(place, config, order, last)
    except Refused:  # it never started, or not again
        settle(place, before)
        raise
    if done is None:
        start_runner(place, config)
        raise Refused("update_timeout")
    if done.returncode == BROKEN or done.returncode < 0:  # a signal ended it, so it may not have started the old one
        start_runner(place, config)
    else:  # a refused update stopped nothing, but settles nothing older either
        settle(place, before and done.returncode != 0)
    if done.returncode != 0:
        raise Refused(red(done), done.returncode & 0xFF)


def confirmed(place: Place, path: Path) -> bytes | None:
    """The order the runner confirmed within `FRESH`; None without one, empty when it is no plain file the runner
    account wrote itself: neither the file nor its directory is a link, and the file belongs to the owner of the
    directory, so root never reads for the runner account what that account may not read."""
    try:
        folder = os.open(path.parent, OPEN | os.O_DIRECTORY)
        try:
            handle = os.open(path.name, OPEN, dir_fd=folder)
            # the time of the very file that is read: another may have its name by now
            if abs(place.now() - datetime.fromtimestamp(os.fstat(handle).st_mtime, UTC)) > FRESH:
                os.close(handle)
                return None
            return read_open(handle, os.fstat(folder).st_uid, 0)
        finally:
            os.close(folder)
    except FileNotFoundError:
        return None
    except OSError as error:
        return None if error.errno in SHORT else b""


def noted(place: Place, path: Path, name: str, now: float) -> tuple[float, bool]:
    """Since when `name` lasts, by the note at `path` (`Place.clock`), and whether it was noted just now: there was no
    note of it, or one from before the last start of the device. An `OSError` when it cannot be written."""
    try:
        found = json.loads(read_trusted(place, path))
        since = float(found["since"]) if found["of"] == name else None
    except (OSError, ValueError, KeyError, TypeError):
        since = None
    if since is not None and since <= now:
        return since, False
    write_file(path, json.dumps({"of": name, "since": now}, sort_keys=True).encode("utf-8"), 0o600)
    return now, True


def postponed(place: Place, digest: str, began: float, reason: str) -> bool:
    """Whether the next run looks again at an order that something passing stopped before its update: within `RETRY`
    after the run that was stopped first began. The hub names the order until then or gives it up itself. A second
    failed fetch starts a new clone. An `OSError` when the time cannot be noted: the service then is not ready."""
    since, fresh = noted(place, place.waiting, digest, began)
    if not fresh and reason == "fetch_failed":
        drop_repo(place)
    if place.clock() - since >= RETRY:
        return False
    print(f"release.self_update state=waiting reason={reason}", file=sys.stderr)
    return True


def unready(place: Place) -> None:
    """Note a run that could not read, trust or write the service's own files, and say so (`Place.not_ready`) once that
    lasted for `READY`."""
    now = place.clock()
    since, _ = noted(place, place.failing, "service", now)
    if now - since >= READY:
        write_file(place.not_ready, b"", 0o644)


def why(error: Exception) -> tuple[str, int | None]:
    """The reason and the exit code of a run that ended with `error`: a fault of this service by name, without its
    text."""
    if isinstance(error, Refused):
        return error.reason, error.code
    return f"unexpected_{type(error).__name__}".lower()[:64], None


def interrupted(place: Place, last: Mapping[str, Any]) -> dict[str, Any] | None:
    """End an update whose service did not live to its end; None while a run holds the release lock: the update may
    still go on without the service, so what became of it is not known yet."""
    with release_lock(place) as free:
        pass
    if not free:
        return None
    ended = {**last, "state": "failed", "reason": "interrupted", "exit": None}
    store_result(place, ended)
    return ended


def take_back(place: Place, last: Mapping[str, Any], before: bool) -> None:
    """The start that was written down never happened: the result and what is owed are as before, so a later run starts
    the same order. It is tried for longer than another result (`TAKE_BACK_TRIES`): a fault of the disk passes."""
    if last:
        store_result(place, last, TAKE_BACK_TRIES)
    else:
        tried(place, lambda: place.result.unlink(missing_ok=True), TAKE_BACK_TRIES)
    settle(place, before)


def still(place: Place, config: Config, order: Order, digest: str) -> bool:
    """Whether everything the checks proved holds at the very moment of the start: the runner confirms the same order,
    the service's configuration is the one that was checked (else False), and the approval counts (`in_time`). Writing
    the start down may have taken longer than the approval lasted."""
    content = confirmed(place, config.order)
    if content is None or hashlib.sha256(content).hexdigest() != digest or load_config(place) != config:
        return False
    in_time(place, parse_release(order.text))
    return True


def begin(place: Place, config: Config, order: Order, last: Mapping[str, Any], started: Mapping[str, Any]) -> bool:
    """Write the start down and install; False when the order went away until then (`release_order.withdraw`) or the
    service's configuration changed (`still`): nothing ran and the start is taken back, as after an approval that ran
    out meanwhile, a fault of a file or a process that could not start (`Place.launched`)."""
    before, place.began = place.owed.exists(), place.clock()
    write_file(place.owed, b"", 0o600)  # first: a start that is written down is never without it
    try:
        store_result(place, started)
    except OSError:
        settle(place, before)
        raise
    try:
        counts = still(place, config, order, started["order"])
    except (Refused, OSError, ValueError, KeyError, TypeError):
        take_back(place, last, before)
        raise
    if not counts:
        take_back(place, last, before)
        return False
    try:
        install(place, config, order, last, before)
    except Refused:
        if not place.launched:
            take_back(place, last, before)
        raise
    return True


def run(place: Place) -> dict[str, Any] | None:
    """One run of the service; the result it stored, None when there was nothing to do or the order waits."""
    began, config, last = place.clock(), load_config(place), load_result(place)
    place.not_ready.unlink(missing_ok=True)  # now, not after an update that may take an hour
    if place.owed.exists():
        start_runner(place, config)
    kept = {name: last.get(name) for name in ("ran", "floor")}
    if last.get("state") == "started":  # the run that wrote it did not live to its end
        return interrupted(place, last)
    content = confirmed(place, config.order)
    digest = hashlib.sha256(content or b"").hexdigest()
    if content is None or (content and last.get("order") == digest):
        return None
    result: dict[str, Any] = {**kept, "order": digest, "request": None, "state": "failed", "reason": None, "exit": None}
    started: dict[str, Any] = {}
    try:
        if not content:
            raise Refused("order_unreadable")
        found = ready(place, content, last)
        if found is None:
            return None  # the next run looks again
        order, script = found
        write_file(place.script, script, 0o600)
        started = {**result, "ran": order.request, "request": order.request, "state": "started", "floor": order.commit}
        if not begin(place, config, order, last, started):
            return None
        result = {**started, "state": "done", "exit": 0, "runner": running(config)}
    except Exception as error:
        reason, code = why(error)
        if load_result(place).get("state") == "started":  # the update began, so it is never tried again
            result = started
        # the last result is this very request's, asked again with other approvals: it stays
        known = reason == "already_run" and last.get("request") == last["ran"]
        passing = isinstance(error, (Passing, OSError, ValueError)) and result["state"] != "started"
        if known or (passing and postponed(place, digest, began, reason)):
            return None
        result = {**result, "state": "failed", "reason": reason, "exit": code}
    store_result(place, result)
    return result


def main() -> int:
    place = Place()
    try:
        found = run(place)
        place.failing.unlink(missing_ok=True)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"release.self_update state=not_ready error={type(error).__name__}", file=sys.stderr)
        with contextlib.suppress(OSError):
            unready(place)
        return 1
    if found is not None:
        print(f"release.self_update state={found['state']} reason={found['reason'] or '-'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
