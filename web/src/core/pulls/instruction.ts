// The fixed platform instruction "fix merge conflicts" (KOR-48, ADR-084 section 3, version 3 of ADR-1088 section 9):
// the text "Fix conflicts" posts as one ordinary prompt to the task a pull request is linked to. It is versioned and
// lives three times (ADR-1088 section 9): the hub's `src/agent_hub/autofix/instruction.py` (the order's text), the agent
// tool's `src/agent_runner/github/fix_instruction.py` (`pr fix-conflicts` through `agent_platform/pulls.py`) and this
// module; `tests/platform/test_fix_instruction_twins.py` keeps the three one text: `{repo}` is `<owner>/<name>`, `{number}` the decimal number, the lines joined with
// "\n" and no trailing newline. A person's "Fix conflicts" sends it without the reason line; the hub's order (ADR-1088
// sections 5 and 9) adds the last line, which names the base branch, the base tip and the head (their first 12
// characters) and the order.
import type { PullRef } from './address';

/** The version named in the text; a change of what hub, tool and web read of it is a new version, a text that only
 *  changes the meaning of its steps keeps it (ADR-1088 section 9). */
export const INSTRUCTION_VERSION = 3;

/** The characters of a commit the reason line names. */
export const SHORT_SHA = 12;

/** The text without the reason line (module comment); the twin test reads its lines from this function. */
function instructionText(ref: PullRef): string {
  const { repo, number } = ref;
  return [
    `Platform instruction "fix merge conflicts" (v${INSTRUCTION_VERSION}, priority 1) for pull request ${repo}#${number}:`,
    '0. Priority 1: finish the step you are in, then do this before any other work; the work you were doing waits until step 9.',
    `1. Call github.merge_base with {"repo": "${repo}", "number": ${number}} yourself, at once; never leave the merge to a subagent whose turn still runs, because an instruction reaches it only when that turn ends.`,
    '2. If the result says up_to_date, say so and go on with step 9.',
    "3. If it is refused with workspace_dirty, neither wait nor discard anything: commit and push files that are finished work of this pull request and call it again; for any other files start a new subagent (subagent.request) at once, whose empty workspace takes steps 1 to 5 under the rules of step 8 and which then ends its turn with the pushed SHA as its answer. If it is refused with merge_unsupported, branch_protected or repo_not_allowed, say so with the refusal's message and go on with step 9.",
    '4. Resolve every listed conflict in the workspace directory of the repository, keeping the intent of both sides; remove every conflict marker; record a decision for every conflict without markers.',
    "5. Call github.commit with merge: true on the pull request's branch, then github.push of that commit to the same branch, both at once and before any test: the base moves while a test run waits. Then tell a subagent that works on this branch that the branch moved (subagent.instruct); for the new subagent of step 3 the session that started it does this.",
    "6. After the push run the targeted tests of the files the merge changed, as far as the repository's rules allow them before a review, and repair what the merge broke in a further commit; the subagent of step 3 does this only as the next instruction of the session that started it.",
    "7. The merge commit is a new head. When nothing conflicted, or only Markdown and CSV files did, and nothing else was changed by hand, order no new review and post none: agent.dfx.swiss compares the two heads itself and keeps the reviews, and only the checks of the new head have to be green. Repeat the reviews the repository's rules require for a new head only when anything else changed, or when agent.dfx.swiss asks for one.",
    '8. Never merge, close or force-push the pull request; decide a resolution you are unsure of consistent with both sides and the repository, record it in the pull request and go on; where the sides exclude each other, keep what the newest order of a person decided. Ask nothing and leave no conflict to a person.',
    '9. Then go back to the work you were doing before this instruction.',
  ].join('\n');
}

/** Why the hub sent the instruction (ADR-1088 section 6): the base branch, the full SHAs of base tip and head, the
 *  order. */
export interface InstructionReason {
  readonly baseRef: string;
  readonly baseSha: string;
  readonly headSha: string;
  readonly orderId: string;
}

/** The last line of the hub's order. */
export function reasonLine(reason: InstructionReason): string {
  const baseSha = reason.baseSha.slice(0, SHORT_SHA);
  const headSha = reason.headSha.slice(0, SHORT_SHA);
  return `Sent by agent.dfx.swiss because the pull request no longer merges into ${reason.baseRef} at ${baseSha} on head ${headSha} (order ${reason.orderId}).`;
}

/** The instruction for the pull request `ref` (module comment), with the reason line when `reason` is given. */
export function fixConflictsInstruction(ref: PullRef, reason?: InstructionReason): string {
  const text = instructionText(ref);
  return reason === undefined ? text : `${text}\n${reasonLine(reason)}`;
}
