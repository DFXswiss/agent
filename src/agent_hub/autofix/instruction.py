"""The platform instruction "fix merge conflicts", version 2, as the hub sends it with its order (ADR-1088 sections 5
and 9).

The hub's own copy: the hub imports nothing of the runner or the tool (`test_import_boundaries`), so the text lives
three times - here, in `agent_runner/github/fix_instruction.py` (the tool's `pr fix-conflicts`) and in
`web/src/core/pulls/instruction.ts` - and `tests/platform/test_fix_instruction_twins.py` keeps them equal: everything
below this docstring is byte-equal to the runner's module, and the web's lines and reason line are the same text.

- `INSTRUCTION`: the text with `{repo}` and `{number}` replaced (`instruction`); it names no reason.
- `REASON`: the last line, which only the hub's order carries (`ordered`): the pull request no longer merges into
  `{base_ref}` at `{base_sha}` on head `{head_sha}`, and the order's ID. `{base_sha}` and `{head_sha}` are the first
  `SHA_SHOWN` characters of the commits.
"""

from __future__ import annotations

INSTRUCTION_VERSION = 2
SHA_SHOWN = 12
INSTRUCTION = "\n".join(
    (
        'Platform instruction "fix merge conflicts" (v2, priority 1) for pull request {repo}#{number}:',
        "0. Priority 1: finish the step you are in, then do this before any other work; the work you were doing waits"
        " until step 9.",
        '1. Call github.merge_base with {"repo": "{repo}", "number": {number}}.',
        "2. If the result says up_to_date, say so and go on with step 9.",
        "3. If it is refused with merge_unsupported, branch_protected or repo_not_allowed, say so with the refusal's"
        " message and go on with step 9.",
        "4. Resolve every listed conflict in the workspace directory of the repository, keeping the intent of both"
        " sides; remove every conflict marker; record a decision for every conflict without markers.",
        "5. Run the targeted tests of the files the merge changed, as far as the repository's rules allow them before a"
        " review, and fix what the merge broke before you commit.",
        "6. Call github.commit with merge: true on the pull request's branch, then github.push of that commit to the"
        " same branch.",
        "7. The merge commit is a new head: repeat the reviews the repository's rules require for it (a new Review 1"
        " comment for the new head before any CI of it), as for every new head.",
        "8. Never merge, close or force-push the pull request; decide a resolution you are unsure of consistent with"
        " both sides and the repository, record it in the pull request and go on; only what would change the"
        " core the person decided is an open step of that person (person.request, reason order_conflict).",
        "9. Then go back to the work you were doing before this instruction.",
    )
)
"""The instruction v2 without its reason line; `{repo}` and `{number}` are replaced (`instruction`)."""
REASON = (
    "Sent by agent.dfx.swiss because the pull request no longer merges into {base_ref} at {base_sha} on head"
    " {head_sha} (order {order_id})."
)
"""The reason line of the hub's order (`ordered`)."""


def instruction(repo: str, number: int) -> str:
    """The instruction v2 for `<owner>/<name>#<number>`, as a person sends it (no reason line)."""
    return INSTRUCTION.replace("{repo}", repo).replace("{number}", str(number))


def ordered(repo: str, number: int, *, base_ref: str, base_sha: str, head_sha: str, order_id: str) -> str:
    """The instruction v2 with the reason line of the hub's order `order_id` (module docstring)."""
    reason = (
        REASON.replace("{base_ref}", base_ref)
        .replace("{base_sha}", base_sha[:SHA_SHOWN])
        .replace("{head_sha}", head_sha[:SHA_SHOWN])
        .replace("{order_id}", order_id)
    )
    return instruction(repo, number) + "\n" + reason
