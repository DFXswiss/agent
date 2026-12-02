"""Operator profiles of a Python process with the pinned py-spy (05-runner.md section 5.6, ADR-465).

A platform operator asks for a profile with the device request `process.profile` (`agent-platform device profile`);
the guest's control process captures it for ``POST /v1/profile`` (``control_routes/profile.py``), the runner for its
own process through its root helper (``agent_runner/profiling``). This module holds what both share and is the only
place that builds a py-spy command line:

* ``parse_options(body)``: the request's options, checked: ``mode`` ``record`` (``seconds`` 1-300, default 30;
  ``rate`` 1-1000 samples per second, default 100; the flags ``threads``, ``gil``, ``idle``, ``native``,
  ``subprocesses``) or ``dump`` (all thread stacks once; only ``native`` and ``subprocesses``). Anything else is
  ``ProfileError("request_invalid")``.
* ``argv(binary, pid, options, output)``: ``py-spy record --nonblocking --format speedscope`` or ``py-spy dump
  --nonblocking``. ``--nonblocking`` reads the target's memory without stopping it, so the target runs on and only
  the sampler's own CPU is added. The one exception is ``native``: py-spy unwinds native stacks only by pausing the
  sampled thread for the moment of each sample (it refuses ``--native`` with ``--nonblocking``), so a native capture
  runs without it - the pause is the sampling itself; where py-spy has no native unwinding (macOS, some
  architectures) the capture is ``failed``. **Local variables and arguments are never captured**: no option of a
  request can add ``--locals`` (``-l``), and ``checked`` refuses any command line that names it
  (``ProfileError("locals")``) before anything runs.
* ``Captures``: at most one capture per process (key) at a time; a second one is ``busy``.
* ``capture(...)``: runs py-spy (wall clock bounded: the duration plus ``GRACE_SECONDS``) and returns its output,
  bounded by ``MAX_OUTPUT_BYTES`` (``too_large`` beyond); ``pack`` compresses it for the wire, at most
  ``MAX_PACKED_BYTES`` of gzip - what the answer of one device request can carry back (``MAX_CHUNKS`` chunks of
  ``CHUNK_BYTES``, `agent_runner.profiling.requests`) - so a larger profile is ``too_large`` before it is sent.

No value of the target's memory beyond function names, file names and line numbers leaves py-spy.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

PY_SPY = "/opt/agent-guest/bin/py-spy"
"""The pinned binary of the golden (``images/provision/install.sh``, root only)."""
MODES = ("record", "dump")
DEFAULT_SECONDS = 30
MAX_SECONDS = 300
DEFAULT_RATE = 100
MAX_RATE = 1000
RECORD_FLAGS = ("threads", "gil", "idle", "native", "subprocesses")
DUMP_FLAGS = ("native", "subprocesses")
LOCALS = ("--locals", "-l")
"""py-spy's options that read local variables and arguments; never on a command line of this module."""
GRACE_SECONDS = 30
"""What py-spy may need beyond the duration (attach, write the file); then it is killed."""
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
"""Bound of a profile (speedscope JSON or dump text) before compression."""
CHUNK_BYTES = 160 * 1024
"""gzip bytes of one `chunk` response of the device request `process.profile` (before base64)."""
MAX_CHUNKS = 24
"""The command line reads every response of a device request in one hub answer of at most 8 MiB
(`agent_runner.sync.http.MAX_RESPONSE_BYTES`); a sealed full chunk is about 291 000 characters, so 24 chunks and the
`done` stay below it (and far below the hub's 100 responses)."""
MAX_PACKED_BYTES = MAX_CHUNKS * CHUNK_BYTES
"""The most gzip one profile may have: what one device request can carry back (3.75 MiB)."""
GZIP_LEVEL = 6
"""zlib's default: the higher levels cost several times the CPU for a few percent."""
FORMATS = {"record": "speedscope", "dump": "text"}
_SHORT_RE = re.compile(r"-[A-Za-z]+")


