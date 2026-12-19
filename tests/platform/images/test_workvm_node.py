"""The Node.js runtimes of the work image (images/README.md, "Node.js runtimes"): the selector `workvm-node` and its
consumer, the Node.js step of `scripts/agent_ci_check.py`.

The default runtime stays the one on PATH; a job names another one explicitly. A runtime counts only when its
directory belongs to the expected owner and nobody else may write it, and when its node answers with the version its
directory names. On an image without the runtime the consumer falls back to a download it checks against the release's
SHA-256 list before unpacking."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path

import pytest

from agent_runner.workvm import image

ROOT = Path(__file__).resolve().parents[3]


def _constant(path: Path, name: str) -> str:
    """A string constant of a script, read without importing it."""
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == [name]:
            return str(ast.literal_eval(node.value))
    raise AssertionError(f"{name} not in {path}")


NODE_SCRIPT = _constant(ROOT / "scripts" / "agent_ci_check.py", "NODE_SCRIPT")
IMAGES = ROOT / "images"
SELECTOR = IMAGES / "workvm" / "files" / "usr" / "local" / "bin" / "workvm-node"
PROVISION = IMAGES / "workvm" / "provision.sh"
VERSIONS = json.loads((IMAGES / "versions.json").read_text(encoding="utf-8"))


CONSTANTS = (
    "DEFAULT_DIR=/usr/local/lib/nodejs",
    "SIDE_ROOT=/opt",
    "OWNER=0",
    "NODE_TIMEOUT_S=10",
    "NODE_ON_PATH=/usr/local/bin/node",
)
"""The trust constants of the deployed selector: never read from the environment."""


def runtime(root: Path, version: str, *, mode: int = 0o755) -> Path:
    """A fake runtime laid out as an official tarball: `bin/node` answers `v<version>`, `bin/npm` is a link to
    `lib/node_modules/npm/bin/npm-cli.js`, a script of `env node` that prints the version JSON of its node."""
    (root / "bin").mkdir(parents=True)
    cli = root / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js"
    cli.parent.mkdir(parents=True)
    report = '{\\"npm\\": \\"11.0.0\\", \\"node\\": \\"${NODE_SELF#v}\\"}'
    cli.write_text(f'#!/usr/bin/env node\necho "{report}"\n', encoding="utf-8")
    # The fake node runs a script it is given (as `env node` does with npm-cli.js) and names itself in NODE_SELF.
    (root / "bin" / "node").write_text(
        f'#!/bin/sh\nif [ -f "$1" ]; then NODE_SELF=v{version} exec sh "$@"; fi\necho v{version}\n', encoding="utf-8"
    )
    (root / "bin" / "npm").symlink_to("../lib/node_modules/npm/bin/npm-cli.js")
    for path in (root / "bin" / "node", cli, root / "bin"):
        path.chmod(0o755)
    root.chmod(mode)
    return root


@pytest.fixture
def opt(tmp_path: Path) -> Path:
    opt = tmp_path / "opt"
    opt.mkdir()
    runtime(tmp_path / "default", "26.13.1")
    runtime(opt / "node-v24.24.0", "24.24.0")
    runtime(opt / "node-v24.9.0", "24.9.0")
    return opt


def isolated(opt: Path, owner: int | None = None, inject: str = "") -> Path:
    """A copy of the selector whose constants name the fixture and the test account; the deployed file is never
    run with places of the test, and nothing of the environment changes what it trusts."""
    text = SELECTOR.read_text(encoding="utf-8")
    for line, value in zip(
        CONSTANTS,
        (
            f"DEFAULT_DIR={opt.parent / 'default'}",
            f"SIDE_ROOT={opt}",
            f"OWNER={os.getuid() if owner is None else owner}",
            "NODE_TIMEOUT_S=2",
            f"NODE_ON_PATH={opt.parent / 'localbin' / 'node'}",
        ),
        strict=True,
    ):
        assert text.count(f"\n{line}\n") == 1
        text = text.replace(f"\n{line}\n", f"\n{value}\n")
    if inject:  # a broken `resolve` for the selftest's last check: the line runs first in resolve
        anchor = "  local spec=$1 version dir best='' best_dir=''\n"
        assert text.count(anchor) == 1
        text = text.replace(anchor, anchor + inject + "\n")
    copy = opt.parent / "workvm-node"
    copy.write_text(text, encoding="utf-8")
    return copy


def selector(
    opt: Path, *args: str, owner: int | None = None, env: dict[str, str] | None = None, inject: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(isolated(opt, owner, inject)), *args],
        env={"PATH": "/usr/bin:/bin", **(env or {})},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_the_deployed_selector_trusts_only_its_constants() -> None:
    """Review of agent#1854: no environment variable may name the places or the owner the selector trusts."""
    text = SELECTOR.read_text(encoding="utf-8")
    for line in CONSTANTS:
        assert f"\n{line}\n" in text
    assert not re.search(r"\$\{?(WORKVM_|[A-Z_]*NODE_(ROOT|OWNER|DIR))", text)


