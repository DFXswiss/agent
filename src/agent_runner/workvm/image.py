"""Work image build and registry (docs/platform/spec/13-work-vm.md section 4, ADR-059).

`Builder.build(...)` turns `images/workvm.yaml` (or the configured template; its directory is the `images/` tree)
into a stopped Lima instance in the runner's own Lima home:

1. `limactl` >= 2.3.0; the name `<prefix>wimg-<yyyymmdd>-<source tag>` (or `<prefix>wimg-<NAME>`) must be free.
2. `limactl create --name=<prefix>wimg-build-<8 hex>` from the template + `start`.
3. `bundle`: the `images/` tree as a tar (root-owned entries, no hidden files or caches) copied in and extracted to
   `GUEST_BUNDLE_DIR`; `provision`: `sudo bash <bundle>/images/workvm/provision.sh`.
4. `reboot`: stop and start the build VM; `smoke`: `python3 --version`, `node --version`, every virtio disk in
   write-through mode as the boot left it (`WRITE_THROUGH_CHECK`, HOT-61), `workvm-job selftest` and `version`
   (= `jobs.HELPER_VERSION`) and no job left from the build, no automatic package updates (`NO_AUTO_UPDATES_CHECK`
   as installed into the image, `INSTALLED_UPDATES_CHECK`, HOT-60), the platform browser; `seal`: bundle removed,
   `sync`.
5. `stop`, the empty mode-000 `sock/` directory Lima leaves behind removed (it makes `limactl clone` fail),
   `rename` to the final name.
6. `export` (slot accounts only, `export_dir` set): the instance's writable disk (`shell.disk_path`: `disk` with
   Lima 2.x, `diffdisk` with older Lima) copied sparsely to `<export_dir>/<name>.img` (0644), the disk each slot
   account creates its base `wbase-<hash>` from (`service.Bases`). In self mode the stopped instance itself is the
   clone base and nothing is exported.
7. `register`: the injected callable records the image (`runner.workvm_image` `ready`). An exported image keeps no
   instance: the build VM is deleted then (`drop_exported`), so the device holds the image once.

Every step is announced as `workvm.image step=<step> name=<instance> seconds=<s>`. Any failure announces
`workvm.image.failed step=<step> name=<instance>` (plus `path=<path>` when a file operation names one), passes Lima's
stderr tail to `log`, deletes the instance and the partial export and re-raises; a failed file operation (`OSError`)
becomes `workvm_image_failed <step>` instead of an internal error. `list_images` reads the registry. All effects are
injected (Lima, clock, now, random source, disk copy, registration), so the tests need neither Lima nor root.

Source tag (HOT-60): an image carries the state of the sources it was built from in its name, `source_tag(images)`:
the first `TAG_LENGTH` hex digits of SHA-256 over the sorted lines `<sha256(file)>  <path>` of the bundle files the
work image is made of (`images/workvm.yaml`, everything below `images/workvm/`, `images/no-auto-updates-check.sh`) and
the pins of `images/versions.json` its provisioning reads (`SOURCE_PINS`), like the golden's cache tag. `tag_of(name)`
reads it back; a name without one (an image before HOT-60, a `--name` build) has none. `freshness(tag, ready)` is
`current` when the `ready` image carries the runner's own tag, `outdated` otherwise and `missing` without one: the
daemon logs `runner.alert workvm_image_outdated` and sets `agent_runner_workvm_image_outdated`, `doctor` warns,
`workvm image list` prints it and the root maintenance (`install.root.ensure_work_image`) builds a new image. Before,
HOT-45 changed the job helper and the image of the VMs stayed the one of 2026-11-25 for every release after.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import tarfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from agent_runner.errors import RunnerError
from agent_runner.store.pool import open_pool
from agent_runner.vm import golden
from agent_runner.vm.lima import Lima, LimaError
from agent_runner.workvm import jobs, records
from agent_runner.workvm.shell import disk_path

GUEST_BUNDLE = "/tmp/agent-workvm.tar"
GUEST_BUNDLE_DIR = "/tmp/agent-workvm"
PROVISION = "images/workvm/provision.sh"
PROVISION_TIMEOUT_S = 3600.0
SMOKE_TIMEOUT_S = 300.0
NO_AUTO_UPDATES_CHECK = "images/no-auto-updates-check.sh"
INSTALLED_UPDATES_CHECK = "/usr/local/sbin/no-auto-updates-check"
"""Where `images/workvm/provision.sh` installs `NO_AUTO_UPDATES_CHECK` (HOT-60): the smoke step runs after the step
`reboot`, and the boot empties `/tmp` with the bundle in `GUEST_BUNDLE_DIR` (Ubuntu's `tmp.conf`)."""
WRITE_THROUGH_CHECK = "ls /sys/block/vd*/queue/write_cache && ! grep -l back /sys/block/vd*/queue/write_cache"
"""HOT-61: the udev rule of the image puts every virtio disk into write-through mode (no flush requests to the host).
The check runs after the build VM was stopped and started again (step `reboot`), so it sees the mode the rule set at
boot, as in a clone; it fails when there is no virtio disk or one still reports `write back` (`grep -l` names it in
the log). No quotes and no `$` in this check itself; `SMOKE_SCRIPT` as a whole has both (HOT-60), which is fine:
`limactl shell` quotes each argument before `sh -c` sees it."""
NODE_RUNTIMES_CHECK = "/usr/local/bin/workvm-node selftest"
"""The Node.js runtimes (images/README.md, "Node.js runtimes"): the default stays the one on PATH, every side-by-side
runtime answers with its exact version and npm, and an untrusted version spec is refused."""
TOOLCHAINS_CHECK = (
    "/usr/lib/postgresql/16/bin/initdb --version && /usr/lib/postgresql/16/bin/postgres --version"
    ' && [ -z "$(pg_lsclusters -h)" ]'
    " && ! systemctl is-active --quiet postgresql.service"
    " && /opt/rust/toolchain/bin/rustc --version && /opt/rust/toolchain/bin/cargo --version"
    " && ls /opt/workvm-python/wheels/*.whl"
)
"""The CI toolchains (images/README.md, "CI toolchains"): PostgreSQL 16 without any cluster and without a running
server, the pinned Rust with cargo and the Python wheels."""
SMOKE_SCRIPT = (
    f"python3 --version && node --version && {NODE_RUNTIMES_CHECK} && {TOOLCHAINS_CHECK} && {WRITE_THROUGH_CHECK}"
    " && /usr/local/sbin/workvm-job selftest"
    f' && [ "$(/usr/local/sbin/workvm-job version)" = {jobs.HELPER_VERSION} ]'
    ' && [ "$(/usr/local/sbin/workvm-job list)" = "[]" ]'
    f" && {INSTALLED_UPDATES_CHECK}"
    " && /usr/local/bin/workvm-browser selftest"
    " && { systemctl stop workvm-browser.service || true; }"
    " && rm -rf /var/lib/workvm-browser /run/workvm-browser.sock"
)
"""The smoke test of a new work image: the toolchains, the write-through disks (HOT-61), the job helper (its version
is the runner's, and no job is left from the build: a fresh VM knows no job, HOT-60), no automatic package updates
(HOT-60) and the platform browser (KOR-44); the browser the selftest started is stopped and its profile removed, so
no clone starts with a used profile."""
CHUNK = 1 << 20
_NAME_RE = re.compile(r"^[0-9a-z]+(?:[.-][0-9a-z]+)*$")

Announce = Callable[[str, dict[str, str | int | bool]], None]
Register = Callable[[str, datetime], None]


def bundle_members(images: Path) -> list[tuple[str, Path]]:
    """`(archive name, path)` of every file below `images/` (archive names `images/...`), sorted by name."""
    members: list[tuple[str, Path]] = []
    for directory, dirnames, filenames in os.walk(images):
        dirnames[:] = sorted(name for name in dirnames if name not in golden.BUNDLE_SKIP and not name.startswith("."))
        for filename in filenames:
            path = Path(directory) / filename
            if filename.startswith(".") or filename.endswith(".pyc") or path.is_symlink():
                continue
            members.append((f"images/{path.relative_to(images).as_posix()}", path))
    return sorted(members)


TAG_LENGTH = 12
SOURCE_FILES = frozenset({"images/workvm.yaml", NO_AUTO_UPDATES_CHECK})
SOURCE_DIR = "images/workvm/"
SOURCE_PINS = (
    "node",
    "node_tarball_url",
    "node_tarball_sha256",
    "node24",
    "node24_tarball_url",
    "node24_tarball_sha256",
    "postgresql",
    "rust",
    "rustup_init_url",
    "rustup_init_sha256",
)
"""The pins of `images/versions.json` that `images/workvm/provision.sh` reads (`$(version ...)`)."""
_TAG_RE = re.compile(rf"wimg-[0-9]{{8}}-([0-9a-f]{{{TAG_LENGTH}}})$")
CURRENT, OUTDATED, MISSING = "current", "outdated", "missing"


def source_tag(images: Path) -> str:
    """The source tag of a work image built from the `images/` tree `images` (module docstring)."""
    lines = [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}\n"
        for name, path in bundle_members(images)
        if name in SOURCE_FILES or name.startswith(SOURCE_DIR)
    ]
    versions = json.loads((images / "versions.json").read_text(encoding="utf-8"))
    pins = json.dumps({key: versions.get(key) for key in SOURCE_PINS}, sort_keys=True)
    lines.append(f"{hashlib.sha256(pins.encode()).hexdigest()}  images/versions.json#pins\n")
    return hashlib.sha256("".join(sorted(lines)).encode()).hexdigest()[:TAG_LENGTH]


