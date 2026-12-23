"""Agent tests run in a test VM of `test.run`, never in the development VM (ADR-1594, `workvm.test_rule`): the runner
applies the rule the hub names in the device state (`test_rule`) and refuses a `workvm_exec` of a test program with
`params_invalid` before any VM is used or started, for a public repository as for a private one; every other command
and a device state without the rule are untouched, and a malformed rule is a visible failure. Against a migrated store,
a fake Lima, a fake job helper and a fake guest (`kit.py`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_hub.features import TESTS_IN_RUN_VM, Switches
from agent_hub.sessions import test_rule as hub_rule
from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.workvm import test_rule
from agent_runner.workvm.manager import CallFailed, WorkVms

from .kit import World, guest, session

DESIRED: dict[str, Any] = {"test_rule": hub_rule.rule(Switches("dev", frozenset({TESTS_IN_RUN_VM})))}
"""The device state of a hub with the switch on: the rule exactly as the hub sends it."""
RULE = test_rule.of(DESIRED)


def refused(program: str) -> str:
    return test_rule.MESSAGE.format(program=program)


# -- the rule of the device state --------------------------------------------------------------------------------------


def test_the_rule_comes_from_the_device_state() -> None:
    assert RULE is not None
    assert RULE.programs == hub_rule.PROGRAMS
    assert RULE.valued_options == frozenset(hub_rule.VALUED_OPTIONS)
    assert RULE.exempt == frozenset(hub_rule.EXEMPT)


@pytest.mark.parametrize("desired", [None, {}, {"test_rule": None}])
def test_without_the_hubs_rule_nothing_is_checked(desired: dict[str, Any] | None) -> None:
    """Null (the switch off) or absent (a hub older than the rule): the hub names no rule, and the runner makes up
    none (rule E-76)."""
    assert test_rule.of(desired) is None
    assert test_rule.refusal("pytest -q", test_rule.of(desired)) is None


@pytest.mark.parametrize(
    "value",
    [
        [],
        "pytest",
        {"programs": [["pytest"]], "valued_options": []},  # incomplete
        {"programs": [[]], "valued_options": [], "exempt": []},  # a program without a name
        {"programs": [["pytest", 1]], "valued_options": [], "exempt": []},
        {"programs": "pytest", "valued_options": [], "exempt": []},
        {"programs": [["pytest"]], "valued_options": [""], "exempt": []},
    ],
)
def test_a_malformed_rule_is_a_visible_failure(value: object) -> None:
    """ADR-820 §4 and §5: never a silent default where the hub's value cannot be applied (`decision_missing`)."""
    with pytest.raises(test_rule.RuleMissing):
        test_rule.of({"test_rule": value})
    assert test_rule.MISSING.startswith("decision_missing test_rule:")
    assert all(" " <= char <= "~" for char in test_rule.MISSING)


