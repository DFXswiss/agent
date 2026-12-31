// The read of the operations page (06-web.md section 7.7, ADR-4753): the hub's items, read when the page opens and
// again on every live frame `platform_operations` and after every reconnect. The page does not poll for news (KONZEPT
// E-105): a change reaches it by the frame.
//
// A renewed measurement of an unchanged state sends no frame, but it moves the end of what the page shows. So, while the
// page is shown, the items are read once more `AHEAD_MS` before the first of them ends; a read that failed or brought
// nothing newer is asked again after `RETRY_MS`. Without anything in a colour there is no such read: the frame tells when
// one comes back. Whatever these reads bring, `now` moves at the first end, so nothing stays in its colour past it.
import { useCallback, useEffect, useState } from 'react';
import { loadOperations, nextEnd, type Operations, type OperationsOrder } from '../../../core/platform/operations';
import { requestErrorCode } from '../../../core/requests/client';
import { useLiveReload } from '../../hooks/useLiveReload';
import { usePageShown } from '../../hooks/usePageShown';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** How long before the first end the items are read again. */
export const AHEAD_MS = 5_000;
/** The least time between two reads no frame asked for. */
export const RETRY_MS = 15_000;

/** What the last read brought; a failed one keeps the items of the one before. */
interface Found {
  readonly answer: Operations | null;
  readonly error: string | null;
  readonly at: number;
}

export interface OperationsRead {
  readonly answer: Operations | null;
  /** The code of the newest read when it failed. */
  readonly error: string | null;
  /** The clock the colours are shown by (Unix ms). */
  readonly now: number;
  readonly reload: () => void;
}

/** The first `limit` items in the order `order`, while `on` (the reader is a platform admin). */
export function useOperations(on: boolean, order: OperationsOrder, limit: number): OperationsRead {
  const { app } = useAppEnv();
  const pulse = useStore((state) => state.platformOperations.pulse, app.store);
  const shown = usePageShown();
  const [round, setRound] = useState(0);
  const [found, setFound] = useState<Found>({ answer: null, error: null, at: 0 });
  const [now, setNow] = useState(() => Date.now());
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useLiveReload(app.store, reload);

  useEffect(() => {
    if (!on) return;
    let live = true;
    const settle = (next: (before: Found) => Omit<Found, 'at'>) => {
      if (!live) return; // a newer read is on its way
      const at = Date.now();
      setNow(at);
      setFound((before) => ({ ...next(before), at }));
    };
    loadOperations(app, order, limit).then(
      (answer) => settle(() => ({ answer, error: null })),
      (failure: unknown) => {
        const error = requestErrorCode(failure);
        // without the right nothing of an earlier answer stays
        settle((before) => ({ answer: error === 'forbidden' ? null : before.answer, error }));
      },
    );
    return () => {
      live = false;
    };
  }, [app, on, order, limit, pulse, round]);

  const { answer, error, at } = found;
  const end = answer === null ? null : nextEnd(answer, now);
  useEffect(() => {
    if (end === null) return;
    const timer = setTimeout(() => setNow(Math.max(end, Date.now())), end - Date.now());
    return () => clearTimeout(timer);
  }, [end]);
  useEffect(() => {
    if (!on || !shown || answer === null) return;
    const first = nextEnd(answer, at);
    if (first === null && error === null) return;
    const due = Math.max(at + RETRY_MS, error !== null || first === null ? 0 : first - AHEAD_MS);
    const timer = setTimeout(reload, due - Date.now());
    return () => clearTimeout(timer);
  }, [on, shown, answer, error, at, reload]);

  return { answer: on ? answer : null, error: on ? error : null, now, reload };
}
