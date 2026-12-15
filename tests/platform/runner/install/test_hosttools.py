"""U-RUN-install-hosttools: the login programs for the host, downloaded at installation (ADR-074 sections 1 and 3):
only the pinned tarball with the right SHA-256, only the regular file `package/claude`, installed 0755 under
`host/claude-code-<sha12>/` with `host/bin/claude` pointing at it, older copies removed, idempotent; and the second
agent program (owner decision of 2026-12-14) the same way, only the build of the device's own architecture, into
`host/codex-<sha12>/codex` with `host/bin/codex`, the absolute path of the runner's fixed login command
(`config.PROGRAM_LOGIN_ARGV`)."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import tarfile
from pathlib import Path

import pytest

from agent_runner.install import hosttools
from agent_runner.install.release import Fetch, Manifest

from .conftest import COMMIT, HUB, ROOT_KEY, VERSION, Kit, refused

URL = "https://registry.npmjs.org/@anthropic-ai/claude-code-darwin-arm64/-/claude-code-darwin-arm64-2.1.330.tgz"
BINARY = b"\xcf\xfa\xed\xfe claude binary"


def tarball(members: list[tarfile.TarInfo | tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for member in members:
            if isinstance(member, tarfile.TarInfo):
                archive.addfile(member)
            else:
                info = tarfile.TarInfo(member[0])
                info.size = len(member[1])
                info.mode = 0o644
                archive.addfile(info, io.BytesIO(member[1]))
    return buffer.getvalue()


GOOD = tarball([("package/package.json", b"{}"), ("package/claude", BINARY)])


def manifest(data: bytes = GOOD, *extra: Fetch, name: str = "claude-code") -> Manifest:
    item = Fetch(name, URL, hashlib.sha256(data).hexdigest())
    return Manifest(VERSION, COMMIT, HUB, ROOT_KEY, {}, (*extra, item))


def test_the_binary_is_read_from_the_tarball() -> None:
    assert hosttools.binary_from(GOOD) == BINARY


def link_member() -> tarfile.TarInfo:
    info = tarfile.TarInfo("package/claude")
    info.type = tarfile.SYMTYPE
    info.linkname = "/etc/passwd"
    return info


def dir_member() -> tarfile.TarInfo:
    info = tarfile.TarInfo("package/claude")
    info.type = tarfile.DIRTYPE
    return info


@pytest.mark.parametrize("members", [[link_member()], [dir_member()]])
def test_a_member_that_is_no_regular_file_is_refused(members: list[tarfile.TarInfo | tuple[str, bytes]]) -> None:
    with refused("host_tools_invalid", "member"):
        hosttools.binary_from(tarball(members))


@pytest.mark.parametrize(
    "data",
    [
        tarball([("package/other", b"x")]),
        tarball([("claude", BINARY)]),
        b"not a tarball",
        GOOD[: len(GOOD) // 2],
    ],
    ids=["other_member", "outside_package", "no_tarball", "truncated"],
)
def test_a_tarball_without_the_binary_is_refused(data: bytes) -> None:
    with refused("host_tools_invalid", "archive"):
        hosttools.binary_from(data)


def test_nothing_happens_when_claude_code_is_not_pinned(kit: Kit) -> None:
    assert hosttools.ensure(kit.system, Manifest(VERSION, COMMIT, HUB, ROOT_KEY, {})) == "not_pinned"
    assert hosttools.ensure(kit.system, manifest(name="other-tool")) == "not_pinned"
    assert kit.fetch.urls == []
    assert not kit.layout.host_tools.exists()


def test_the_pinned_binary_is_installed_and_linked(kit: Kit) -> None:
    kit.fetch.files[URL] = GOOD
    other = Fetch("other-tool", "https://example.com/x", "00" * 32)
    pinned = manifest(GOOD, other)
    assert hosttools.ensure(kit.system, pinned) == "installed"
    target = kit.layout.host_tools / f"claude-code-{hashlib.sha256(GOOD).hexdigest()[:12]}"
    binary = target / "claude"
    link = kit.layout.host_tools / "bin/claude"
    assert binary.read_bytes() == BINARY
    assert stat.S_IMODE(binary.stat().st_mode) == 0o755
    assert link.is_symlink()
    assert os.readlink(link) == str(binary)
    assert sorted(item.name for item in target.iterdir()) == ["claude"]
    assert sorted(item.name for item in link.parent.iterdir()) == ["claude"]
    assert kit.fetch.urls == [URL]
    # a second run finds it ready and downloads nothing
    assert hosttools.ensure(kit.system, pinned) == "ready"
    assert kit.fetch.urls == [URL]


def test_a_new_pin_replaces_the_old_copy(kit: Kit) -> None:
    kit.fetch.files[URL] = GOOD
    assert hosttools.ensure(kit.system, manifest(GOOD)) == "installed"
    old = kit.layout.host_tools / f"claude-code-{hashlib.sha256(GOOD).hexdigest()[:12]}"
    keep = kit.layout.host_tools / "notes"
    keep.mkdir()
    (kit.layout.host_tools / "bin/.claude.link").symlink_to("/stale")
    newer = tarball([("package/claude", b"new binary")])
    kit.fetch.files[URL] = newer
    assert hosttools.ensure(kit.system, manifest(newer)) == "installed"
    target = kit.layout.host_tools / f"claude-code-{hashlib.sha256(newer).hexdigest()[:12]}"
    assert os.readlink(kit.layout.host_tools / "bin/claude") == str(target / "claude")
    assert (target / "claude").read_bytes() == b"new binary"
    assert not old.exists()
    assert keep.is_dir()
    assert sorted(item.name for item in kit.layout.host_tools.iterdir()) == ["bin", target.name, "notes"]
    assert sorted(item.name for item in (kit.layout.host_tools / "bin").iterdir()) == ["claude"]


def test_a_broken_installation_is_repaired(kit: Kit) -> None:
    kit.fetch.files[URL] = GOOD
    pinned = manifest()
    assert hosttools.ensure(kit.system, pinned) == "installed"
    link = kit.layout.host_tools / "bin/claude"
    link.unlink()
    assert hosttools.ensure(kit.system, pinned) == "installed"
    link.unlink()
    link.symlink_to("/usr/bin/false")
    assert hosttools.ensure(kit.system, pinned) == "installed"
    assert hosttools.ensure(kit.system, pinned) == "ready"
    binary = kit.layout.host_tools / f"claude-code-{hashlib.sha256(GOOD).hexdigest()[:12]}/claude"
    binary.unlink()
    assert hosttools.ensure(kit.system, pinned) == "installed"
    assert binary.read_bytes() == BINARY
    assert len(kit.fetch.urls) == 4


def test_a_download_with_another_digest_is_refused(kit: Kit) -> None:
    kit.fetch.files[URL] = GOOD + b"\0"
    with refused("host_tools_invalid", "digest"):
        hosttools.ensure(kit.system, manifest(GOOD))
    assert not kit.layout.host_tools.exists()


def test_a_pinned_tarball_without_the_binary_installs_nothing(kit: Kit) -> None:
    empty = tarball([("package/package.json", b"{}")])
    kit.fetch.files[URL] = empty
    with refused("host_tools_invalid", "archive"):
        hosttools.ensure(kit.system, manifest(empty))
    assert not kit.layout.host_tools.exists()


# --- the second agent program (owner decision of 2026-12-14) -------------------------------------------------------

RELEASE = "https://github.com/openai/codex/releases/download/rust-v0.166.0"
PROGRAM_URLS = {
    "darwin-arm64": f"{RELEASE}/codex-aarch64-apple-darwin.tar.gz",
    "darwin-x86-64": f"{RELEASE}/codex-x86_64-apple-darwin.tar.gz",
}
PROGRAMS = {
    "darwin-arm64": tarball([("codex-aarch64-apple-darwin", b"\xcf\xfa\xed\xfe arm64 program")]),
    "darwin-x86-64": tarball([("codex-x86_64-apple-darwin", b"\xcf\xfa\xed\xfe x86_64 program")]),
}


def program_manifest(*builds: str, data: dict[str, bytes] | None = None) -> Manifest:
    """A manifest pinning the second program for `builds` (by default each build's own tarball's digest)."""
    found = PROGRAMS if data is None else data
    items = tuple(
        Fetch(f"codex-{build}", PROGRAM_URLS[build], hashlib.sha256(found[build]).hexdigest()) for build in builds
    )
    return Manifest(VERSION, COMMIT, HUB, ROOT_KEY, {}, items)


def program_dir(kit: Kit, build: str) -> Path:
    return kit.layout.host_tools / f"codex-{hashlib.sha256(PROGRAMS[build]).hexdigest()[:12]}"


@pytest.mark.parametrize(
    ("system", "machine", "build"),
    [
        ("Darwin", "arm64", "darwin-arm64"),
        ("Darwin", "x86_64", "darwin-x86-64"),
        ("Linux", "aarch64", "linux-arm64"),
        ("Linux", "AMD64", "linux-x86-64"),
        ("Darwin", "ppc", None),
    ],
)
def test_the_build_of_the_device(system: str, machine: str, build: str | None) -> None:
    assert hosttools.device_build(system, machine) == build


def test_the_build_of_this_device_is_read_from_the_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    import platform  # noqa: PLC0415

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    assert hosttools.device_build() == "darwin-arm64"


@pytest.mark.parametrize(
    ("url", "member"),
    [
        (PROGRAM_URLS["darwin-arm64"], "codex-aarch64-apple-darwin"),
        (f"{RELEASE}/codex-aarch64-apple-darwin.zip", None),
        (f"{RELEASE}/.tar.gz", None),
    ],
)
def test_the_member_is_named_by_the_tarball(url: str, member: str | None) -> None:
    assert hosttools.program_member(url) == member


@pytest.mark.parametrize("build", ["darwin-arm64", "darwin-x86-64"])
def test_the_pinned_program_of_the_devices_architecture_is_installed_and_linked(kit: Kit, build: str) -> None:
    kit.fetch.files.update({PROGRAM_URLS[name]: data for name, data in PROGRAMS.items()})
    pinned = program_manifest("darwin-arm64", "darwin-x86-64")
    assert hosttools.ensure_program(kit.system, pinned, build) == "installed"
    binary = program_dir(kit, build) / "codex"
    link = kit.layout.program_login()
    assert link == kit.layout.host_tools / "bin/codex"
    assert binary.read_bytes() == binary_of(build)
    assert stat.S_IMODE(binary.stat().st_mode) == 0o755
    assert os.readlink(link) == str(binary)
    assert kit.fetch.urls == [PROGRAM_URLS[build]]  # only the device's own build is downloaded
    assert hosttools.ensure_program(kit.system, pinned, build) == "ready"
    assert kit.fetch.urls == [PROGRAM_URLS[build]]


def binary_of(build: str) -> bytes:
    return hosttools.binary_from(PROGRAMS[build], hosttools.program_member(PROGRAM_URLS[build]) or "")


def test_a_device_without_a_pinned_build_installs_no_program(kit: Kit, monkeypatch: pytest.MonkeyPatch) -> None:
    import platform  # noqa: PLC0415

    pinned = program_manifest("darwin-arm64")
    assert hosttools.ensure_program(kit.system, pinned, "darwin-x86-64") == "not_pinned"
    monkeypatch.setattr(platform, "machine", lambda: "ppc")
    assert hosttools.ensure_program(kit.system, pinned) == "not_pinned"  # no build of this architecture at all
    assert kit.fetch.urls == []
    assert not kit.layout.host_tools.exists()


def test_a_program_download_with_another_digest_is_refused(kit: Kit) -> None:
    kit.fetch.files[PROGRAM_URLS["darwin-arm64"]] = PROGRAMS["darwin-x86-64"]  # the other build, not the pinned one
    with refused("host_tools_invalid", "digest"):
        hosttools.ensure_program(kit.system, program_manifest("darwin-arm64"), "darwin-arm64")
    assert not kit.layout.host_tools.exists()


def test_a_program_tarball_without_its_member_or_with_another_name_is_refused(kit: Kit) -> None:
    other = tarball([("codex", b"renamed")])
    kit.fetch.files[PROGRAM_URLS["darwin-arm64"]] = other
    with refused("host_tools_invalid", "archive"):
        hosttools.ensure_program(
            kit.system, program_manifest("darwin-arm64", data={"darwin-arm64": other}), "darwin-arm64"
        )
    unnamed = Manifest(
        VERSION, COMMIT, HUB, ROOT_KEY, {}, (Fetch("codex-darwin-arm64", f"{RELEASE}/x.zip", "00" * 32),)
    )
    with refused("host_tools_invalid", "member"):
        hosttools.ensure_program(kit.system, unnamed, "darwin-arm64")
    assert kit.fetch.urls == [PROGRAM_URLS["darwin-arm64"]]
    assert not kit.layout.host_tools.exists()


def test_a_new_program_pin_replaces_the_old_copy_and_keeps_the_first_programs(kit: Kit) -> None:
    kit.fetch.files[URL] = GOOD
    kit.fetch.files[PROGRAM_URLS["darwin-arm64"]] = PROGRAMS["darwin-arm64"]
    both = Manifest(VERSION, COMMIT, HUB, ROOT_KEY, {}, (*program_manifest("darwin-arm64").fetch, *manifest().fetch))
    assert hosttools.ensure(kit.system, both, "darwin-arm64") == "installed"
    assert hosttools.ensure(kit.system, both, "darwin-arm64") == "ready"
    old = program_dir(kit, "darwin-arm64")
    newer = tarball([("codex-aarch64-apple-darwin", b"newer program")])
    kit.fetch.files[PROGRAM_URLS["darwin-arm64"]] = newer
    pinned = program_manifest("darwin-arm64", data={"darwin-arm64": newer})
    assert (
        hosttools.ensure(
            kit.system, Manifest(VERSION, COMMIT, HUB, ROOT_KEY, {}, (*pinned.fetch, *manifest().fetch)), "darwin-arm64"
        )
        == "installed"
    )
    target = kit.layout.host_tools / f"codex-{hashlib.sha256(newer).hexdigest()[:12]}"
    assert os.readlink(kit.layout.program_login()) == str(target / "codex")
    assert not old.exists()
    claude = kit.layout.host_tools / f"claude-code-{hashlib.sha256(GOOD).hexdigest()[:12]}"
    assert sorted(item.name for item in kit.layout.host_tools.iterdir()) == sorted(["bin", target.name, claude.name])
    assert sorted(item.name for item in (kit.layout.host_tools / "bin").iterdir()) == ["claude", "codex"]


@pytest.mark.parametrize(
    ("states", "state"),
    [
        (("not_pinned", "not_pinned"), "not_pinned"),
        (("ready", "not_pinned"), "ready"),
        (("not_pinned", "ready"), "ready"),
        (("ready", "installed"), "installed"),
        (("installed", "not_pinned"), "installed"),
    ],
)
def test_the_state_of_both_programs(states: tuple[str, str], state: str) -> None:
    assert hosttools.combined(*states) == state


def test_the_download_is_limited(kit: Kit) -> None:
    sizes: list[int] = []

    def fetch(url: str, limit: int) -> bytes:
        sizes.append(limit)
        return GOOD

    kit.system.fetch = fetch
    assert hosttools.ensure(kit.system, manifest()) == "installed"
    assert sizes == [512 * 1024 * 1024]
