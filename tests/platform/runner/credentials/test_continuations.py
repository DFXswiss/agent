"""U-RUN-credentials (HOT-51 point 7): every prompt the runner writes itself keeps the person of the turn it continues.

On 2026-12-01 a task's turn was continued by the platform after its model access was refused ("OAuth token
revoked"); that continuation was the only one handed to the guest without `acting.continuation`, so the continued
turn had no acting user and every GitHub action of the person's instruction was refused (`github_not_connected`).
This structural check keeps the class closed: a prompt reaches a guest only through `prompts.speaker.register`, and a
module that hands over a prompt with the platform's sender line records its person first."""

from __future__ import annotations

from pathlib import Path

import agent_runner

SOURCE = Path(agent_runner.__file__).resolve().parent


def _modules() -> dict[str, str]:
    return {path.relative_to(SOURCE).as_posix(): path.read_text(encoding="utf-8") for path in SOURCE.rglob("*.py")}


def test_a_prompt_reaches_a_guest_only_through_the_speaker() -> None:
    callers = sorted(name for name, text in _modules().items() if ".register_prompt(" in text)
    assert callers == ["prompts/speaker.py"]


def test_every_platform_prompt_records_the_person_of_its_turn() -> None:
    writers = {name: text for name, text in _modules().items() if "speaker.PLATFORM_" in text}
    assert sorted(writers) == [
        "billing/pause.py",
        "github/keeper.py",
        "github/moved_target.py",
        "model/fallback.py",
        "model/retry.py",
        "pings/wake.py",
    ]
    for name, text in writers.items():
        assert "acting.continuation(" in text, name


def test_every_continuation_checks_that_its_person_still_writes_in_the_workgroup() -> None:
    """ADR-070, ADR-089: the person a continuation is stored with is remembered from an earlier turn, a pause or the
    choice of a mode; each caller passes it through `acting.still_acting` first (`credentials/acting.py`)."""
    callers = {name: text for name, text in _modules().items() if "acting.continuation(" in text}
    assert sorted(callers) == [
        "billing/pause.py",
        "github/keeper.py",
        "github/moved_target.py",
        "github/watch.py",
        "model/fallback.py",
        "model/retry.py",
        "modes/drivers.py",
        "pings/wake.py",
    ]
    for name, text in callers.items():
        assert text.count("acting.still_acting(") >= text.count("acting.continuation("), name


def test_every_background_use_of_the_last_turns_person_checks_it() -> None:
    """The person of a session's last turn stays after `idle`; a module outside `credentials` that reads it to act in
    the background (a GitHub identity, a continuation) checks it with `acting.still_acting`."""
    readers = {
        name: text for name, text in _modules().items() if "turn_actor" in text and not name.startswith("credentials/")
    }
    assert sorted(readers) == [
        "contexts/outcomes.py",
        "github/keeper.py",
        "github/moved_target.py",
        "github/watch.py",
        "model/fallback.py",
        "model/retry.py",
        "pings/wake.py",
    ]
    for name, text in readers.items():
        assert "acting.still_acting(" in text, name