def tag_of(name: str) -> str | None:
    """The source tag in an image's name; None for a name without one."""
    found = _TAG_RE.search(name)
    return found.group(1) if found else None


BASE_PREFIX = "wbase-"


def base_suffix(name: str) -> str:
    """The name (without the Lima prefix) of a slot's clone base of the image `name` (`service.Bases`), which the
    daemon deletes with the slot's last VM (`WorkVms._end_bases`) and once the image is `retired`
    (`WorkVms._delete_orphans`)."""
    return BASE_PREFIX + hashlib.sha256(name.encode()).hexdigest()[:8]


def freshness(tag: str, ready: str | None) -> str:
    """`current`, `outdated` or `missing` for the `ready` image against the runner's own source tag."""
    if ready is None:
        return MISSING
    return CURRENT if tag_of(ready) == tag else OUTDATED


def own_tag(template: Path) -> str | None:
    """The source tag of the runner's own `images/` tree (the template's directory); None when it cannot be read."""
    try:
        return source_tag(template.resolve().parent)
    except (OSError, ValueError):
        return None


def write_bundle(images: Path, target: Path) -> None:
    """The bundle tar of `images/` (root-owned entries, mode 0755 for executables, else 0644)."""
    with tarfile.open(target, "w", format=tarfile.PAX_FORMAT) as archive:
        for name, path in bundle_members(images):
            data = path.read_bytes()
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), int(path.stat().st_mtime)
            info.mode = 0o755 if os.access(path, os.X_OK) else 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            archive.addfile(info, io.BytesIO(data))


