"""Build of the runner package of an own device (ADR-074 section 1).

`python -m agent_runner.install.build (--checkout DIR | --source DIR --commit-time SECONDS) --commit REF --hub URL
--root-key KEY --release-key-file FILE --work DIR --out DIR [--sign-identity ID] [--installer-identity ID] [--notarized]
[--expires-days N] [--feed-only]`

With `--feed-only` nothing is built: only step 7 runs again, over the package and `release.json` that a build of the
same commit left in `--out` (after `xcrun stapler staple`, which changes the package's bytes; `feed_only`).

Everything comes from one commit (`git archive`) and its lock (`scripts/macos-package/lock.json`,
`scripts/macos-package/requirements.lock`):

1. the version is the commit time in UTC (`YYYY.MM.DD.HHMM`);
2. the pinned inputs are downloaded into `<work>/cache` and checked by SHA-256 (a cached file that matches is reused);
3. the payload is staged: the relocatable CPython (`python/`), the runner's dependencies installed into it with
   `pip --require-hashes` and the packages `agent_runner` and `agent_cli` copied into its `site-packages`, Lima
   (`lima/`, without its agents for macOS guests: own devices run Linux guests only), PostgreSQL (`postgresql/`),
   the golden's sources (`golden-src/`: `images/`, `src/agent_guest/`, `contracts/`) and the launchers in `libexec/`;
4. modes and times are normalised (0755 for executables and directories, 0644 for the rest, the commit time
   everywhere) and the interpreter's whole library is compiled with unchecked hashes (no time stamps; the launcher
   runs `python -I -B`, so nothing is ever written into the payload), each file in a fresh interpreter that reads no
   byte code (`compile_python`), so two builds of one commit stage the same tree;
5. with `--sign-identity` every Mach-O file is signed with the hardened runtime and a time stamp (entitlements from
   `scripts/macos-package/entitlements/`), **before** the manifest is written; a Mach-O file inside an archive
   (`.gz`, `.zip`, `.whl`, `.tar*`, found by content) cannot be signed there and refuses the build
   (`build_failed` `sign_missing`, the log names each `sign_missing path=…`), since notarisation rejects it;
6. `release.json` (every file's SHA-256, the pinned Claude Code download and the pinned builds of the second agent
   program, `codex-<system>-<arch>`, which the installation downloads itself) is written and signed with the release
   key; `pkgbuild` makes the package (signed with `--installer-identity` when given), whose `postinstall` runs the
   root helper;
   the release key must already be listed in the payload's `release_keys.py`; `--trust-build-key` adds the build's
   own key instead (test builds, never a release);
7. `latest.json` names the package and its digest, is signed and expires after `--expires-days` (at most 120).

Outputs in `--out`: the package, `release.json`, `latest.json` and `latest.json.sig`. The private release key is read
from a file (base64url of the 32-byte Ed25519 seed) and never written anywhere.
"""

from __future__ import annotations

import argparse
import ast
import bz2
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import sys
import tarfile
import zipfile
import zlib
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.install import release
from agent_runner.install.layout import PACKAGE_ID, Layout
from agent_runner.install.system import Fetcher, Runner, fetch_url, run_argv