class ProfileError(Exception):
    """A capture that did not happen: ``request_invalid``, ``locals``, ``busy``, ``binary_missing``, ``failed``,
    ``timeout``, ``too_large`` or, from the guest's route, ``not_running`` (no API process)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Options:
    mode: str
    seconds: int = DEFAULT_SECONDS
    rate: int = DEFAULT_RATE
    flags: tuple[str, ...] = ()
    """The set flags, in the order of ``RECORD_FLAGS``."""

    @property
    def format(self) -> str:
        return FORMATS[self.mode]


def _count(value: object, most: int) -> int:
    if type(value) is not int or not 1 <= value <= most:
        raise ProfileError("request_invalid")
    return value


def parse_options(body: Mapping[str, Any], extra: Sequence[str] = ()) -> Options:
    """The options of a request body (module docstring); ``extra`` names the other keys the caller reads itself."""
    mode = body.get("mode")
    if mode not in MODES:
        raise ProfileError("request_invalid")
    allowed = RECORD_FLAGS if mode == "record" else DUMP_FLAGS
    numbers = ("seconds", "rate") if mode == "record" else ()
    if not set(body) <= {"mode", *numbers, *allowed, *extra}:
        raise ProfileError("request_invalid")
    for name in allowed:
        if name in body and type(body[name]) is not bool:
            raise ProfileError("request_invalid")
    flags = tuple(name for name in allowed if body.get(name) is True)
    if mode == "dump":
        return Options(mode="dump", flags=flags)
    seconds = _count(body.get("seconds", DEFAULT_SECONDS), MAX_SECONDS)
    rate = _count(body.get("rate", DEFAULT_RATE), MAX_RATE)
    return Options(mode="record", seconds=seconds, rate=rate, flags=flags)


def options_body(options: Options) -> dict[str, Any]:
    """The request body of ``options`` (the inverse of ``parse_options``)."""
    body: dict[str, Any] = {"mode": options.mode}
    if options.mode == "record":
        body["seconds"], body["rate"] = options.seconds, options.rate
    body.update(dict.fromkeys(options.flags, True))
    return body


def checked(command: Sequence[str]) -> list[str]:
    """``command`` unchanged, or ``ProfileError("locals")`` when any word asks py-spy for local variables: ``--locals``
    (also ``--locals=…``), ``-l`` or a cluster of short options that holds ``l``."""
    for word in command:
        if word.split("=", 1)[0] in LOCALS or (_SHORT_RE.fullmatch(word) and "l" in word[1:]):
            raise ProfileError("locals")
    return list(command)


def argv(binary: str, pid: int, options: Options, output: str | None = None) -> list[str]:
    """The py-spy command line for ``pid``; ``output`` is the file of a ``record``. ``--nonblocking`` unless the capture
    is ``native`` (module docstring)."""
    if type(pid) is not int or pid < 1:
        raise ProfileError("request_invalid")
    flags = [f"--{name}" for name in options.flags]
    blocking = [] if "native" in options.flags else ["--nonblocking"]
    if options.mode == "dump":
        return checked([binary, "dump", "--pid", str(pid), *blocking, *flags])
    if output is None:
        raise ProfileError("request_invalid")
    command = [binary, "record", "--pid", str(pid), *blocking, "--format", "speedscope", "--output", output]
    command += ["--duration", str(options.seconds), "--rate", str(options.rate), *flags]
    return checked(command)


class Captures:
    """The processes being profiled now (one capture per key at a time)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._busy: set[str] = set()

    def acquire(self, key: str) -> None:
        """Mark ``key`` busy; ``ProfileError("busy")`` when a capture of it runs."""
        with self._lock:
            if key in self._busy:
                raise ProfileError("busy")
            self._busy.add(key)

    def release(self, key: str) -> None:
        with self._lock:
            self._busy.discard(key)

    def busy(self, key: str) -> bool:
        with self._lock:
            return key in self._busy


CAPTURES = Captures()

Run = Callable[..., "subprocess.CompletedProcess[bytes]"]


def timeout_of(options: Options) -> int:
    """Wall-clock bound of one py-spy run."""
    return (options.seconds if options.mode == "record" else 0) + GRACE_SECONDS


def capture(
    pid: int,
    options: Options,
    *,
    binary: str | None = None,
    run: Run = subprocess.run,
    scratch: str | None = None,
) -> bytes:
    """Profile ``pid`` once and return py-spy's output (speedscope JSON of a ``record``, the text of a ``dump``);
    ``binary`` defaults to ``PY_SPY``. Both go to a file of a private folder first (a record by ``--output``, a dump
    as standard output), so the output is size-checked before it is read."""
    binary = PY_SPY if binary is None else binary
    if not os.access(binary, os.X_OK):
        raise ProfileError("binary_missing")
    folder = tempfile.mkdtemp(prefix="profile-", dir=scratch)
    try:
        output = os.path.join(folder, "profile.out")
        command = argv(binary, pid, options, output if options.mode == "record" else None)
        with open(output, "wb") as sink:
            try:
                done = run(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=sink if options.mode == "dump" else subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout_of(options),
                    check=False,
                )
            except subprocess.TimeoutExpired:
                raise ProfileError("timeout") from None
            except OSError:
                raise ProfileError("failed") from None
        size = os.path.getsize(output)
        if done.returncode != 0 or (options.mode == "record" and size == 0):
            raise ProfileError("failed")
        if size > MAX_OUTPUT_BYTES:
            raise ProfileError("too_large")
        with open(output, "rb") as handle:
            data = handle.read(MAX_OUTPUT_BYTES + 1)
        if len(data) > MAX_OUTPUT_BYTES:
            raise ProfileError("too_large")
        return data
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def compress(data: bytes) -> bytes:
    """gzip of ``data`` (no time stamp); ``ProfileError("too_large")`` beyond ``MAX_PACKED_BYTES``, which no device
    request could carry back."""
    packed = gzip.compress(data, compresslevel=GZIP_LEVEL, mtime=0)
    if len(packed) > MAX_PACKED_BYTES:
        raise ProfileError("too_large")
    return packed


def pack(data: bytes, options: Options) -> dict[str, Any]:
    """``{format, bytes, sha256, data}``: the output compressed (``compress``) in base64."""
    return {
        "format": options.format,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "data": base64.b64encode(compress(data)).decode("ascii"),
    }


def unpack(packed: Mapping[str, Any], limit: int = MAX_OUTPUT_BYTES) -> bytes:
    """The output of ``pack``, checked against its size and digest; ``ProfileError("failed")`` otherwise."""
    try:
        compressed = base64.b64decode(str(packed["data"]), validate=True)
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            data = stream.read(limit + 1)
    except (KeyError, ValueError, OSError, EOFError):
        raise ProfileError("failed") from None
    if (
        len(data) > limit
        or len(data) != packed.get("bytes")
        or hashlib.sha256(data).hexdigest() != packed.get("sha256")
    ):
        raise ProfileError("failed")
    return data


def fields_text(fields: Mapping[str, object]) -> str:
    """``key=value ...`` of a capture's journal line (never content of the profile)."""
    return " ".join(f"{key}={value}" for key, value in fields.items())
