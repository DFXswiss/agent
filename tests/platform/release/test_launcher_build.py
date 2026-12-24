"""The release build of the launcher (`scripts/release/launcher_build.py`, ADR-2020 ML-04): the commit's tree, the
pinned Go for darwin/arm64 without cgo, the optional Developer ID signature and the manifest signed with a listed
release key."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tarfile
from collections.abc import Callable, Sequence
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


def test_relative_paths_name_the_callers_places_with_a_separate_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `git -C` runs in the checkout and `go -C` in the module: a relative --work or --out must not land there
    caller = tmp_path / "caller"
    caller.mkdir()
    (tmp_path / "repo").mkdir()
    monkeypatch.chdir(caller)
    fake = Fake(tree())
    relative = options(tmp_path, checkout=Path("../repo"), work=Path("work"), out=Path("out"))
    result = launcher_build.build(relative, launcher_build.Tools(run=fake))
    assert result["ok"] is True
    assert (caller / "out" / launcher_build.BINARY).is_file()
    assert (caller / "out" / launcher_build.MANIFEST).is_file()
    assert not (tmp_path / "repo" / "work").exists()
    archive = next(call for call in fake.calls if "archive" in call)
    assert archive[2] == str(tmp_path / "repo")
    assert archive[archive.index("-o") + 1] == str(caller / "work" / "launcher-source.tar")
    build = next(call for call in fake.calls if "build" in call)
    assert build[build.index("-o") + 1] == str(caller / "out" / launcher_build.BINARY)
    assert build[build.index("-C") + 1] == str(caller / "work" / "launcher-source" / "launcher")
    key = tmp_path / "release.key"
    key.write_text(b64u_encode(KEY) + "\n", "ascii")
    paths = ["--checkout", "../repo", "--work", "w", "--out", "o"]
    parsed = launcher_build.parse([*paths, "--commit", "develop", "--release-key-file", str(key)])
    assert (parsed.checkout, parsed.work, parsed.out) == (tmp_path / "repo", caller / "w", caller / "o")


GO_SH = (ROOT / "scripts" / "launcher" / "go.sh").read_bytes()
CURL = """#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in -o) out=$2; shift 2 ;; *) url=$1; shift ;; esac
done
echo "$url" >> "$HOME/urls"
printf 'not the go archive' > "$out"
"""
NO_GO = '#!/bin/sh\n[ "$1 $2" = "env GOVERSION" ] && echo go1.0\n'


def machine(tmp_path: Path, system: str, hardware: str) -> Path:
    """A directory of stand-ins for uname, curl and a go of another version, first on the PATH of go.sh."""
    found = tmp_path / "machine"
    found.mkdir()
    uname = f'#!/bin/sh\ncase "$1" in -s) echo {system} ;; -m) echo {hardware} ;; esac\n'
    for name, text in (("uname", uname), ("curl", CURL), ("go", NO_GO)):
        (found / name).write_text(text, encoding="utf-8")
        (found / name).chmod(0o755)
    return found


def real_go_sh(stand_ins: Path, fake: Fake) -> Callable[[Sequence[str]], subprocess.CompletedProcess[str]]:
    """A runner that runs the toolchain step for real - the commit's go.sh under bash, with the stand-ins first on its
    PATH - and every other step with fake."""

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        args = list(argv)
        if not args[-1].endswith("go.sh"):
            return fake(argv)
        args = [f"PATH={stand_ins}:/usr/bin:/bin" if arg.startswith("PATH=") else arg for arg in args]
        return subprocess.run(args, capture_output=True, text=True, check=False, timeout=60)

    return run


@pytest.mark.parametrize(
    ("system", "hardware", "platform", "pinned"),
    [
        ("Darwin", "arm64", "darwin-arm64", "fc3e42ad253316ca380b8c79650e5949a2070035240bcba14020400eef19d2b0"),
        ("Darwin", "x86_64", "darwin-amd64", "830cfc7aa9cac957f03908131bee2a0e0e5d5b22f1596e2b5dcdd8740e1ee597"),
        ("Linux", "aarch64", "linux-arm64", "6646f0fca41f88090aef3ebbfc2b93a80b33c329f16f8a140302809eea0ebbdb"),
        ("Linux", "x86_64", "linux-amd64", "174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91"),
    ],
)
def test_the_commits_go_sh_picks_the_pinned_digest_of_the_machine(
    tmp_path: Path, system: str, hardware: str, platform: str, pinned: str
) -> None:
    files = {**tree(), "scripts/launcher/go.sh": GO_SH}
    tools = launcher_build.Tools(run=real_go_sh(machine(tmp_path, system, hardware), Fake(files)))
    with pytest.raises(RunnerError) as raised:
        launcher_build.build(options(tmp_path), tools)
    assert raised.value.name == "go"
    got = hashlib.sha256(b"not the go archive").hexdigest()
    assert f"go.sh: go1.27.5.{platform} has SHA-256 {got}, not {pinned}" in tools.log[-1]
    urls = (tmp_path / "work" / "urls").read_text(encoding="utf-8").split()
    assert urls == [f"https://go.dev/dl/go1.27.5.{platform}.tar.gz"]
    assert not list((tmp_path / "work" / "go").glob("*.part"))


def test_the_commits_go_sh_refuses_a_machine_without_a_pinned_go(tmp_path: Path) -> None:
    files = {**tree(), "scripts/launcher/go.sh": GO_SH}
    tools = launcher_build.Tools(run=real_go_sh(machine(tmp_path, "SunOS", "sparc64"), Fake(files)))
    with pytest.raises(RunnerError) as raised:
        launcher_build.build(options(tmp_path), tools)
    assert raised.value.name == "go"
    assert "go.sh: no pinned Go for sunos-sparc64" in tools.log[-1]


def test_the_build_runs_the_go_that_the_commits_go_sh_names(tmp_path: Path) -> None:
    # a toolchain the cache holds already: go.sh downloads nothing and names it, and the build runs exactly it
    cached = tmp_path / "work" / "go" / "go1.27.5-darwin-arm64" / "go" / "bin" / "go"
    cached.parent.mkdir(parents=True)
    cached.write_text("#!/bin/sh\n", encoding="utf-8")
    cached.chmod(0o755)
    fake = Fake({**tree(), "scripts/launcher/go.sh": GO_SH})
    tools = launcher_build.Tools(run=real_go_sh(machine(tmp_path, "Darwin", "arm64"), fake))
    result = launcher_build.build(options(tmp_path), tools)
    assert result["ok"] is True
    assert not (tmp_path / "work" / "urls").exists()
    build = next(call for call in fake.calls if "build" in call)
    assert build[build.index("-C") - 1] == str(cached)
    assert build[:2] == ["/usr/bin/env", "-i"]
    assert f"GOCACHE={tmp_path / 'work' / 'go'}/build" in build