LOCK = "scripts/macos-package/lock.json"
REQUIREMENTS = "scripts/macos-package/requirements.lock"
ENTITLEMENTS = "scripts/macos-package/entitlements"
VERSIONS = "images/versions.json"
PROGRAM_LOCK = "codex"
"""The second agent program in the lock and in `images/versions.json` (the golden's pin); its `fetch` entries are
`codex-<system>-<arch>` (`install.hosttools.ensure_program`)."""
PROGRAM_BUILD_RE = re.compile(r"^[a-z]+-(?:arm64|x86-64)$")
"""A build of the lock (`install.hosttools.device_build`); it becomes part of a `fetch` name, which has no `_`."""
GOLDEN_PARTS = ("images", "src/agent_guest", "contracts", "src/agent_platform", "src/agent_runner", "src/agent_cli")
"""The golden's sources an own device builds its image from (`vm/golden.py`): the guest, its contracts and the main
orchestrator's agent tool with what it imports (05-runner.md section 17.4)."""
PACKAGES = ("agent_runner", "agent_cli", "agent_guest")
"""The runner imports parts of the guest (`agent_guest.profiler`, `contract_version` and `sandbox`)."""
LIBRARY = "python/lib/python3.12"
SITE = LIBRARY + "/site-packages"
MIN_MACOS = "14.0"
KEYS_LINE = re.compile(r"^KEYS: tuple\[str, \.\.\.\] = (\(.*\))$", re.MULTILINE)
SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
MAX_INPUT = 1024**3
PYC_TAG = "cpython-312"
# Where the compiling interpreter would look for byte code: nothing can ever exist below /dev/null, so it reads none.
NO_PYCACHE = "/dev/null"
# Compiles one file (argv: source, target, installed path) exactly as `py_compile` does with unchecked hashes; it
# imports nothing beyond the interpreter's start (built-in and frozen modules, `encodings`, `importlib`).
ENV = "/usr/bin/env"
COMPILE_ONE = """import _imp, os, sys
from importlib import _bootstrap_external as bootstrap
source, target, installed = sys.argv[1:]
with open(source, "rb") as handle:
    data = handle.read()
code = compile(data, installed, "exec", dont_inherit=True)
os.makedirs(os.path.dirname(target), exist_ok=True)
pyc = bootstrap._code_to_hash_pyc(code, _imp.source_hash(bootstrap._RAW_MAGIC_NUMBER, data), False)
bootstrap._write_atomic(target, pyc, 0o644)
"""
# The agents Lima runs inside macOS guests (Mach-O in gzip); own devices run Linux guests only (HOT-20).
MACOS_GUEST_AGENTS = "share/lima/lima-guestagent.Darwin-*"
# Archives looked into for Mach-O files: zip (also wheels and jars), gzip, xz, bzip2 and tar (`ustar` at 257).
ZIP = b"PK\x03\x04"
STREAMS: tuple[tuple[bytes, Callable[[bytes], bytes]], ...] = (
    (b"\x1f\x8b", gzip.decompress),
    (b"\xfd7zXZ\x00", lzma.decompress),
    (b"BZh", bz2.decompress),
)
TAR_MAGIC = (257, b"ustar")
# What reading a damaged or unsupported archive raises (ValueError: a truncated stream; RuntimeError: an encrypted
# zip member; NotImplementedError: an unsupported zip method).
UNREADABLE = (
    OSError,
    EOFError,
    ValueError,
    RuntimeError,
    NotImplementedError,
    zlib.error,
    lzma.LZMAError,
    zipfile.BadZipFile,
    tarfile.TarError,
)
HEAD = 262
MACHO = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf", b"\xbe\xba\xfe\xca")
LAUNCHER = """#!/bin/sh
# Runs a module of the payload's interpreter, isolated from the caller's Python settings (ADR-074 section 3).
here=$(cd "$(dirname "$0")/.." && pwd -P)
exec "$here/python/bin/python3" -I -B -m "$@"
"""
ROOT_HELPER = """#!/bin/sh
# The privileged helper of the runner package (ADR-074 section 3); only root runs it.
exec "$(dirname "$0")/dfx-agent-runner" agent_runner.install.root "$@"
"""
POSTINSTALL = """#!/bin/sh
# postinstall of the runner package (ADR-074 section 3): everything that needs root happens in the root helper.
exec "{payload}/libexec/root-helper" postinstall --version "{version}"
"""


