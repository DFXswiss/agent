"""The guard over the commands of the agent tool (ADR-4749, 11-agent-access.md section 8.4): no command answers success
when the hub refused a part of its effect. `test_refusal_sources.py` holds the source to the same rule.

Every command of the argparse tree stands in exactly one of the three tables of `refusal_cases.py`; a new command fails
`test_refusal_sources.py`, which runs among the light checks, until its author decided which one it is:

- `WRITES`: the command with minimal arguments. It runs on the prepared account (`refusing.World`) once as it is, which
  has to write something, and then once per write with that write refused, as `403 forbidden` and as `409 conflict`:
  every one of these runs ends with a non-zero exit code and `ok: false`, and names what was refused. The command need
  not succeed as a whole: where the hub fake lacks the route of a write, the command is tested up to that write. A
  command that needs an object of its own has a preparation (`refusal_preparations.py`), and `SEVERAL` names how many
  writes a command that sends several has to reach, so none of them drops out of the runs unseen.
- `READS`: the command with arguments that let it read. It writes nothing.
- `ELSEWHERE`: a command that needs a browser or a part of this computer, or that sends one write about an object the
  hub fake does not have, with the reason and the suites that cover it. The source guard and the ledger of `cli.execute`
  hold for it all the same.

These runs take too long for the light checks (`PLANNED_SECONDS` of `test_light_consistency.py`): they are part of the
suite of the tool.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from typing import Any

import pytest

from . import refusal_cases as cases
from . import refusing
from .hubfake import HubFake
from .refusal_preparations import PREPARED

REFUSALS = ((403, "forbidden"), (409, "conflict"))
UNNAMED = {"internal", "invalid_argument"}
"""Codes that say nothing about a refusal of the hub."""


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[refusing.World]:
    """One prepared account for all commands: every run starts from the same state (`World.run`)."""
    fake = HubFake().start()
    root = tmp_path_factory.mktemp("guard")
    try:
        with pytest.MonkeyPatch.context() as patch:
            made = refusing.installed(refusing.World(root, fake), patch)
            refusing.seeded(made).keep()
            yield made
    finally:
        fake.stop()


def arguments(world: refusing.World, command: str, case: str | tuple[str, str]) -> tuple[list[str], str]:
    """The arguments and the standard input of a case, with the IDs of the prepared account for its `{names}`."""
    text, stdin = (case, "") if isinstance(case, str) else case
    named = {name: shlex.quote(value) for name, value in world.values.items()}
    return [*command.split(), *shlex.split(text.format(**named))], stdin.format(**world.values)


def hidden(run: refusing.Run, code: str) -> str | None:
    """What is wrong with the answer to a refused write, None when it is a failure that names the refusal."""
    answer = run.document
    if run.code == 0 or answer.get("ok") is not False:
        return "a success"
    if answer.get("error") in UNNAMED:
        return f"the failure {answer.get('error')}"
    if not answer.get("next"):
        return "no next step"
    entries: list[dict[str, Any]] = answer.get("refused", [])
    if any(not (item.get("step") and item.get("error") and item.get("next")) for item in entries):
        return "an entry of `refused` without its step, code or next step"
    if answer.get("error") in ("partly_refused", "not_done") and not entries:
        return "no entry in `refused`"
    return None


@pytest.mark.parametrize("command", sorted(cases.WRITES))
def test_a_refused_write_is_no_success(world: refusing.World, command: str) -> None:
    with world.prepared(PREPARED.get(command)):
        argv, stdin = arguments(world, command, cases.WRITES[command])
        whole = world.run(argv, stdin)
        assert whole.writes, (command, "writes nothing", whole.document)
        assert len(whole.writes) >= cases.SEVERAL.get(command, 1), (command, whole.writes, whole.document)
        wrong = [
            (status, run.refused, problem, run.document)
            for status, code in REFUSALS
            for run in world.refusals(argv, stdin, status, code)
            if (problem := hidden(run, code)) is not None
            and (command, status, run.refused[0] if run.refused else "") not in cases.SETTLED
        ]
    assert wrong == []


@pytest.mark.parametrize("command", sorted(cases.READS))
def test_a_reading_command_writes_nothing(world: refusing.World, command: str) -> None:
    argv, stdin = arguments(world, command, cases.READS[command])
    run = world.run(argv, stdin)
    assert run.writes == []
    assert run.code == 0 or run.missing, (command, "fails before it reads", run.document)
