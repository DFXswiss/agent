"""The runner's side of the job helper in the work VM (docs/platform/spec/13-work-vm.md sections 3 and 5).

Commands run in the work VM through `/usr/local/sbin/workvm-job` over Lima's SSH (`Shell`, injected). The VM belongs to
the session and its root may have replaced the helper: every answer is untrusted. `parse_wait` therefore accepts only
one JSON header line of at most `HEADER_LIMIT` bytes with a closed set of fields and types, followed by exactly
`body_bytes` bytes (at most the requested limit); anything else is `WorkVmError("workvm_answer_invalid")`, which the
tools report as `unavailable`. Output becomes text with invalid UTF-8 and NUL replaced by U+FFFD (the journal and
the event store refuse NUL), and is never interpreted.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import Coroutine, Mapping, Sequence
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from agent_runner.errors import RunnerError

HELPER = "/usr/local/sbin/workvm-job"
GUEST_LINK = "/usr/local/sbin/workvm-guestlink"
"""The guest's own link to the hub in the work VM (ML-06, `images/workvm/files/usr/local/sbin/workvm-guestlink`)."""
NO_GUEST_LINK = 127
"""The exit code of `link_argv` on a work image without `GUEST_LINK` (the shell's code for a missing command): the
program is checked before it is run, and neither the job helper nor the program answers it."""
LINK_SCRIPT = f'test -x "$1" || exit {NO_GUEST_LINK}; exec sudo -n "$1" link'
"""The script of `link_argv`: the program's path is its one argument, so nothing of it is quoted into the script."""
HELPER_VERSION = 12
"""The helper this runner was written for (`HELPER_VERSION` of `images/workvm/files/usr/local/sbin/workvm-job`); the
work image's smoke step checks it (HOT-60). Whether the image in use is the one of the runner's sources decides its
source tag (`image.source_tag`)."""
VAULT_HELPER = 6
"""The first helper that places vault items of a job and masks them in its output (ADR-904 stage S1c): a job with
items starts only in a VM whose helper answers `version` with at least this (`helper_version`)."""
SSH_HELPER = 7
"""The first helper that relays a job's SSH agent socket to the runner (`agent`, ADR-904 stage S1d): a job with SSH keys
starts only in a VM whose helper answers `version` with at least this."""
COLLECT_HELPER = 9
"""The first helper that packs the result files of a run and names all it leaves out (`collect`, ADR-2488): a run
that names files starts only in a VM whose helper answers `version` with at least this."""
RELAY_HELPER = 10
"""The first helper that makes a key of its VM and opens the grant of a run's model access with it (`relaykey`,
ADR-2970): a run that asked for model access starts only in a VM whose helper answers `version` with at least this."""
LIST_HELPER = 12
"""The first helper whose `list` names a running job however many jobs started after it (ADR-093 addendum PR-5764); an
older one names the newest `LISTED` jobs alone."""
PACK_TOO_LARGE = 3
"""The exit code of `workvm-job pack` for a directory beyond its entries or bytes, and of `collect` beyond its limits
(`TOO_LARGE_EXIT` of the helper, ADR-524); a helper of an older image answers it with 2, like any other refusal."""
CRYPT_FAILED = 3
"""The exit code of a `workvm-job crypt` that could not open the task volume (`CRYPT_FAILED` of the helper, ADR-776
section 4)."""
UNKNOWN_COMMAND = 2
"""The exit code of a helper for a command it does not know (`die`): an older work image has no `crypt`."""
HEADER_LIMIT = 4096
OUTPUT_LIMIT = 32768
JOB_ID_RE = re.compile(r"^j-[0-9a-f]{12}$")
RELAY_KEY_RE = re.compile(r"[A-Za-z0-9_-]{43}")
STATES = frozenset({"running", "exited", "killed", "timed_out"})
SIGNALS = frozenset({"TERM", "INT", "HUP", "KILL"})
MAX_SAFE = 2**53 - 1
LIST_LIMIT = 256 * 1024
LISTED = 50
"""The jobs a `list` answer names at most."""


class WorkVmError(RunnerError):
    """A work VM failure with a closed code (`workvm_*`)."""


ANSWER_BY: ContextVar[float | None] = ContextVar("workvm_answer_by", default=None)
"""When the answer of the tool call in progress is due (`time.monotonic`; None: no tool call): a call of a VM on another
device whose stream is broken is not tried again beyond it (`placed_source.PlacedShell`)."""
CAME: ContextVar[datetime | None] = ContextVar("workvm_call_came", default=None)
"""When the call that runs for another device came in here (`remote.RemoteServer.serve`), before anything of it was
prepared; None: the call came from this device."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def outliving[T](work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
    """A task that may go on after the tool call that began it: the call's due answer (`ANSWER_BY`) is not its own."""
    context = copy_context()
    context.run(ANSWER_BY.set, None)
    return asyncio.create_task(work, context=context)