def test_the_environment_changes_nothing_the_selector_trusts(opt: Path, tmp_path: Path) -> None:
    planted = runtime(tmp_path / "planted" / "node-v24.99.0", "24.99.0")
    env = {"WORKVM_NODE_ROOT": str(planted.parent), "WORKVM_NODE_DEFAULT_DIR": str(planted), "WORKVM_NODE_OWNER": "0"}
    assert Path(selector(opt, "dir", "24", env=env).stdout.strip()) == opt / "node-v24.24.0"


def test_list_names_the_default_first_and_every_side_by_side_runtime(opt: Path) -> None:
    done = selector(opt, "list")
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert lines[0] == f"26.13.1 {opt.parent / 'default'}"
    assert sorted(lines[1:]) == [f"24.24.0 {opt / 'node-v24.24.0'}", f"24.9.0 {opt / 'node-v24.9.0'}"]


@pytest.mark.parametrize(
    ("spec", "found"),
    [
        ("24", "node-v24.24.0"),  # the newest of the major, by version order, not by text
        ("v24", "node-v24.24.0"),
        ("24.24", "node-v24.24.0"),
        ("24.24.0", "node-v24.24.0"),
        ("v24.9.0", "node-v24.9.0"),
        ("26", "../default"),
        ("default", "../default"),
    ],
)
def test_dir_selects_exactly_and_by_prefix(opt: Path, spec: str, found: str) -> None:
    done = selector(opt, "dir", spec)
    assert done.returncode == 0, done.stderr
    assert Path(done.stdout.strip()).resolve() == (opt / found).resolve()


@pytest.mark.parametrize("spec", ["2", "24.2", "24.24.1", "22", "25"])
def test_a_runtime_the_image_lacks_is_exit_3(opt: Path, spec: str) -> None:
    """A prefix matches on a dot boundary only: `2` is not 24 or 26, `24.2` is not 24.24."""
    done = selector(opt, "dir", spec)
    assert (done.returncode, done.stdout) == (3, "")


@pytest.mark.parametrize("spec", ["lts/*", "../node-v24.24.0", "24.x", ">=24", "24 ", "", "24;id", "$(id)"])
def test_an_untrusted_spec_is_refused_with_exit_2(opt: Path, spec: str) -> None:
    done = selector(opt, "dir", spec)
    assert (done.returncode, done.stdout) == (2, "")
    assert "unsupported version spec" in done.stderr


def test_exec_puts_the_chosen_runtime_first_and_keeps_the_arguments(opt: Path) -> None:
    done = selector(opt, "exec", "24", "--", "bash", "-c", 'echo "$(node --version) $1"', "-", "a b")
    assert (done.returncode, done.stdout) == (0, "v24.24.0 a b\n"), done.stderr
    assert selector(opt, "exec", "24", "node", "--version").returncode == 2  # the `--` is required


def test_a_runtime_others_may_write_does_not_count(opt: Path) -> None:
    """A job of the VM could replace its node; the selector skips it rather than run it."""
    (opt / "node-v24.24.0").chmod(0o775)
    assert Path(selector(opt, "dir", "24").stdout.strip()) == opt / "node-v24.9.0"
    (opt / "node-v24.9.0" / "bin" / "node").chmod(0o757)
    assert selector(opt, "dir", "24").returncode == 3


def test_a_runtime_of_another_owner_does_not_count(opt: Path) -> None:
    assert selector(opt, "dir", "24.24.0", owner=os.getuid() + 1).returncode == 3


