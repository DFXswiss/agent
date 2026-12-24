"""Build of the launcher of a runner device (ADR-2020 sections 3 to 6, package ML-04): one Go binary, signed.

`python3 scripts/release/launcher_build.py --checkout DIR --commit REF --release-key-file FILE --work DIR --out DIR
[--sign-identity ID] [--trust-build-key]`

Done by the release operator like the runner package (`runbooks/own-device-release.md`, `agent_runner.install.build`),
from the repository's environment, on a Mac when the binary is signed with a Developer ID; nothing is installed
anywhere (package ML-08 installs it):

1. the commit's tree is exported (`git archive`) and its version is the commit time in UTC,
   `<year>.<month and day>.<hour and minute>` without leading zeros (`2026.1223.1130`, the report's pattern
   `^[0-9]{1,4}.[0-9]{1,4}.[0-9]{1,4}$`, rising with every commit time);
2. the pinned Go of `scripts/launcher/go.sh` builds `launcher/cmd/agent-launcher` for darwin/arm64 without cgo, with
   `-trimpath`, no VCS stamp and no build ID, so two builds of one commit give the same bytes;
3. with `--sign-identity` the binary is signed with the hardened runtime and a time stamp;
4. `launcher-release.json` (`launcher-release/v1`: version, commit, the numeric IDs of the launcher account and the
   SHA-256 and size of the binary, its LaunchDaemon plist and the pinned roots of the hub, `hub-roots.pem`) is written
   in canonical JSON and signed with the release key (`launcher-release.json.sig`), a key the commit's
   `release_keys.py` lists (`--trust-build-key`: the build's own key, test builds only).

Outputs in `--out`: `agent-launcher`, `swiss.dfx.agent-launcher.plist`, `hub-roots.pem`, `launcher-release.json` and its
signature.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import hashlib
import json
import re
import shutil
import sys
import tarfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.install import release
from agent_runner.install.build import KEYS_LINE
from agent_runner.install.system import Runner, run_argv

SCHEMA = "launcher-release/v1"
MANIFEST = "launcher-release.json"
BINARY = "agent-launcher"
PLIST = "swiss.dfx.agent-launcher.plist"
ROOTS = "hub-roots.pem"
"""The pinned roots of the hub's certificate chain that install.sh installs as the launcher's ca_file."""
COPIED = (PLIST, ROOTS)
PARTS = ("launcher", "scripts/launcher", "images/launcher", "src/agent_runner/install/release_keys.py")
"""What the build reads of the commit."""
IDS = re.compile(r"^\s*(UID|GID)\s*=\s*(\d+)\s*$", re.M)
PATH = "PATH=/usr/bin:/bin:/usr/sbin:/sbin"


@dataclass(frozen=True)
class Options:
    checkout: Path
    commit: str
    release_key: bytes
    work: Path
    out: Path
    sign_identity: str | None = None
    trust_build_key: bool = False


@dataclass
class Tools:
    run: Runner = run_argv
    log: list[str] = field(default_factory=list)


def _must(tools: Tools, argv: Sequence[str], step: str) -> str:
    done = tools.run(argv)
    if done.returncode != 0:
        tools.log.append(f"{step} exit={done.returncode} {done.stderr.strip()[-400:]}")
        raise RunnerError("build_failed", step)
    return done.stdout


def version(seconds: int) -> str:
    moment = datetime.fromtimestamp(seconds, UTC)
    return f"{moment.year}.{moment.month * 100 + moment.day}.{moment.hour * 100 + moment.minute}"


def origin(tools: Tools, options: Options) -> tuple[str, int, Path]:
    """The full commit, its time and its exported tree."""
    text = _must(tools, ["git", "-C", str(options.checkout), "show", "-s", "--format=%H %ct", options.commit], "git")
    parts = text.split()
    if len(parts) != 2 or not parts[1].isdigit() or release.COMMIT_RE.fullmatch(parts[0]) is None:
        raise RunnerError("build_failed", "git")
    archive = options.work / "launcher-source.tar"
    _must(tools, ["git", "-C", str(options.checkout), "archive", "-o", str(archive), parts[0], *PARTS], "git")
    source = options.work / "launcher-source"
    if source.exists():
        shutil.rmtree(source)
    source.mkdir(parents=True)
    with tarfile.open(archive) as handle:
        handle.extractall(source, filter="data")
    archive.unlink()
    return parts[0], int(parts[1]), source


def trust(options: Options, source: Path) -> None:
    """The release key must be one the commit lists (`build.trust`)."""
    match = KEYS_LINE.search((source / PARTS[3]).read_text(encoding="utf-8"))
    if match is None:
        raise RunnerError("build_failed", "release_keys")
    keys = release.keys_from({"keys": list(ast.literal_eval(match.group(1)))})
    if release.public_key(options.release_key) not in keys and not options.trust_build_key:
        raise RunnerError("build_failed", "release_key_untrusted")


def account(source: Path) -> dict[str, int]:
    """The numeric IDs compiled into the launcher (`launcher/internal/config/config.go`)."""
    found = {
        name.lower(): int(value)
        for name, value in IDS.findall((source / "launcher/internal/config/config.go").read_text("utf-8"))
    }
    if set(found) != {"uid", "gid"}:
        raise RunnerError("build_failed", "account")
    return found


def compile_binary(tools: Tools, options: Options, source: Path, tag: str) -> Path:
    cache = options.work / "go"
    go = _must(
        tools,
        [
            "/usr/bin/env",
            f"HOME={options.work}",
            f"LAUNCHER_GO_CACHE={cache}",
            PATH,
            "bash",
            str(source / "scripts/launcher/go.sh"),
        ],
        "go",
    ).strip()
    options.out.mkdir(parents=True, exist_ok=True)
    binary = options.out / BINARY
    env = [
        f"HOME={options.work}",
        PATH,
        f"GOCACHE={cache}/build",
        f"GOPATH={cache}/path",
        "GOOS=darwin",
        "GOARCH=arm64",
        "CGO_ENABLED=0",
        "GOTOOLCHAIN=local",
        "GOFLAGS=-mod=readonly",
        "GOPROXY=off",
        "GOWORK=off",
    ]
    flags = f"-s -w -buildid= -X main.version={tag}"
    _must(
        tools,
        [
            "/usr/bin/env",
            "-i",
            *env,
            go,
            "-C",
            str(source / "launcher"),
            "build",
            "-trimpath",
            "-buildvcs=false",
            "-ldflags",
            flags,
            "-o",
            str(binary),
            "./cmd/agent-launcher",
        ],
        "go_build",
    )
    if options.sign_identity is not None:
        _must(
            tools,
            [
                "codesign",
                "--force",
                "--options",
                "runtime",
                "--timestamp",
                "--sign",
                options.sign_identity,
                str(binary),
            ],
            "codesign",
        )
    return binary


def manifest(options: Options, tag: str, commit: str, ids: dict[str, int]) -> bytes:
    files = {
        name: {"sha256": release.sha256_file(options.out / name), "size": (options.out / name).stat().st_size}
        for name in (BINARY, *COPIED)
    }
    data = release.canonical({"schema": SCHEMA, "v": 1, "version": tag, "commit": commit, **ids, "files": files})
    (options.out / MANIFEST).write_bytes(data)
    (options.out / (MANIFEST + release.SIGNATURE_SUFFIX)).write_text(release.sign(data, options.release_key), "ascii")
    return data


def absolute(options: Options) -> Options:
    """The options with absolute paths: `git -C` and `go -C` change the directory, so a relative --work or --out would
    name another place under the checkout or the module than under the caller's directory."""
    return dataclasses.replace(
        options, checkout=options.checkout.resolve(), work=options.work.resolve(), out=options.out.resolve()
    )


