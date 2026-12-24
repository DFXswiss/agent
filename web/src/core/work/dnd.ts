// Drag and drop with its pending state (ADR-906 section 10, "Drag and drop shows nothing the hub has not answered";
// work package WM-06): the one behaviour of the board, the backlog and the timeline (WM-20, WM-21 and WM-22 use it and
// build no second one). This module is its state, free of the page:
//
// - `idle` - nothing moves;
// - `lifted` - an item is picked up (by pointer, by touch or with the keyboard) and is over a target; it follows the
//   pointer, or the keyboard moves it from target to target; Escape puts it back;
// - `pending` - it was dropped on a target other than its own: it holds its drop place with a pending mark - the
//   person's own request, on its way - while the write goes to the hub; no figure of the page changes meanwhile;
// - then the hub's state: the new place when the hub accepted (the store holds the hub's answer, and the page shows the
//   item there), its old place with the hub's refusal said in words when it refused (`refused`, until the person moves
//   on or dismisses it).
//
// One item moves at a time: while one is pending, no other is lifted.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';

/** Why the hub refused a move, in the words a part says (the catalog of `core/i18n/lazy/work.*.json`). */
export type Refusal =
  | 'transition'
  | 'condition'
  | 'hierarchy'
  | 'rank'
  | 'conflict'
  | 'forbidden'
  | 'not_found'
  | 'failed';

/** How often a move the hub refused with `409 conflict`, `detail.reason` `rank`, is sent again before the refusal is
 *  shown (`withRankResend`). */
export const RANK_RESENDS = 2;
/** The pause before the first resend in milliseconds; each further resend waits twice as long. */
export const RANK_RESEND_PAUSE_MS = 150;

/** Whether the hub refused a write of a rank and changed nothing (`409 conflict`, `detail.reason` `rank`): another
 *  move held a task the move needed, or no room was left in the gap (`agent_hub.boards.ranks`, 03-api.md). */
export function isRankRefusal(error: unknown): boolean {
  return (
    error instanceof HubError && error.code === 'conflict' && isRecord(error.detail) && error.detail.reason === 'rank'
  );
}

const pause = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Sends a write of a rank (a move by anchor, or a drop with its rank) and sends it again, at most `RANK_RESENDS` times
 * with a growing pause, while the hub answers `409 conflict` with `detail.reason` `rank`: the hub refuses a move
 * without waiting when another move holds one of its tasks, and nothing was written, so the same request may go again.
 * Any other answer, and the refusal after the last resend, is the caller's as it came.
 */
export async function withRankResend<T>(
  send: () => Promise<T>,
  wait: (ms: number) => Promise<void> = pause,
): Promise<T> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await send();
    } catch (error) {
      if (attempt >= RANK_RESENDS || !isRankRefusal(error)) throw error;
      await wait(RANK_RESEND_PAUSE_MS * 2 ** attempt);
    }
  }
}

export type DragState =
  | { readonly phase: 'idle' }
  | { readonly phase: 'lifted'; readonly item: string; readonly from: string; readonly over: string }
  | { readonly phase: 'pending'; readonly item: string; readonly from: string; readonly to: string }
  | {
      readonly phase: 'refused';
      readonly item: string;
      readonly from: string;
      readonly to: string;
      /** A `Refusal`, or a reason of the place's own reading of a failed move (`useDragDrop`, option `refusal`). */
      readonly reason: string;
      /** The failing condition codes the hub named (`409 conflict`, `condition`). */
      readonly conditions: readonly string[];
    };

export type DragAction =
  | { readonly type: 'lift'; readonly item: string; readonly from: string }
  | { readonly type: 'over'; readonly target: string }
  | { readonly type: 'cancel' }
  | { readonly type: 'drop'; readonly target?: string }
  | { readonly type: 'accepted' }
  | { readonly type: 'refused'; readonly reason: string; readonly conditions: readonly string[] }
  | { readonly type: 'dismiss' };

export const IDLE: DragState = { phase: 'idle' };

/** The next state (module comment); an action that does not fit the state leaves it as it is. */
export function dragReducer(state: DragState, action: DragAction): DragState {
  switch (action.type) {
    case 'lift':
      // one item at a time: nothing is lifted while a move waits for the hub
      return state.phase === 'pending'
        ? state
        : { phase: 'lifted', item: action.item, from: action.from, over: action.from };
    case 'over':
      return state.phase === 'lifted' && state.over !== action.target ? { ...state, over: action.target } : state;
    case 'cancel':
      return state.phase === 'lifted' ? IDLE : state;
    case 'drop': {
      if (state.phase !== 'lifted') return state;
      const to = action.target ?? state.over;
      return to === state.from ? IDLE : { phase: 'pending', item: state.item, from: state.from, to };
    }
    case 'accepted':
      return state.phase === 'pending' ? IDLE : state;
    case 'refused':
      return state.phase === 'pending'
        ? { ...state, phase: 'refused', reason: action.reason, conditions: action.conditions }
        : state;
    case 'dismiss':
      return state.phase === 'refused' ? IDLE : state;
  }
}

/** Where `item` stands while `state` holds: its drop place while it waits for the hub, else `home`. */
export function placeOf(state: DragState, item: string, home: string): string {
  return state.phase === 'pending' && state.item === item ? state.to : home;
}

/** Whether `item` waits for the hub's answer to its move. */
export const isPending = (state: DragState, item: string): boolean => state.phase === 'pending' && state.item === item;

/** The refusal of a failed write, in the words a part says (module comment of `Refusal`). */
export function refusalOf(error: unknown): { readonly reason: Refusal; readonly conditions: readonly string[] } {
  if (!(error instanceof HubError)) return { reason: 'failed', conditions: [] };
  const detail = isRecord(error.detail) ? error.detail : {};
  if (error.code === 'conflict') {
    const reason = detail.reason;
    const conditions = Array.isArray(detail.conditions)
      ? detail.conditions.filter((code): code is string => typeof code === 'string')
      : [];
    if (reason === 'transition' || reason === 'condition' || reason === 'hierarchy') return { reason, conditions };
    // the order could not be changed now, also after the resends of `withRankResend`: its own words
    if (reason === 'rank') return { reason, conditions: [] };
    return { reason: 'conflict', conditions: [] };
  }
  if (error.code === 'forbidden' || error.code === 'not_found') return { reason: error.code, conditions: [] };
  return { reason: 'failed', conditions: [] };
}

/** The target `step` places from `current` in `targets` (the keyboard's arrows), staying at the ends. */
export function stepTarget(targets: readonly string[], current: string, step: number): string {
  const at = targets.indexOf(current);
  if (at < 0) return targets[0] ?? current;
  return targets[Math.min(targets.length - 1, Math.max(0, at + step))]!;
}
