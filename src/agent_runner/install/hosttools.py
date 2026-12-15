"""The login programs of the host, downloaded at installation (ADR-074 sections 1 and 3; 05-runner.md section 11.2).

The package redistributes neither program. Its signed manifest pins each download (`fetch` entries); the root helper
downloads it, checks the SHA-256, extracts only the one binary (a regular file, no links, no path outside it), installs
it root-owned 0755 in a directory named by the digest below `host/` and points `host/bin/<name>` at it. Older copies
are removed.

- **Claude Code** (`fetch` entry `claude-code`): the npm tarball of the native macOS binary, member `package/claude`,
  into `host/claude-code-<sha12>/claude`, linked as `host/bin/claude` (`LOGIN_ARGV`, the runner's `PATH`).
- **The second agent program** (owner decision of 2026-12-14: its subscription login takes the first program's paths,
  `login.program_login`): the release of the golden's pin (`images/versions.json` `codex`, tag
  `rust-v0.166.0`) built for the device's own system and architecture, one `fetch` entry per build
  (`codex-<system>-<arch>`, for example `codex-darwin-arm64`; `device_build`). The tarball holds one member named
  like the tarball without `.tar.gz` (`codex-aarch64-apple-darwin`); it is installed into `host/codex-<sha12>/codex`
  and linked as `host/bin/codex`, the absolute path of the runner's fixed login command (`config.PROGRAM_LOGIN_ARGV`,
  no device setting), so the login never runs a program of the device's own `PATH`. A device whose build has no entry
  installs nothing (`not_pinned`) and its `agent-runner doctor` fails `program_login_cli` (unless it was stripped:
  without the login browser the check is ok `stripped`).
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import posixpath
import shutil
import tarfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from agent_runner.errors import RunnerError
from agent_runner.install.release import Fetch, Manifest
from agent_runner.install.system import System

NAME = "claude-code"
MEMBER = "package/claude"
MAX_TARBALL = 512 * 1024 * 1024
PREFIX = "claude-code-"
PROGRAM = "codex"
"""The second program's binary, its directory prefix (`codex-<sha12>`) and the prefix of its `fetch` entries."""
PROGRAM_SUFFIX = ".tar.gz"
ARCHITECTURES = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86-64", "amd64": "x86-64"}
"""`platform.machine()` -> the architecture of a `fetch` entry (a `fetch` name has no `_`: `release._FETCH_NAME_RE`)."""
NOT_PINNED, READY, INSTALLED = "not_pinned", "ready", "installed"


@dataclass(frozen=True)
class Tool:
    """One login program of the host: its `fetch` item, the archive member, the directory prefix and the binary."""

    item: Fetch
    member: str
    prefix: str
    binary: str


def _item(manifest: Manifest, name: str = NAME) -> Fetch | None:
    return next((item for item in manifest.fetch if item.name == name), None)


def device_build(system_name: str | None = None, machine: str | None = None) -> str | None:
    """`<system>-<arch>` of this device (`darwin-arm64`), None for an architecture no release is built for."""
    arch = ARCHITECTURES.get((platform.machine() if machine is None else machine).lower())
    name = (platform.system() if system_name is None else system_name).lower()
    return None if arch is None else f"{name}-{arch}"


def program_member(url: str) -> str | None:
    """The member of the second program's release tarball: its file name without `.tar.gz`; None for another URL."""
    name = posixpath.basename(urlsplit(url).path)
    if not name.endswith(PROGRAM_SUFFIX) or name == PROGRAM_SUFFIX:
        return None
    return name[: -len(PROGRAM_SUFFIX)]


def binary_from(tarball: bytes, member: str = MEMBER) -> bytes:
    """The bytes of `member` in a gzip tarball; `RunnerError` when it is missing or not a regular file."""
    try:
        with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
            found = archive.getmember(member)
            handle = archive.extractfile(found) if found.isreg() else None
            if handle is None:
                raise RunnerError("host_tools_invalid", "member")
            return handle.read()
    except (KeyError, tarfile.TarError, OSError, EOFError, zlib.error):
        raise RunnerError("host_tools_invalid", "archive") from None


def _install(system: System, tool: Tool, link: Path) -> str:
    """Install `tool` when it is missing (module docstring); `ready` or `installed`."""
    host = system.layout.host_tools
    target = host / f"{tool.prefix}{tool.item.sha256[:12]}"
    binary = target / tool.binary
    if binary.is_file() and link.is_symlink() and os.readlink(link) == str(binary):
        return READY
    tarball = system.fetch(tool.item.url, MAX_TARBALL)
    if hashlib.sha256(tarball).hexdigest() != tool.item.sha256:
        raise RunnerError("host_tools_invalid", "digest")
    content = binary_from(tarball, tool.member)
    target.mkdir(mode=0o755, parents=True, exist_ok=True)
    temporary = target / f".{tool.binary}.tmp"
    temporary.write_bytes(content)
    temporary.chmod(0o755)
    os.replace(temporary, binary)
    link.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    fresh = link.with_name(f".{tool.binary}.link")
    fresh.unlink(missing_ok=True)
    fresh.symlink_to(binary)
    os.replace(fresh, link)
    for old in host.iterdir():
        if old.name.startswith(tool.prefix) and old != target:
            shutil.rmtree(old)
    return INSTALLED


def ensure_claude(system: System, manifest: Manifest) -> str:
    """Install the pinned Claude Code for the host when it is missing; `ready`, `installed` or `not_pinned`."""
    item = _item(manifest)
    if item is None:
        return NOT_PINNED
    return _install(system, Tool(item, MEMBER, PREFIX, "claude"), system.layout.claude_bin() / "claude")


def ensure_program(system: System, manifest: Manifest, build: str | None = None) -> str:
    """Install the second program's pinned build of this device (`device_build`, or `build`) when it is missing;
    `ready`, `installed` or `not_pinned`. An entry whose URL names no member is `host_tools_invalid` `member`."""
    found = device_build() if build is None else build
    item = None if found is None else _item(manifest, f"{PROGRAM}-{found}")
    if item is None:
        return NOT_PINNED
    member = program_member(item.url)
    if member is None:
        raise RunnerError("host_tools_invalid", "member")
    return _install(system, Tool(item, member, f"{PROGRAM}-", PROGRAM), system.layout.program_login())


def combined(*states: str) -> str:
    """One state of several tools: `installed` when any was installed, else `ready` when any is pinned."""
    pinned = [state for state in states if state != NOT_PINNED]
    if not pinned:
        return NOT_PINNED
    return INSTALLED if INSTALLED in pinned else READY


def ensure(system: System, manifest: Manifest, build: str | None = None) -> str:
    """Install every pinned login program of the host when it is missing (module docstring); `ready`, `installed` or
    `not_pinned`."""
    return combined(ensure_claude(system, manifest), ensure_program(system, manifest, build))