def copy_sparse(source: Path, target: Path) -> None:
    """Copy `source` to `target` (created, never followed), leaving holes where `source` has zero blocks."""
    zero = bytes(CHUNK)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with source.open("rb") as reader, os.fdopen(descriptor, "wb") as writer:
        while chunk := reader.read(CHUNK):
            if chunk == zero[: len(chunk)]:
                writer.seek(len(chunk), os.SEEK_CUR)
            else:
                writer.write(chunk)
        writer.truncate()


@dataclass(frozen=True)
class Built:
    name: str
    seconds: float
    export: Path | None


@dataclass
class Builder:
    """One work image build with all collaborators injected (see the module docstring)."""

    lima: Lima
    template: Path
    scratch: Path
    register: Register
    export_dir: Path | None = None
    announce: Announce = field(default=lambda _name, _fields: None)
    log: Callable[[str], None] = field(default=lambda _text: None)
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    token_hex: Callable[[int], str] = secrets.token_hex
    copy_disk: Callable[[Path, Path], None] = copy_sparse

    @contextlib.contextmanager
    def _step(self, step: str, name: str) -> Iterator[None]:
        start = self.clock()
        try:
            yield
        except BaseException as exc:
            fields: dict[str, str | int | bool] = {"step": step, "name": name}
            if isinstance(exc, OSError) and isinstance(exc.filename, str):
                fields["path"] = exc.filename
            self.announce("workvm.image.failed", fields)
            if isinstance(exc, LimaError) and exc.detail:
                self.log(f"workvm image step {step}: limactl {exc.operation} exit {exc.returncode}\n{exc.detail}\n")
            if isinstance(exc, OSError):
                raise RunnerError("workvm_image_failed", step) from exc
            raise
        self.announce("workvm.image", {"step": step, "name": name, "seconds": f"{self.clock() - start:.3f}"})

    @property
    def images(self) -> Path:
        """The `images/` tree of the template (a configured template brings its own provisioning)."""
        return self.template.resolve().parent

    def _root(self, name: str, script: str, *args: str) -> None:
        self.lima.shell(name, ["sudo", "sh", "-c", script, "sh", *args])

    def build(self, suffix: str | None = None) -> Built:
        if suffix is not None and not _NAME_RE.fullmatch(suffix):
            raise RunnerError("usage", "name")
        if not (self.images / "workvm" / "provision.sh").is_file():
            raise RunnerError("workvm_image_source_missing")
        if self.export_dir is not None and not self.export_dir.is_dir():
            raise RunnerError("workvm_not_installed", "images")
        started = self.clock()
        self.lima.check_version()
        final = self.lima.name(f"wimg-{suffix or f'{self.now():%Y%m%d}-{source_tag(self.images)}'}")
        export = None if self.export_dir is None else self.export_dir / f"{final}.img"
        if self.lima.get(final) is not None or (export is not None and export.exists()):
            raise RunnerError("workvm_image_exists")
        build = self.lima.name(f"wimg-build-{self.token_hex(4)}")
        current = build
        try:
            self._provision(build)
            with self._step("stop", build):
                self.lima.stop(build)
                self._clear_socket_dir(build)
            with self._step("rename", build):
                self.lima.rename(build, final)
                current = final
            if export is not None:
                with self._step("export", final):
                    self._export(final, export)
            with self._step("register", final):
                self.register(final, self.now())
        except BaseException:
            with contextlib.suppress(LimaError):
                self.lima.delete(current)
            if export is not None:
                for leftover in (_part(export), export):
                    with contextlib.suppress(OSError):
                        leftover.unlink(missing_ok=True)
            raise
        if export is not None:
            drop_exported(self.lima, final, export, self.announce)
        return Built(name=final, seconds=round(self.clock() - started, 3), export=export)

    def _provision(self, name: str) -> None:
        with self._step("create", name):
            self.lima.create(name, str(self.template))
        with self._step("start", name):
            self.lima.start(name)
        with self._step("bundle", name):
            bundle = self.scratch / f"workvm-bundle-{self.token_hex(4)}.tar"
            try:
                write_bundle(self.images, bundle)
                self.lima.copy_to(str(bundle), name, GUEST_BUNDLE)
            finally:
                bundle.unlink(missing_ok=True)
            self._root(
                name,
                'rm -rf "$1" && mkdir -m 0700 "$1" && tar -xf "$2" -C "$1" --no-same-owner && rm -f "$2"',
                GUEST_BUNDLE_DIR,
                GUEST_BUNDLE,
            )
        with self._step("provision", name):
            self.lima.shell(name, ["sudo", "bash", f"{GUEST_BUNDLE_DIR}/{PROVISION}"], timeout=PROVISION_TIMEOUT_S)
        with self._step("reboot", name):  # the smoke test sees what a clone sees at boot (HOT-61: udev rules)
            self.lima.stop(name)
            self.lima.start(name)
        with self._step("smoke", name):
            self.lima.shell(name, ["sudo", "sh", "-c", SMOKE_SCRIPT], timeout=SMOKE_TIMEOUT_S)
        with self._step("seal", name):
            self._root(name, 'rm -rf "$1" && sync', GUEST_BUNDLE_DIR)

    def _export(self, name: str, export: Path) -> None:
        """Copy the stopped instance's writable disk to `export` (0644, through a hidden partial file)."""
        instance = self.lima.get(name)
        if instance is None:
            raise RunnerError("workvm_image_failed", "export")
        part = _part(export)
        part.unlink(missing_ok=True)
        self.copy_disk(Path(disk_path(instance.dir)), part)
        part.chmod(0o644)
        part.replace(export)

    def _clear_socket_dir(self, name: str) -> None:
        """Remove the empty mode-000 `<instance dir>/sock` Lima leaves behind (see `golden.Builder`)."""
        instance = self.lima.get(name)
        if instance is None:
            raise RunnerError("workvm_image_failed", "stop")
        directory = Path(instance.dir) / "sock"
        if directory.is_dir() and not directory.is_symlink():
            directory.chmod(0o700)
            shutil.rmtree(directory)


