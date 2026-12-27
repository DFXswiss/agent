"""The builder of the golden image inside a Linux build VM without KVM (ADR-2020 D-2020-8; ML-05 part 2 step 3,
contracts/changes/ML-05.md "Second part"): a compressed qcow2 with its SHA-256 and size, built in a VM the hub orders,
never on macOS.

The build VM runs `images/provision/chroot-build.sh` (`SCRIPT`) as root, one phase per call over its shell (`Shell`), as
`golden.Builder` drives a build instance over `Lima.shell`; nothing is booted:

1. `open`: the pinned Ubuntu cloud image (`images/versions.json`), checked, as a raw disk of the template's `disk`
   (`images/golden.yaml`), mounted with `/dev`, `/proc`, `/sys` and a fresh `/run`; the Lima default user made in it
   (`user`, `uid`), which cloud-init makes in a build instance before the stage-2 installer runs.
2. `put`: the bundle of `agent-runner image build` (`golden.write_bundle`, made on the device) into the root.
3. `run`, the steps of `golden.Builder` that need no booted guest, unchanged and in its order: the unpack
   (`golden.UNPACK_SCRIPT`), the slim step `images/provision/10-slim.sh` (which Lima runs at the first start), the
   stage-2 installer `images/provision/install.sh`, the contracts (`golden.CONTRACTS_SCRIPT`), the smoke step `claude`
   and the seal (`golden.SEAL_SCRIPT`).
4. `close`: trimmed, unmounted and converted into a compressed qcow2 (`IMAGE_PATH`); its SHA-256 and size (`Built`) are
   what the device reports `built` and uploads to the executor with `archive.upload_image` and the kind `vm_image`.

A failed phase (an exit code other than 0, a shell that times out or cannot run it, or a `close` whose result is out of
form or above the bound) announces `image.failed` with the phase, runs `abort` (unmounted, the loop device detached, the
work directory removed) and raises `RunnerError` `golden_chroot_failed` with the phase; a phase is announced done
(`image.step`) only after its output was read. `discard` runs `abort` after the device copied the image out; it never
raises an `Exception`, so after a failed build the build's own error is the one raised.

Not here (contracts/changes/ML-05.md, step 3): the steps of `golden.Builder` that read the built system under its own
kernel (`inspect`: the Landlock ABI and the exec paths; the probes of the further programs; `build.json`) and the smoke
that needs the guest booted (`services`, `health`, `selftest`, `tui`, and `updates`, whose check asks
`systemctl is-active`, which a chroot answers for every unit). Nothing calls this module yet: the device side of step 4
does.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from agent_runner.errors import RunnerError
from agent_runner.vm import golden

SCRIPT = "images/provision/chroot-build.sh"
"""The builder in the build VM, relative to the checkout of the source commit there."""
WORK = "/var/tmp/agent-golden-chroot"
"""The work directory of the build in the build VM: the raw disk, its mounted root and the image."""
IMAGE_PATH = f"{WORK}/golden.qcow2"
CIDATA = "/tmp/agent-golden-cidata"
"""The Lima configuration in the root the installer reads its default user from (`AGENT_GOLDEN_CIDATA`)."""
MAX_IMAGE_BYTES = 68719476736
"""The largest image a `built` report names (`api/device-image-builds-report.request.json`, 64 GiB)."""
HASH_CHUNK_BYTES = 1 << 20
_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
LARGEST_UID = 65533
"""The largest ID of the default user: 65534 is `nobody` (the builder refuses it, as `chroot-build.sh` does)."""

Shell = Callable[[list[str], float], tuple[int, str]]
"""Run an argument list as root in the build VM within a time in seconds: `(exit code, standard output)`."""
Announce = Callable[[str, dict[str, str | int | bool]], None]
T = TypeVar("T")  # not the 3.12 form `def f[T]`: the package supports Python 3.11 (CONTRIBUTING.md)


@dataclass(frozen=True)
class Built:
    """The image the build left at `IMAGE_PATH`: its SHA-256 (hex) and size in bytes."""

    sha256: str
    size_bytes: int

    def report(self) -> dict[str, str | int]:
        """The fields of the `built` report (`POST /v1/device/image-builds/{id}/report`)."""
        return {"event": "built", "sha256": self.sha256, "size_bytes": self.size_bytes}


def built(text: str, max_bytes: int = MAX_IMAGE_BYTES) -> Built:
    """The image the phase `close` names on its last line; `golden_chroot_failed` `close` for anything else (a line that
    is no JSON or nested too deep for the decoder, which raises `RecursionError`), a digest out of form, or a size of 0
    or above `max_bytes`."""
    lines = text.strip().splitlines()
    try:
        found = json.loads(lines[-1]) if lines else None
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict) or set(found) != {"sha256", "size_bytes"}:
        raise RunnerError("golden_chroot_failed", "close")
    sha256, size = found["sha256"], found["size_bytes"]
    if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
        raise RunnerError("golden_chroot_failed", "close")
    if type(size) is not int or not 0 < size <= max_bytes:
        raise RunnerError("golden_chroot_failed", "close")
    return Built(sha256=sha256, size_bytes=size)


def verify(path: Path, found: Built) -> None:
    """The copied image `path` is exactly the one the build named (its size and SHA-256); `golden_chroot_failed`
    `image` otherwise."""
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK_BYTES):
            digest.update(chunk)
            size += len(chunk)
    if size != found.size_bytes or digest.hexdigest() != found.sha256:
        raise RunnerError("golden_chroot_failed", "image")


@dataclass
class ChrootBuilder:
    """One build of the golden in a build VM (module docstring); every effect goes through `shell`."""

    shell: Shell
    tree: str
    """The checkout of the source commit in the build VM, which holds `SCRIPT`."""
    user: str
    uid: int
    max_bytes: int = MAX_IMAGE_BYTES
    announce: Announce = field(default=lambda _name, _fields: None)
    clock: Callable[[], float] = time.monotonic
    steps: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _USER_RE.fullmatch(self.user) or type(self.uid) is not int or not 0 < self.uid <= LARGEST_UID:
            raise RunnerError("usage", "user")

    def _phase(self, name: str, phase: list[str], timeout: float) -> str:
        """One call of the builder and its standard output (`_read`)."""
        return self._read(name, phase, timeout, str)

    def _read(self, name: str, phase: list[str], timeout: float, read: Callable[[str], T]) -> T:
        """One call of the builder, its output read by `read` before the phase counts as done: its time in `steps` and
        `image.step`; a failed call, a shell that cannot run it (a timeout, a broken transport: any `Exception`, as the
        Lima shell turns a timeout into a failed call) or an output `read` refuses announce `image.failed step=<name>`
        and raise `golden_chroot_failed` with the phase."""
        start = self.clock()
        try:
            code, out = self.shell(["bash", f"{self.tree}/{SCRIPT}", phase[0], "--work", WORK, *phase[1:]], timeout)
        except Exception:
            code, out = -1, ""
        try:
            if code != 0:
                raise RunnerError("golden_chroot_failed", name)
            found = read(out)
        except RunnerError:
            self.announce("image.failed", {"step": name})
            raise
        seconds = round(self.clock() - start, 3)
        self.steps[name] = seconds
        self.announce("image.step", {"step": name, "seconds": f"{seconds:.3f}"})
        return found

    def _run(self, name: str, *argv: str) -> str:
        """A step as root in the build's root (the phase `run`)."""
        return self._phase(name, ["run", "--", *argv], golden.INSTALL_TIMEOUT_S)

    def build(self, source: golden.Source, bundle: str) -> Built:
        """The golden of `source` from its bundle `bundle` in the build VM; the image stays at `IMAGE_PATH` until
        `discard`."""
        try:
            self._phase("open", ["open", "--user", self.user, "--uid", str(self.uid)], golden.INSTALL_TIMEOUT_S)
            self._phase("put", ["put", bundle, golden.GUEST_BUNDLE], golden.INSTALL_TIMEOUT_S)
            self._provision(source)
            return self._read("close", ["close"], golden.INSTALL_TIMEOUT_S, self._built)
        except BaseException:
            self.discard()
            raise

    def _provision(self, source: golden.Source) -> None:
        """The steps of `golden.Builder` that need no booted guest, in its order (module docstring, point 3)."""
        bundle = golden.GUEST_BUNDLE_DIR
        self._run("bundle", "sh", "-c", golden.UNPACK_SCRIPT, "sh", bundle, golden.GUEST_BUNDLE)
        self._run("slim", "bash", f"{bundle}/images/provision/10-slim.sh")
        self._run("install", "env", f"AGENT_GOLDEN_CIDATA={CIDATA}", "bash", f"{bundle}/images/provision/install.sh")
        contracts = (f"{bundle}/contracts", f"{golden.GUEST_ROOT}/contracts")
        self._run("contracts", "sh", "-c", golden.CONTRACTS_SCRIPT, "sh", *contracts)
        shown = self._run("claude", "/opt/claude/claude", "--version")
        if not shown.startswith(f"{source.claude_version} "):
            self.announce("image.failed", {"step": "claude_version"})
            raise RunnerError("golden_chroot_failed", "claude_version")
        self._run("seal", "sh", "-c", golden.SEAL_SCRIPT, "sh", golden.TOKEN_FILE, bundle)

    def _built(self, text: str) -> Built:
        """The image the phase `close` names, within this builder's bound (`built`)."""
        return built(text, self.max_bytes)

    def discard(self) -> None:
        """Everything of the build removed from the build VM (the phase `abort`), the image too; never raises an
        `Exception` (a shell that cannot run it, a timeout), so the failure of a build stays the one raised."""
        try:
            self.shell(["bash", f"{self.tree}/{SCRIPT}", "abort", "--work", WORK], golden.INSTALL_TIMEOUT_S)
        except Exception:
            return


def describe(builder: ChrootBuilder, found: Built) -> dict[str, Any]:
    """The record of a build: the image and the time of each phase (as `golden.Builder` records its steps)."""
    return {"image": {"sha256": found.sha256, "size_bytes": found.size_bytes}, "steps": dict(builder.steps)}
