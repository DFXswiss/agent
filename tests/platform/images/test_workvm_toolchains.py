"""The Rust and Python steps of the work image (images/workvm/provision.sh, images/README.md "CI toolchains").

Both blocks run here, between their `# BEGIN`/`# END` markers, with their constant places replaced by directories of
the test and with fake tools that record what they were asked: Rust comes only from the rustup-init the step fetched
by its digest, with the pinned toolchain, and rustc and cargo must answer with the pin; every pip call of the Python
step checks hashes or reads no index, the locked build backend is installed before the download, and a download the
step does not expect stops the build. The lock pins every package by its hash and covers what the CI installs."""

from __future__ import annotations

import json
import re
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
IMAGES = ROOT / "images"
PROVISION = IMAGES / "workvm" / "provision.sh"
LOCK = IMAGES / "workvm" / "python-ci.txt"
VERSIONS = json.loads((IMAGES / "versions.json").read_text(encoding="utf-8"))
ENTRY = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)((?: \\\n +--hash=sha256:[0-9a-f]{64})+)$", re.MULTILINE)


def block(name: str) -> str:
    text = PROVISION.read_text(encoding="utf-8")
    found = re.search(rf"^# BEGIN {name}\b.*?\n(.*?)^# END {name}$", text, re.MULTILINE | re.DOTALL)
    assert found is not None, name
    return found.group(1)


def relocated(name: str, places: dict[str, Path]) -> str:
    text = block(name)
    for line in [line for line in text.splitlines() if re.match(r"^[A-Za-z_]+=/", line)]:
        key = line.split("=", 1)[0]
        assert text.count(f"\n{line}\n") + text.startswith(f"{line}\n") == 1, line
        text = text.replace(f"{line}\n", f"{key}={places[key]}\n", 1)
    return text


