"""The release build of the launcher (`scripts/release/launcher_build.py`, ADR-2020 ML-04): the commit's tree, the
pinned Go for darwin/arm64 without cgo, the optional Developer ID signature and the manifest signed with a listed
release key."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tarfile
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.errors import RunnerError
from agent_runner.install import release

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "release" / "launcher_build.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_launcher_build", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["release_launcher_build"] = module
    spec.loader.exec_module(module)
    return module


launcher_build = _load()
COMMIT = "a" * 40
SECONDS = 1_798_025_400  # 2026-12-23 11:30:00 UTC
KEY = bytes(range(32))
KEYS_FILE = f'KEYS: tuple[str, ...] = ("{release.public_key(KEY)}",)\n'
CONFIG = "package config\n\nconst (\n\tUID = 470\n\tGID = 470\n)\n"


def tree(keys: str = KEYS_FILE, config: str = CONFIG) -> dict[str, bytes]:
    return {
        "launcher/internal/config/config.go": config.encode(),
        "src/agent_runner/install/release_keys.py": keys.encode(),
        "images/launcher/swiss.dfx.agent-launcher.plist": b"<plist/>\n",
        "images/launcher/hub-roots.pem": b"-----BEGIN CERTIFICATE-----\n",
        "scripts/launcher/go.sh": b"#!/bin/sh\n",
    }


class Fake:
    """git, the toolchain script, go build and codesign of a build."""

    def __init__(self, files: dict[str, bytes], fail: str | None = None, show: str = f"{COMMIT} {SECONDS}\n") -> None:
        self.files, self.fail, self.show = files, fail, show
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        args = list(argv)
        self.calls.append(args)
        step = (
            "codesign"
            if args[0] == "codesign"
            else "build"
            if "build" in args
            else "go"
            if "go.sh" in args[-1]
            else args[3]
        )
        if step == self.fail:
            return subprocess.CompletedProcess(args, 1, "", "refused\n")
        if step == "show":
            return subprocess.CompletedProcess(args, 0, self.show, "")
        if step == "archive":
            with tarfile.open(args[5], "w") as handle:
                for name, data in self.files.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    handle.addfile(info, io.BytesIO(data))
        if step == "go":
            return subprocess.CompletedProcess(args, 0, "/toolchain/go/bin/go\n", "")
        if step == "build":
            Path(args[args.index("-o") + 1]).write_bytes(b"\xcf\xfa\xed\xfe binary")
        return subprocess.CompletedProcess(args, 0, "", "")


def options(tmp_path: Path, **changes: object) -> Any:
    """The script's Options (a module loaded from its path has no static type here)."""
    values: dict[str, object] = {
        "checkout": tmp_path / "repo",
        "commit": "develop",
        "release_key": KEY,
        "work": tmp_path / "work",
        "out": tmp_path / "out",
    }
    values.update(changes)
    return launcher_build.Options(**values)


def test_a_build_writes_the_binary_the_plist_and_the_signed_manifest(tmp_path: Path) -> None:
    fake = Fake(tree())
    result = launcher_build.build(
        options(tmp_path, sign_identity="Developer ID Application: Test"), launcher_build.Tools(run=fake)
    )
    assert result["version"] == "2026.1223.1130"
    assert result["commit"] == COMMIT
    out = tmp_path / "out"
    data = (out / launcher_build.MANIFEST).read_bytes()
    document = release.verify(data, (out / "launcher-release.json.sig").read_text("ascii"), [release.public_key(KEY)])
    assert document["schema"] == "launcher-release/v1"
    assert document["uid"] == document["gid"] == 470
    assert document["files"]["agent-launcher"] == {"sha256": release.sha256_file(out / "agent-launcher"), "size": 11}
    assert (out / launcher_build.PLIST).read_bytes() == b"<plist/>\n"
    assert document["files"]["hub-roots.pem"]["sha256"] == release.sha256_file(out / "hub-roots.pem")
    build = next(call for call in fake.calls if "build" in call)
    for needed in ("GOOS=darwin", "GOARCH=arm64", "CGO_ENABLED=0", "-trimpath", "-buildvcs=false"):
        assert needed in build
    assert "-s -w -buildid= -X main.version=2026.1223.1130" in build
    assert fake.calls[-1][:5] == ["codesign", "--force", "--options", "runtime", "--timestamp"]
    # a second build of the same commit replaces the exported tree and gives the same manifest without a signature
    again = launcher_build.build(options(tmp_path), launcher_build.Tools(run=Fake(tree())))
    assert again["manifest_sha256"] == result["manifest_sha256"]


def test_the_version_rises_with_the_commit_time() -> None:
    assert launcher_build.version(1_767_225_600) == "2026.101.0"  # 2026-01-01 00:00 UTC
    assert launcher_build.version(SECONDS) == "2026.1223.1130"


@pytest.mark.parametrize(
    ("fake", "changes", "name"),
    [
        (Fake(tree(), show="nonsense\n"), {}, "git"),
        (Fake(tree(), fail="archive"), {}, "git"),
        (Fake(tree(keys="KEYS = ()\n")), {}, "release_keys"),
        (Fake(tree(keys='KEYS: tuple[str, ...] = ("' + b64u_encode(bytes(32)) + '",)\n')), {}, "release_key_untrusted"),
        (Fake(tree(config="package config\n")), {}, "account"),
        (Fake(tree(), fail="go"), {}, "go"),
        (Fake(tree(), fail="build"), {}, "go_build"),
        (Fake(tree(), fail="codesign"), {"sign_identity": "x"}, "codesign"),
    ],
)
def test_a_failed_step_names_itself(tmp_path: Path, fake: Fake, changes: dict[str, object], name: str) -> None:
    tools = launcher_build.Tools(run=fake)
    with pytest.raises(RunnerError) as raised:
        launcher_build.build(options(tmp_path, **changes), tools)
    assert raised.value.code == "build_failed"
    assert raised.value.name == name


def test_an_untrusted_key_builds_only_with_trust_build_key(tmp_path: Path) -> None:
    other = tree(keys='KEYS: tuple[str, ...] = ("' + b64u_encode(bytes(32)) + '",)\n')
    result = launcher_build.build(options(tmp_path, trust_build_key=True), launcher_build.Tools(run=Fake(other)))
    assert result["ok"] is True


def test_main_parses_and_reports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    key = tmp_path / "release.key"
    key.write_text(b64u_encode(KEY) + "\n", "ascii")
    argv = [
        "--checkout",
        str(tmp_path),
        "--commit",
        "develop",
        "--release-key-file",
        str(key),
        "--work",
        str(tmp_path / "work"),
        "--out",
        str(tmp_path / "out"),
    ]
    assert launcher_build.main(argv, launcher_build.Tools(run=Fake(tree()))) == 0
    assert json.loads(capsys.readouterr().out)["version"] == "2026.1223.1130"
    tools = launcher_build.Tools(run=Fake(tree(), fail="build"))
    assert launcher_build.main(argv, tools) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"ok": False, "error": {"code": "build_failed", "name": "go_build"}}
    assert "go_build exit=1 refused" in captured.err
    assert launcher_build.main(["--checkout"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "usage"
    bad = [*argv[:5], str(tmp_path / "missing.key"), *argv[6:]]
    assert launcher_build.main(bad) == 1
    assert json.loads(capsys.readouterr().out)["error"] == {"code": "build_failed", "name": "release_key"}


def test_the_build_reads_only_parts_of_the_commit_that_exist() -> None:
    for part in launcher_build.PARTS:
        assert (ROOT / part).exists(), part
