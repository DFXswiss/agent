"""U-RUN-github: `github.bundle` (HOT-58, 05-runner.md section 12.1, 03-api.md section 9) through the operation
pipeline against the GitHub double and the real guest file code: the REST pre-check and one Git fetch, the bundle in
the workspace, and what the work VM does with it - `git clone` gives a clean checkout of the head with the base commit
and the file modes of the commit, on which `agent a38 run` writes its report without a special case; also for the head
of a pull request from a fork whose name differs from the target's (HOT-56) and for a private repository, without the
credential ever reaching the workspace."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_cli import a38
from agent_guest.schema import SchemaSet
from agent_runner.github import bundle, gitwire
from agent_runner.github.client import GitHubOptions

from ..sync.fakehub import CONTRACTS
from .conftest import REPO, TOKEN, GitHub
from .run10_kit import R10, MockDouble, known_user, refused, run10, world

SCHEMAS = SchemaSet(CONTRACTS)
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def sha(github: GitHub, branch: str, repo: str = REPO) -> str:
    owner, name = repo.split("/")
    found = github.double.world.repo(owner, name)
    assert found is not None
    head = found.branch(branch)
    assert head is not None
    return head


def clone(r: R10, sid: str, target: Path, path: str = "bundles/octo-org/hello/git.bundle") -> Path:
    source = r.guest.work(sid) / path
    subprocess.run(["git", "clone", "-q", str(source), str(target)], check=True)
    return target


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


POLICY = {
    "schema": "a38/v1",
    "standard": "A38",
    "documentation": "docs/a38.md",
    "mode": "enforce",
    "jobs": [
        {
            "id": "modes",
            "name": "Executable bits and both commits",
            "timeout_s": 60,
            "workflow": ".github/workflows/ci.yml",
            "job": "modes",
            "command": 'test -x run.sh && git cat-file -e "$A38_BASE_SHA^{commit}"'
            ' && test "$(git rev-parse HEAD)" = "$A38_HEAD_SHA"',
        }
    ],
    "exclusions": [],
}


def a38_run(repo: Path, base: str, out: Path) -> tuple[str, str]:
    """`agent a38 run --repo REPO --policy ... --base-sha BASE --repository octo-org/hello --private` must pass; the
    head and base the written report names."""
    policy = out / "policy.json"
    policy.write_text(json.dumps(POLICY), encoding="utf-8")
    loaded = a38.load_policy(policy.read_text(encoding="utf-8"))
    verdict = a38.run_policy(
        repo,
        loaded,
        output=out / "report.md",
        logs_dir=out / "logs",
        base_sha=base,
        private=True,
        repository=REPO,
        policy_path=policy,
    )
    assert (verdict["ok"], verdict["status"], verdict["repo"], verdict["private"]) == (True, "pass", REPO, True)
    text = (out / "report.md").read_text(encoding="utf-8")
    assert "| modes: Executable bits and both commits |" in text
    assert "| pass | 0 |" in text
    head = text.split("Head: `", 1)[1].split("`", 1)[0]
    named_base = text.split("Base: `", 1)[1].split("`", 1)[0]
    assert head == verdict["head"]
    return head, named_base


@needs_git
def test_a_bundle_of_head_and_base_is_a_clean_clone_for_a38(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    data = world()
    data["repositories"][0]["private"] = False  # ADR-552: the pre-check notes a public repository
    github = start_github(world=data)
    head, base = sha(github, "feature"), sha(github, "main")

    async def body(r: R10) -> None:
        sid = await r.session()
        op = await r.run(sid, "github.bundle", {"repo": REPO, "ref": "feature", "base": "main"})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert SCHEMAS.errors("ops/github.bundle.result.json", op.result) == []
        assert {k: op.result[k] for k in ("repo", "head_sha", "base_sha", "path")} == {
            "repo": REPO,
            "head_sha": head,
            "base_sha": base,
            "path": "bundles/octo-org/hello/git.bundle",
        }
        assert op.result["objects"] > 0
        assert op.checked is not None
        assert op.checked["data"]["public"] is True  # ADR-552: its tests run on GitHub Actions
        assert r.journal() == [
            "GET /user",
            f"GET /repos/{REPO}",
            f"GET /repos/{REPO}/commits/feature",
            f"GET /repos/{REPO}/commits/main",
            f"POST /{REPO}.git/git-upload-pack",
        ]
        workspace = r.guest.work(sid)
        bundled = workspace / op.result["path"]
        assert bundled.stat().st_size == op.result["bytes"]
        assert TOKEN.encode() not in bundled.read_bytes()  # the credential stays on the runner
        assert sorted(str(p.relative_to(workspace)) for p in workspace.rglob("*")) == [
            "bundles",
            "bundles/octo-org",
            "bundles/octo-org/hello",
            "bundles/octo-org/hello/git.bundle",
        ]
        assert r.scratch() == []
        assert f"runner.github bundle operation_id={op.id} objects={op.result['objects']}" in "\n".join(r.ok.lines)

        repo = clone(r, sid, tmp_path / "clone")
        assert git(repo, "rev-parse", "HEAD") == head
        assert git(repo, "rev-parse", "--verify", f"{base}^{{commit}}") == base
        assert git(repo, "status", "--porcelain", "--untracked-files=all") == ""
        assert (repo / "run.sh").stat().st_mode & 0o111  # the executable bit of the commit (100755)
        assert not (repo / "README.md").stat().st_mode & 0o111
        assert (repo / "link").is_symlink()  # a link is a link again, never a file the runner wrote
        git(repo, "fsck", "--strict", "--no-progress")

        out = tmp_path / "a38"
        out.mkdir()
        assert a38_run(repo, base, out) == (head, base)

    run10(store_dsn, github, tmp_path, body)


@needs_git
def test_the_head_of_a_pull_request_from_a_renamed_fork_comes_from_the_target(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    # HOT-56: the fork's name differs from the target's; the bundle names the target repository and the head SHA
    data = world()
    data["repositories"].append(
        {
            "full_name": "other-user/hello-fork",
            "fork_of": REPO,
            "branches": [{"name": "fix", "from": "main", "commits": [{"files": {"src/app.py": "x = 3\n"}}]}],
        }
    )
    data["repositories"][0]["private"] = True
    github = start_github(world=data)
    fork_head, base = sha(github, "fix", "other-user/hello-fork"), sha(github, "main")
    target = github.double.world.repo("octo-org", "hello")
    fork = github.double.world.repo("other-user", "hello-fork")
    assert target is not None
    assert fork is not None

    async def body(r: R10) -> None:
        sid = await r.session()
        # no pull request yet: the double serves only commits reachable from the target's refs and pull requests (real
        # GitHub may serve objects of the fork network anyway); the error path is what this pins
        early = await r.run(sid, "github.bundle", {"repo": REPO, "ref": fork_head, "base": base})
        assert (early.state, early.error_code) == ("failed", "not_found")
        assert r.guest.imports == []
        with github.double.world.lock:
            pull = github.double.world.add_pull(
                target, title="Fix", body=None, head="fix", base="main", draft=True, user="other-user"
            )
            pull.source = fork
        op = await r.run(sid, "github.bundle", {"repo": REPO, "ref": fork_head, "base": base})
        assert op.state == "succeeded", op.answer
        assert op.checked is not None
        assert op.checked["data"]["public"] is False  # a private repository keeps its tests in the work VMs (ADR-552)
        repo = clone(r, sid, tmp_path / "clone")
        assert git(repo, "rev-parse", "HEAD") == fork_head
        assert (repo / "src" / "app.py").read_text() == "x = 3\n"
        out = tmp_path / "a38"
        out.mkdir()
        assert a38_run(repo, base, out) == (fork_head, base)

    run10(store_dsn, github, tmp_path, body)


def test_without_ref_the_default_branch_is_bundled_alone(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    head = sha(github, "main")

    async def body(r: R10) -> None:
        sid = await r.session()
        op = await r.run(sid, "github.bundle", {"repo": REPO, "base": "main"})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert (op.result["head_sha"], op.result["base_sha"]) == (head, head)
        data = (r.guest.work(sid) / op.result["path"]).read_bytes()
        assert data.startswith(f"# v2 git bundle\n{head} refs/heads/head\n{head} HEAD\n\nPACK".encode())
        assert bundle.refs(head, None) == [(head, "refs/heads/head"), (head, "HEAD")]

    run10(store_dsn, github, tmp_path, body)


def test_without_a_base_the_bundle_names_the_head_only(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    head = sha(github, "feature")

    async def body(r: R10) -> None:
        sid = await r.session()
        op = await r.run(sid, "github.bundle", {"repo": REPO, "ref": "feature"})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert SCHEMAS.errors("ops/github.bundle.result.json", op.result) == []
        assert (op.result["head_sha"], "base_sha" in op.result) == (head, False)
        data = (r.guest.work(sid) / op.result["path"]).read_bytes()
        assert data.startswith(f"# v2 git bundle\n{head} refs/heads/head\n{head} HEAD\n\nPACK".encode())

    run10(store_dsn, github, tmp_path, body)


def test_a_ref_github_cannot_look_up_now_is_no_refusal(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """Only GitHub's `not_found` and `unprocessable` mean the ref does not exist; any other failure of the lookup is
    GitHub's: the operation is not refused but waits for the next attempt of its pre-check."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        github.faults({"route": "GET /repos/{owner}/{repo}/commits/{ref}", "kind": "error", "status": 502, "times": 8})
        op = await r.run(sid, "github.bundle", {"repo": REPO, "ref": "feature"})
        assert (op.state, op.error_code, op.answer) == ("received", None, None)
        assert r.journal()[-1] == f"GET /repos/{REPO}/commits/feature"
        assert r.guest.imports == []

    run10(store_dsn, github, tmp_path, body)


