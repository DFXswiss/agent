"""The Rust and Python steps of the work image (images/workvm/provision.sh, images/README.md "CI toolchains").

Rust is installed only from the rustup-init of the pinned digest and must answer with the pinned version; every Python
wheel or source distribution comes from the lock images/workvm/python-ci.txt with its hash, and no build dependency is
taken from the index unchecked. The lock covers the extras the CI installs. The extraction script the step embeds runs
here on the real lock."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PROVISION = ROOT / "images" / "workvm" / "provision.sh"
LOCK = ROOT / "images" / "workvm" / "python-ci.txt"
VERSIONS = json.loads((ROOT / "images" / "versions.json").read_text(encoding="utf-8"))
ENTRY = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)((?: \\\n +--hash=sha256:[0-9a-f]{64})+)$", re.MULTILINE)


def section(start: str, end: str) -> str:
    text = PROVISION.read_text(encoding="utf-8")
    return text[text.index(start) : text.index(end, text.index(start))]


def normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_name(spec: str) -> str:
    return normalized(re.split(r"[\s<>=!~\[;]", spec, maxsplit=1)[0])


def test_the_lock_pins_every_package_by_its_hash() -> None:
    text = LOCK.read_text(encoding="utf-8")
    pinned = {normalized(name) for name, _version, _hashes in ENTRY.findall(text)}
    requirements = [line for line in text.splitlines() if re.match(r"^[A-Za-z0-9]", line)]
    assert len(requirements) == len(ENTRY.findall(text)) == len(pinned) > 0
    assert {"setuptools", "wheel"} <= pinned


def test_the_lock_covers_what_the_ci_installs() -> None:
    """scripts/agent_ci_check.py installs the package with `platform,platform-test,login` or `test`; every dependency
    of those (and of the base) is in the lock, so the image's wheels serve them without the index."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    wanted = {requirement_name(spec) for spec in project["dependencies"]}
    for extra in ("test", "platform", "platform-test", "login"):
        wanted |= {requirement_name(spec) for spec in project["optional-dependencies"][extra]}
    pinned = {normalized(name) for name, _version, _hashes in ENTRY.findall(LOCK.read_text(encoding="utf-8"))}
    assert wanted - pinned == set()


def test_rust_comes_only_from_the_checked_rustup_init_and_its_pin() -> None:
    block = section('log "Rust $(version rust)"', 'log "Python CI wheels"')
    assert 'fetch "$(version rustup_init_url)" "$(version rustup_init_sha256)" rustup-init' in block
    assert '"$CACHE/rustup-init" -y -q --no-modify-path' in block
    assert '--profile minimal --default-toolchain "$rust_version"' in block
    assert "curl" not in block  # nothing is downloaded around the digest check
    for tool in ("rustc", "cargo"):
        assert f'[ "$(/opt/rust/toolchain/bin/{tool} --version | cut -d\' \' -f2)" = "$rust_version" ]' in block
    assert "chmod -R go-w /opt/rust" in block
    assert VERSIONS["rustup_init_url"].endswith("/aarch64-unknown-linux-gnu/rustup-init")
    assert re.fullmatch(r"[0-9a-f]{64}", VERSIONS["rustup_init_sha256"])
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSIONS["rust"])


def test_python_takes_nothing_unchecked_from_the_index() -> None:
    block = section('log "Python CI wheels"', 'log "Node"')
    pips = [line for line in block.splitlines() if '"$pyvenv/bin/pip"' in line]
    assert pips
    for line in pips:
        # every pip either checks hashes or reads no index; the line after a backslash belongs to it
        joined = line + (block.split(line, 1)[1].splitlines()[1] if line.endswith("\\") else "")
        assert "--require-hashes" in joined or "--no-index" in joined, line
    install = block.index('"$pyvenv/bin/pip" install -q --require-hashes --no-deps -r "$pydl/build.txt"')
    download = block.index('"$pyvenv/bin/pip" download -q --require-hashes --no-deps --no-build-isolation')
    assert install < download  # the locked build backend is there before any metadata is prepared
    assert "--no-index --no-deps --no-build-isolation -w /opt/workvm-python/wheels" in block


def _extraction() -> str:
    block = section('log "Python CI wheels"', 'log "Node"')
    found = re.search(r"<<'PY'\n(.*?)\nPY\n", block, re.DOTALL)
    assert found is not None
    return found.group(1)


def _extract(lock: Path, out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-", str(lock), str(out)],
        input=_extraction(),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_the_build_backend_entries_are_taken_from_the_real_lock(tmp_path: Path) -> None:
    out = tmp_path / "build.txt"
    done = _extract(LOCK, out)
    assert done.returncode == 0, done.stderr
    blocks = ENTRY.findall(out.read_text(encoding="utf-8"))
    assert sorted(name for name, _version, _hashes in blocks) == ["setuptools", "wheel"]
    assert all("--hash=sha256:" in hashes for _name, _version, hashes in blocks)


@pytest.mark.parametrize("drop", ["setuptools", "wheel"])
def test_a_lock_without_a_hashed_build_backend_stops_the_build(tmp_path: Path, drop: str) -> None:
    text = LOCK.read_text(encoding="utf-8")
    entry = next(match.group(0) for match in ENTRY.finditer(text) if match.group(1) == drop)
    lock = tmp_path / "python-ci.txt"
    lock.write_text(text.replace(entry, entry.split(" \\")[0]), encoding="utf-8")  # the entry without its hashes
    done = _extract(lock, tmp_path / "build.txt")
    assert done.returncode != 0
    assert "lacks hashed entries of setuptools and wheel" in done.stderr
    assert not (tmp_path / "build.txt").exists()
