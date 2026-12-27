"""The hub's continuation of a main session that ended its turn early (pull request #2194, the owner's order of
2026-12-23).

The hub never reads the session's text (as for the moved-target check, ADR-1316 D-5), so the continuation names only
the kind of the early stop the guest reported (`cause`) and the rule. The sender line after the platform's prefix is
the hub's own sentence (`LINE`); the device puts the prefix before it (`agent_runner.notices.delivery.hand`), so the
session reads it as an instruction of the platform, not of a person.
"""

from __future__ import annotations

from agent_hub.earlystop.rule import REPORT_LINE

LINE = "your last turn ended before the work you can do yourself was done, and the work continues."
"""The sender line after the platform's prefix: the hub's own sentence; the runner holds no copy of it."""
CAUSES = {
    "question": "a question in plain text",
    "announced": "an announced next step",
    "open": "work it names as still open or parks on a person",
}
"""What each cause of the guest's report (`agent_guest.early_stop.CAUSES`) is called in the continuation."""
ANSWER = (
    "Your last turn ended with {cause} while your task still leaves work it asks for that you can do yourself. Do"
    " not stop to ask, announce or defer: do that open work now; other work worth doing that the task does not ask"
    " for you name in a line of its own that begins with 'Other work worth doing:' and do not do. Where you are not"
    " sure what the right way is, first look at how the"
    ' repository and the platform already solve the same kind of thing, then decide by the principle "consistent with'
    ' what exists, and professional", write the decision and its reason down (in your answer or in the pull request)'
    " and go on. Offer no choice and hand nothing to a person: your recommendation is the decision, so carry it out."
    " End your turn only when everything you can do yourself is done. What is technically impossible for you you report"
    " in one plain sentence of this form: " + REPORT_LINE + " Nothing waits for it. If the person's instruction asked"
    " only for an answer, a plan or a stop, or you wait for something the platform wakes you for (an operation that"
    " answered pending, a subagent at work, checks you wait for with wait_seconds), say so in one sentence and end your"
    " turn."
)


def text(cause: str) -> str:
    """The continuation of an early stop of the kind `cause` (module docstring); an unknown kind reads as open work."""
    return ANSWER.format(cause=CAUSES.get(cause, CAUSES["open"]))
