// Slice `alerts`: the live signal of the platform's alert rules (03-api.md section 5, ADR-4754). The hub sends the frame
// `platform_alerts` `{evaluated_at, stale_at, changed}` to every platform admin after each evaluation. The slice counts
// the frames that say something changed, and keeps the times of the newest evaluation: a page reads the list again when
// the count moves, and otherwise only knows that what it shows still holds. No rule and no device stands in the frame.
import type { Evaluated } from '../../platform/alerts';
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export interface AlertsState {
  /** The frames with a change so far. */
  readonly changes: number;
  /** The newest evaluation a frame named; null before the first one. */
  readonly evaluated: Evaluated | null;
}

declare module '../store' {
  interface StoreState {
    alerts: AlertsState;
  }
}

export const slice: Slice<'alerts'> = { name: 'alerts', initial: () => ({ changes: 0, evaluated: null }) };

const timeOf = (value: unknown): number => (typeof value === 'string' ? Date.parse(value) : NaN);

/** The frames this slice applies (`core/net/frames.ts`): `platform_alerts`; one out of form is ignored. */
export const frames = {
  platform_alerts: (store: Store, data: unknown) => {
    if (!isRecord(data) || typeof data.changed !== 'boolean') return;
    const evaluated = { evaluatedAt: timeOf(data.evaluated_at), staleAt: timeOf(data.stale_at) };
    if (Number.isNaN(evaluated.evaluatedAt) || Number.isNaN(evaluated.staleAt)) return;
    const step = data.changed ? 1 : 0;
    store.update('alerts', (state) => ({ changes: state.changes + step, evaluated }));
  },
};
