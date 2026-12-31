# agent-resources: cpus=2 memory=4GiB
"""The time a checkout needs to read a whole commit, with and without the Git mirror (ADR-4717).

Run alone with the package installed (`pip install -e ".[platform,hub]"`), `git` and access to GitHub:

    python docs/platform/measurements/git-mirror/measure.py <work directory> <owner/name> [<owner/name> ...]

The repositories are public; they are read without a token. The real service (`python -m agent_gitmirror`) runs beside
it on the loopback interface, without TLS, and fills itself from GitHub. What is timed is the runner's own code
(`agent_runner.github.archives.plain`): the fetch of one commit without its history, every check of the answer, and the
plain tar a checkout unpacks. The ticket is one of the hub's (`agent_hub.gitmirror.ticket`) with a test key.

Per repository, `REPEATS` times after one round to warm up, one case after the other in each round, so that a change of
the network meets all of them:

- `mirror`: from the mirror;
- `github`: from GitHub, as before the mirror;
- `down`: the mirror refuses the connection, then GitHub;
- `stalled`: the mirror takes the connection and never answers, then GitHub;
- `missing`: a commit the mirror lacks and fetches from GitHub once: the merge commit GitHub makes for an open pull
  request, which the mirror's full fetch leaves out. Each round takes another one.

Every case checks that the commit came the way it names; the way over GitHub's REST tarball is closed. Further: the
time of a ticket's signature, the size of the repositories on the mirror's disk, and the peak of the memory of the
service with its `git` children (the sum of their proportional set sizes, sampled every 0.2 s; `anonymous` is the part
the system cannot drop).

The results are printed as JSON and written to `<work directory>/results.json`. No name of a repository is in them.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_core.signing import HubSigner
from agent_hub.gitmirror import ticket
from agent_runner.github import archives, gitmirror
from agent_runner.github.client import GitHubClient, RateGate

REPEATS = 5
SIGNATURES = 5000
FILL_SECONDS = 2400
GITHUB = "https://github.com"
SIGNER = HubSigner.from_seed_hex("hub-test", "07" * 32)


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as found:
        return int(found.getsockname()[1])


def output(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def refs(repo: str) -> tuple[str, list[str]]:
    """The commit of the default branch and the merge commits of the open pull requests, newest first."""
    lines = [line.split("\t") for line in output("git", "ls-remote", f"{GITHUB}/{repo}.git").splitlines()]
    pulls = [(sha, name.split("/")) for sha, name in lines if name.startswith("refs/pull/")]
    merges = [(int(parts[2]), sha) for sha, parts in pulls if parts[3] == "merge"]
    return next(sha for sha, name in lines if name == "HEAD"), [sha for _number, sha in sorted(merges, reverse=True)]


class Memory(threading.Thread):
    """The peak memory of a process and its descendants, per phase."""

    def __init__(self, pid: int) -> None:
        super().__init__(daemon=True)
        self.pid = pid
        self.phase = "fill"
        self.peaks: dict[str, dict[str, int]] = {}

    def run(self) -> None:
        while True:
            total = {"all": 0, "anonymous": 0}
            for pid in self.family():
                try:
                    text = Path(f"/proc/{pid}/smaps_rollup").read_text("ascii")
                except OSError:
                    continue  # it ended meanwhile
                sizes = {line.split(":")[0]: line.split()[1] for line in text.splitlines()[1:]}
                total["all"] += int(sizes["Pss"])
                total["anonymous"] += int(sizes["Pss_Anon"])
            peak = self.peaks.setdefault(self.phase, {"all": 0, "anonymous": 0})
            for name, size in total.items():
                peak[name] = max(peak[name], size)
            time.sleep(0.2)

    def family(self) -> list[int]:
        parents: dict[int, int] = {}
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                try:
                    parents[int(entry.name)] = int((entry / "stat").read_text("utf-8").rpartition(")")[2].split()[1])
                except OSError:
                    continue
        found = [self.pid]
        for pid in found:  # grows while it is read
            found += [child for child, parent in parents.items() if parent == pid]
        return found

    def megabytes(self) -> dict[str, dict[str, int]]:
        return {phase: {name: size // 1024 for name, size in peak.items()} for phase, peak in self.peaks.items()}


class Bench:
    def __init__(self, work: Path, repos: list[str]) -> None:
        self.work, self.repos = work, repos
        self.root = work / "mirror"
        self.port = free_port()
        self.closed = free_port()
        self.silent = socket.create_server(("127.0.0.1", 0), backlog=64)  # takes connections, never answers
        settings = {
            "HUB_KEY": SIGNER.public_key.hex(),
            "ROOT": str(self.root),
            "REPOS": ",".join(repos),
            "LISTEN": f"127.0.0.1:{self.port}",
            "METRICS_LISTEN": f"127.0.0.1:{free_port()}",
        }
        environ = os.environ | {f"AGENT_GITMIRROR_{name}": value for name, value in settings.items()}
        with (work / "mirror.log").open("w") as log:
            self.service = subprocess.Popen([sys.executable, "-m", "agent_gitmirror"], env=environ, stderr=log)
        self.memory = Memory(self.service.pid)
        self.memory.start()

    def path(self, repo: str) -> Path:
        return self.root / f"{repo.lower()}.git"

    def filled(self, repo: str, name: str) -> float:
        """Wait for the mark `name` of the service in the repository; when it was made."""
        until = time.monotonic() + FILL_SECONDS
        while not (self.path(repo) / name).exists():
            if self.service.poll() is not None or time.monotonic() > until:
                sys.exit(f"the mirror did not fill itself:\n{(self.work / 'mirror.log').read_text()[-2000:]}")
            time.sleep(0.2)
        return float((self.path(repo) / name).read_text("ascii"))

    async def read(self, repo: str, sha: str, port: int | None, source: str, failure: str | None) -> dict[str, Any]:
        """One read of `sha`, from the mirror at `port` first unless that is None, which must come from `source`."""
        lines: list[str] = []
        into = self.work / "commit.tar"
        github = GitHubClient(
            api_url="https://api.github.com",
            web_url=GITHUB,
            token=None,
            wall=time.time,
            sleep=asyncio.sleep,
            gate=RateGate(),
        )

        async def refuse(*_args: Any, **_more: Any) -> int:
            raise RuntimeError("the Git protocol did not give the commit")

        github.download = refuse  # type: ignore[method-assign]
        async with github:
            started = time.monotonic()
            mirror = None
            if port is not None:
                operation = str(uuid.uuid4())
                signed = ticket.fetch(
                    SIGNER, repo.lower(), device=str(uuid.uuid4()), operation=operation, now=time.time()
                )
                given = {"url": f"http://127.0.0.1:{port}", "ticket": signed}
                mirror = gitmirror.Reads(
                    operation, "github.checkout", lines.append, github.meter.count, given, secure=False
                )
            found = await archives.plain(github, repo, sha, into, mirror=mirror)
            seconds = time.monotonic() - started
        into.unlink()
        if mirror is not None and (mirror.source, mirror.failed) != (source, failure):
            sys.exit(f"read from {mirror.source} ({mirror.failed}) instead of {source} ({failure}): {lines}")
        sent = int(lines[0].partition(" bytes=")[2].split()[0]) if lines else 0
        return {"s": seconds, "files": found.stats.files, "bytes": found.stats.bytes, "pack": sent}

    async def measure(self, repo: str, sha: str, merges: list[str]) -> dict[str, Any]:
        silent = int(self.silent.getsockname()[1])
        cases: dict[str, Callable[[int], Any]] = {
            "mirror": lambda _n: self.read(repo, sha, self.port, "mirror", None),
            "github": lambda _n: self.read(repo, sha, None, "github", None),
            "down": lambda _n: self.read(repo, sha, self.closed, "github", "unreachable"),
            "stalled": lambda _n: self.read(repo, sha, silent, "github", "slow"),
            "missing": lambda n: self.read(repo, merges[n], self.port, "mirror", None),
        }
        taken: dict[str, list[dict[str, Any]]] = {name: [] for name in cases}
        for number in range(REPEATS + 1):
            for name, case in cases.items():
                if name != "missing" or number < len(merges):
                    one = await case(number)
                    print(f"round {number} {name}: {one['s']:.2f} s", flush=True)
                    taken[name].append(one)
        first = taken["mirror"][0]
        result: dict[str, Any] = {
            "files": first["files"],
            "content_mb": first["bytes"] / 1e6,
            "pack_mb": first["pack"] / 1e6,
        }
        for name, found in taken.items():
            times = [one["s"] for one in found[1:]]
            if times:
                result[name] = {
                    "n": len(times),
                    "median_s": statistics.median(times),
                    "max_s": max(times),
                    "all": times,
                }
        return result

    def lacks(self, repo: str, shas: list[str]) -> list[str]:
        """Those of `shas` the mirror does not have."""
        asked = subprocess.run(
            ["git", f"--git-dir={self.path(repo)}", "cat-file", "--batch-check"],
            input="".join(f"{sha}\n" for sha in shas), check=True, capture_output=True, text=True,
        )  # fmt: skip
        return [line.split()[0] for line in asked.stdout.splitlines() if line.endswith(" missing")]


def signatures() -> dict[str, float]:
    device, operation, times = str(uuid.uuid4()), str(uuid.uuid4()), []
    for _ in range(SIGNATURES):
        started = time.perf_counter_ns()
        ticket.fetch(SIGNER, "example-org/example-repo", device=device, operation=operation, now=1000.0)
        times.append((time.perf_counter_ns() - started) / 1000)
    times.sort()
    return {"median_us": statistics.median(times), "p99_us": times[int(SIGNATURES * 0.99)], "max_us": times[-1]}


def main() -> None:
    work, repos = Path(sys.argv[1]).resolve(), sys.argv[2:]
    work.mkdir(parents=True, exist_ok=True)
    cpu = next(
        line for line in Path("/proc/cpuinfo").read_text().splitlines() if "model name" in line or "CPU part" in line
    )
    found: dict[str, Any] = {
        "machine": {
            "cores": os.cpu_count(),
            "memory_mb": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**20,
            "cpu": cpu.partition(":")[2].strip(),
            "git": output("git", "--version").strip(),
            "python": sys.version.split()[0],
        },
        "ticket": signatures(),
        "repositories": [],
    }
    print(json.dumps(found, indent=1), flush=True)
    named = {repo: refs(repo) for repo in repos}
    started = time.time()
    bench = Bench(work, repos)
    try:
        fills = {repo: bench.filled(repo, "gitmirror-synced") - started for repo in repos}
        print(f"filled: {list(fills.values())}", flush=True)
        for repo in repos:
            bench.filled(repo, "gitmirror-maintained")
        print("maintained", flush=True)
        bench.memory.phase = "reads"
        for number, repo in enumerate(repos, 1):
            sha, merges = named[repo]
            print(f"repository {number}", flush=True)
            one = asyncio.run(bench.measure(repo, sha, bench.lacks(repo, merges)))
            blocks = sum(file.lstat().st_blocks for file in bench.path(repo).rglob("*"))
            one |= {"filled_after_s": fills[repo], "disk_mb": blocks * 512 / 1e6}
            found["repositories"].append(one)
            found["memory_mb"] = bench.memory.megabytes()
            (work / "results.json").write_text(json.dumps(found, indent=1), "utf-8")
    finally:
        bench.service.terminate()
        bench.service.wait(30)
    print(json.dumps(found), flush=True)


if __name__ == "__main__":
    main()
