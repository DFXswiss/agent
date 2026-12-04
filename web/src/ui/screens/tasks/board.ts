import type { AgentState } from '../../../core/attention/agent-state';

export type BoardStage = 'waiting' | 'working' | 'no-agent' | 'closed';

/** The broad Board stage that owns each situation of an open task. */
export const BOARD_OF_SITUATION: Readonly<Record<string, Exclude<BoardStage, 'closed'>>> = {
  answer: 'waiting',
  person: 'waiting',
  merge: 'waiting',
  decision: 'waiting',
  working: 'working',
  stuck: 'no-agent',
  paused: 'no-agent',
  result: 'no-agent',
  todo: 'no-agent',
};

/** Fine agent state to the same four board groups (`BOARD_OF_SITUATION` for an open task, plus closed). */
const STAGE_OF_STATE: Readonly<Record<AgentState, BoardStage>> = {
  question: 'waiting',
  merge: 'waiting',
  assigned: 'waiting',
  working: 'working',
  starting: 'working',
  failed: 'no-agent',
  paused: 'no-agent',
  result: 'no-agent',
  none: 'no-agent',
  closed: 'closed',
};

/**
 * Board stage of one fine agent state, the same four groups as the board columns. A question, a merge or an assigned
 * person waits; working or starting is in progress; failed, paused, result or none has no agent; closed stays closed.
 */
export function stageOf(state: AgentState): BoardStage {
  return STAGE_OF_STATE[state];
}

/** Whether the task's overview belongs to the Board stage that can show a question. */
export function waitsForAnswer(overview: string | null): boolean {
  return overview === 'waiting' || (overview !== null && BOARD_OF_SITUATION[overview] === 'waiting');
}

/** The selected situation when it belongs to `stage`, otherwise the broad Board hint. */
export function boardHint(overview: string | null, stage: Exclude<BoardStage, 'closed'>, broad: string): string {
  return overview !== null && BOARD_OF_SITUATION[overview] === stage ? overview : broad;
}
