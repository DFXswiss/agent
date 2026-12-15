"""U-RUN-credentials (HOT-51 point 7): every prompt the runner writes itself keeps the person of the turn it continues.

On 2026-12-01 a task's turn was continued by the platform after its model access was refused ("OAuth token
revoked"); that continuation was the only one handed to the guest without `acting.continuation`, so the continued
turn had no acting user and every GitHub action of the person's instruction was refused (`github_not_connected`).
This structural check keeps the class closed: a prompt reaches a guest only through `prompts.speaker.register`, and a
module that hands over a prompt with the platform's sender line records its person first."""

from __future__ import annotations

from pathlib import Path

import agent_runner
from agent_runner.github import autofix as github_autofix

SOURCE = Path(agent_runner.__file__).resolve().parent


def _modules() -> dict[str, str]:
    return {path.relative_to(SOURCE).as_posix(): path.read_text(encoding="utf-8") for path in SOURCE.rglob("*.py")}


def test_a_prompt_reaches_a_guest_only_through_the_speaker() -> None:
    """The one other caller is the hub's order "fix merge conflicts" (`github/autofix.py`, ADR-1088 section 6): it is
    the platform's own order with no person (05-runner.md, `runner.platform_prompt` cause `fix_order`), it must reach
    the guest with `first` and is never handed without it, so it cannot take the speaker's retry without the sender
    line; it still sends the platform's sender line (`speaker.platform_line`). Its GitHub work acts with the task
    owner's identity like every turn (`github.identity`, ADR-636), never with the person of a turn."""
    callers = sorted(name for name, text in _modules().items() if ".register_prompt(" in text)
    assert callers == ["github/autofix.py", "prompts/speaker.py"]
    autofix = _modules()["github/autofix.py"]
    assert "speaker.platform_line(LINE, order.text)" in autofix
    assert "register_prompt(session_id, order.prompt_id, order.text, line, first=True)" in autofix
    # the stored row names no person (`actor_id` NULL, not typed): the order is the platform's own
    assert "actor_id, cause, actor_typed, priority, handed_at, hold_until) VALUES (%s, %s, NULL, %s, false," in (
        github_autofix.HAND
    )


def test_every_platform_prompt_records_the_person_of_its_turn() -> None:
    writers = {name: text for name, text in _modules().items() if "speaker.PLATFORM_" in text}
    assert sorted(writers) == [
        "billing/pause.py",
        "contexts/obligations.py",
        "github/keeper.py",
        "github/moved_target.py",
        "model/fallback.py",
        "model/retry.py",
        "pings/wake.py",
    ]
    # the instruction of a merge obligation (ADR-1153) is handed through the branch keeper's notice, which stores the
    # person of the turn it continues (`keeper.notify` -> `acting.continue_turn`)
    delegates = {"contexts/obligations.py": "keeper.notify("}
    keeper = _modules()["github/keeper.py"]
    notify = keeper[keeper.index("async def notify(") : keeper.index("# -- rows")]
    assert "await acting.continue_turn(" in notify
    for name, text in writers.items():
        if name in delegates:
            assert delegates[name] in text, name
            continue
        assert "acting.continuation(" in text or "acting.continue_turn(" in text, name


def test_every_continuation_checks_that_its_person_still_writes_in_the_workgroup() -> None:
    """ADR-070, ADR-089: the person a continuation is stored with is remembered from an earlier turn, a pause or the
    choice of a mode; each caller passes it through `acting.still_acting` first (`credentials/acting.py`), or stores
    the current turn's person with `acting.continue_turn`, which does so itself (ADR-636: with the typed flag)."""
    callers = {name: text for name, text in _modules().items() if "acting.continuation(" in text}
    assert sorted(callers) == ["billing/pause.py", "github/watch.py", "model/fallback.py", "modes/drivers.py"]
    for name, text in callers.items():
        assert text.count("acting.still_acting(") >= text.count("acting.continuation("), name
    # the wake of a finished operation or subagent (`pings/wake.py`) continues the last turn with its typed flag too
    helpers = sorted(name for name, text in _modules().items() if "acting.continue_turn(" in text)
    assert helpers == [
        "github/keeper.py",
        "github/moved_target.py",
        "model/fallback.py",
        "model/retry.py",
        "pings/wake.py",
    ]
    acting = _modules()["credentials/acting.py"]
    helper = acting[acting.index("async def continue_turn(") : acting.index("def continued(")]
    assert "await still_acting(" in helper
    assert "await continuation(" in helper


def test_every_background_use_of_the_last_turns_person_checks_it() -> None:
    """The person of a session's last turn stays after `idle`; a module outside `credentials` that reads it to name it
    for a continuation checks it with `acting.still_acting`. Background GitHub work reads it only to attribute a
    notice (the conflict watch, ADR-608 as amended by ADR-636): it acts with the task owner's records
    (`acting.writing_owner`)."""
    readers = {
        name: text
        for name, text in _modules().items()
        if "acting.turn_actor(" in text and not name.startswith("credentials/")
    }
    # every other reader goes through `acting.continue_turn`, which checks it (above)
    assert sorted(readers) == ["github/watch.py"]
    watch = readers["github/watch.py"]
    assert "acting.still_acting(env.context, conn, session_id, await acting.turn_actor(" in watch
    assert "acting.writing_owner(" in watch