@dataclass(frozen=True)
class Options:
    """`checkout` is a git repository whose `commit` is exported; or `source` is the commit's tree already exported
    (a test device without the repository's history), with `commit` the full SHA-1 and `commit_time` its UNIX time."""

    checkout: Path
    commit: str
    hub: str
    root_key: str
    release_key: bytes
    work: Path
    out: Path
    sign_identity: str | None = None
    installer_identity: str | None = None
    notarized: bool = False
    expires_days: int = 90
    source: Path | None = None
    commit_time: int | None = None
    trust_build_key: bool = False
    feed_only: bool = False


@dataclass
class Tools:
    run: Runner = run_argv
    fetch: Fetcher = fetch_url
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    log: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Result:
    version: str
    package: Path
    package_sha256: str
    manifest_sha256: str


def _must(tools: Tools, argv: Sequence[str], step: str) -> str:
    done = tools.run(argv)
    if done.returncode != 0:
        raise RunnerError("build_failed", step)
    return done.stdout


def version_of(tools: Tools, options: Options) -> tuple[str, int]:
    """The release version and the commit time (UNIX seconds) of the commit."""
    text = _must(tools, ["git", "-C", str(options.checkout), "show", "-s", "--format=%H %ct", options.commit], "git")
    parts = text.split()
    if len(parts) != 2 or not parts[1].isdigit() or release.COMMIT_RE.fullmatch(parts[0]) is None:
        raise RunnerError("build_failed", "git")
    seconds = int(parts[1])
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y.%m.%d.%H%M"), seconds


def full_commit(tools: Tools, options: Options) -> str:
    return _must(tools, ["git", "-C", str(options.checkout), "rev-parse", options.commit + "^{commit}"], "git").strip()


def export(tools: Tools, options: Options, target: Path) -> None:
    """The commit's tree in `target` (`git archive`, extracted with the data filter)."""
    archive = options.work / "source.tar"
    _must(tools, ["git", "-C", str(options.checkout), "archive", "-o", str(archive), options.commit], "git")
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    with tarfile.open(archive) as handle:
        handle.extractall(target, filter="data")
    archive.unlink()