# -- which commands run a test program ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "program"),
    [
        ("pytest", "pytest"),
        ("pytest -q tests/platform/runner/workvm/test_test_rule.py", "pytest"),
        ("/usr/local/bin/pytest -x", "pytest"),
        ("py.test", "py.test"),
        ("python -m pytest tests", "python -m pytest"),
        ("python3.12 -B -m pytest", "python3.12 -m pytest"),
        ("python3 -m unittest discover", "python3 -m unittest"),
        ("tox -e py312", "tox"),
        ("nox -s tests", "nox"),
        ("npx vitest run", "vitest"),
        ("./node_modules/.bin/jest --ci", "jest"),
        ("mocha", "mocha"),
        ("npx playwright test", "playwright test"),
        ("npm ci && npm test", "npm test"),
        ("npm t", "npm t"),
        ("npm run test", "npm run test"),
        ("npm run test:unit -- --watch=false", "npm run test:unit"),
        ("yarn test", "yarn test"),
        ("yarn test:e2e", "yarn test:e2e"),
        ("pnpm run test", "pnpm run test"),
        ("bun test", "bun test"),
        ("deno test -A", "deno test"),
        ("go test ./...", "go test"),
        ("cargo test --workspace", "cargo test"),
        ("cargo nextest run", "cargo nextest"),
        ("make test", "make test"),
        ("make -C web test", "make test"),
        ("make test-unit", "make test-unit"),
        ("make tests", "make tests"),
        ("make check", "make check"),
        # the full suite in every form of the CLI (ADR-552, addendum of 2026-12-23)
        ("cd /root/pr && agent a38 run --repository o/n --public", "agent a38 run"),
        ("/root/venv/bin/agent a38 job unit", "agent a38 job"),
        ("PYTHONPATH=src python3 -m agent_cli.a38 run --public", "python3 -m agent_cli.a38 run"),
        ("python3 -m agent_cli.a38 job unit", "python3 -m agent_cli.a38 job"),
        ("python3 -m agent_cli a38 run", "python3 -m agent_cli a38 run"),
        ("python -m agent_cli.main a38 job unit", "python -m agent_cli.main a38 job"),
        # prefixes, operators, sub-shells, redirections, line ends
        ("cd repos/example-org/private-api && pip install -e . && pytest", "pytest"),
        ("PYTHONPATH=src timeout 1800 pytest -q > out.log 2>&1", "pytest"),
        ("sudo -u ubuntu env CI=1 npm test", "npm test"),
        ("uv run pytest", "pytest"),
        ("poetry run pytest", "pytest"),
        ("(cd web && npm test)", "npm test"),
        ("make build\nmake test", "make test"),
        ("make build; go test ./... | tee log", "go test"),
        ("if pytest; then echo ok; fi", "pytest"),
        # a shell's command line and a substitution are commands of their own
        ("bash -lc 'cd /workspace && pytest -q'", "pytest"),
        ('sh -c "npm test"', "npm test"),
        ("bash -o pipefail -c 'pytest x'", "pytest"),
        ("bash -euo pipefail -c 'npm test'", "npm test"),
        ("find tests -name 'test_*.py' | xargs pytest -q", "pytest"),
        ("ls | xargs -n 1 -P 4 go test", "go test"),
        ("echo result: $(pytest -q)", "pytest"),
        # Review 2 of #1594: backtick substitutions and `$(...)` inside double quotes run as well
        ("echo `pytest -q`", "pytest"),
        ("x=`npm test`", "npm test"),
        ('echo "result: `go test ./...`"', "go test"),
        ('echo "result: $(pytest -q)"', "pytest"),
        ('echo "$(cd web && (npm test))"', "npm test"),
        ("echo 'text' \"$(make test)\" # done", "make test"),
        # a single quote inside double quotes is text and does not hide the substitution after it
        ('echo "it\'s `pytest`"', "pytest"),
        # Review 1 of #1606: a here-string and arithmetic are no here-document, so nothing after them is skipped
        ('cat <<< "`pytest`"', "pytest"),
        ("cat <<< `pytest`", "pytest"),
        ('jq . <<< "$json"\necho `pytest`', "pytest"),
        ("echo $((1<<2))\necho `npm test`", "npm test"),
        # Review 2 of #1606: a `#` right after a substitution or a line continuation inside a word is no comment
        ("echo $(true)#`pytest`", "pytest"),
        ("echo a\\\nb#`pytest`", "pytest"),
        # Review 1 of #1848: a process substitution inside a word runs as well
        ("echo a<(echo `pytest`)", "pytest"),
        ("x=<(echo `npm test`)", "npm test"),
        ("echo a<(true)#`pytest`", "pytest"),
        # Review 2 of #1848: a process substitution inside a word without a backtick, and one closing inside quotes
        ("echo a<(pytest)", "pytest"),
        ('echo "a $(cd web && (npm test)) b"', "npm test"),
        ("diff <(npm test) expected.txt", "npm test"),
    ],
)
def test_a_command_that_runs_a_test_program(command: str, program: str) -> None:
    assert test_rule.program(command, RULE) == program  # type: ignore[arg-type]  # RULE is set (test above)
    assert test_rule.refusal(command, RULE) == refused(program)


@pytest.mark.parametrize(
    "command",
    [
        "npm ci",
        "agent a38 verify --report r.md",
        "agent a38 policy",
        "grep -rn 'agent a38 run' docs",
        "npm run build",
        "npm run lint && npx prettier --check .",
        "make",
        "make build",
        "make -C web build",
        "go build -o test ./cmd/x",
        "go vet ./...",
        "cargo build",
        "ruff check . && mypy src",
        "pip install pytest",
        "which pytest",
        "python -c 'import pytest'",
        "python scripts/check_markdown.py",
        # a quoted argument of another command is no command
        "grep -rn 'pytest' docs",
        'echo "npm test"',
        "git commit -m 'make test pass'",
        # a here-document is text
        "cat <<EOF > run.sh\npytest\nEOF",
        # a comment is no command
        "make build # then make test",
        # exempt: it only prints, runs nothing
        "pytest --version",
        "pytest --collect-only -q",
        "npm test -- --help",
        "go test -h",
        # documented limits: a script, another target, a container, an option the rule does not know
        "./run_tests.sh",
        "bash scripts/test.sh",
        "make ci",
        "docker compose run app pytest",
        "npm --loglevel warn test",
        # the shell runs no substitution in single quotes, after a backslash, in a comment or in a here-document's text
        "echo '`pytest`'",
        "echo '$(pytest)'",
        "echo \\`pytest\\`",
        'echo "\\`npm test\\`"',
        'echo "\\$(pytest)"',
        "make build # `pytest` later",
        # Review 2 of #1606: after a line continuation a `#` at the start of a word still starts a comment
        "make build \\\n# `pytest` later",
        "make build \\\n  # `npm test`",
        # Review 2 of #1848: a here-document inside a substitution is text, also with a `)` in a line of it
        "notes=$(cat <<'EOF'\n1) build\n2) run `pytest` in the test VM\nEOF\n)",
        # Review 2 of #1848: the same inside double quotes, the usual form of a commit message
        "git commit -m \"$(cat <<'EOF'\nFix the parser.\n1) run `pytest` in the test VM\nEOF\n)\"",
        # a `)` that closes a sub-shell ends a word, so a `#` after a blank is a comment
        "(cd web && npm run build) # `pytest` later",
        "cat <<'EOF' > notes.md\nrun `pytest` and $(npm test)\nEOF",
        # arithmetic and a here-string are no command
        'echo "$((1 + 2))"',
        "echo $((1<<2))",
        'jq . <<< "$json"',
        # a command the shell refuses itself
        "pytest 'unclosed",
    ],
)
def test_a_command_that_runs_no_test_program(command: str) -> None:
    assert test_rule.program(command, RULE) is None  # type: ignore[arg-type]
    assert test_rule.refusal(command, RULE) is None