def drop_exported(lima: Lima, name: str, export: Path, announce: Announce) -> None:
    """Delete the build instance of an image whose disk is exported: the slots clone from the exported disk alone
    (`service.Bases`), so the instance is a second copy of it. Never without that disk; a failure is announced
    (`workvm.image.instance_kept`) and the next build tries again (`retire_superseded`)."""
    if not export.is_file():
        return
    try:
        if lima.owns(name):
            lima.delete(name)
    except LimaError:
        announce("workvm.image.instance_kept", {"name": name})


def _part(export: Path) -> Path:
    return export.with_name(f".{export.name}.part")


def register_ready(dsn: str, name: str, at: datetime) -> None:
    """Record `name` as a `ready` work image in the runner store."""

    async def main() -> None:
        db = await open_pool(dsn, min_size=1, max_size=1)
        try:
            await records.set_image(db, name, "ready", at)
        finally:
            await db.close()

    asyncio.run(main())


@dataclass(frozen=True)
class Image:
    name: str
    state: str
    built_at: datetime


def list_images(dsn: str) -> list[Image]:
    """The registered work images, oldest first."""
    with golden.connect(dsn) as conn:
        rows = conn.execute("SELECT name, state, built_at FROM runner.workvm_image ORDER BY built_at, name").fetchall()
    return [Image(name=row["name"], state=row["state"], built_at=row["built_at"]) for row in rows]


