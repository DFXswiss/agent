// The one read behind the figures of the page "Pull Requests" and its course over time (`core/repos/openView.ts`): both
// change on the page at the same moment, so the line never ends at another number than the total above it. It runs as
// every read of these pages does (`useOrgRead`).
import { useRef } from 'react';
import { DEFAULT_HISTORY_DAYS, HISTORY_DAYS, type HistoryDays, type OpenHistory } from '../../../core/repos/openHistory';
import type { OpenCounts } from '../../../core/repos/openCounts';
import { loadOpenView } from '../../../core/repos/openView';
import { useQueryParam } from '../../calm/useQuery';
import { type OpenCountsRead, type OrgRead, useOrgRead } from './OpenPullsScreen';

/** The key of the period of the course in the address. */
export const HISTORY_KEY = 'history';
/** The periods as the monitoring's range switch names them. */
export const RANGE_OF: Readonly<Record<HistoryDays, string>> = { 1: '24h', 7: '7d', 30: '30d' };

export function daysOf(id: string): HistoryDays {
  return HISTORY_DAYS.find((days) => RANGE_OF[days] === id) ?? DEFAULT_HISTORY_DAYS;
}

/** The read of the course. */
export type OpenHistoryRead = OrgRead<OpenHistory>;

/** The figures and the course for the person and the age, in the period of the address; nothing is read while `ready` is
 *  false. Another period changes the course alone, so the figures of the same filter stay while it is read; they go
 *  with a failed read, as in every read of these pages. */
export function useOpenView(
  org: string,
  person: string | null,
  age: string | null,
  ready: boolean,
  limit: number,
): { readonly counts: OpenCountsRead; readonly course: OpenHistoryRead } {
  const [range] = useQueryParam(HISTORY_KEY);
  const days = daysOf(range);
  const filter = `${person ?? ''} ${age ?? ''} ${limit}`;
  const read = useOrgRead(
    org,
    `${filter} ${days}`,
    ready ? (tasks) => loadOpenView(tasks, org, { person, age, days, limit }) : null,
  );
  const scope = `${org}\n${filter}`;
  const kept = useRef<{ readonly scope: string; readonly counts: OpenCounts; readonly readAt: number | null } | null>(
    null,
  );
  if (read.answer !== null) kept.current = { scope, counts: read.answer.counts, readAt: read.readAt };
  else if (read.error !== null) kept.current = null;
  const held = kept.current?.scope === scope ? kept.current : null;
  return {
    counts: { ...read, answer: held?.counts ?? null, readAt: read.readAt ?? held?.readAt ?? null },
    course: { ...read, answer: read.answer?.history ?? null, error: read.error ?? read.answer?.historyError ?? null },
  };
}