def test_the_message_is_printable_and_short() -> None:
    long = "x" * 2000
    found = test_rule.refusal(f"python{long} -m pytest", RULE)
    assert found is not None
    assert len(found) <= 1024
    assert all(" " <= char <= "~" for char in found)
    assert "test.run" in found
    assert "workvm_sync direction from_vm" in found


# -- workvm_exec -------------------------------------------------------------------------------------------------------


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    # the private repository's suite declares 8 cores: they would size the development VM if the test ran there
    created.workspace = {"repos/example-org/private-api/pytest.ini": b"# agent-resources: cpus=8\n[pytest]\n"}
    for command in (
        "npm run build",
        "pytest -q",
    ):
        created.scripts[command] = (b"ok\n", "exited", 0)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


@pytest.mark.parametrize("name", ["private-api", "public-app"])
def test_a_test_in_the_development_vm_is_refused_before_any_vm(world: World, name: str) -> None:
    """The development VM is neither started nor enlarged: the declaration `cpus=8` of `pytest.ini` is not even read.
    A public repository's test is no exception (ADR-552, addendum of 2026-12-23)."""

    async def body(vms: WorkVms) -> CallFailed:
        vms.deps.test_rule = lambda: RULE
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", {"command": f"cd repos/example-org/{name} && pytest -q"})
        return caught.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("params_invalid", refused("pytest"))
    assert world.started == []
    assert any(line.startswith("runner.workvm test_vm_only") for line in world.logs)


def test_other_commands_go_on_in_a_development_vm_of_one_core(world: World) -> None:
    """Building stays in the development VM, which gets the hub's default of 1 core when the call names no size."""

    async def body(vms: WorkVms) -> tuple[Any, list[int]]:
        vms.deps.test_rule = lambda: RULE
        vms.deps.default_cpus = lambda: 1
        await guest(vms)
        result = await vms.call(None, session(), "workvm_exec", {"command": "npm run build", "sync": "none"})
        async with vms.deps.db.connection() as conn:
            cursor = await conn.execute("SELECT cpus FROM runner.workvm WHERE state <> 'deleted'")
            sizes = [row[0] for row in await cursor.fetchall()]
        return result["exit_code"], sizes

    assert world.run(body) == (0, [1])


def test_without_the_hubs_rule_a_test_still_runs(world: World) -> None:
    """An older hub or the switch off: the runner checks nothing (it has no rule of its own)."""

    async def body(vms: WorkVms) -> int:
        await guest(vms)
        result = await vms.call(None, session(), "workvm_exec", {"cpus": 1, "command": "pytest -q", "sync": "none"})
        return int(result["exit_code"])

    assert world.run(body) == 0


def test_a_malformed_rule_refuses_the_call_visibly(world: World) -> None:
    """ADR-820 §4 and §5: a rule the runner cannot apply is `unavailable` with `decision_missing test_rule` before any
    VM, also for a command that runs no test - never a silent run without the check."""

    def malformed() -> test_rule.Rule | None:
        return test_rule.of({"test_rule": {"programs": "pytest"}})

    async def body(vms: WorkVms) -> CallFailed:
        vms.deps.test_rule = malformed
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", {"command": "npm run build", "sync": "none"})
        return caught.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", test_rule.MISSING)
    assert world.started == []
    assert any(line.startswith("runner.workvm decision_missing field=test_rule") for line in world.logs)
