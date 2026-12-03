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

/** Whether the task's overview belongs to the Board stage that can show a question. */
export function waitsForAnswer(overview: string | null): boolean {
  return overview === 'waiting' || (overview !== null && BOARD_OF_SITUATION[overview] === 'waiting');
}

/** The selected situation when it belongs to `stage`, otherwise the broad Board hint. */
export function boardHint(overview: string | null, stage: Exclude<BoardStage, 'closed'>, broad: string): string {
  return overview !== null && BOARD_OF_SITUATION[overview] === stage ? overview : broad;
}
