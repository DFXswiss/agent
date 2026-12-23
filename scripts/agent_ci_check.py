"""One check of this repository on the platform CI (ADR-817): the command of every check of `.agent/ci.json`.

    python3 -I scripts/agent_ci_check.py platform|legacy|static|web

The CI controller (spec 16 section 18.1) runs it as root in a fresh CI VM, in `/workspace`, which holds the head's
files from GitHub's archive (no `.git`), with the head it checks as `AGENT_CI_REPOSITORY`, `AGENT_CI_PULL_REQUEST`,
`AGENT_CI_HEAD_SHA` and `AGENT_CI_BASE_REF` (`agent_runner.ci.area.head_env`). The VM holds no credential, and this
script needs none: the repository is public. It runs each suite with the steps, options and gates of its GitHub
workflow, on the merge of the head into its base, as GitHub tests a pull request. The heavy GitHub workflows
(`test.yml`, `platform-runner.yml`, `platform-web.yml`) run only by hand there (ADR-863, ADR-889; also on the newest
staging head, where a person starts them through the release suites, ADR-1065 section 11); this script keeps the
pull request selection they had: `platform` runs what `scripts/ci_plan.py` selects for the change. Which check
starts when is the kind in `.agent/ci.json` (ADR-889): `static` is light, `platform`, `legacy` and `web` are heavy
and start only on a person's manual command.

1. **History** (`history`): many tests compare with the target branch (`test_legacy_untouched`, `test_hygiene`,
   `scripts/ci_plan.py`). The script makes `/workspace` a git checkout of the head without touching a file: `git
   init`, a partial fetch (`--filter=blob:none`: commits and trees, blobs on demand) of the head and of the base branch
   as `origin/<base>` from the public repository, and `git reset` to the head, which sets the index only. Then it
   merges the base into the head (`git merge --no-ff`), as GitHub checks out `refs/pull/<n>/merge` for a pull
   request's run; a change that does not merge fails the check there.
2. **Scope** (`scope`): the files the pull request changes since its merge base. A suite whose GitHub workflow would
   not run for them passes at once, naming why: `static` and `web` by the paths the gate of ADR-902 dispatched
   `platform-static.yml` for until ADR-1921 and the former `paths` of `platform-web.yml` (`STATIC_PATHS`,
   `WEB_PATHS`), `legacy` by the rule `legacy_needed` (the one the job `scope` of `test.yml` applied until that
   suite became manual-only, ADR-863). `platform` runs what
   `scripts/ci_plan.py platform` selects, as the job `plan` does.
3. **Tools** (`tools`): what GitHub's runner image has and the CI image does not - PostgreSQL 16, Node.js of
   `web/.nvmrc`, Rust (`rustup`, the OPAQUE binding needs 1.85), a virtual environment with the package - and an
   account `ci`: PostgreSQL's `initdb` refuses root, and GitHub runs its jobs as such an account too. Only the guest
   tests that need root (`-m linux`) run as root, as `platform-guest-linux.yml` runs them with `sudo`.
   A work image that carries them (images/README.md, "Node.js runtimes" and "CI toolchains") saves the installs:
   PostgreSQL 16 without apt (a fresh cluster of this job), the Node.js of `web/.nvmrc`, the Rust of the head's pin
   with this job's own CARGO_HOME, and the hash-checked wheels into this job's own virtual environment; each is used
   only when root owns it and nobody else may write it, and anything else installs as before.
4. **The suite** (`suite`), with the steps, options and coverage gates of its workflow: `platform` (the shards, the
   guest tests and `combine` in one VM with every CPU as an xdist worker; its PostgreSQL keeps the data directory and
   WAL in a tmpfs of `PG_TMPFS_SIZE`, as the workflows' service containers since #2117, and prints how full it is after
   the tests, also after failed ones, with the end of the server's log when it no longer runs; a CI VM with less than
   `PG_TMPFS_MIN_GIB` GiB keeps them on disk and says so, so its COMMITs then wait for the VM disk's flush), `legacy`
   (the shards with `fail_under`, then the `timing` tests without coverage), `static` (`make platform-lint
   platform-types`), `web` (`build:check`, `lint`, `typecheck`, `test:coverage`, `build`).

Every step is printed before it runs; the first that fails ends the check with its exit code. The output goes with the
check's VM (agent.dfx.swiss stores only its size, ADR-080 addendum of 2026-12-12); GitHub gets only the state
(`agent/ci`).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITES = ("platform", "legacy", "static", "web")
USER = "ci"
VENV = "/opt/agent-ci/venv"
NODE_DIR = "/opt/agent-ci/node"
CARGO_HOME = "/opt/agent-ci/cargo"
RUSTUP_HOME = "/opt/agent-ci/rustup"
BROWSERS = "/opt/agent-ci/ms-playwright"
HUB_PG = "postgresql://postgres:postgres@127.0.0.1:5432/postgres"
LEGACY_PG = "host=127.0.0.1 port=5432 user=agent dbname=postgres"
RECORD_PG = "host=127.0.0.1 port=5433 user=agent dbname=postgres"
NODE_SCRIPT = (
    'set -euo pipefail; dir=$1 spec=$2; mkdir -p "$(dirname "$dir")"; '
    'if found=$(timeout 30 workvm-node dir "$spec" 2>/dev/null) && [[ $found == /* && -d $found ]] '
    '&& v=$(timeout 30 "$found/bin/node" --version 2>/dev/null) '
    '&& [[ ${v#v} == "${spec#v}" || ${v#v} == "${spec#v}".* ]]; '
    'then rm -rf "$dir"; ln -s "$found" "$dir"; '
    '[ "$("$dir/bin/node" --version)" = "$v" ]; echo "agent-ci: Node.js $v of the work image ($found)"; exit 0; fi; '
    '[[ $spec =~ ^[0-9]+$ ]] || { echo "agent-ci: web/.nvmrc names no major: $spec" >&2; exit 2; }; '
    'arch=$(uname -m | sed "s/aarch64/arm64/;s/x86_64/x64/"); base="https://nodejs.org/dist/latest-v$spec.x"; '
    'tmp=$(mktemp -d); sums=$(curl -fsSL --retry 3 "$base/SHASUMS256.txt"); '
    'line=$(grep -E "^[0-9a-f]{64}  node-v[0-9.]+-linux-$arch\\.tar\\.xz$" <<<"$sums" | head -n 1 || true); '
    '[ -n "$line" ] || { echo "agent-ci: no Node.js $spec for $arch" >&2; exit 1; }; file=${line##* }; '
    'curl -fsSL --retry 3 -o "$tmp/$file" "$base/$file"; (cd "$tmp" && sha256sum -c --quiet <<<"$line"); '
    'rm -rf "$dir"; mkdir -p "$dir"; tar -xJf "$tmp/$file" --strip-components=1 --no-same-owner -C "$dir"; '
    'rm -rf "$tmp"'
)
"""The Node.js of `web/.nvmrc` at `NODE_DIR` (`$1`, spec `$2`): the work image's runtime when it has one for the spec
(`workvm-node`, images/README.md "Node.js runtimes"), linked and not copied, once its node answers with a version of
the spec; whatever stood at `NODE_DIR` before (a directory of an earlier cold run, an earlier link) is replaced, never
linked into. Otherwise (an image before the side-by-side runtimes, a `.nvmrc` the image does not carry, a selector
answer that cannot be used) the newest release of that major from nodejs.org, checked against the SHA-256 of its
`SHASUMS256.txt` before it is unpacked."""
PG_VERSION = "16"
"""PostgreSQL of Ubuntu 24.04, the CI image's base, as in the workflows' `postgres:16` service containers."""
STATIC_PATHS = (
    "src/**",
    "scripts/**",
    "deploy/monitoring/**",
    "tests/platform/**",
    "native/**",
    "pyproject.toml",
    "Makefile",
    ".agent/migrations.json",
    ".github/workflows/platform-static.yml",
)
"""The paths for which the gate `ci-after-review-1.yml` dispatched `platform-static.yml` until ADR-1921 (the `paths`
that workflow's pull_request trigger had until ADR-902); since ADR-1921 the gate dispatches it for every change, and
only this platform check keeps the paths (`tests/platform/test_agent_ci_check.py` pins them)."""
MARKDOWN_PATHS = ("*.md",)
"""Every Markdown file (`*` crosses `/`, as in `fnmatch`): `make platform-lint` checks its layout (ADR-1040), so the
check `static` runs for a change of Markdown files alone, beyond the paths of the gate."""
WEB_PATHS = (
    "web/**",
    "contracts/**",
    "tests/vectors/**",
    "src/agent_platform/guide.md",
    ".github/workflows/platform-web.yml",
)
"""The `paths` `platform-web.yml` had while it ran on pull requests (ADR-854); since ADR-889 it is a heavy suite that
runs only by hand, and these paths keep the scope of the platform check `web`."""
LEGACY_ALWAYS = (
    "scripts/pytest_shard.py",
    "tests/platform/conftest.py",
    "tests/platform/threadcheck.py",
    "src/agent_runner/__init__.py",
    "src/agent_runner/bulkio.py",
)
LEGACY_NEVER = (
    "src/agent_hub/*",
    "src/agent_runner/*",
    "src/agent_guest/*",
    "src/agent_doubles/*",
    "src/agent_platform/*",
    "tests/platform/*",
    "docs/platform/*",
    "contracts/*",
    "scripts/*",
    "images/*",
    "deploy/monitoring/*",
    "web/*",
    "native/*",
    "e2e/platform/*",
    "Makefile",
    ".coveragerc-platform",
    ".agent/ci.json",
)
"""The case patterns of the job `scope` of `test.yml`, in its order: the files of `LEGACY_ALWAYS` run the legacy
suite, then the platform areas of ADR-001 do not, and every other file does (a test keeps both equal)."""


class CheckFailed(Exception):
    """A step ended other than 0; the check ends with its exit code."""

    def __init__(self, code: int, what: str) -> None:
        super().__init__(f"{what} ended with {code}")
        self.code = code


@dataclass(frozen=True)
class Head:
    """The head the controller named (`AGENT_CI_*`)."""

    repo: str
    number: int
    sha: str
    base: str


def head_of(env: Mapping[str, str]) -> Head:
    repo, number = env.get("AGENT_CI_REPOSITORY", ""), env.get("AGENT_CI_PULL_REQUEST", "")
    sha, base = env.get("AGENT_CI_HEAD_SHA", ""), env.get("AGENT_CI_BASE_REF", "")
    if not repo or not number.isdigit() or len(sha) != 40 or not base:
        raise CheckFailed(2, "the platform CI named no head (AGENT_CI_*): a controller before ADR-817")
    return Head(repo, int(number), sha, base)


Run = Callable[[Sequence[str], Mapping[str, str]], int]
Read = Callable[[Sequence[str], Mapping[str, str]], tuple[int, str]]


def _run(argv: Sequence[str], env: Mapping[str, str]) -> int:
    return subprocess.run(list(argv), cwd=ROOT, env={**os.environ, **env}, check=False).returncode


def _read(argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
    done = subprocess.run(list(argv), cwd=ROOT, env={**os.environ, **env}, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout


@dataclass
class Steps:
    """Runs the steps of one check (`run` and `read` are replaced in the tests); `log` receives each step before it
    runs."""

    run: Run = _run
    read: Read = _read
    log: Callable[[str], None] = field(default=lambda line: print(line, flush=True))
    """Flushed at once, so each line stands before the output of the step it names."""
    done: list[str] = field(default_factory=list)

    def __call__(self, argv: Sequence[str], env: Mapping[str, str] | None = None, *, what: str) -> None:
        self.log(f"agent-ci: {what}")
        self.done.append(what)
        code = self.run(argv, dict(env or {}))
        if code != 0:
            raise CheckFailed(code, what)

    def output(self, argv: Sequence[str], env: Mapping[str, str] | None = None) -> str:
        """The standard output of a command that only reads (git, the plan); a failure ends the check."""
        code, text = self.read(argv, dict(env or {}))
        if code != 0:
            raise CheckFailed(code, " ".join(argv[:3]))
        return text


def as_user(argv: Sequence[str], env: Mapping[str, str]) -> list[str]:
    """`argv` as the account `ci` with `env`. `runuser -u` keeps root's environment except `HOME`, `SHELL`, `USER` and
    `LOGNAME`, so `env` sets `PATH` and `HOME` for the account; root's environment holds no credential in the CI VM."""
    pairs = [f"{name}={value}" for name, value in env.items()]
    return ["runuser", "-u", USER, "--", "env", f"PATH={tool_path()}", f"HOME=/home/{USER}", *pairs, *argv]


def tool_path() -> str:
    return f"{VENV}/bin:{NODE_DIR}/bin:{CARGO_HOME}/bin:{pg_bin()}:/usr/local/bin:/usr/bin:/bin"


def pg_bin(root: Path = Path("/usr/lib/postgresql")) -> str:
    """The newest PostgreSQL's binaries (`initdb` for the runner's ephemeral clusters), as the workflows find them."""
    found = sorted(root.glob("*/bin"), key=lambda path: int(path.parent.name) if path.parent.name.isdigit() else 0)
    return str(found[-1]) if found else str(root / PG_VERSION / "bin")


def pg_version() -> str:
    """The version directory of `pg_bin` (the cluster commands name it)."""
    return Path(pg_bin()).parent.name


def _checkout() -> bool:
    """Whether the workspace is a git checkout already (a run outside the CI VM). `stat`, never `Path.exists`
    (CONTRIBUTING.md, "Python versions"): only a missing `.git` is no checkout; one that cannot be read ends the
    check."""
    try:
        (ROOT / ".git").stat()
    except FileNotFoundError:
        return False
    except OSError as error:
        raise CheckFailed(1, f"{ROOT / '.git'} cannot be read ({error.strerror})") from error
    return True


def history(steps: Steps, head: Head) -> None:
    """Module docstring step 1. Root reads the checkout after it belongs to the account `ci` (the plan, the scope), so
    git is told to trust it."""
    steps(["git", "config", "--global", "--add", "safe.directory", str(ROOT)], what="git trusts the workspace")
    if _checkout():
        return
    steps(["git", "init", "-q"], what="git init")
    steps(["git", "remote", "add", "origin", f"https://github.com/{head.repo}.git"], what="git remote")
    steps(
        [
            "git",
            "fetch",
            "-q",
            "--filter=blob:none",
            "origin",
            head.sha,
            f"+refs/heads/{head.base}:refs/remotes/origin/{head.base}",
        ],
        what=f"git fetch {head.sha[:12]} and {head.base}",
    )
    steps(["git", "reset", "-q", head.sha], what="git reset (index only)")
    steps(
        [
            "git",
            "-c",
            "user.name=agent-ci",
            "-c",
            "user.email=agent-ci@localhost",
            "merge",
            "-q",
            "--no-ff",
            "--no-edit",
            f"origin/{head.base}",
        ],
        what=f"merge {head.base} into the head, as GitHub tests it",
    )


def scope(steps: Steps, head: Head) -> list[str]:
    """The files of the change since its merge base with the target branch, also the old name of a renamed one."""
    base = steps.output(["git", "merge-base", f"origin/{head.base}", head.sha]).strip()
    text = steps.output(["git", "diff", "--name-status", "--no-renames", base, head.sha])
    return sorted({line.split("\t")[-1] for line in text.splitlines() if "\t" in line})


def matches(path: str, patterns: Sequence[str]) -> bool:
    """GitHub's `paths` for these patterns: `**` any depth, otherwise an exact name."""
    return any(
        path.startswith(pattern[:-2]) if pattern.endswith("/**") else fnmatch.fnmatchcase(path, pattern)
        for pattern in patterns
    )


def legacy_needed(files: Sequence[str]) -> bool:
    """The rule of the job `scope` of `test.yml`; no files (an unreadable change) runs the suite."""
    if not files:
        return True
    for path in files:
        if path in LEGACY_ALWAYS or not any(fnmatch.fnmatchcase(path, pattern) for pattern in LEGACY_NEVER):
            return True
    return False


def tools(steps: Steps, suite: str) -> None:
    """Module docstring step 3: only what the suite needs. The legacy suite's container tests (`A38_TEST_DOCKER`) need
    the account in the group `docker`; the workspace belongs to it after the installs, which write into it as root
    (the editable install's metadata, the OPAQUE binding's build)."""
    steps(
        ["bash", "-c", f"id -u {USER} >/dev/null 2>&1 || useradd --create-home --shell /bin/bash {USER}"],
        what=f"account {USER}",
    )
    if suite == "legacy":
        steps(["usermod", "-aG", "docker", USER], what=f"{USER} may use docker")
    _install(steps, suite)
    steps(["chown", "-R", f"{USER}:{USER}", str(ROOT)], what="the workspace belongs to ci")


IMAGE_RUST = Path("/opt/rust/toolchain")
"""The Rust toolchain of the work image (images/README.md, "CI toolchains"): its bin holds rustc and cargo."""
IMAGE_WHEELS = Path("/opt/workvm-python/wheels")
"""The hash-checked wheels of the CI's extras in the work image (images/workvm/python-ci.txt)."""
IMAGE_PG = Path("/usr/lib/postgresql")
PG_CLUSTER_SCRIPT = (
    'pg_lsclusters -h | awk -v v="$1" \'$1 == v && $2 == "main" {f = 1} END {exit !f}\' '
    '|| pg_createcluster "$1" main --port 5432'
)
"""A fresh cluster `main` of this job when the VM has none (the work image holds no cluster and runs no server)."""
PG_TMPFS_SIZE = "10G"
"""The size of the tmpfs that holds the data directory and WAL of the check `platform` (`PG_TMPFS_SCRIPT`), as the job
`timing` of `platform-runner.yml`: a volume test of the timing suite grew its data directory past 4.45 GB on a work VM
(#2117); a tmpfs takes memory only for what is written. One that fills fails a statement that extends a table or a
temporary file ("No space left on device"), and the first WAL write that finds no room makes PostgreSQL PANIC and the
server stop, so the tests after it fail on the lost server, never a hidden pass; the step after the tests
(`PG_DF_SCRIPT`) then prints the end of the server's log."""
PG_TMPFS_MIN_GIB = 15
"""The least memory (GiB, `MemTotal` rounded down) of the CI VM for the tmpfs: the check's 8 cores get 16 GiB in every
class (`contracts/vm/packages.json`), which `MemTotal` shows a little below 16; a smaller VM keeps the cluster on disk
and says so."""
PG_TMPFS_SCRIPT = (
    "set -euo pipefail; v=$1 size=$2 least=$3; "
    'dir=$(pg_lsclusters -h | awk -v v="$v" \'$1 == v && $2 == "main" {print $6}\'); '
    '[ -n "$dir" ] || { echo "agent-ci: no cluster main of PostgreSQL $v" >&2; exit 1; }; '
    "gib=$(awk '/^MemTotal:/ {print int($2 / 1048576)}' /proc/meminfo); "
    'if [ "$gib" -lt "$least" ]; then echo "agent-ci: $gib GiB of memory, below $least GiB: the data directory and WAL '
    "stay on disk ($dir), so a COMMIT there waits for the VM disk's flush\"; exit 0; fi; "
    'if ! mountpoint -q "$dir"; then pg_ctlcluster "$v" main stop || true; mv "$dir" "$dir.disk"; '
    'install -d -o postgres -g postgres -m 0700 "$dir"; '
    'mount -t tmpfs -o "size=$size,mode=0700,uid=$(id -u postgres),gid=$(id -g postgres)" tmpfs "$dir"; '
    'cp -a "$dir.disk/." "$dir/"; rm -rf "$dir.disk"; pg_ctlcluster "$v" main start; fi; '
    'df -h "$dir"'
)
"""The data directory of the cluster `main`, with its WAL (`pg_wal` inside it), in a tmpfs of `$2` (`PG_TMPFS_SIZE`), as
the workflows' service containers keep theirs since #2117: a COMMIT flushes to memory, not to the CI VM's disk, so the
check's hub statements are not timed with the disk's flush. A VM with less memory than `$3` GiB (`PG_TMPFS_MIN_GIB`)
keeps the cluster on disk and prints why. Every durability setting stays as it is."""
PG_DF_SCRIPT = (
    "v=$1; "
    'read -r _ _ _ status _ dir log < <(pg_lsclusters -h | awk -v v="$v" \'$1 == v && $2 == "main"\'); '
    'df -h "$dir"; '
    'case "$status" in online*) ;; *) echo "agent-ci: the cluster main of PostgreSQL $v is ${status:-gone}; the end of '
    'its log ($log):"; tail -n 50 "$log";; esac'
)
"""How full the file system of the cluster's data directory is after the tests (the tmpfs, or a small VM's disk), and,
when the server no longer runs (a full tmpfs makes PostgreSQL PANIC and stop), the end of its log, which names the
cause."""
PG_DF_WHAT = "the test database's tmpfs"


def image_owned(path: Path) -> bool:
    """Whether `path` exists and its real path and every directory above it belong to root and nobody else may write
    them: only then is it the work image's own, not something a job of the VM could have put there."""
    try:
        real = path.resolve(strict=True)
        for part in (real, *real.parents):
            info = part.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                return False
    except (OSError, RuntimeError):
        return False
    return True


def image_rust(steps: Steps) -> bool:
    """Whether the work image's Rust is exactly the pin of the head's `images/versions.json` (`rust`); any other
    version, an unreadable pin or a toolchain that is not the image's takes rustup as before."""
    try:
        pin = json.loads((ROOT / "images/versions.json").read_text(encoding="utf-8")).get("rust")
    except (OSError, ValueError):
        return False
    if not isinstance(pin, str):
        return False
    for tool in ("rustc", "cargo"):  # the OPAQUE build needs both; a toolchain without cargo is not the image's
        if not image_owned(IMAGE_RUST / "bin" / tool):
            return False
        code, text = steps.read([str(IMAGE_RUST / "bin" / tool), "--version"], {})
        if code != 0 or text.split()[1:2] != [pin]:
            return False
    return True


def image_pg(steps: Steps) -> bool:
    """Whether the work image's PostgreSQL is complete: the server binaries and the cluster tools of
    postgresql-common, root's, and a `postgres` that answers with the major `PG_VERSION`. A half-installed or
    removed one takes apt as before."""
    bin_dir = IMAGE_PG / PG_VERSION / "bin"
    tools = [bin_dir / name for name in ("initdb", "postgres", "pg_ctl")]
    tools += [Path("/usr/bin/pg_createcluster"), Path("/usr/bin/pg_lsclusters")]
    if not all(image_owned(tool) for tool in tools):
        return False
    code, text = steps.read([str(bin_dir / "postgres"), "--version"], {})
    found = re.match(r"postgres \(PostgreSQL\) (\d+)\.", text)
    return code == 0 and found is not None and found.group(1) == PG_VERSION


def _install(steps: Steps, suite: str) -> None:
    if suite in ("platform", "legacy"):
        if image_pg(steps):
            steps(["bash", "-c", PG_CLUSTER_SCRIPT, "pg", PG_VERSION], what="PostgreSQL of the work image")
        else:
            steps(["apt-get", "-qq", "update"], what="apt-get update")
            steps(
                ["apt-get", "-qq", "install", "-y", "postgresql", "postgresql-contrib"],
                {"DEBIAN_FRONTEND": "noninteractive"},
                what="PostgreSQL",
            )
            # On an older image the package created `main` itself; on a work image whose PostgreSQL did not pass
            # image_pg the package is configured already and cluster creation is off (images/README.md), so apt
            # creates none: the job's own cluster comes from the script, which leaves an existing `main` alone.
            steps(["bash", "-c", PG_CLUSTER_SCRIPT, "pg", pg_version()], what="PostgreSQL cluster of this job")
    if suite in ("platform", "web"):
        version = (ROOT / "web/.nvmrc").read_text(encoding="utf-8").strip()
        steps(["bash", "-c", NODE_SCRIPT, "node", NODE_DIR, version], what=f"Node.js {version}")
    if suite == "web":
        return
    steps(["python3", "-m", "venv", VENV], what="virtual environment")
    extras = "test" if suite == "legacy" else "platform,platform-test,login"
    packages = [f".[{extras}]"] + (["pytest-xdist>=3.8"] if suite == "legacy" else [])
    if image_owned(IMAGE_WHEELS):
        # The image's wheels first, without the network; a head whose pyproject.toml needs other versions than the
        # image's lock gets the index, as before. Both install into this job's own virtual environment.
        pip = f"{VENV}/bin/pip"
        steps(
            [
                "bash",
                "-c",
                f'{pip} install -q --no-index --find-links {IMAGE_WHEELS} -e "$@" || '
                f'{{ echo "agent-ci: the image wheels do not fit this head; the index follows"; '
                f'{pip} install -q -e "$@"; }}',
                "pip",
                *packages,
            ],
            what=f"pip install .[{extras}] (image wheels first)",
        )
    else:
        steps([f"{VENV}/bin/pip", "install", "-q", "-e", *packages], what=f"pip install .[{extras}]")
    if suite == "platform":
        rust = {"CARGO_HOME": CARGO_HOME, "RUSTUP_HOME": RUSTUP_HOME}
        path = tool_path()
        if image_rust(steps):
            # The image's toolchain on PATH; CARGO_HOME stays this job's, so the crates and the build are the job's.
            steps.log(f"agent-ci: Rust of the work image ({IMAGE_RUST})")
            path = f"{IMAGE_RUST}/bin:{path}"
        else:
            steps(
                ["bash", "-c", "curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal --no-modify-path"],
                rust,
                what="Rust (rustup)",
            )
        steps(
            [f"{VENV}/bin/pip", "wheel", "-q", "--no-deps", "--wheel-dir", "/opt/agent-ci/wheel", "./native/opaque"],
            {**rust, "PATH": path},
            what="OPAQUE binding",
        )
        steps(
            ["bash", "-c", f"{VENV}/bin/pip install -q --no-index --no-deps /opt/agent-ci/wheel/agent_opaque-*.whl"],
            what="install the OPAQUE binding",
        )
        steps(
            [f"{VENV}/bin/python", "-m", "playwright", "install", "--with-deps", "chromium"],
            {"PLAYWRIGHT_BROWSERS_PATH": BROWSERS},
            what="Chromium (Playwright)",
        )


def postgres(steps: Steps, suite: str) -> None:
    """The servers of the workflows' service containers: the hub tests' (`platform`, its data directory and WAL in a
    tmpfs as in the workflows, `PG_TMPFS_SCRIPT`), or the two of the legacy suite (trust, user `agent`: the agent_cli
    tests and the record tests of agent_core)."""
    version = pg_version()
    if suite == "platform":
        steps(
            ["bash", "-c", PG_TMPFS_SCRIPT, "pg-tmpfs", version, PG_TMPFS_SIZE, str(PG_TMPFS_MIN_GIB)],
            what="PostgreSQL data in a tmpfs",
        )
        steps(["pg_ctlcluster", version, "main", "restart"], what="PostgreSQL 5432")
        steps(
            ["runuser", "-u", "postgres", "--", "psql", "-qc", "ALTER USER postgres PASSWORD 'postgres'"],
            what="password of postgres",
        )
        return
    for port, name in (("5432", "main"), ("5433", "record")):
        if name != "main":
            steps(["pg_createcluster", version, name, "--port", port], what=f"cluster {name}")
        conf = f"/etc/postgresql/{version}/{name}/pg_hba.conf"
        steps(
            ["bash", "-c", f'printf "local all all trust\\nhost all all 127.0.0.1/32 trust\\n" > {conf}'],
            what=f"trust on {port}",
        )
        steps(["pg_ctlcluster", version, name, "restart"], what=f"PostgreSQL {port}")
        steps(
            ["runuser", "-u", "postgres", "--", "createuser", "-p", port, "--superuser", "agent"], what=f"agent@{port}"
        )


def platform_plan(steps: Steps, head: Head) -> dict[str, str]:
    """The outputs of `scripts/ci_plan.py platform` for the pull request, as the job `plan` writes them."""
    text = steps.output(
        [f"{VENV}/bin/python", "scripts/ci_plan.py", "platform"], {"EVENT": "pull_request", "BASE_REF": head.base}
    )
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def suite(steps: Steps, name: str, head: Head) -> str:
    """Module docstring step 4; the answer says what ran."""
    workers = str(os.cpu_count() or 4)
    if name == "static":
        steps(["make", f"PYTHON={VENV}/bin/python", "platform-lint", "platform-types"], what="platform-lint/types")
        return "lint and types passed"
    if name == "web":
        npm = f"{NODE_DIR}/bin/npm"
        for script in ("ci", "run build:check", "run lint", "run typecheck", "run test:coverage", "run build"):
            steps(as_user([npm, "--prefix", "web", *script.split()], {}), what=f"npm {script}")
        return "web client passed"
    postgres(steps, name)
    if name == "legacy":
        env = {"AGENT_TEST_PG": LEGACY_PG, "AGENT_CORE_TEST_POSTGRES": RECORD_PG, "A38_TEST_DOCKER": "1"}
        env["PYTHONPATH"] = "scripts"
        steps(as_user(["coverage", "run", "-m", "pytest", "-n", workers, "-m", "not timing"], env), what="legacy suite")
        steps(as_user(["coverage", "combine"], {}), what="coverage combine")
        steps(as_user(["coverage", "report"], {}), what="coverage report (fail_under)")
        steps(as_user(["pytest", "-m", "timing"], {"AGENT_TEST_PG": LEGACY_PG}), what="timing tests")
        return "legacy suite passed"
    plan = platform_plan(steps, head)
    steps(as_user(["npm", "ci", "--prefix", "contracts"], {}), what="npm ci contracts")
    env = {
        "AGENT_HUB_TEST_POSTGRES": HUB_PG,
        "PYTHONPATH": "scripts",
        "PLAYWRIGHT_BROWSERS_PATH": BROWSERS,
        "COVERAGE_FILE": ".coverage.platform",
    }
    pytest = [
        "-m",
        "pytest",
        "-c",
        "tests/platform/pytest.ini",
        "--confcutdir=tests/platform",
        "--import-mode=importlib",
    ]
    targets = plan.get("targets", "tests/platform").split()
    try:
        _platform_tests(steps, pytest, workers, targets, env)
    except CheckFailed:
        database_state(steps)
        raise
    database_state(steps)
    if plan.get("guest_linux") != "false" and any((ROOT / "tests/platform/guest_linux").glob("test_*.py")):
        steps(
            [
                "env",
                f"PATH={tool_path()}",
                "COVERAGE_FILE=.coverage.linux",
                f"{VENV}/bin/coverage",
                "run",
                "--rcfile=.coveragerc-platform",
                *pytest,
                "-m",
                "linux",
                "tests/platform/guest_linux",
            ],
            what="Linux guest tests (root)",
        )
        steps(["bash", "-c", f"chown {USER}:{USER} .coverage.linux.*"], what="guest coverage to ci")
    steps(as_user(["coverage", "combine", "--rcfile=.coveragerc-platform", "."], {}), what="coverage combine")
    cover = plan.get("cover", "")
    steps(as_user(["python", "scripts/ci_plan.py", "measured"], {"COVER": cover}), what="every changed module measured")
    if cover == "none":
        return "platform suite passed; it changed no platform module"
    include = [f"--include={cover}"] if cover else []
    steps(as_user(["coverage", "report", "--rcfile=.coveragerc-platform", *include], {}), what="coverage gate")
    return "platform suite passed"


def database_state(steps: Steps) -> None:
    """Observability only, after the platform tests, also after failed ones: how full the test database's tmpfs is and,
    when the server stopped, the end of its log (`PG_DF_SCRIPT`). Its own failure ends nothing: the tests' result
    decides the check."""
    try:
        steps(["bash", "-c", PG_DF_SCRIPT, "pg-df", pg_version()], what=PG_DF_WHAT)
    except CheckFailed as failed:
        steps.log(f"agent-ci: {failed} (observability only)")


def _platform_tests(
    steps: Steps, pytest: Sequence[str], workers: str, targets: Sequence[str], env: Mapping[str, str]
) -> None:
    steps(
        as_user(
            [
                "coverage",
                "run",
                "--rcfile=.coveragerc-platform",
                *pytest,
                "-n",
                workers,
                "-m",
                "not linux and not live",
                *targets,
            ],
            env,
        ),
        what=f"platform tests ({len(targets)} targets)",
    )


def needed(name: str, files: Sequence[str]) -> str | None:
    """Why the suite has nothing to check for these files, or None when it runs (module docstring step 2)."""
    if name == "static" and files and not any(matches(path, (*STATIC_PATHS, *MARKDOWN_PATHS)) for path in files):
        return "no file platform-static.yml checks changed"
    if name == "web" and files and not any(matches(path, WEB_PATHS) for path in files):
        return "no file platform-web.yml checks changed"
    if name == "legacy" and not legacy_needed(files):
        return "only platform areas changed (ADR-001); the legacy suite has nothing to check"
    return None


def check(name: str, env: Mapping[str, str], steps: Steps) -> str:
    if name not in SUITES:
        raise CheckFailed(2, f"unknown suite {name!r} (one of {', '.join(SUITES)})")
    head = head_of(env)
    history(steps, head)
    files = scope(steps, head)
    skip = needed(name, files)
    if skip is not None:
        return skip
    tools(steps, name)
    return suite(steps, name, head)


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None, steps: Steps | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    environ = os.environ if env is None else env
    runner = Steps() if steps is None else steps
    try:
        if len(args) != 1:
            raise CheckFailed(2, "usage: agent_ci_check.py platform|legacy|static|web")
        runner.log(f"agent-ci: {args[0]}: {check(args[0], environ, runner)}")
    except CheckFailed as failed:
        runner.log(f"agent-ci: {failed}")
        return failed.code
    return 0


if __name__ == "__main__":
    sys.exit(main())
