"""U-RUN-github rebase (FIX-02): `github.rebase` through the operation pipeline - a real PostgreSQL, the GitHub double
with a fork - after `github.commit` and `github.push` of the same task:

- the task's own fork branch is replayed onto the moved upstream and moved with force; its new head counts as a commit
  of the task (`results.own_commits`), so a second rebase pinned to it passes;
- after a move to another device the head the task pushed there stays its own, as the hub registered it;
- a branch of the fork whose head the task did not write (the fork's `topic`) is refused, also when a rebase that
  wrote nothing ran before and that branch sits at the upstream tip; a protected branch is refused before;
- a rebase whose every change is on the upstream already moves nothing and names the old head;
- with a repository list that names the fork but not its parent, the rebase is refused `repo_not_allowed` with the
  upstream named and with it left to its default, and the branch stays where it is.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_guest.schema import SchemaSet
from agent_runner.crypto.ids import uuid7

from ..operations.kit import pull
from ..queries.kit import TASK, TaskHub, task_row
from ..reconcile.rig import seal
from ..sessions.kit import ORG, WG
from ..sync.fakehub import CONTRACTS
from .conftest import REPO, GitHub
from .run10_kit import R10, refused, run10, world

SCHEMAS = SchemaSet(CONTRACTS)
READER = "ghp_double-reader"  # not a secret: the double only compares it
FORK = "octo-user/hello-mine"
README = "README.md"


def reader_world() -> dict[str, Any]:
    """The RUN-10 world in which `octo-user` reads `octo-org/hello` only and writes its fork `octo-user/hello-mine`."""
    data = copy.deepcopy(world())
    user = data["users"][0]
    user["readonly"] = [REPO]
    user["tokens"].append({"token": READER, "kind": "classic", "scopes": ["repo"]})
    data["repositories"].append({"full_name": FORK, "fork_of": REPO})
    return data


def refs(github: GitHub, name: str) -> dict[str, str]:
    owner, repo = name.split("/")
    found = github.double.world.repo(owner, repo)
    assert found is not None
    return found.refs


def advance(github: GitHub, files: dict[str, str]) -> str:
    """A new commit on `main` of the upstream."""
    body = {"repo": REPO, "branch": "main", "commit": {"message": "Upstream.", "files": files}}
    answer = github.control.request("POST", "/_double/commits", body)
    assert answer.status == 200, answer.body
    sha: str = answer.json()["sha"]
    return sha


def ok(op: Any, op_type: str) -> dict[str, Any]:
    assert op.state == "succeeded", op.answer
    assert op.result is not None
    assert SCHEMAS.errors(f"ops/{op_type}.result.json", op.result) == []
    result: dict[str, Any] = op.result
    return result


def test_the_own_branch_is_rebased_and_its_new_head_stays_the_task_s(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    github = start_github(world=reader_world())

    async def body(r: R10) -> None:
        sid = await r.session()
        ok(
            await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"}),
            "github.create_branch",
        )
        checkout = await r.run(sid, "github.checkout", {"repo": REPO})
        assert checkout.state == "succeeded", checkout.answer
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
        (root / README).write_text("changed in the fork\n")
        made = ok(
            await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Change."}), "github.commit"
        )
        mine = made["commit_sha"]
        ok(await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": mine}), "github.push")

        # the upstream moves on: the branch is replayed onto it and moved with force
        tip = advance(github, {"upstream.txt": "one\n"})
        first = ok(await r.run(sid, "github.rebase", {"repo": FORK, "branch": "work", "onto": "main"}), "github.rebase")
        assert (first["old_sha"], first["base_sha"], first["commits"], first["up_to_date"]) == (mine, tip, 1, False)
        assert refs(github, FORK)["refs/heads/work"] == first["new_sha"] != mine
        found = github.double.world.repo("octo-user", "hello-mine")
        assert found is not None
        assert found.objects.commit(first["new_sha"]).parents == (tip,)

        # its new head is the task's: a second rebase pinned to it passes
        tip = advance(github, {"upstream.txt": "two\n"})
        params = {"repo": FORK, "branch": "work", "onto": "main", "expected_sha": first["new_sha"]}
        second = ok(await r.run(sid, "github.rebase", params), "github.rebase")
        assert (second["old_sha"], second["base_sha"], second["commits"]) == (first["new_sha"], tip, 1)

        # every change on the upstream already: nothing is moved, the old head is named
        advance(github, {README: "changed in the fork\n"})
        same = ok(await r.run(sid, "github.rebase", {"repo": FORK, "branch": "work", "onto": "main"}), "github.rebase")
        assert (same["new_sha"], same["commits"], same["up_to_date"]) == (second["new_sha"], 0, True)
        assert refs(github, FORK)["refs/heads/work"] == second["new_sha"]

        # a branch the task did not write - the fork's topic, synced to the upstream tip - is refused (main is a
        # protected branch here and refused before)
        upstream_tip = refs(github, REPO)["refs/heads/main"]
        refs(github, FORK)["refs/heads/topic"] = upstream_tip
        other = await r.run(sid, "github.rebase", {"repo": FORK, "branch": "topic", "onto": "main"})
        assert refused(other) == "not_found"
        pinned = {"repo": FORK, "branch": "topic", "onto": "main", "expected_sha": upstream_tip}
        assert refused(await r.run(sid, "github.rebase", pinned)) == "not_found"
        assert refused(await r.run(sid, "github.rebase", {"repo": FORK, "branch": "main", "onto": "main"})) == (
            "branch_protected"
        )
        assert refs(github, FORK)["refs/heads/topic"] == upstream_tip

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK), token=READER)


def test_a_session_that_moved_devices_rebases_its_own_head(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    """The task committed and pushed on another device (its rows are not on this one); the hub registered that
    operation with its result event, which this device keeps: the rebase pinned to that head passes, and a push of that
    commit passes the formal check. Without the hub's registration - 404, unreachable, another event - it is refused."""
    github = start_github(world=reader_world())

    async def body(r: R10) -> None:
        env = r.ok.env
        sid = await r.session()
        ok(
            await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"}),
            "github.create_branch",
        )
        assert (await r.run(sid, "github.checkout", {"repo": REPO})).state == "succeeded"
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
        (root / README).write_text("changed on the old device\n")
        made = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Change."})
        mine = ok(made, "github.commit")["commit_sha"]
        ok(await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": mine}), "github.push")
        # the move: this device holds no row of the commit, only the result event the old device wrote
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.operation WHERE type IN ('github.commit', 'github.push')")
        org = env.world.orgs[ORG]
        result = {"operation_id": made.id, "status": "succeeded", "result": made.result}
        env.world.add_event(
            WG, 1000, seal(org, "rdev", "operation.result", label="moved", body=result, ref=made.id, task=TASK)
        )
        await pull(env)
        rows = await env.rows("SELECT event_id::text FROM runner.operation_result WHERE operation_id = %s", made.id)
        hub = TaskHub(env, tasks=[task_row(TASK)])
        hub.install()
        advance(github, {"upstream.txt": "one\n"})
        pinned = {"repo": FORK, "branch": "work", "onto": "main", "expected_sha": mine}

        # the hub does not know the task, cannot be reached, or names another event: refused as before
        assert refused(await r.run(sid, "github.rebase", pinned)) == "not_found"
        hub.operations[TASK] = [operation_row(made.id, "github.commit", uuid7())]
        assert refused(await r.run(sid, "github.rebase", pinned)) == "not_found"
        hub.operations[TASK] = [operation_row(made.id, "github.commit", str(rows[0][0]))]
        hub.unreachable = True
        assert refused(await r.run(sid, "github.rebase", pinned)) == "not_found"
        assert refs(github, FORK)["refs/heads/work"] == mine

        # the hub registered the commit with its result event: the task's own head on every device
        hub.unreachable = False
        moved = ok(await r.run(sid, "github.rebase", pinned), "github.rebase")
        assert (moved["old_sha"], moved["commits"], moved["up_to_date"]) == (mine, 1, False)
        assert refs(github, FORK)["refs/heads/work"] == moved["new_sha"]
        # a push of the commit made on the other device passes the formal check (the branch moved on: not a fast
        # forward, which GitHub decides, not the attribution)
        again = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": mine})
        assert again.answer is not None
        assert again.answer.get("error", {}).get("code") != "not_found", again.answer

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK), token=READER)