def read_lock(source: Path) -> dict[str, Any]:
    try:
        lock = json.loads((source / LOCK).read_text(encoding="utf-8"))
        versions = json.loads((source / VERSIONS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RunnerError("build_failed", "lock") from None
    names = ("python", "lima", "postgresql", "claude_code")
    if not isinstance(lock, dict) or lock.get("v") != 1 or not all(isinstance(lock.get(n), dict) for n in names):
        raise RunnerError("build_failed", "lock")
    for name in names:
        item = lock[name]
        if (
            not str(item.get("url", "")).startswith("https://")
            or release.DIGEST_RE.fullmatch(str(item.get("sha256", ""))) is None
        ):
            raise RunnerError("build_failed", "lock")
    if lock["claude_code"].get("version") != versions.get("claude_code"):
        raise RunnerError("build_failed", "claude_pin")
    program_builds(lock, versions)
    return lock


def program_builds(lock: dict[str, Any], versions: dict[str, Any]) -> dict[str, dict[str, str]]:
    """The second agent program's builds of the lock (`PROGRAM_LOCK`: `{version, <system>-<arch>: {url, sha256}}`,
    at least one; `install.hosttools.ensure_program`): `build_failed` `lock` when malformed, `codex_pin` when its
    version is not the golden's pin (`images/versions.json` `codex`)."""
    program = lock.get(PROGRAM_LOCK)
    builds = {name: item for name, item in program.items() if name != "version"} if isinstance(program, dict) else {}
    if not builds or not all(
        PROGRAM_BUILD_RE.fullmatch(name) is not None
        and isinstance(item, dict)
        and str(item.get("url", "")).startswith("https://")
        and release.DIGEST_RE.fullmatch(str(item.get("sha256", ""))) is not None
        for name, item in builds.items()
    ):
        raise RunnerError("build_failed", "lock")
    assert isinstance(program, dict)
    if program.get("version") != versions.get(PROGRAM_LOCK):
        raise RunnerError("build_failed", "codex_pin")
    return {name: {"url": str(item["url"]), "sha256": str(item["sha256"])} for name, item in sorted(builds.items())}


def fetch_input(tools: Tools, cache: Path, name: str, item: dict[str, Any]) -> Path:
    """The pinned input `name` in the cache, downloaded when missing or different; `build_failed` on a digest error."""
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{name}-{item['sha256'][:16]}"
    if path.is_file() and release.sha256_file(path) == item["sha256"]:
        return path
    data = tools.fetch(str(item["url"]), MAX_INPUT)
    if hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise RunnerError("build_failed", f"digest_{name}")
    path.write_bytes(data)
    return path


def _extract_tar(archive: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as handle:
        handle.extractall(target, filter="data")


def stage_postgresql(jar: Path, target: Path) -> None:
    """The binaries inside the pinned jar (`postgres-darwin-arm_64.txz`)."""
    with zipfile.ZipFile(jar) as archive:
        inner = [name for name in archive.namelist() if name.endswith(".txz")]
        if len(inner) != 1:
            raise RunnerError("build_failed", "postgresql")
        data = archive.read(inner[0])
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as handle:
        handle.extractall(target, filter="data")


def drop_scripts(folder: Path, stage_root: Path, site: Path) -> list[str]:
    """Remove the console scripts pip wrote (their first line names the build directory; nothing runs them) and
    their lines in the `RECORD` files of `site`."""
    marker = b"#!" + str(stage_root).encode() + b"/"
    removed: list[str] = []
    for path in sorted(folder.iterdir()):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as handle:
                head = handle.read(len(marker))
            if head == marker:
                path.unlink()
                removed.append(path.name)
    suffixes = tuple(f"/bin/{name}," for name in removed)
    for record in sorted(site.glob("*.dist-info/RECORD")):
        lines = record.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [line for line in lines if not line.startswith("../") or not any(s in line for s in suffixes)]
        record.write_text("".join(kept), encoding="utf-8")
    return removed


def stage(tools: Tools, options: Options, source: Path, lock: dict[str, Any], target: Path, *, version: str) -> None:
    cache = options.work / "cache"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    _extract_tar(fetch_input(tools, cache, "python", lock["python"]), target)
    python = target / "python/bin/python3"
    if not python.is_file():
        raise RunnerError("build_failed", "python")
    pip = [str(python), "-I", "-B", "-m", "pip", "install", "--disable-pip-version-check", "--no-compile"]
    _must(tools, [*pip, "--require-hashes", "--only-binary=:all:", "-r", str(source / REQUIREMENTS)], "pip")
    site = target / SITE
    for package in PACKAGES:
        shutil.copytree(source / "src" / package, site / package, ignore=SKIP)
    drop_scripts(target / "python/bin", target, site)
    _extract_tar(fetch_input(tools, cache, "lima", lock["lima"]), target / "lima")
    for agent in sorted((target / "lima").glob(MACOS_GUEST_AGENTS)):
        agent.unlink()
    stage_postgresql(fetch_input(tools, cache, "postgresql", lock["postgresql"]), target / "postgresql")
    for part in GOLDEN_PARTS:
        shutil.copytree(source / part, target / "golden-src" / part, ignore=SKIP)
    libexec = target / "libexec"
    libexec.mkdir()
    (libexec / "dfx-agent-runner").write_text(LAUNCHER, encoding="utf-8")
    (libexec / "root-helper").write_text(ROOT_HELPER, encoding="utf-8")
    for name in ("dfx-agent-runner", "root-helper"):
        (libexec / name).chmod(0o755)


def python_sources(library: Path) -> list[Path]:
    """Every `.py` file below `library` in a fixed order, as `compileall` finds them (no `__pycache__`, no linked
    directories, nothing that is not a file or a link to one)."""
    found: list[Path] = []
    for directory, dirnames, filenames in os.walk(library):
        dirnames[:] = sorted(name for name in dirnames if name != "__pycache__")
        files = (Path(directory) / name for name in sorted(filenames) if name.endswith(".py"))
        found += [path for path in files if path.is_file()]
    return found


def compile_python(tools: Tools, tree: Path, version: str) -> None:
    """Byte code of the whole interpreter library with unchecked hashes (no time stamps, so it stays valid after
    `normalise`) and the installed path as its source path; existing files of the interpreter's own archive are
    replaced.

    Every file is compiled by its own fresh interpreter (`-I -S -B`, byte code looked up below `NO_PYCACHE`, so it
    reads none and only runs built-in, frozen and source modules of this tree), with an empty environment and UTF-8
    mode (the locale would otherwise choose the codec modules imported at start). Byte code depends on the state of
    the compiling process: the parser interns every identifier for the life of the process, and a code object
    rebuilds a constant `frozenset` when one of its strings equals an already interned one, which decides whether
    `marshal` shares it (`FLAG_REF`). With one process for many files (`compileall -j`) that state is whatever the
    process compiled before; here it is the same for every build, whatever the cores, order, directory or time.
    Files that do not compile are logged (`pyc_failed`) and fail the build."""
    library = tree / LIBRARY
    final = Layout().version_dir(version) / LIBRARY
    python = str(tree / "python/bin/python3")

    def one(source: Path) -> str | None:
        target = source.parent / "__pycache__" / f"{source.stem}.{PYC_TAG}.pyc"
        installed = final / source.relative_to(library)
        argv = [ENV, "-i", python, "-I", "-S", "-B", "-X", "utf8", "-X", f"pycache_prefix={NO_PYCACHE}"]
        done = tools.run([*argv, "-c", COMPILE_ONE, str(source), str(target), str(installed)])
        return None if done.returncode == 0 else str(source.relative_to(library))

    with ThreadPoolExecutor(max_workers=os.cpu_count()) as pool:
        failed = [name for name in pool.map(one, python_sources(library)) if name is not None]
    if failed:
        tools.log += [f"pyc_failed {name}" for name in failed]
        raise RunnerError("build_failed", "pyc")


def normalise(tree: Path, seconds: int) -> None:
    """Modes 0755/0644 and the commit time on every entry (links keep their own mode)."""
    for directory, dirnames, filenames in os.walk(tree, topdown=False):
        base = Path(directory)
        for name in [*filenames, *dirnames]:
            path = base / name
            if path.is_symlink():
                os.utime(path, (seconds, seconds), follow_symlinks=False)
                continue
            executable = path.is_dir() or path.stat().st_mode & 0o111
            path.chmod(0o755 if executable else 0o644)
            os.utime(path, (seconds, seconds))
    tree.chmod(0o755)
    os.utime(tree, (seconds, seconds))


def macho_files(tree: Path) -> list[Path]:
    found: list[Path] = []
    for directory, _dirnames, filenames in os.walk(tree):
        for name in sorted(filenames):
            path = Path(directory) / name
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as handle:
                if handle.read(4) in MACHO:
                    found.append(path)
    return sorted(found)


def _is_archive(head: bytes) -> bool:
    start, magic = TAR_MAGIC
    return head.startswith(ZIP) or any(head.startswith(m) for m, _ in STREAMS) or head[start : start + 5] == magic


def _members(name: str, data: bytes) -> list[tuple[str, bytes]]:
    """The regular files of the archive `data` (`name/member`); a compressed stream that is no tar is one member
    named like the archive without its suffix. Data that does not read as its archive holds no member."""
    try:
        return _read_members(name, data)
    except UNREADABLE:
        return []


def _read_members(name: str, data: bytes) -> list[tuple[str, bytes]]:
    if data.startswith(ZIP):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return [(f"{name}/{i.filename}", archive.read(i)) for i in archive.infolist() if not i.is_dir()]
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
            found: list[tuple[str, bytes]] = []
            for info in archive.getmembers():
                handle = archive.extractfile(info) if info.isfile() else None
                if handle is not None:
                    found.append((f"{name}/{info.name}", handle.read()))
            return found
    except tarfile.ReadError:
        pass  # no tar: a compressed stream of one file, or no archive after all
    for magic, decompress in STREAMS:
        if data.startswith(magic):
            return [(f"{name}/{Path(name).stem}", decompress(data))]
    return []


def archived_macho(tree: Path) -> list[str]:
    """Mach-O files inside archives below `tree` (nested archives included), as `archive/member` paths relative to
    `tree`; `codesign` cannot sign them in place. One archive of the tree is held in memory at a time."""
    found: list[str] = []
    for directory, _dirnames, filenames in os.walk(tree):
        for name in sorted(filenames):
            path = Path(directory) / name
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as handle:
                head = handle.read(HEAD)
            if _is_archive(head):
                found += _archived_macho(path.relative_to(tree).as_posix(), path.read_bytes())
    return sorted(found)


def _archived_macho(name: str, data: bytes) -> list[str]:
    found: list[str] = []
    for member, content in _members(name, data):
        if content[:4] in MACHO:
            found.append(member)
        elif _is_archive(content[:HEAD]):
            found += _archived_macho(member, content)
    return found


def refuse_archived_macho(tools: Tools, options: Options, tree: Path) -> None:
    """A signed build stops when a Mach-O file lies inside an archive: `codesign` cannot sign it in place and
    notarisation rejects it (`build_failed` `sign_missing`, each one logged as `sign_missing path=<archive>/<member>`).
    Without an identity nothing is checked."""
    if options.sign_identity is None:
        return
    archived = archived_macho(tree)
    if archived:
        tools.log += [f"sign_missing path={name}" for name in archived]
        raise RunnerError("build_failed", "sign_missing")


def entitlements_for(source: Path, path: Path) -> Path | None:
    folder = source / ENTITLEMENTS
    if path.name == "limactl":
        return folder / "limactl.plist"
    if path.name.startswith("python3"):
        return folder / "python.plist"
    return None


def codesign(tools: Tools, options: Options, source: Path, tree: Path) -> int:
    """Sign every Mach-O file (hardened runtime, time stamp); returns their number. No identity: nothing. Archived
    Mach-O files were refused before (`refuse_archived_macho`)."""
    if options.sign_identity is None:
        return 0
    files = macho_files(tree)
    for path in files:
        argv = ["codesign", "--force", "--options", "runtime", "--timestamp", "--sign", options.sign_identity]
        entitlements = entitlements_for(source, path)
        if entitlements is not None:
            argv += ["--entitlements", str(entitlements)]
        _must(tools, [*argv, str(path)], "codesign")
    return len(files)


def write_manifest(options: Options, tree: Path, version: str, commit: str, lock: dict[str, Any]) -> bytes:
    claude = lock["claude_code"]
    program = lock[PROGRAM_LOCK]
    builds = tuple(
        release.Fetch(f"{PROGRAM_LOCK}-{name}", str(item["url"]), str(item["sha256"]))
        for name, item in sorted(program.items())
        if name != "version"
    )
    manifest = release.Manifest(
        version=version,
        commit=commit,
        hub=options.hub,
        platform_root_key=options.root_key,
        files=release.tree_entries(tree),
        fetch=(release.Fetch("claude-code", str(claude["url"]), str(claude["sha256"])), *builds),
    )
    data = release.canonical(manifest.document())
    release.manifest_from(json.loads(data))
    (tree / release.MANIFEST).write_bytes(data)
    (tree / (release.MANIFEST + release.SIGNATURE_SUFFIX)).write_text(
        release.sign(data, options.release_key), encoding="ascii"
    )
    return data


def package(tools: Tools, options: Options, tree: Path, version: str, seconds: int) -> Path:
    payload = Layout().version_dir(version)
    scripts = options.work / "scripts"
    if scripts.exists():
        shutil.rmtree(scripts)
    scripts.mkdir(parents=True)
    script = scripts / "postinstall"
    script.write_text(POSTINSTALL.format(payload=payload, version=version), encoding="utf-8")
    script.chmod(0o755)
    normalise(scripts, seconds)
    options.out.mkdir(parents=True, exist_ok=True)
    output = options.out / f"DFX-Agent-Runner-{version}.pkg"
    argv = [
        "pkgbuild",
        "--root",
        str(tree),
        "--identifier",
        PACKAGE_ID,
        "--version",
        version,
        "--install-location",
        str(payload),
        "--scripts",
        str(scripts),
        "--ownership",
        "recommended",
    ]
    if options.installer_identity is not None:
        argv += ["--sign", options.installer_identity, "--timestamp"]
    _must(tools, [*argv, str(output)], "pkgbuild")
    return output


def write_feed(tools: Tools, options: Options, version: str, output: Path, manifest: bytes) -> release.Feed:
    if not 1 <= options.expires_days <= release.FEED_MAX_DAYS:
        raise RunnerError("build_failed", "expires")
    now = tools.now().replace(microsecond=0)
    feed = release.Feed(
        version=version,
        package=output.name,
        package_sha256=release.sha256_file(output),
        manifest_sha256=hashlib.sha256(manifest).hexdigest(),
        min_macos=MIN_MACOS,
        notarized=options.notarized,
        signed_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        expires=(now + timedelta(days=options.expires_days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    data = release.canonical(feed.document())
    release.feed_from(json.loads(data))
    (options.out / release.FEED).write_bytes(data)
    (options.out / (release.FEED + release.SIGNATURE_SUFFIX)).write_text(
        release.sign(data, options.release_key), encoding="ascii"
    )
    (options.out / release.MANIFEST).write_bytes(manifest)
    return feed


def identity(tools: Tools, options: Options) -> tuple[str, str, int]:
    """Commit, version and commit time of the build, from the checkout or from `--commit` and `--commit-time`."""
    if options.source is None:
        commit = full_commit(tools, options)
        version, seconds = version_of(tools, options)
        return commit, version, seconds
    if release.COMMIT_RE.fullmatch(options.commit) is None or options.commit_time is None:
        raise RunnerError("build_failed", "source")
    seconds = options.commit_time
    return options.commit, datetime.fromtimestamp(seconds, UTC).strftime("%Y.%m.%d.%H%M"), seconds


def origin(tools: Tools, options: Options) -> tuple[str, str, int, Path]:
    """Commit, version, commit time and the source tree of the build."""
    commit, version, seconds = identity(tools, options)
    if options.source is not None:
        return commit, version, seconds, options.source
    source = options.work / "source"
    export(tools, options, source)
    return commit, version, seconds, source


def feed_only(options: Options, tools: Tools) -> Result:
    """`--feed-only`: a new signed feed for the package and `release.json` a build of the same commit left in `--out`.
    Stapling the notarisation ticket changes the package's bytes, so the feed is signed after stapling, over the stapled
    file, without building (and so changing) the package again. `release.json` must name the commit, its version and
    `--hub`; the package must be the one of that version."""
    commit, version, _ = identity(tools, options)
    try:
        manifest = (options.out / release.MANIFEST).read_bytes()
        named = release.manifest_from(json.loads(manifest))
    except (OSError, ValueError, TypeError, AttributeError, RunnerError):
        raise RunnerError("build_failed", "feed_only_manifest") from None
    if (named.version, named.commit, named.hub) != (version, commit, options.hub):
        raise RunnerError("build_failed", "feed_only_manifest")
    output = options.out / f"DFX-Agent-Runner-{version}.pkg"
    if not output.is_file():
        raise RunnerError("build_failed", "feed_only_package")
    feed = write_feed(tools, options, version, output, manifest)
    tools.log.append(f"feed version={version} package={output.name} notarized={options.notarized}")
    return Result(version, output, feed.package_sha256, feed.manifest_sha256)


def trust(options: Options, tree: Path) -> None:
    """The release key must be one the payload trusts; `--trust-build-key` adds it (test builds only)."""
    path = tree / SITE / "agent_runner/install" / release.KEYS_MODULE
    text = path.read_text(encoding="utf-8")
    match = KEYS_LINE.search(text)
    if match is None:
        raise RunnerError("build_failed", "release_keys")
    keys = release.keys_from({"keys": list(ast.literal_eval(match.group(1)))})
    own = release.public_key(options.release_key)
    if own in keys:
        return
    if not options.trust_build_key:
        raise RunnerError("build_failed", "release_key_untrusted")
    line = f"KEYS: tuple[str, ...] = {(*keys, own)!r}"
    path.write_text(text[: match.start()] + line + text[match.end() :], encoding="utf-8")


def build(options: Options, tools: Tools) -> Result:
    if options.feed_only:
        return feed_only(options, tools)
    options.work.mkdir(parents=True, exist_ok=True)
    commit, version, seconds, source = origin(tools, options)
    lock = read_lock(source)
    tree = options.work / "stage"
    stage(tools, options, source, lock, tree, version=version)
    trust(options, tree)
    refuse_archived_macho(tools, options, tree)
    normalise(tree, seconds)
    compile_python(tools, tree, version)
    normalise(tree, seconds)
    signed = codesign(tools, options, source, tree)
    manifest = write_manifest(options, tree, version, commit, lock)
    normalise(tree, seconds)
    output = package(tools, options, tree, version, seconds)
    feed = write_feed(tools, options, version, output, manifest)
    tools.log.append(f"build version={version} signed_files={signed} package={output.name}")
    return Result(version, output, feed.package_sha256, feed.manifest_sha256)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise RunnerError("usage")


def parse(argv: Sequence[str]) -> Options:
    parser = _Parser(prog="agent-runner-build", add_help=False)
    for name in ("--commit", "--hub", "--root-key", "--release-key-file", "--work", "--out"):
        parser.add_argument(name, required=True)
    origin_group = parser.add_mutually_exclusive_group(required=True)
    origin_group.add_argument("--checkout")
    origin_group.add_argument("--source")
    parser.add_argument("--commit-time", type=int)
    parser.add_argument("--sign-identity")
    parser.add_argument("--installer-identity")
    parser.add_argument("--notarized", action="store_true")
    parser.add_argument("--trust-build-key", action="store_true")
    parser.add_argument("--feed-only", action="store_true")
    parser.add_argument("--expires-days", type=int, default=90)
    args = parser.parse_args(list(argv))
    try:
        key = b64u_decode(Path(args.release_key_file).read_text(encoding="ascii").strip(), 32)
    except (OSError, UnicodeDecodeError, CryptoError):
        raise RunnerError("build_failed", "release_key") from None
    return Options(
        checkout=Path(args.checkout or "."),
        commit=args.commit,
        hub=args.hub,
        root_key=args.root_key,
        release_key=key,
        work=Path(args.work),
        out=Path(args.out),
        sign_identity=args.sign_identity,
        installer_identity=args.installer_identity,
        notarized=args.notarized,
        expires_days=args.expires_days,
        source=None if args.source is None else Path(args.source),
        commit_time=args.commit_time,
        trust_build_key=args.trust_build_key,
        feed_only=args.feed_only,
    )


def main(argv: Sequence[str] | None = None, tools: Tools | None = None) -> int:
    used = tools or Tools()
    try:
        result = build(parse(sys.argv[1:] if argv is None else argv), used)
    except RunnerError as error:
        sys.stderr.writelines(line + "\n" for line in used.log)
        sys.stdout.write(json.dumps({"ok": False, "error": {"code": error.code, "name": error.name}}) + "\n")
        return 1
    sys.stdout.write(
        json.dumps(
            {
                "ok": True,
                "version": result.version,
                "package": str(result.package),
                "package_sha256": result.package_sha256,
                "manifest_sha256": result.manifest_sha256,
            },
            sort_keys=True,
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