@dataclass(frozen=True)
class Lost:
    """What is known of a call whose answer did not come from the device of its VM (`placed_source.PlacedShell`)."""

    ran: bool | None
    """True: it ran, its result is lost. False: it did not run. None: that is not known."""
    ended: bool
    """The hub says that the placement of the VM ended, and the VM with it."""


@dataclass(frozen=True)
class ShellResult:
    returncode: int
    stdout: bytes
    truncated: bool
    lost: Lost | None = None
    """Only of a VM on another device, and only when no answer came (`EXIT_TIMEOUT`) or its device refused the call."""


class Shell(Protocol):
    """Runs `argv` in the work VM as root (`sudo` inside the VM) and returns its stdout, at most `limit` bytes."""

    async def __call__(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult: ...


@dataclass(frozen=True)
class JobView:
    """One job as the tools return it (`mcp/objects.json#/$defs/output_workvm_exec` without `synced`)."""

    job_id: str
    command: str
    state: str
    exit_code: int | None
    output: str
    output_start: int
    output_bytes: int
    duration_ms: int

    def result(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "command": self.command,
            "state": self.state,
            "exit_code": self.exit_code,
            "output": self.output,
            "output_start": self.output_start,
            "output_bytes": self.output_bytes,
            "duration_ms": self.duration_ms,
        }


def new_job_id() -> str:
    return "j-" + secrets.token_hex(6)


def text(data: bytes) -> str:
    """Output bytes as text: invalid UTF-8 and NUL become U+FFFD; lone surrogates cannot occur after decoding."""
    return data.decode("utf-8", errors="replace").replace("\x00", "�")


def command_label(command: str) -> str:
    """The first 256 characters of a command (the job's label in answers and lists)."""
    return text(command.encode("utf-8", errors="replace"))[:256]


def _count(value: object) -> int:
    if type(value) is not int or not 0 <= value <= MAX_SAFE:
        raise WorkVmError("workvm_answer_invalid")
    return value


def _exit_code(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 255:
        raise WorkVmError("workvm_answer_invalid")
    return value


def _header(data: bytes) -> tuple[dict[str, Any], bytes]:
    newline = data.find(b"\n", 0, HEADER_LIMIT + 1)
    if newline < 0:
        raise WorkVmError("workvm_answer_invalid")
    try:
        header = json.loads(data[:newline].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise WorkVmError("workvm_answer_invalid") from None
    if not isinstance(header, dict):
        raise WorkVmError("workvm_answer_invalid")
    return header, data[newline + 1 :]


def parse_wait(result: ShellResult, *, job_id: str, command: str, limit: int) -> JobView:
    """The job of a `workvm-job wait` answer (`not_found` for an unknown job)."""
    piece = parse_piece(result, limit=limit)
    return JobView(
        job_id=job_id,
        command=command_label(command),
        state=piece.state,
        exit_code=piece.exit_code,
        output=text(piece.body),
        output_start=piece.start,
        output_bytes=piece.output_bytes,
        duration_ms=piece.duration_ms,
    )


@dataclass(frozen=True)
class Piece:
    """Raw output bytes of a job from `start` (a `wait` answer read as bytes, for a log)."""

    state: str
    exit_code: int | None
    output_bytes: int
    start: int
    body: bytes
    duration_ms: int


def parse_piece(result: ShellResult, *, limit: int) -> Piece:
    """The raw bytes of a `workvm-job wait` answer (the same checks as `parse_wait`, the body stays bytes)."""
    if result.returncode != 0 or result.truncated:
        raise WorkVmError("workvm_answer_invalid")
    header, body = _header(result.stdout)
    if header == {"error": "not_found"}:
        raise WorkVmError("workvm_job_unknown")
    if set(header) != {"state", "exit_code", "output_bytes", "output_start", "body_bytes", "duration_ms"}:
        raise WorkVmError("workvm_answer_invalid")
    state = header["state"]
    if not isinstance(state, str) or state not in STATES:
        raise WorkVmError("workvm_answer_invalid")
    output_bytes, start = _count(header["output_bytes"]), _count(header["output_start"])
    body_bytes, duration = _count(header["body_bytes"]), _count(header["duration_ms"])
    if body_bytes != len(body) or body_bytes > limit or start + body_bytes > output_bytes:
        raise WorkVmError("workvm_answer_invalid")
    return Piece(str(state), _exit_code(header["exit_code"]), output_bytes, start, body, duration)


def crypt_argv(size_gib: int) -> list[str]:
    """`workvm-job crypt`: open the task volume of `size_gib` GiB; the key goes on stdin (ADR-776 section 4)."""
    return ["sudo", "-n", HELPER, "crypt", str(int(size_gib))]


def start_argv(job_id: str, cwd: str, timeout: int | None) -> list[str]:
    if not JOB_ID_RE.fullmatch(job_id):
        raise ValueError(job_id)
    return ["sudo", "-n", HELPER, "start", job_id, cwd, str(timeout or 0)]


def start_input(
    command: str,
    env: Sequence[Mapping[str, str]],
    stdin: str | None,
    vault: Sequence[Mapping[str, str]] = (),
    *,
    ssh_agent: bool = False,
    relay: Mapping[str, str] | None = None,
) -> bytes:
    """The job spec `start` reads on stdin; `vault` the placed items `{name, value, as}` (ADR-904 stage S1c), which
    the helper keeps in a tmpfs and masks in the output, never in the job's directory; `ssh_agent` gives the job the
    socket of its relay as `SSH_AUTH_SOCK` (ADR-904 stage S1d; no key is in the spec); `relay` the sealed grant of a
    run's model access `{sealed, placement_id, grant_id}`, which only the helper opens (ADR-2970)."""
    spec: dict[str, Any] = {"command": command, "env": {item["name"]: item["value"] for item in env}}
    if stdin is not None:
        spec["stdin"] = stdin
    if vault:
        spec["vault"] = [{"name": item["name"], "value": item["value"], "as": item["as"]} for item in vault]
    if ssh_agent:
        spec["ssh_agent"] = True
    if relay is not None:
        spec["relay"] = dict(relay)
    return json.dumps(spec).encode("utf-8")


def agent_argv(job_id: str) -> list[str]:
    """`workvm-job agent`: the relay of the job's SSH agent socket (ADR-904 stage S1d), a long-lived process."""
    if not JOB_ID_RE.fullmatch(job_id):
        raise ValueError(job_id)
    return ["sudo", "-n", HELPER, "agent", job_id]


def version_argv() -> list[str]:
    return ["sudo", "-n", HELPER, "version"]


def helper_version(result: ShellResult) -> int | None:
    """The helper's answer to `version` (one integer line); None for any other answer (an untrusted VM)."""
    text = result.stdout.decode("ascii", errors="replace").strip()
    if result.returncode != 0 or result.truncated or not text.isdigit() or len(text) > 6:
        return None
    return int(text)


def relay_key_argv() -> list[str]:
    """`workvm-job relaykey`: a fresh key of the VM for the grant of a run's model access (ADR-2970)."""
    return ["sudo", "-n", HELPER, "relaykey"]


def relay_key(result: ShellResult) -> str | None:
    """The public key `relaykey` answered (43 characters b64u); None for any other answer (an untrusted VM)."""
    text = result.stdout.decode("ascii", errors="replace").strip()
    return text if result.returncode == 0 and not result.truncated and RELAY_KEY_RE.fullmatch(text) else None


def collect_argv(max_files: int, max_bytes: int) -> list[str]:
    """`workvm-job collect`: the result files of a run, their paths on stdin (ADR-2488)."""
    return ["sudo", "-n", HELPER, "collect", str(max_files), str(max_bytes)]


def wait_argv(job_id: str, offset: int | None, limit: int, wait: float) -> list[str]:
    if not JOB_ID_RE.fullmatch(job_id):
        raise ValueError(job_id)
    return ["sudo", "-n", HELPER, "wait", job_id, str(-1 if offset is None else offset), str(limit), f"{wait:g}"]


def kill_argv(job_id: str, signal: str) -> list[str]:
    if not JOB_ID_RE.fullmatch(job_id) or signal not in SIGNALS:
        raise ValueError(job_id)
    return ["sudo", "-n", HELPER, "kill", job_id, signal]


def list_argv() -> list[str]:
    return ["sudo", "-n", HELPER, "list"]


def link_argv() -> list[str]:
    """`workvm-guestlink link` (ML-06): stdin `{"hub": <origin>, "code": <b64u>}`, the hub's single-use code, which the
    guest signs in with once before it starts its reports; it then answers like `list_argv` (the job helper's exit
    code). An image without the program answers `NO_GUEST_LINK` before anything runs, so the device tells it from a
    failed ask (Review 2 of #2336 at 96e306d8)."""
    return ["/bin/sh", "-c", LINK_SCRIPT, "sh", GUEST_LINK]


def parse_list(result: ShellResult) -> list[dict[str, Any]]:
    """The jobs of a `workvm-job list` answer, each checked (an invalid entry makes the whole answer invalid)."""
    if result.returncode != 0 or result.truncated:
        raise WorkVmError("workvm_answer_invalid")
    try:
        items = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise WorkVmError("workvm_answer_invalid") from None
    if not isinstance(items, list) or len(items) > LISTED:
        raise WorkVmError("workvm_answer_invalid")
    jobs: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {
            "job_id",
            "command",
            "state",
            "exit_code",
            "started_at",
            "duration_ms",
        }:
            raise WorkVmError("workvm_answer_invalid")
        job_id, command, state = item["job_id"], item["command"], item["state"]
        if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id) or not isinstance(command, str):
            raise WorkVmError("workvm_answer_invalid")
        if not isinstance(state, str) or state not in STATES:
            raise WorkVmError("workvm_answer_invalid")
        jobs.append(
            {
                "job_id": job_id,
                "command": command_label(command),
                "state": state,
                "exit_code": _exit_code(item["exit_code"]),
                "started_at": _count(item["started_at"]),
                "duration_ms": _count(item["duration_ms"]),
            }
        )
    return jobs