def test_a_runtime_whose_node_names_another_version_or_a_link_does_not_count(opt: Path) -> None:
    """A changed pin: the directory says 24.24.0, its node something else (a half-replaced or planted tree)."""
    (opt / "node-v24.24.0" / "bin" / "node").write_text("#!/bin/sh\necho v24.25.0\n", encoding="utf-8")
    (opt / "node-v24.30.0").symlink_to(opt / "node-v24.9.0")
    runtime(opt / "node-v24.31.0.part", "24.31.0")
    assert Path(selector(opt, "dir", "24").stdout.strip()) == opt / "node-v24.9.0"


def test_symlinked_executables_do_not_count(opt: Path, tmp_path: Path) -> None:
    """Review of agent#1854: a node that is a link, or an npm that leaves its runtime, could run anything."""
    outside = runtime(tmp_path / "elsewhere", "24.24.0")
    node = opt / "node-v24.24.0" / "bin" / "node"
    node.unlink()
    node.symlink_to(outside / "bin" / "node")
    assert Path(selector(opt, "dir", "24").stdout.strip()) == opt / "node-v24.9.0"
    npm = opt / "node-v24.9.0" / "bin" / "npm"
    npm.unlink()
    npm.symlink_to(outside / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js")
    assert selector(opt, "dir", "24").returncode == 3
    assert selector(opt, "dir", "26").returncode == 0


@pytest.mark.parametrize(
    "body",
    [
        "#!/bin/sh\nexit 1\n",  # a node that fails
        "#!/bin/sh\necho garbage\n",  # a node that answers no version
        "#!/bin/sh\nexec sleep 30\n",  # a node that hangs: ended after NODE_TIMEOUT_S
        "not a script\n",  # a node that cannot run
    ],
)
def test_a_malformed_runtime_never_breaks_the_other_choices(opt: Path, body: str) -> None:
    """Review of agent#1854: an optional runtime that fails is skipped; every other one is listed and chosen."""
    bad = runtime(opt / "node-v24.30.0", "24.30.0")
    (bad / "bin" / "node").write_text(body, encoding="utf-8")
    (opt / "node-v24.31.0").mkdir()  # no bin at all
    done = selector(opt, "list")
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[0].split()[0] == "26.13.1"
    assert sorted(line.split()[0] for line in done.stdout.splitlines()[1:]) == ["24.24.0", "24.9.0"]
    assert Path(selector(opt, "dir", "24").stdout.strip()) == opt / "node-v24.24.0"
    assert Path(selector(opt, "dir", "default").stdout.strip()) == opt.parent / "default"


def test_npm_runs_on_the_chosen_runtime(opt: Path) -> None:
    """Review of agent#1854: npm is a script of `env node`; under `exec` it runs on the chosen node, not the
    default one first on PATH."""
    default_bin = opt.parent / "default" / "bin"
    done = selector(opt, "exec", "24.9", "--", "npm", "version", "--json", env={"PATH": f"{default_bin}:/usr/bin:/bin"})
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["node"] == "24.9.0"


def test_a_missing_default_is_exit_3(opt: Path) -> None:
    (opt.parent / "default" / "bin" / "node").unlink()
    assert selector(opt, "dir", "default").returncode == 3
    assert selector(opt, "dir", "24.24.0").returncode == 0


def test_the_image_installs_and_checks_the_pinned_runtime_side_by_side() -> None:
    text = PROVISION.read_text(encoding="utf-8")
    assert re.fullmatch(r"24\.\d+\.\d+", VERSIONS["node24"])
    assert VERSIONS["node24_tarball_url"] == (
        f"https://nodejs.org/dist/v{VERSIONS['node24']}/node-v{VERSIONS['node24']}-linux-arm64.tar.xz"
    )
    assert re.fullmatch(r"[0-9a-f]{64}", VERSIONS["node24_tarball_sha256"])
    # the default stays the one on PATH, the side-by-side runtime is never linked into it
    assert text.index('fetch "$(version node24_tarball_url)" "$node24_sha256"') > text.index(
        'ln -sf "/usr/local/lib/nodejs/bin/$tool" "/usr/local/bin/$tool"'
    )
    assert "/usr/local/bin/node" not in text.split('log "Node $(version node24) side by side"')[1].split("log ")[0]
    assert "node24_dir=/opt/node-v$node24_version" in text
    assert "/usr/local/bin/workvm-node selftest" in text
    assert image.NODE_RUNTIMES_CHECK in image.SMOKE_SCRIPT.split(" && ")
    assert {"node24", "node24_tarball_url", "node24_tarball_sha256"} <= set(image.SOURCE_PINS)


# The image's own check: `workvm-node selftest` (image.NODE_RUNTIMES_CHECK), run on an image-like fixture


@pytest.fixture
def image_opt(tmp_path: Path) -> Path:
    """An image as provision.sh leaves it: the default runtime with its node linked as NODE_ON_PATH, and one pinned
    runtime of another major side by side with its digest record."""
    opt = tmp_path / "opt"
    opt.mkdir()
    default = runtime(tmp_path / "default", "26.13.1")
    side = runtime(opt / "node-v24.24.0", "24.24.0")
    (side / ".workvm-tarball.sha256").write_text(f"{'0' * 64}  node-v24.24.0-linux-arm64.tar.xz\n", encoding="utf-8")
    (tmp_path / "localbin").mkdir()
    (tmp_path / "localbin" / "node").symlink_to(default / "bin" / "node")
    return opt


def selftest(opt: Path, *, on_path: bool = True, inject: str = "") -> subprocess.CompletedProcess[str]:
    path = f"{opt.parent / 'localbin'}:/usr/bin:/bin" if on_path else "/usr/bin:/bin"
    return selector(opt, "selftest", env={"PATH": path}, inject=inject)


def test_the_selftest_fails_when_resolve_accepts_a_refused_spec(image_opt: Path) -> None:
    """Review 1 of agent#1873: the selftest's last check guards `resolve`; a copy whose resolve accepts `lts/*`
    passes every other check and fails exactly there."""
    done = selftest(image_opt, inject='  [ "$spec" = "lts/*" ] && { echo "$DEFAULT_DIR"; return; }')
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert "accepted 'lts/*'" in done.stderr


def test_the_selftest_fails_without_a_usable_default_runtime(image_opt: Path) -> None:
    (image_opt.parent / "default" / "bin" / "node").unlink()
    done = selftest(image_opt)
    assert done.returncode == 3
    assert "the image has no usable default runtime" in done.stderr
    assert "selftest passed" not in done.stdout


def test_the_selftest_passes_on_the_image_as_provision_leaves_it(image_opt: Path) -> None:
    done = selftest(image_opt)
    assert (done.returncode, done.stdout) == (0, "workvm-node: selftest passed\n"), done.stderr


def _wrong_exec(opt: Path) -> None:
    """A side runtime whose node answers its version only when it is not first on PATH, as under `exec`."""
    node = opt / "node-v24.24.0" / "bin" / "node"
    node.write_text(
        f'#!/bin/sh\ncase "$PATH" in {node.parent}:*) echo v24.0.0;; *) echo v24.24.0;; esac\n', encoding="utf-8"
    )


def _wrong_npm(opt: Path) -> None:
    cli = opt / "node-v24.24.0" / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js"
    cli.write_text('#!/usr/bin/env node\necho "{\\"node\\": \\"26.13.1\\"}"\n', encoding="utf-8")


def _moved_default(opt: Path) -> None:
    link = opt.parent / "localbin" / "node"
    link.unlink()
    link.symlink_to(opt / "node-v24.24.0" / "bin" / "node")


@pytest.mark.parametrize(
    ("breakage", "on_path", "message"),
    [
        (lambda opt: None, False, "node on PATH is not the default runtime"),
        (_moved_default, True, "default moved"),
        (lambda opt: runtime(opt / "node-v26.13.1", "26.13.1"), True, "exact 26.13.1 resolves to"),
        (lambda opt: runtime(opt / "node-v24.9.0", "24.9.0"), True, "major of 24.9.0"),
        (lambda opt: (opt / "node-v24.24.0" / ".workvm-tarball.sha256").unlink(), True, "has no digest record"),
        (_wrong_exec, True, "exec 24.24.0"),
        (_wrong_npm, True, "npm of 24.24.0 does not run on it"),
        (lambda opt: shutil.rmtree(opt / "node-v24.24.0"), True, "no side-by-side runtime"),
    ],
)
def test_the_selftest_fails_on_each_broken_image(
    image_opt: Path, breakage: Callable[[Path], object], on_path: bool, message: str
) -> None:
    """Review 2 of agent#1854: every check of the selftest the image build relies on fails when its fact breaks.
    The last check (a refused spec accepted) is a guard of `resolve`, whose refusals the spec tests above cover."""
    breakage(image_opt)
    done = selftest(image_opt, on_path=on_path)
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert message in done.stderr
    assert "selftest passed" not in done.stdout


def test_the_web_clients_nvmrc_is_served_by_the_image() -> None:
    """The consumer in this repository: web/.nvmrc names a major the image carries."""
    nvmrc = (ROOT / "web" / ".nvmrc").read_text(encoding="utf-8").strip()
    assert VERSIONS["node24"] == nvmrc or VERSIONS["node24"].startswith(f"{nvmrc}.")


# The consumer: the Node.js step of scripts/agent_ci_check.py


def fake_bin(tmp_path: Path, workvm_node: str | None) -> Path:
    """`curl` that serves `tmp_path/dist/<file>`, and a `workvm-node` with the given body (or exit 127: an old
    image)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/bash\nout= url=\nwhile [ $# -gt 0 ]; do case $1 in -o) out=$2; shift 2;; --retry) shift 2;; "
        '-*) shift;; *) url=$1; shift;; esac; done\necho "$url" >>"$DIST/requests"\nsrc="$DIST/${url##*/}"\n'
        '[ -f "$src" ] || exit 22\nif [ -n "$out" ]; then cp "$src" "$out"; else cat "$src"; fi\n',
        encoding="utf-8",
    )
    node = bin_dir / "workvm-node"
    node.write_text(workvm_node or "#!/bin/sh\nexit 127\n", encoding="utf-8")
    for path in (curl, node):
        path.chmod(0o755)
    return bin_dir


def dist(tmp_path: Path, version: str, *, corrupt: bool = False) -> Path:
    arch = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "x64", "amd64": "x64"}[platform.machine().lower()]
    name = f"node-v{version}-linux-{arch}"
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:xz") as archive:
        body = f"#!/bin/sh\necho v{version}\n".encode()
        info = tarfile.TarInfo(f"{name}/bin/node")
        info.size, info.mode = len(body), 0o755
        archive.addfile(info, io.BytesIO(body))
    folder = tmp_path / "dist"
    folder.mkdir()
    (folder / f"{name}.tar.xz").write_bytes(data.getvalue())
    digest = hashlib.sha256(data.getvalue() + (b"x" if corrupt else b"")).hexdigest()
    (folder / "SHASUMS256.txt").write_text(f"{'0' * 64}  {name}.pkg\n{digest}  {name}.tar.xz\n", encoding="utf-8")
    return folder


def node_step(tmp_path: Path, bin_dir: Path, spec: str) -> subprocess.CompletedProcess[str]:
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "DIST": str(tmp_path / "dist")}
    return subprocess.run(
        ["bash", "-c", NODE_SCRIPT, "node", str(tmp_path / "ci" / "node"), spec],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_ci_step_links_the_images_runtime_and_downloads_nothing(tmp_path: Path) -> None:
    found = runtime(tmp_path / "opt" / "node-v24.24.0", "24.24.0")
    (tmp_path / "dist").mkdir()
    bin_dir = fake_bin(tmp_path, f'#!/bin/sh\n[ "$1 $2" = "dir 24" ] && echo {found}\n')
    done = node_step(tmp_path, bin_dir, "24")
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "ci" / "node").resolve() == found
    assert "Node.js v24.24.0 of the work image" in done.stdout
    assert not (tmp_path / "dist" / "requests").exists()


def node_version(path: Path) -> str:
    return subprocess.run([str(path / "bin" / "node"), "--version"], capture_output=True, text=True, check=True).stdout


def test_the_image_runtime_replaces_a_real_directory_of_the_cold_path_and_reruns(tmp_path: Path) -> None:
    """Review of agent#1854: `ln -sfn` into an existing real directory put the link inside it and left the cold
    path's node in use. The directory is replaced by the link, and a rerun keeps it."""
    found = runtime(tmp_path / "opt" / "node-v24.24.0", "24.24.0")
    (tmp_path / "dist").mkdir()
    old = runtime(tmp_path / "ci" / "node", "24.1.0")  # what a cold run left behind
    bin_dir = fake_bin(tmp_path, f'#!/bin/sh\n[ "$1 $2" = "dir 24" ] && echo {found}\n')
    for _ in range(2):
        done = node_step(tmp_path, bin_dir, "24")
        assert done.returncode == 0, done.stderr
        assert old.is_symlink()
        assert Path(os.readlink(old)) == found
        assert node_version(old) == "v24.24.0\n"
        assert sorted(path.name for path in found.iterdir()) == ["bin", "lib"]  # nothing was linked into it
    assert not (tmp_path / "dist" / "requests").exists()


def test_the_cold_path_replaces_a_link_of_an_earlier_run_without_touching_its_target(tmp_path: Path) -> None:
    found = runtime(tmp_path / "opt" / "node-v24.24.0", "24.24.0")
    (tmp_path / "ci").mkdir()
    (tmp_path / "ci" / "node").symlink_to(found)
    dist(tmp_path, "24.30.1")
    done = node_step(tmp_path, fake_bin(tmp_path, None), "24")
    assert done.returncode == 0, done.stderr
    assert not (tmp_path / "ci" / "node").is_symlink()
    assert node_version(tmp_path / "ci" / "node") == "v24.30.1\n"
    assert node_version(found) == "v24.24.0\n"


@pytest.mark.parametrize(
    "answer",
    [
        "echo relative/node-v24.24.0",  # no absolute path
        "echo {missing}",  # a directory that does not exist
        "echo {wrong}",  # a runtime of another major
        "echo {broken}",  # a runtime whose node fails
        "exit 3",  # the image has no such runtime
    ],
)
def test_a_selector_answer_the_step_cannot_use_falls_back_to_the_cold_path(tmp_path: Path, answer: str) -> None:
    """Review of agent#1854: a malformed runtime or answer never breaks the cold path."""
    wrong = runtime(tmp_path / "opt" / "node-v22.1.0", "22.1.0")
    broken = runtime(tmp_path / "opt" / "node-v24.24.0", "24.24.0")
    (broken / "bin" / "node").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    body = answer.format(missing=tmp_path / "nowhere", wrong=wrong, broken=broken)
    dist(tmp_path, "24.30.1")
    done = node_step(tmp_path, fake_bin(tmp_path, f"#!/bin/sh\n{body}\n"), "24")
    assert done.returncode == 0, done.stderr
    assert node_version(tmp_path / "ci" / "node") == "v24.30.1\n"


def test_an_old_image_falls_back_to_the_checked_download(tmp_path: Path) -> None:
    dist(tmp_path, "24.30.1")
    done = node_step(tmp_path, fake_bin(tmp_path, None), "24")
    assert done.returncode == 0, done.stderr
    node = tmp_path / "ci" / "node" / "bin" / "node"
    assert subprocess.run([str(node)], capture_output=True, text=True, check=True).stdout == "v24.30.1\n"
    assert (tmp_path / "dist" / "requests").read_text(encoding="utf-8").splitlines() == [
        "https://nodejs.org/dist/latest-v24.x/SHASUMS256.txt",
        f"https://nodejs.org/dist/latest-v24.x/{next((tmp_path / 'dist').glob('*.tar.xz')).name}",
    ]


def test_a_corrupt_download_is_never_unpacked(tmp_path: Path) -> None:
    dist(tmp_path, "24.30.1", corrupt=True)
    done = node_step(tmp_path, fake_bin(tmp_path, None), "24")
    assert done.returncode != 0
    assert not (tmp_path / "ci" / "node").exists()


def test_a_spec_the_image_lacks_and_the_fallback_cannot_name_fails(tmp_path: Path) -> None:
    (tmp_path / "dist").mkdir()
    done = node_step(tmp_path, fake_bin(tmp_path, "#!/bin/sh\nexit 2\n"), "lts/*")
    assert done.returncode == 2
    assert "names no major" in done.stderr
    assert not (tmp_path / "dist" / "requests").exists()
