"""The runner's side of the job helper in the work VM (docs/platform/spec/13-work-vm.md sections 3 and 5).

Commands run in the work VM through `/usr/local/sbin/workvm-job` over Lima's SSH (`Shell`, injected). The VM belongs to
the session and its root may have replaced the helper: every answer is untrusted. `parse_wait` therefore accepts only
one JSON header line of at most `HEADER_LIMIT` bytes with a closed set of fields and types, followed by exactly
`body_bytes` bytes (at most the requested limit); anything else is `WorkVmError("workvm_answer_invalid")`, which the
tools report as `unavailable`. Output becomes text with invalid UTF-8 and NUL replaced by U+FFFD (the journal and
the event store refuse NUL), and is never interpreted.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from agent_runner.errors import RunnerError

HELPER = "/usr/local/sbin/workvm-job"
HELPER_VERSION = 7
"""The helper this runner was written for (`HELPER_VERSION` of `images/workvm/files/usr/local/sbin/workvm-job`); the
work image's smoke step checks it (HOT-60). Whether the image in use is the one of the runner's sources decides its
source tag (`image.source_tag`)."""
VAULT_HELPER = 6
"""The first helper that places vault items of a job and masks them in its output (ADR-904 stage S1c): a job with
items starts only in a VM whose helper answers `version` with at least this (`helper_version`)."""
SSH_HELPER = 7
"""The first helper that relays a job's SSH agent socket to the runner (`agent`, ADR-904 stage S1d): a job with SSH keys
starts only in a VM whose helper answers `version` with at least this."""
PACK_TOO_LARGE = 3
"""The exit code of `workvm-job pack` for a directory beyond its entries or bytes (`TOO_LARGE_EXIT` of the helper,
ADR-524); a helper of an older image answers it with 2, like any other refusal."""
CRYPT_FAILED = 3
"""The exit code of a `workvm-job crypt` that could not open the task volume (`CRYPT_FAILED` of the helper, ADR-776
section 4)."""
UNKNOWN_COMMAND = 2
"""The exit code of a helper for a command it does not know (`die`): an older work image has no `crypt`."""
HEADER_LIMIT = 4096
OUTPUT_LIMIT = 32768
JOB_ID_RE = re.compile(r"^j-[0-9a-f]{12}$")
STATES = frozenset({"running", "exited", "killed", "timed_out"})
SIGNALS = frozenset({"TERM", "INT", "HUP", "KILL"})
MAX_SAFE = 2**53 - 1
LIST_LIMIT = 256 * 1024


class WorkVmError(RunnerError):
    """A work VM failure with a closed code (`workvm_*`)."""


@dataclass(frozen=True)
class ShellResult:
    returncode: int
    stdout: bytes
    truncated: bool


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
) -> bytes:
    """The job spec `start` reads on stdin; `vault` the placed items `{name, value, as}` (ADR-904 stage S1c), which
    the helper keeps in a tmpfs and masks in the output, never in the job's directory; `ssh_agent` gives the job the
    socket of its relay as `SSH_AUTH_SOCK` (ADR-904 stage S1d; no key is in the spec)."""
    spec: dict[str, Any] = {"command": command, "env": {item["name"]: item["value"] for item in env}}
    if stdin is not None:
        spec["stdin"] = stdin
    if vault:
        spec["vault"] = [{"name": item["name"], "value": item["value"], "as": item["as"]} for item in vault]
    if ssh_agent:
        spec["ssh_agent"] = True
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


def parse_list(result: ShellResult) -> list[dict[str, Any]]:
    """The jobs of a `workvm-job list` answer, each checked (an invalid entry makes the whole answer invalid)."""
    if result.returncode != 0 or result.truncated:
        raise WorkVmError("workvm_answer_invalid")
    try:
        items = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise WorkVmError("workvm_answer_invalid") from None
    if not isinstance(items, list) or len(items) > 50:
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


# -- a job that ended on a full disk (ADR-1085 addendum of 2026-12-22, contracts/changes/ADR-1085-run-disk.md) ---------

DISK_FULL = "disk_full"
"""The reason of a test run or CI check that ended on its VM's full disk. The disk of every VM is finite - the disk of
its cores, or for the VM of a CI check the class's cap (`vm_size.run_disk_gib`, `manager.clone_gib`): a job that
writes more than it holds fails, and such an end is never silent - once a job ended `failed` or `timed_out` without
a reason, its runner asks the VM before the VM goes whether a file system the job writes to has no block left
(`DF_ARGV`); if one has none, the end gets this reason on the check's status, its `ci.check` event, the `ci.job`
audit row and the `test.run` result. The VM measures and the runner only reads the answer (rule E-76): full is exactly
no available byte, as `df` reports it. A VM that does not answer, or an answer that is no list of numbers, gives no
reason."""
DISK_FULL_ENDS = frozenset({"failed", "timed_out"})
"""The ends of a job its VM's full disk may have caused: a command that failed, or one that hung on a write until its
limit. A passed job, a cancelled one and an end the platform already named (a reason) are left as they are."""
DF_ARGV = ("df", "--output=avail", "-B1", "/", "/workspace")
"""The bytes the VM's root file system and its task volume below `/workspace` (`workvm-job crypt`) still have
available, one number per line below a header."""


def full_disk(stdout: bytes) -> bool:
    """Whether the answer of `DF_ARGV` names a file system without an available byte; False for an answer that is not
    one header and one number per file system (nothing is inferred from it)."""
    lines = stdout.decode("utf-8", "replace").split()
    if len(lines) != len(DF_ARGV) - 2 or not all(line.isdigit() for line in lines[1:]):
        return False
    return any(int(line) == 0 for line in lines[1:])


async def disk_full(shell: Shell) -> bool:
    """Whether the VM behind `shell` has a full file system now (`full_disk` of its `DF_ARGV` answer); False when it
    does not answer."""
    try:
        result = await shell(list(DF_ARGV), stdin=None, timeout=10.0, limit=4096)
    except WorkVmError:
        return False
    return result.returncode == 0 and full_disk(result.stdout)