KEEP_READY = 1
"""Ready work images kept after a build: the new one alone. The boot image is the only thing of the work VMs a device
holds before a start (KONZEPT E-96), once. A start whose base or clone fails because its image was retired
meanwhile is made once more, from the new one, except for an entry of the warm pool (`WorkVms._replaced`)."""


def retire_superseded(
    dsn: str, lima: Lima, export_dir: Path | None, announce: Announce = lambda _name, _fields: None
) -> list[str]:
    """Retire every `ready` work image older than the `KEEP_READY` newest (HOT-60 review): the root maintenance builds
    one per change of the image's sources, and each kept its instance in the runner's Lima home and its exported disk.
    Per image the instance is deleted, the exported disk and the template an earlier version of the runner kept beside
    it (`<export_dir>/<name>.img`, `.yaml`) are removed, and its record becomes `retired`. A VM is a clone of its own
    and keeps running. An image that cannot be removed stays `ready` and is tried again after the next build
    (`workvm.image.retire_failed name=<name>`). Returns the retired names, oldest first."""
    newest_first = sorted(
        (row for row in list_images(dsn) if row.state == "ready"),
        key=lambda row: (row.built_at, row.name),
        reverse=True,
    )
    if export_dir is not None:  # the build instances an earlier version kept beside the exported disks
        for row in newest_first[:KEEP_READY]:
            drop_exported(lima, row.name, export_dir / f"{row.name}.img", announce)
    retired: list[str] = []
    for row in reversed(newest_first[KEEP_READY:]):
        try:
            if lima.owns(row.name):
                lima.delete(row.name)
            if export_dir is not None:
                for suffix in (".img", ".yaml"):
                    (export_dir / f"{row.name}{suffix}").unlink(missing_ok=True)
        except (LimaError, OSError):
            announce("workvm.image.retire_failed", {"name": row.name})
            continue
        with golden.connect(dsn) as conn:
            conn.execute("UPDATE runner.workvm_image SET state = 'retired' WHERE name = %s", (row.name,))
        announce("workvm.image.retired", {"name": row.name})
        retired.append(row.name)
    return retired