def test_a_repository_without_a_valid_default_branch_is_refused(store_dsn: str, tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"default_branch": "-bad"})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        sid = await r.session()
        op = await r.run(sid, "github.bundle", {"repo": REPO})
        assert refused(op) == "upstream_error"

    run10(store_dsn, MockDouble(), tmp_path, body)


def test_refusals_of_the_precheck_and_of_the_fetch(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        unknown = await r.run(sid, "github.bundle", {"repo": REPO, "ref": "feature", "base": "nope"})
        assert refused(unknown) == "not_found"
        github.faults({"route": "POST /{owner}/{repo}.git/git-upload-pack", "kind": "error", "status": 502, "times": 4})
        failing = await r.run(sid, "github.bundle", {"repo": REPO})
        assert (failing.state, failing.error_code, failing.attempt) == ("failed", "upstream_error", 4)
        monkeypatch.setattr(bundle, "LIMIT", 100)
        small = await r.run(sid, "github.bundle", {"repo": REPO})
        assert (small.state, small.error_code) == ("failed", "size_exceeded")
        monkeypatch.undo()

        def broken(answer: Path, named: list[tuple[str, str]], target: Path) -> tuple[int, int]:
            raise gitwire.WireInvalid("bad")

        monkeypatch.setattr(bundle, "build", broken)
        invalid = await r.run(sid, "github.bundle", {"repo": REPO})
        assert (invalid.state, invalid.error_code) == ("failed", "upstream_error")
        assert r.guest.imports == []
        assert r.scratch() == []

    run10(store_dsn, github, tmp_path, body)
