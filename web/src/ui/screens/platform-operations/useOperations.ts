// The read of the operations page (06-web.md section 7.8, ADR-4753): the hub's items, read when the page opens and
// again on every live frame `platform_operations` and after every reconnect. The page asks for nothing by a timer
// (KONZEPT E-105): the hub sends the frame when an item changed and when it was measured again, so fresh times come by it.
// The one timer here sends no request: `now` moves at the first end of what is shown, so nothing stays in its colour past
// it. A read that failed says so beside what the page still shows, and the next frame reads again.
import { useCallback, useEffect, useState } from 'react';
import { loadOperations, nextEnd, type Operations, type OperationsOrder } from '../../../core/platform/operations';
import { requestErrorCode } from '../../../core/requests/client';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** What the last read brought; a failed one keeps the items of the one before. */
interface Found {
  readonly answer: Operations | null;
  readonly error: string | null;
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
  const [round, setRound] = useState(0);
  const [found, setFound] = useState<Found>({ answer: null, error: null });
  const [now, setNow] = useState(() => Date.now());
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useLiveReload(app.store, reload);

  useEffect(() => {
    if (!on) return;
    let live = true;
    const settle = (next: (before: Found) => Found) => {
      if (!live) return; // a newer read is on its way
      setNow(Date.now());
      setFound(next);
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

  const { answer, error } = found;
  const end = answer === null ? null : nextEnd(answer, now);
  useEffect(() => {
    if (end === null) return;
    const timer = setTimeout(() => setNow(Math.max(end, Date.now())), end - Date.now());
    return () => clearTimeout(timer);
  }, [end]);

  return { answer: on ? answer : null, error: on ? error : null, now, reload };
}
