// What the page of the platform's alert rules reads (ADR-4754): the list when it opens, when the live frame
// `platform_alerts` says it changed (`core/store/slices/alerts.ts`) and after every reconnect (`useLiveReload`), never
// at an interval (E-105). A frame without a change moves the time of the evaluation of what the page shows, and only of
// an answer that knows every change so far. From the end the hub names (`staleAt`) a state is no longer known: the page
// counts to that moment itself, because a hub that stopped sends nothing. Each row ends by its own evaluation, since the
// hub also judges the connection of a device alone, while the others wait for their first evaluation or got none; the
// evaluation of the whole list ends with its oldest row.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { type Alert, type Alerts, type Evaluated, loadAlerts } from '../../../core/platform/alerts';
import { requestErrorCode } from '../../../core/requests/client';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

interface Answer {
  readonly read: Alerts;
  /** The changes the slice had counted when it was asked for. */
  readonly changes: number;
}

/** An alert with whether the evaluation behind its state no longer counts. */
export interface Judged {
  readonly alert: Alert;
  readonly stale: boolean;
}

/** This browser's time, read again right after each of the times `ends`. */
function useNowAfter(ends: readonly number[]): number {
  const [now, setNow] = useState(() => Date.now());
  const next = Math.min(...ends.filter((at) => at >= now));
  useEffect(() => {
    if (next === Infinity) return; // every one of them has passed
    const timer = setTimeout(() => setNow(Date.now()), Math.max(0, next - Date.now()) + 1);
    return () => clearTimeout(timer);
  }, [next, now]);
  return now;
}

/** The later one of the evaluation the answer names and the newest one a frame told of. */
const later = (own: Evaluated | null, told: Evaluated | null): Evaluated | null =>
  own !== null && told !== null && told.staleAt > own.staleAt ? told : own;

/** The rules with their states while `on` (the reader is a platform admin). */
export function useAlerts(on: boolean) {
  const { app } = useAppEnv();
  const { changes, evaluated: told } = useStore((state) => state.alerts, app.store);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useLiveReload(app.store, reload);
  useEffect(() => {
    if (!on) return;
    let current = true;
    loadAlerts(app.tasks).then(
      (read) => {
        if (!current) return;
        setAnswer({ read, changes });
        setError(null);
      },
      (failure: unknown) => {
        if (!current) return;
        // states of an earlier read never stand as the current ones, above all not after the right is gone
        setAnswer(null);
        setError(requestErrorCode(failure));
      },
    );
    return () => {
      current = false;
    };
  }, [on, app, changes, round]);
  const own = answer?.read.evaluated ?? null;
  const evaluated = answer?.changes === changes ? later(own, told) : own;
  // the frame names the end of the oldest row, so no row ends before it
  const oldest = evaluated?.staleAt ?? 0;
  const read = answer?.read.alerts ?? null;
  const ends = useMemo(() => (read ?? []).map(({ staleAt }) => Math.max(staleAt, oldest)), [read, oldest]);
  const now = useNowAfter(ends);
  const alerts = useMemo(
    () => read?.map((alert, index): Judged => ({ alert, stale: now > ends[index]! })) ?? null,
    [read, ends, now],
  );
  return { alerts, evaluated, stale: evaluated !== null && now > oldest, error, reload };
}
