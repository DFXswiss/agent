// What the page of the platform's alert rules reads (ADR-4754): the list when it opens, when the live frame
// `platform_alerts` says it changed (`core/store/slices/alerts.ts`) and after every reconnect (`useLiveReload`), never
// at an interval (E-105). A frame without a change moves the time of the evaluation of what the page shows, and only of
// an answer that knows every change so far. From the end the hub names (`staleAt`) the states are no longer known: the
// page counts to that moment itself, because a hub that stopped sends nothing.
import { useCallback, useEffect, useState } from 'react';
import { type Alerts, type Evaluated, loadAlerts } from '../../../core/platform/alerts';
import { requestErrorCode } from '../../../core/requests/client';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

interface Answer {
  readonly read: Alerts;
  /** The changes the slice had counted when it was asked for. */
  readonly changes: number;
}

/** Whether `at` has passed on this browser's clock (null: there is nothing to pass). */
function usePassed(at: number | null): boolean {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (at === null || now > at) return;
    const timer = setTimeout(() => setNow(Date.now()), Math.max(0, at - Date.now()) + 1);
    return () => clearTimeout(timer);
  }, [at, now]);
  return at !== null && now > at;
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
  const stale = usePassed(evaluated?.staleAt ?? null);
  return { alerts: answer?.read.alerts ?? null, evaluated, stale, error, reload };
}