def build(options: Options, tools: Tools) -> dict[str, object]:
    options = absolute(options)
    options.work.mkdir(parents=True, exist_ok=True)
    commit, seconds, source = origin(tools, options)
    trust(options, source)
    ids = account(source)
    tag = version(seconds)
    compile_binary(tools, options, source, tag)
    for name in COPIED:
        shutil.copyfile(source / "images/launcher" / name, options.out / name)
    data = manifest(options, tag, commit, ids)
    tools.log.append(f"launcher build version={tag} signed={options.sign_identity is not None}")
    return {"ok": True, "version": tag, "commit": commit, "manifest_sha256": hashlib.sha256(data).hexdigest()}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise RunnerError("usage")


def parse(argv: Sequence[str]) -> Options:
    parser = _Parser(prog="agent-launcher-build", add_help=False)
    for name in ("--checkout", "--commit", "--release-key-file", "--work", "--out"):
        parser.add_argument(name, required=True)
    parser.add_argument("--sign-identity")
    parser.add_argument("--trust-build-key", action="store_true")
    args = parser.parse_args(list(argv))
    try:
        key = b64u_decode(Path(args.release_key_file).read_text(encoding="ascii").strip(), 32)
    except (OSError, UnicodeDecodeError, CryptoError):
        raise RunnerError("build_failed", "release_key") from None
    return absolute(
        Options(
            checkout=Path(args.checkout),
            commit=args.commit,
            release_key=key,
            work=Path(args.work),
            out=Path(args.out),
            sign_identity=args.sign_identity,
            trust_build_key=args.trust_build_key,
        )
    )


def main(argv: Sequence[str] | None = None, tools: Tools | None = None) -> int:
    used = tools or Tools()
    try:
        result = build(parse(sys.argv[1:] if argv is None else argv), used)
    except RunnerError as error:
        sys.stderr.writelines(line + "\n" for line in used.log)
        sys.stdout.write(json.dumps({"ok": False, "error": {"code": error.code, "name": error.name}}) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
