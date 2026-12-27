// The chat line of the hub's order "fix merge conflicts" (ADR-1088 section 10; the twin of the renderer of
// `agent-platform task follow`): with the hand-over the device writes the sealed event `pr.fix_instruction`
// `{order_id, repo, number, head_sha, base_ref, base_sha, instruction_version, priority: 1, session_id}` through its
// outbox. The kind belongs to the feature `auto_fix_conflicts` (`core/work/kinds.ts`).
//
// - `parseFixInstruction`: the decrypted body checked field by field (every field required, no other field); anything
//   else is null and the chat shows a neutral row instead of content;
// - `fixInstructionParts`: what the line names - the pull request `owner/name#n`, the head and the base tip (their first
//   12 characters, as the instruction's reason line names them) and the base branch.
import { NUMBER_MAX, pullLabel } from '../pulls/address';
import { SHORT_SHA } from '../pulls/instruction';
import { type Check, integer, matches, oneOf, pattern, uuid } from './shape';

export { PR_FIX_INSTRUCTION } from '../work/kinds';

/** `body_pr_fix_instruction`. */
export interface FixInstruction {
  readonly order_id: string;
  readonly repo: string;
  readonly number: number;
  readonly head_sha: string;
  readonly base_ref: string;
  readonly base_sha: string;
  readonly instruction_version: 2 | 3;
  readonly priority: 1;
  readonly session_id: string;
}

/** `<owner>/<name>` as a pull-request address takes them (`core/pulls/address.ts`). */
const REPO = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;
/** A full commit SHA (SHA-1 or SHA-256). */
const SHA = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
/** A branch name: no white space, at most 255 characters (rendered only as text). */
const REF = /^\S{1,255}$/;

const SHAPE: Readonly<Record<keyof FixInstruction, Check>> = {
  order_id: uuid,
  repo: pattern(REPO),
  number: integer(1, NUMBER_MAX),
  head_sha: pattern(SHA),
  base_ref: pattern(REF),
  base_sha: pattern(SHA),
  instruction_version: oneOf(2, 3),
  priority: oneOf(1),
  session_id: uuid,
};

/** A `pr.fix_instruction` body, or null when it does not follow the contract. */
export const parseFixInstruction = (body: unknown): FixInstruction | null =>
  matches(body, SHAPE) ? (body as unknown as FixInstruction) : null;

/** The parts the line names (module comment). */
export function fixInstructionParts(body: FixInstruction): {
  readonly pull: string;
  readonly head: string;
  readonly base: string;
  readonly tip: string;
} {
  return {
    pull: pullLabel({ repo: body.repo, number: body.number }),
    head: body.head_sha.slice(0, SHORT_SHA),
    base: body.base_ref,
    tip: body.base_sha.slice(0, SHORT_SHA),
  };
}
