"""The visible texts of a failed `subagent.instruct` or `subagent.stop` that a local child (`turns`,
`target_checks`) and a child the hub placed on another device (`remote`, ADR-631 section 7) share. One module that
imports nothing, so `remote` reuses them without importing `turns`, which imports `remote`; `turns` and
`target_checks` keep their names (`turns.NOT_CHILD`, `turns.ENDED`, `turns.REFUSED`, `target_checks.NOT_CHILD`).
"""

from __future__ import annotations

NEXT = (
    "What it did not commit and push is gone with it. Give the job to a new subagent (subagent.request) and put"
    " everything it needs into its prompt."
)
"""What a parent does instead of instructing a subagent that ended: a subagent is ended once its job is done (the hub's
job `sessions.end_finished`, 05 section 13), and a new one knows nothing of it."""
NOT_CHILD = f"The session is no running subagent of this session: a subagent is ended once its job is done. {NEXT}"
ENDED = f"The subagent ended before it received the instruction. {NEXT}"
REFUSED = "The computer of the subagent refused the instruction."
NOT_TAKEN = "The subagent did not take this instruction, so it has no answer."
"""The `final_text` of an instruction the guest took and could not hand to the agent (`Instruction.not_taken`)."""
AGAIN = "Give the instruction again."
"""What follows `NOT_TAKEN` while the subagent has not ended."""