def run_block(script: str, tmp_path: Path, bin_dir: Path) -> subprocess.CompletedProcess[str]:
    versions = tmp_path / "versions.json"
    versions.write_text(json.dumps(VERSIONS), encoding="utf-8")
    helpers = (
        "set -euo pipefail\n"
        f'IMAGES={IMAGES}\nCACHE={tmp_path / "cache"}\nmkdir -p "$CACHE"\n'
        'log() { echo "workvm-image: $*"; }\n'
        'die() { echo "workvm-image: $*" >&2; exit 1; }\n'
        "version() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "
        f'{versions} "$1"; }}\n'
        # the fetch of provision.sh (download and digest check) is tested with the golden; here it records its call
        f'fetch() {{ echo "fetch $*" >>{tmp_path / "calls"}; cp {bin_dir / "rustup-init"} "$CACHE/$3"; }}\n'
    )
    path = tmp_path / "block.sh"
    path.write_text(helpers + script, encoding="utf-8")
    return subprocess.run(
        ["bash", str(path)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


# --- Rust ------------------------------------------------------------------------------------------------------------


def rust_bin(tmp_path: Path, installs: str, rustc: str, cargo: str) -> Path:
    """A fake rustup-init that installs the toolchain `installs` whose rustc and cargo answer `rustc`/`cargo`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable(
        bin_dir / "rustup-init",
        "#!/bin/bash\n"
        f'echo "rustup-init $* RUSTUP_HOME=$RUSTUP_HOME CARGO_HOME=$CARGO_HOME" >>{tmp_path / "calls"}\n'
        f'tc="$RUSTUP_HOME/toolchains/{installs}-aarch64-unknown-linux-gnu/bin"\n'
        'mkdir -p "$tc" "$RUSTUP_HOME/downloads" "$RUSTUP_HOME/tmp" "$CARGO_HOME/registry"\n'
        f'printf \'#!/bin/sh\\necho "rustc {rustc} (x)"\\n\' >"$tc/rustc"\n'
        f'printf \'#!/bin/sh\\necho "cargo {cargo} (x)"\\n\' >"$tc/cargo"\n'
        'chmod 0777 "$tc/rustc" "$tc/cargo"\n',
    )
    return bin_dir


def rust(
    tmp_path: Path, installs: str | None = None, rustc: str | None = None, cargo: str | None = None
) -> tuple[subprocess.CompletedProcess[str], Path]:
    pin = VERSIONS["rust"]
    root = tmp_path / "opt-rust"
    root.mkdir()
    (root / "stale").write_text("from an earlier build\n", encoding="utf-8")
    bin_dir = rust_bin(tmp_path, installs or pin, rustc or pin, cargo or pin)
    return run_block(relocated("rust", {"RUST_ROOT": root}), tmp_path, bin_dir), root


def test_rust_comes_from_the_fetched_rustup_init_with_the_pinned_toolchain(tmp_path: Path) -> None:
    done, root = rust(tmp_path)
    assert done.returncode == 0, done.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert calls[0] == f"fetch {VERSIONS['rustup_init_url']} {VERSIONS['rustup_init_sha256']} rustup-init"
    assert calls[1] == (
        f"rustup-init -y -q --no-modify-path --profile minimal --default-toolchain {VERSIONS['rust']} "
        f"RUSTUP_HOME={root}/rustup CARGO_HOME={root}/cargo"
    )
    assert len(calls) == 2  # nothing else is fetched or run
    assert not (root / "stale").exists()  # an earlier tree is replaced
    assert (root / "toolchain").resolve().name == f"{VERSIONS['rust']}-aarch64-unknown-linux-gnu"
    for gone in ("rustup/downloads", "rustup/tmp", "cargo/registry"):
        assert not (root / gone).exists(), gone
    for path in [root, *root.rglob("*")]:
        if not path.is_symlink():
            assert not path.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH), path


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ({"installs": "1.0.0"}, "rustup installed no toolchain"),
        ({"rustc": "1.0.0"}, "rustc is not"),
        ({"cargo": "1.0.0"}, "cargo is not"),
    ],
)
def test_a_toolchain_other_than_the_pin_stops_the_build(tmp_path: Path, fault: dict[str, str], message: str) -> None:
    done, _root = rust(tmp_path, **fault)
    assert done.returncode == 1
    assert message in done.stderr


# --- Python ----------------------------------------------------------------------------------------------------------


def python_bin(tmp_path: Path, downloads: tuple[str, ...]) -> Path:
    """A fake `python3 -m venv` whose pip records every call and its requirements file, downloads `downloads` and
    builds a wheel of each source distribution; the venv's python is the real one. Every file pip writes is writable
    by others (0666), so only the block's `chmod -R go-w` makes the result read-only."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "pip.log"
    pip = (
        "#!/bin/bash\n"
        f'echo "pip $*" >>{log}\n'
        'args=("$@"); for i in "${!args[@]}"; do\n'
        '  case "${args[$i]}" in\n'
        f'    -r) echo "requirements: $(tr "\\n" " " <"${{args[$((i + 1))]}}")" >>{log} ;;\n'
        "    -d) for f in " + " ".join(downloads) + '; do : >"${args[$((i + 1))]}/$f";'
        ' chmod 0666 "${args[$((i + 1))]}/$f"; done ;;\n'
        '    -w) for s in "${args[@]}"; do case $s in *.tar.gz) n=$(basename "$s" .tar.gz);'
        ' : >"${args[$((i + 1))]}/$n-py3-none-any.whl"; chmod 0666 "${args[$((i + 1))]}/$n-py3-none-any.whl" ;;'
        " esac; done ;;\n"
        "  esac\n"
        "done\n"
    )
    executable(
        bin_dir / "python3",
        "#!/bin/bash\n"
        'if [ "$1 $2" = "-m venv" ]; then\n'
        '  mkdir -p "$3/bin"\n'
        f'  printf \'#!/bin/sh\\nexec {sys.executable} "$@"\\n\' >"$3/bin/python"\n'
        f"  cat >\"$3/bin/pip\" <<'PIP'\n{pip}PIP\n"
        '  chmod 0755 "$3/bin/python" "$3/bin/pip"\n'
        "  exit 0\n"
        "fi\n"
        f'exec {sys.executable} "$@"\n',
    )
    return bin_dir


def python(
    tmp_path: Path, downloads: tuple[str, ...] = ("a-1-py3-none-any.whl", "pyaes-1.6.1.tar.gz")
) -> tuple[subprocess.CompletedProcess[str], dict[str, Path]]:
    places = {"PY_ROOT": tmp_path / "opt-py", "pyvenv": tmp_path / "venv", "pydl": tmp_path / "download"}
    places["PY_ROOT"].mkdir()
    (places["PY_ROOT"] / "stale").write_text("old\n", encoding="utf-8")
    done = run_block(relocated("python", places), tmp_path, python_bin(tmp_path, downloads))
    return done, places


def pip_calls(tmp_path: Path) -> list[str]:
    return [line for line in (tmp_path / "pip.log").read_text(encoding="utf-8").splitlines() if line.startswith("pip ")]


def test_python_takes_nothing_unchecked_from_the_index(tmp_path: Path) -> None:
    done, places = python(tmp_path)
    assert done.returncode == 0, done.stderr
    calls = pip_calls(tmp_path)
    assert [call.split()[1] for call in calls] == ["install", "download", "wheel"]
    install, download, wheel = calls
    assert install == f"pip install -q --require-hashes --no-deps -r {places['pydl']}/build.txt"
    assert download == (
        f"pip download -q --require-hashes --no-deps --no-build-isolation -r {LOCK} -d {places['pydl']}"
    )
    assert "--no-index --no-deps --no-build-isolation" in wheel
    for call in calls:
        assert "--require-hashes" in call or "--no-index" in call, call
    # the build backend the install got: the hashed entries of setuptools and wheel, and nothing else
    requirements = [
        line for line in (tmp_path / "pip.log").read_text(encoding="utf-8").splitlines() if "requirements:" in line
    ]
    build = requirements[0]
    assert build.count("--hash=sha256:") >= 2
    assert sorted(re.findall(r"(\S+)==", build)) == ["setuptools", "wheel"]
    wheels = sorted(path.name for path in (places["PY_ROOT"] / "wheels").iterdir())
    assert wheels == ["a-1-py3-none-any.whl", "pyaes-1.6.1-py3-none-any.whl"]
    assert (places["PY_ROOT"] / "python-ci.txt").read_bytes() == LOCK.read_bytes()
    assert not (places["PY_ROOT"] / "stale").exists()
    assert not places["pyvenv"].exists()
    assert not places["pydl"].exists()
    for path in [places["PY_ROOT"], *places["PY_ROOT"].rglob("*")]:
        assert not path.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH), path


def test_an_unexpected_download_stops_the_build(tmp_path: Path) -> None:
    done, _places = python(tmp_path, ("a-1-py3-none-any.whl", "other-1.egg"))
    assert done.returncode == 1
    assert "unexpected Python download" in done.stderr


@pytest.mark.parametrize("drop", ["setuptools", "wheel"])
def test_a_lock_without_a_hashed_build_backend_stops_before_any_pip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drop: str
) -> None:
    text = LOCK.read_text(encoding="utf-8")
    entry = next(match.group(0) for match in ENTRY.finditer(text) if match.group(1) == drop)
    images = tmp_path / "images"
    (images / "workvm").mkdir(parents=True)
    (images / "workvm" / "python-ci.txt").write_text(text.replace(entry, entry.split(" \\")[0]), encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "IMAGES", images)
    done, _places = python(tmp_path)
    assert done.returncode != 0
    assert "lacks hashed entries of setuptools and wheel" in done.stderr
    assert not (tmp_path / "pip.log").exists() or pip_calls(tmp_path) == []


# --- the lock --------------------------------------------------------------------------------------------------------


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
