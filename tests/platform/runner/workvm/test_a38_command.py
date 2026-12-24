"""What a shell line runs and names, as the hold of the full suite reads it (ADR-655, `workvm.a38_command`): the A38
runs in every form, the repository such a run measures and the repositories a command and its directory name."""

from __future__ import annotations

import pytest

from agent_runner.workvm import a38_command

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
    assert a38_command.concerned(command, cwd) == frozenset(repos)


@pytest.mark.parametrize(
    ("command", "target"),
    [
        ("agent a38 run --repository O/N.git --public", "o/n"),
        ("agent a38 run --repository=o/n", "o/n"),
        ("agent a38 run --repo .", None),
    ],
)
def test_a38_target(command: str, target: str | None) -> None:
    assert a38_command.a38_target(command) == target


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
    assert a38_command.is_a38_run(command) is a38


@pytest.mark.parametrize(
    ("command", "subcommands", "found"),
    [
        ("agent a38 job x", a38_command.RUN, False),  # the local CI report only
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
    assert a38_command.is_a38_run(command, subcommands=subcommands) is found
