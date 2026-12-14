"""Tests and A38 of a public repository run on GitHub Actions, never in a work VM (ADR-552, `workvm.public_ci`): the
`test.run` pre-check refuses `repo_not_allowed` and `workvm_exec` of `agent a38 run` refuses `params_invalid` before any
VM is used, for a repository the task fetched as public; private repositories and every other command are untouched.
Against a migrated store, a fake Lima, a fake job helper and a fake guest (`kit.py`)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest
from agent_runner.store.migrate import migrate
from agent_runner.workvm import op_prechecks, public_ci
from agent_runner.workvm.manager import CallFailed, WorkVms

from .kit import SESSION, TASK, TASK_B, VM_ID, WG, World, bundled, reviewed, session

PUBLIC = "Example-Org/Public-App"
PRIVATE = "example-org/private-api"


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.workspace = {"ci.sh": b"#!/bin/bash\n"}
    created.scripts.update({"agent a38 run --repository example-org/private-api": (b"ok\n", "exited", 0)})
    created.scripts.update({"cd repos/example-org/public-app && npm run build": (b"ok\n", "exited", 0)})

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


async def fetched(
    vms: WorkVms,
    repo: str | None,
    public: object,
    *,
    kind: str = "github.checkout",
    state: str = "succeeded",
    task_id: str = TASK,
    at: str = "2026-12-03T10:00:00Z",
) -> None:
    """One fetch of `repo` by the task, with the pre-check data `public` (absent when `public` is ...)."""
    data: dict[str, Any] = {"commit_sha": "a" * 40}
    if public is not ...:
        data["public"] = public
    async with vms.deps.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, checked, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)",
            (
                str(uuid.uuid4()),
                SESSION,
                task_id,
                WG,
                kind,
                state,
                json.dumps({"repo": repo}),
                json.dumps({"params": {"repo": repo}, "dedupe": {}, "data": data}),
                at,
            ),
        )


async def guest(vms: WorkVms) -> None:
    async with vms.deps.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state)"
            " VALUES ('g-test', 'golden-test', '2.1.330', '0.25.0', 'sha256:x', 'ready')"
        )
        await conn.execute(
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES (%s, 'wp-t-vm', 'g-test', 'running', 'x', 2, 4096)",
            (VM_ID,),
        )


def message(repo: str) -> str:
    return public_ci.MESSAGE.format(repo=repo)


# -- which repositories a command concerns -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "cwd", "repos"),
    [
        ("cd repos/Example-Org/Public-App && npm test", "/workspace", {"example-org/public-app"}),
        ("npm test", "/workspace/repos/example-org/public-app", {"example-org/public-app"}),
        ("git clone /workspace/bundles/o/n/git.bundle /root/pr && cd /root/pr && pytest", "/workspace", {"o/n"}),
        ("agent a38 run --repository o/n.git --public", "/root/pr", {"o/n"}),
        ("python -m agent_cli.a38 run --repository='O/N' --base-sha x", "/root/pr", {"o/n"}),
        ("cd myrepos/o/n && make", "/workspace", set()),
        ("pytest", "/workspace", set()),
        ("make -C repos/a/b test && make -C repos/c/d test", "/workspace", {"a/b", "c/d"}),
        # a URL names no repository of the workspace
        ("curl -s https://api.github.com/repos/o/n/actions/runs && pytest", "/workspace", set()),
    ],
)
def test_concerned_names_every_repository_of_the_command_and_its_directory(
    command: str, cwd: str, repos: set[str]
) -> None:
    assert public_ci.concerned(command, cwd) == frozenset(repos)


@pytest.mark.parametrize(
    ("command", "target"),
    [
        ("agent a38 run --repository O/N.git --public", "o/n"),
        ("agent a38 run --repository=o/n", "o/n"),
        ("agent a38 run --repo .", None),
    ],
)
def test_a38_target(command: str, target: str | None) -> None:
    assert public_ci.a38_target(command) == target


@pytest.mark.parametrize(
    ("command", "a38"),
    [
        ("agent a38 run --repo .", True),
        ("cd /root/pr && python3 -m agent_cli.a38 run --public", True),
        ("python src/agent_cli/a38.py run", True),
        ("/root/venv/bin/agent a38 run --public", True),
        ("sudo -E env A=1 agent a38 run", True),
        ('su agenttest -c "cd /root/pr && agent a38 run --public"', True),
        ("x=1; (agent a38 run)", True),
        ("/root/venv/bin/python3.12 -u -m agent_cli.a38 run", True),
        # assignments and wrappers in front of the command
        ("PYTHONPATH=src python3 -m agent_cli.a38 run --public", True),
        ("timeout 1800 agent a38 run --public", True),
        ("timeout -s KILL 30m agent a38 run", True),
        ("nohup agent a38 run &", True),
        ("time agent a38 run", True),
        ("nice -n 10 agent a38 run", True),
        ("sudo -u agenttest agent a38 run", True),
        ("uv run agent a38 run", True),
        ("uv run --frozen agent a38 run", True),
        ("echo x | xargs agent a38 run", True),
        # the CLI module of the package
        ("/opt/v/bin/python -m agent_cli.main a38 run --public", True),
        ("python3 -m agent_cli a38 run", True),
        # a quoted argument of another command is no command; a shell's -c and eval are
        ('grep -rn "agent a38 run" docs', False),
        ('git commit -m "agent a38 run fix"', False),
        ("bash -lc 'cd /root/pr && agent a38 run'", True),
        ("eval agent a38 run", True),
        ('bash -c \'bash -c "bash -c \\"bash -c agent\\""\'', False),
        ("bash -c", False),
        # redirections and uv options with a value
        ("agent a38 run>log 2>&1", True),
        ("uv run --with x agent a38 run", True),
        # unbalanced quotes: the plain words
        ("agent a38 run 'x", True),
        # reserved words and grouping in front of the command, backquotes
        ("if ! agent a38 run --repository o/n; then echo x; fi", True),
        ("for i in 1; do agent a38 run; done", True),
        ("{ agent a38 run; } | tee log", True),
        ("! agent a38 run", True),
        ("OUT=`agent a38 run`", True),
        ("while true; do sleep 1; done", False),
        # a command substitution inside a double-quoted word still runs
        ('echo "`agent a38 run`"', True),
        ('echo "$(agent a38 run --public)"', True),
        ('echo "$(date)"', False),
        # but not inside single quotes, where the shell runs nothing
        ("grep -rn '`agent a38 run`' docs", False),
        ("git commit -m 'docs: explain `agent a38 run`'", False),
        ("echo 'run $(agent a38 run) later'", False),
        ('echo "it\'s `agent a38 run`"', True),
        ("echo \\'`agent a38 run`", True),
        ("A=1 B=2", False),
        ("timeout", False),
        ("uv sync", False),
        # words inside an argument are no command
        ("grep -rn 'a38 run' docs", False),
        ('git log --grep "a38 run"', False),
        ("agent 'a38' run", True),  # the shell removes the quotes
        ("python3", False),
        ("python3 -m pytest", False),
        ("agent a38 verify --report r.md", False),
        ("agent a38 runner", False),
        ("echo ba38 run", False),
        ("npm test", False),
    ],
)
def test_is_a38_run(command: str, a38: bool) -> None:
    assert public_ci.is_a38_run(command) is a38


@pytest.mark.parametrize(
    ("command", "subcommands", "found"),
    [
        ("agent a38 job x", public_ci.RUN, False),  # the public rule holds the report only
        ("agent a38 job x", frozenset({"run", "job"}), True),
        ("python3 -m agent_cli.a38 job x", frozenset({"job"}), True),
        ("python3 -m agent_cli a38 job x", frozenset({"job"}), True),
        ("python a38.py job", frozenset({"job"}), True),
        ("bash -c 'agent a38 job x'", frozenset({"job"}), True),
        ('echo "$(agent a38 job x)"', frozenset({"job"}), True),
        ("agent a38 run", frozenset({"job"}), False),
    ],
)
def test_is_a38_run_with_other_subcommands(command: str, subcommands: frozenset[str], found: bool) -> None:
    assert public_ci.is_a38_run(command, subcommands=subcommands) is found


# -- the decision ------------------------------------------------------------------------------------------------------

KNOWN = {"example-org/public-app": True, "example-org/private-api": False}


@pytest.mark.parametrize(
    ("command", "known", "a38", "refused"),
    [
        # a public repository the command names
        ("cd repos/example-org/public-app && npm test", KNOWN, False, message("example-org/public-app")),
        (
            "make -C repos/example-org/public-app && make -C repos/o/other-public",
            {**KNOWN, "o/other-public": True},
            False,
            message("example-org/public-app, o/other-public"),
        ),
        # a private one, or one the task never fetched
        ("cd repos/example-org/private-api && npm test", KNOWN, False, None),
        ("cd repos/o/unknown && npm test", KNOWN, False, None),
        # no repository named: refused only when every fetched one is public
        ("pytest", {"example-org/public-app": True}, False, message(public_ci.EVERY_FETCHED)),
        ("pytest", KNOWN, False, None),
        ("pytest", {}, False, None),
        # A38 with --public reports a public repository
        ("agent a38 run --public", {}, True, message(public_ci.A38_PUBLIC)),
        ("agent a38 run --public-key x", {}, True, None),
        ("npm test --public", {}, False, None),
        ("agent a38 run --private --repository example-org/private-api", KNOWN, True, None),
        # a private repository's run is never refused, also when it installs a public one
        (
            "pip install /workspace/repos/example-org/public-app && cd repos/example-org/private-api && pytest",
            KNOWN,
            False,
            None,
        ),
        # the --repository of an A38 run alone decides for it
        (
            "agent a38 run --repository example-org/private-api --policy repos/example-org/public-app/a.json",
            KNOWN,
            True,
            None,
        ),
        (
            "agent a38 run --repository Example-Org/Public-App --policy repos/example-org/private-api/a.json",
            KNOWN,
            True,
            message("example-org/public-app"),
        ),
    ],
)
def test_decide(command: str, known: dict[str, bool], a38: bool, refused: str | None) -> None:
    assert public_ci.decide(command, "/workspace", known, a38=a38) == refused


def test_a_refusal_naming_many_repositories_stays_within_the_message_limit() -> None:
    names = [f"org/{'r' * 90}{index:03d}" for index in range(20)]
    known = dict.fromkeys(names, True)
    refused = public_ci.decide(" ".join(f"repos/{name}" for name in names), "/workspace", known)
    assert refused is not None
    assert len(refused) == public_ci.MESSAGE_LIMIT
    assert refused.isascii()
    assert refused.isprintable()
    longest = public_ci.MESSAGE.format(repo=max((public_ci.EVERY_FETCHED, public_ci.A38_PUBLIC), key=len))
    assert len(longest) <= public_ci.MESSAGE_LIMIT


# -- what the task fetched ---------------------------------------------------------------------------------------------


def test_visibility_takes_the_newest_succeeded_fetch_of_this_task(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, bool]:
        await fetched(vms, PUBLIC, False, at="2026-12-03T09:00:00Z")
        await fetched(vms, PUBLIC, True, kind="github.bundle", at="2026-12-03T10:00:00Z")
        await fetched(vms, PRIVATE, True, at="2026-12-03T09:00:00Z")
        await fetched(vms, PRIVATE, False, at="2026-12-03T10:00:00Z")
        await fetched(vms, "o/failed", True, state="failed")
        await fetched(vms, "o/other-task", True, task_id=TASK_B)
        await fetched(vms, "o/before-the-rule", ...)
        await fetched(vms, "o/merge", True, kind="github.merge_base")
        await fetched(vms, None, True)  # a row without a repository names none
        async with vms.deps.db.connection() as conn:
            return await public_ci.visibility(conn, TASK)

    assert world.run(body) == {
        "example-org/public-app": True,
        "example-org/private-api": False,
        "o/before-the-rule": False,
        "o/merge": True,  # github.merge_base fills repos/ as well
    }


# -- test.run ----------------------------------------------------------------------------------------------------------


def request(vms: WorkVms, params: dict[str, Any]) -> PrecheckRequest:
    op: Any = SimpleNamespace(id="0193000a-0000-7000-8000-0000000000f1", task_id=TASK, type="test.run")
    settings: Any = None  # the pre-check reads no workgroup setting
    return PrecheckRequest(
        context=SimpleNamespace(pool=vms.deps.db), operation=op, session=session(), settings=settings, params=params
    )


@pytest.mark.parametrize(
    ("params", "refused"),
    [
        (
            {"cpus": 4, "kind": "unit", "command": "cd repos/example-org/public-app && npm test"},
            message("example-org/public-app"),
        ),
        (
            {"cpus": 4, "kind": "unit", "command": "npm test", "cwd": "/workspace/repos/example-org/public-app"},
            message("example-org/public-app"),
        ),
        ({"cpus": 4, "kind": "unit", "command": "cd repos/example-org/private-api && npm test"}, None),
        ({"cpus": 4, "kind": "lint", "command": "npm run lint"}, None),
    ],
)
def test_a_test_run_of_a_public_repository_is_refused_by_its_precheck(
    world: World, params: dict[str, Any], refused: str | None
) -> None:
    async def body(vms: WorkVms) -> tuple[str, str | None] | None:
        await fetched(vms, PUBLIC, True)
        await fetched(vms, PRIVATE, False)
        if refused is None:
            await op_prechecks.run_check(request(vms, params))
            return None
        with pytest.raises(CheckFailed) as caught:
            await op_prechecks.run_check(request(vms, params))
        return caught.value.code, caught.value.message

    assert world.run(body) == (None if refused is None else ("repo_not_allowed", refused))
    assert world.started == []


def test_the_precheck_is_registered_for_test_run() -> None:
    registered = op_prechecks.PRECHECKS
    assert registered == {"test.run": op_prechecks.run_check}


# -- workvm_exec of A38 ------------------------------------------------------------------------------------------------


def test_an_a38_run_of_a_public_repository_is_refused_before_any_vm(world: World) -> None:
    async def body(vms: WorkVms) -> CallFailed:
        await fetched(vms, PUBLIC, True)
        with pytest.raises(CallFailed) as caught:
            await vms.call(
                None,
                session(),
                "workvm_exec",
                {"cpus": 4, "command": "agent a38 run --repository Example-Org/Public-App --public", "sync": "none"},
            )
        return caught.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("params_invalid", message("example-org/public-app"))
    assert world.started == []
    assert any(line.startswith("runner.workvm public_ci_refused") for line in world.logs)


def test_other_commands_and_private_a38_runs_go_on(world: World) -> None:
    async def body(vms: WorkVms) -> list[int | None]:
        await guest(vms)
        await fetched(vms, PUBLIC, True)
        await fetched(vms, PRIVATE, False)
        # ADR-655: a private A38 run needs the Review 1 comment of the head it measures (`test_full_suite.py`)
        await bundled(vms, PRIVATE, "1" * 40)
        await reviewed(vms, PRIVATE, "1" * 40)
        found = []
        for command in (
            "agent a38 run --repository example-org/private-api",
            "cd repos/example-org/public-app && npm run build",
        ):
            result = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": command, "sync": "none"})
            found.append(result["exit_code"])
        return found

    assert world.run(body) == [0, 0]
