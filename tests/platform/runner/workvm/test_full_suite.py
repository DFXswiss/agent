"""The full test suite of a pull request runs only after its defect-free Review 1 (ADR-655, `workvm.full_suite`):
`test.run` and `workvm_exec` of `agent a38 run` or `agent a38 job` are refused `params_invalid` before any VM while no
Review 1 comment of the head the task fetched with `github.bundle` was posted through `github.comment`; every other
command is a targeted run and goes on. Against a migrated store, a fake Lima, a fake job helper and a fake guest
(`kit.py`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.operations.extensions import CheckFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm import full_suite, op_prechecks
from agent_runner.workvm.manager import CallFailed, WorkVms

from .kit import TASK, TASK_B, World, bundled, guest, operation, request, review_body, reviewed, session

REPO = "example-org/private-api"
OTHER = "example-org/private-web"
HEAD = "1" * 40
NEWER = "2" * 40
RUN = f"agent a38 run --repository {REPO} --private"


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.scripts.update({RUN: (b"ok\n", "exited", 0), "pytest tests/test_x.py": (b"ok\n", "exited", 0)})

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def held(repo: str = REPO, head: str = HEAD) -> str:
    return full_suite.HELD.format(repo=repo, head=head[:12])


# -- what a full suite is ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "full"),
    [
        ("agent a38 run --repo .", True),
        ("agent a38 job commands --config '{}'", True),
        ("python3 -m agent_cli.a38 job compose --config x", True),
        ("/opt/v/bin/python -m agent_cli.main a38 job x", True),
        ("python src/agent_cli/a38.py job x", True),
        ("bash -lc 'cd /root/pr && agent a38 job x'", True),
        ('echo "$(agent a38 run)"', True),
        # other A38 subcommands and targeted runs
        ("agent a38 verify --file r.md", False),
        ("agent a38 policy --file p.json", False),
        ("python3 -m agent_cli.a38 report", False),
        ("agent a38", False),
        ("python3 -m agent_cli a38", False),
        ("pytest tests/test_x.py::test_y", False),
        ('grep -rn "agent a38 job" docs', False),
    ],
)
def test_is_full_suite(command: str, full: bool) -> None:
    assert full_suite.is_full_suite(command) is full


@pytest.mark.parametrize(
    ("command", "cwd", "heads", "found"),
    [
        # the --repository of the run decides
        (RUN, "/root/pr", {OTHER: NEWER}, [REPO]),
        # else the bundled repositories the command names
        (
            "cd /workspace/bundles/example-org/private-web && agent a38 job x",
            "/workspace",
            {REPO: HEAD, OTHER: NEWER},
            [OTHER],
        ),
        ("agent a38 job x", "/workspace/repos/example-org/private-api", {OTHER: NEWER, REPO: HEAD}, [REPO]),
        # else the newest bundle of the task
        ("agent a38 run --repo .", "/root/pr", {OTHER: NEWER, REPO: HEAD}, [OTHER]),
        ("agent a38 run --repo .", "/root/pr", {}, []),
    ],
)
def test_targets(command: str, cwd: str, heads: dict[str, str], found: list[str]) -> None:
    assert full_suite.targets(command, cwd, heads) == found


def test_every_message_fits_the_limit() -> None:
    longest = full_suite.held("o/" + "r" * 100, HEAD)
    assert len(longest) <= full_suite.MESSAGE_LIMIT
    assert longest.isascii()
    assert full_suite.NO_HEAD.isascii()
    assert len(full_suite.held("o/" + "r" * 2000, HEAD)) == full_suite.MESSAGE_LIMIT


# -- the records of the task -------------------------------------------------------------------------------------------


def test_bundle_heads_take_the_newest_succeeded_bundle_of_this_task(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, str]:
        await bundled(vms, REPO, "3" * 40, at="2026-12-04T09:00:00Z")
        await bundled(vms, "Example-Org/Private-API", HEAD, at="2026-12-04T10:00:00Z")
        await bundled(vms, OTHER, NEWER, at="2026-12-04T11:00:00Z")
        await bundled(vms, "o/failed", HEAD, state="failed")
        await bundled(vms, "o/other-task", HEAD, task_id=TASK_B)
        await operation(vms, "github.bundle", {"repo": "o/pending"}, None)  # no result yet
        async with vms.deps.db.connection() as conn:
            return await full_suite.bundle_heads(conn, TASK)

    heads = world.run(body)
    assert heads == {OTHER: NEWER, REPO: HEAD}
    assert list(heads) == [OTHER, REPO]  # newest bundle first


def test_reviewed_needs_a_succeeded_first_run_on_exactly_that_head(world: World) -> None:
    async def body(vms: WorkVms) -> list[bool]:
        found = []
        await reviewed(vms, REPO, HEAD, run="second")
        await reviewed(vms, REPO, HEAD, state="failed")
        await reviewed(vms, REPO, NEWER)
        await reviewed(vms, OTHER, HEAD)
        await operation(vms, "github.comment", {"repo": REPO, "number": 7, "body": "x"}, {"comment_id": 2})
        async with vms.deps.db.connection() as conn:
            found.append(await full_suite.reviewed(conn, REPO, HEAD))
        # the check counted it while HEAD was the head, but the comment names an ancestor (markdown changed after it)
        await reviewed(vms, REPO, HEAD, declared=NEWER)
        await operation(
            vms, "github.comment", {"repo": REPO, "number": 7, "body": 5}, {"a38": {"run": "first", "head": HEAD}}
        )
        async with vms.deps.db.connection() as conn:
            found.append(await full_suite.reviewed(conn, REPO, HEAD))
        await reviewed(vms, "Example-Org/Private-API", HEAD, task_id=TASK_B, flag=False)  # any task, case, marker
        async with vms.deps.db.connection() as conn:
            found.append(await full_suite.reviewed(conn, REPO, HEAD))
        return found

    assert world.run(body) == [False, False, True]


@pytest.mark.parametrize(
    ("body", "head"),
    [
        (review_body(HEAD), HEAD),
        ("no block", None),
        (None, None),
        ('<!-- A38-REVIEW:v1 -->\n```json\n{"head": 5}\n```\n<!-- /A38-REVIEW:v1 -->\n', None),
    ],
)
def test_declared_head(body: object, head: str | None) -> None:
    assert full_suite.declared_head(body) == head


# -- the decision ------------------------------------------------------------------------------------------------------


def test_refusal(world: World) -> None:
    async def body(vms: WorkVms) -> list[str | None]:
        found = []
        async with vms.deps.db.connection() as conn:
            found.append(await full_suite.refusal(conn, TASK, RUN, "/root/pr"))  # no bundle: no head
            found.append(await full_suite.refusal(conn, TASK, "pytest tests/test_x.py", "/workspace"))
        await bundled(vms, REPO, HEAD)
        async with vms.deps.db.connection() as conn:
            found.append(await full_suite.refusal(conn, TASK, RUN, "/root/pr"))
        await reviewed(vms, REPO, HEAD)
        async with vms.deps.db.connection() as conn:
            found.append(await full_suite.refusal(conn, TASK, RUN, "/root/pr"))
            # a run for a repository the task did not bundle
            found.append(await full_suite.refusal(conn, TASK, f"agent a38 run --repository {OTHER}", "/root/pr"))
        await bundled(vms, REPO, NEWER, at="2026-12-04T12:00:00Z")  # a new head needs a new Review 1
        async with vms.deps.db.connection() as conn:
            found.append(await full_suite.refusal(conn, TASK, RUN, "/root/pr"))
        return found

    assert world.run(body) == [full_suite.NO_HEAD, None, held(), None, full_suite.NO_HEAD, held(head=NEWER)]


def test_a_run_naming_two_bundled_repositories_needs_the_review_1_of_both(world: World) -> None:
    command = "cd repos/example-org/private-api && agent a38 job x && cd /workspace/repos/example-org/private-web"

    async def body(vms: WorkVms) -> list[str | None]:
        await bundled(vms, REPO, HEAD)
        await bundled(vms, OTHER, NEWER)
        await reviewed(vms, REPO, HEAD)
        found = []
        async with vms.deps.db.connection() as conn:
            found.append(await full_suite.refusal(conn, TASK, command, "/workspace"))
        await reviewed(vms, OTHER, NEWER)
        async with vms.deps.db.connection() as conn:
            found.append(await full_suite.refusal(conn, TASK, command, "/workspace"))
        return found

    assert world.run(body) == [held(OTHER, NEWER), None]


# -- test.run ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "refused"),
    [
        ({"cpus": 4, "kind": "unit", "command": RUN}, held()),
        ({"cpus": 4, "kind": "custom", "command": "cd /root/pr && agent a38 job commands --config x"}, held()),
        ({"cpus": 4, "kind": "unit", "command": "pytest tests/test_x.py"}, None),
        # the A38 run of a public repository waits for Review 1 as well, its other runs are refused by nothing (ADR-552)
        ({"cpus": 4, "kind": "unit", "command": f"{RUN.removesuffix('--private')}--public"}, held()),
        ({"cpus": 4, "kind": "lint", "command": "cd repos/example-org/public-app && npm run lint"}, None),
        ({"cpus": 4, "kind": "unit", "command": "npm test", "cwd": "/workspace/repos/example-org/public-app"}, None),
    ],
)
def test_a_test_run_of_a_full_suite_before_review_1_is_refused_by_its_precheck(
    world: World, params: dict[str, Any], refused: str | None
) -> None:
    async def body(vms: WorkVms) -> tuple[str, str | None] | None:
        await bundled(vms, REPO, HEAD)
        if refused is None:
            await op_prechecks.run_check(request(vms, params))
            return None
        with pytest.raises(CheckFailed) as caught:
            await op_prechecks.run_check(request(vms, params))
        return caught.value.code, caught.value.message

    assert world.run(body) == (None if refused is None else ("params_invalid", refused))
    assert world.started == []


def test_a_test_run_of_a_full_suite_after_review_1_goes_on(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        await bundled(vms, REPO, HEAD)
        await reviewed(vms, REPO, HEAD)
        await op_prechecks.run_check(request(vms, {"cpus": 4, "kind": "unit", "command": RUN}))

    world.run(body)


def test_the_precheck_is_registered_for_test_run() -> None:
    assert {"test.run": op_prechecks.run_check} == op_prechecks.PRECHECKS


# -- workvm_exec -------------------------------------------------------------------------------------------------------


def test_a_full_suite_in_the_work_vm_is_held_before_any_vm_until_review_1(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[CallFailed, int | None, int | None]:
        await guest(vms)
        await bundled(vms, REPO, HEAD)
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": RUN, "sync": "none"})
        with pytest.raises(CallFailed) as job:  # one manifest job is held as well (not only the report)
            await vms.call(
                None,
                session(),
                "workvm_exec",
                {"cpus": 4, "command": f"agent a38 job x --repository {REPO}", "sync": "none"},
            )
        assert (job.value.error, job.value.message) == ("params_invalid", held())
        assert world.started == []
        targeted = await vms.call(
            None, session(), "workvm_exec", {"cpus": 4, "command": "pytest tests/test_x.py", "sync": "none"}
        )
        await reviewed(vms, REPO, HEAD)
        result = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": RUN, "sync": "none"})
        return caught.value, targeted["exit_code"], result["exit_code"]

    failed, targeted, ran = world.run(body)
    assert (failed.error, failed.message) == ("params_invalid", held())
    assert (targeted, ran) == (0, 0)
    assert any(line.startswith("runner.workvm full_suite_held") for line in world.logs)
