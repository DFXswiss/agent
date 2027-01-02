"""The platform instruction "fix merge conflicts", version 3, as the hub sends it with its order (ADR-1088 sections 5
and 9).

The hub's own copy: the hub imports nothing of the runner or the tool (`test_import_boundaries`), so the text lives
three times - here, in `agent_runner/github/fix_instruction.py` (the tool's `pr fix-conflicts`) and in
`web/src/core/pulls/instruction.ts` - and `tests/platform/test_fix_instruction_twins.py` keeps them equal: everything
below this docstring is byte-equal to the runner's module, and the web's lines and reason line are the same text.

- `INSTRUCTION`: the text with `{repo}` and `{number}` replaced (`instruction`); it names no reason.
- `REASON`: the last line, which only the hub's order carries (`ordered`): the pull request no longer merges into
  `{base_ref}` at `{base_sha}` on head `{head_sha}`, and the order's ID. `{base_sha}` and `{head_sha}` are the first
  `SHA_SHOWN` characters of the commits.

Steps 5 and 6 instruct a subagent again. The hub ends every finished subagent (`agent_hub.sessions.finished`), and
neither of these is finished: the one that "works on this branch" is in its turn, which a resting state excludes, and
the one of step 3 has just ended its turn, whose end wakes the session that started it, so the next instruction comes
within `DELIVERY_BOUND` and keeps it from then on. One that has ended all the same answers `not_found`, which names a
new subagent as the way on (`agent_runner.subagents.texts`).
"""

from __future__ import annotations

INSTRUCTION_VERSION = 3
SHA_SHOWN = 12
INSTRUCTION = "\n".join(
    (
        'Platform instruction "fix merge conflicts" (v3, priority 1) for pull request {repo}#{number}:',
        "0. Priority 1: finish the step you are in, then do this before any other work; the work you were doing waits"
        " until step 9.",
        '1. Call github.merge_base with {"repo": "{repo}", "number": {number}} yourself, at once; never leave the merge'
        " to a subagent whose turn still runs, because an instruction reaches it only when that turn ends.",
        "2. If the result says up_to_date, say so and go on with step 9.",
        "3. If it is refused with workspace_dirty, neither wait nor discard anything: commit and push files that are"
        " finished work of this pull request and call it again; for any other files start a new subagent"
        " (subagent.request) at once, whose empty workspace takes steps 1 to 5 under the rules of step 8 and"
        " which then ends its turn with the pushed SHA as its answer. If it is refused with merge_unsupported,"
        " branch_protected or repo_not_allowed, say so with the refusal's message and go on with step 9.",
        "4. Resolve every listed conflict in the workspace directory of the repository, keeping the intent of both"
        " sides; remove every conflict marker; record a decision for every conflict without markers.",
        "5. Call github.commit with merge: true on the pull request's branch, then github.push of that commit to the"
        " same branch, both at once and before any test: the base moves while a test run waits. Then tell a subagent"
        " that works on this branch that the branch moved (subagent.instruct); for the new subagent of step 3 the"
        " session that started it does this.",
        "6. After the push run the targeted tests of the files the merge changed, as far as the repository's rules"
        " allow them before a review, and repair what the merge broke in a further commit; the subagent of step 3 does"
        " this only as the next instruction of the session that started it.",
        "7. The merge commit is a new head. When nothing conflicted, or only Markdown and CSV files did, and nothing"
        " else was changed by hand, order no new review and post none: agent.dfx.swiss compares the two heads itself"
        " and keeps the reviews, and only the checks of the new head have to be green. Repeat the reviews the"
        " repository's rules require for a new head only when anything else changed, or when agent.dfx.swiss asks for"
        " one.",
        "8. Never merge, close or force-push the pull request; decide a resolution you are unsure of consistent with"
        " both sides and the repository, record it in the pull request and go on; where the sides exclude each"
        " other, keep what the newest order of a person decided. Ask nothing and leave no conflict to a person.",
        "9. Then go back to the work you were doing before this instruction.",
    )
)
"""The instruction v3 without its reason line; `{repo}` and `{number}` are replaced (`instruction`)."""
REASON = (
    "Sent by agent.dfx.swiss because the pull request no longer merges into {base_ref} at {base_sha} on head"
    " {head_sha} (order {order_id})."
)
"""The reason line of the hub's order (`ordered`)."""


def instruction(repo: str, number: int) -> str:
    """The instruction v3 for `<owner>/<name>#<number>`, as a person sends it (no reason line)."""
    return INSTRUCTION.replace("{repo}", repo).replace("{number}", str(number))


def ordered(repo: str, number: int, *, base_ref: str, base_sha: str, head_sha: str, order_id: str) -> str:
    """The instruction v3 with the reason line of the hub's order `order_id` (module docstring)."""
    reason = (
        REASON.replace("{base_ref}", base_ref)
        .replace("{base_sha}", base_sha[:SHA_SHOWN])
        .replace("{head_sha}", head_sha[:SHA_SHOWN])
        .replace("{order_id}", order_id)
    )
    return instruction(repo, number) + "\n" + reason