def operation_row(operation_id: str, op_type: str, result_event_id: str) -> dict[str, Any]:
    """An operation row of `GET /v1/device/tasks/{task}` (`contracts/api/device-task-get.response.json`)."""
    return {
        "id": operation_id,
        "type": op_type,
        "state": "succeeded",
        "error_code": None,
        "result_event_id": result_event_id,
    }


def test_a_rebase_needs_the_upstream_on_the_repository_list(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    github = start_github(world=reader_world())

    async def body(r: R10) -> None:
        sid = await r.session()
        assert refused(await r.run(sid, "github.checkout", {"repo": REPO})) == "repo_not_allowed"
        ok(
            await r.run(sid, "github.create_branch", {"repo": FORK, "branch": "feat", "from": "main"}),
            "github.create_branch",
        )
        checkout = await r.run(sid, "github.checkout", {"repo": FORK, "ref": "feat"})
        assert checkout.state == "succeeded", checkout.answer
        (r.guest.work(sid) / "repos" / "octo-user" / "hello-mine" / README).write_text("changed in the fork\n")
        made = ok(
            await r.run(sid, "github.commit", {"repo": FORK, "branch": "feat", "message": "Change."}), "github.commit"
        )
        mine = made["commit_sha"]
        ok(await r.run(sid, "github.push", {"repo": FORK, "branch": "feat", "commit_sha": mine}), "github.push")

        # the upstream moved on, but it is not on the list: neither a named nor the default upstream is read
        advance(github, {"upstream.txt": "one\n"})
        named = {"repo": FORK, "branch": "feat", "onto": "main", "upstream": REPO}
        assert refused(await r.run(sid, "github.rebase", named)) == "repo_not_allowed"
        default = {"repo": FORK, "branch": "feat", "onto": "main", "expected_sha": mine}
        assert refused(await r.run(sid, "github.rebase", default)) == "repo_not_allowed"
        assert refs(github, FORK)["refs/heads/feat"] == mine

    run10(store_dsn, github, tmp_path, body, allowed=(FORK,), token=READER)
