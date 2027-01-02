// The read of the operations page (06-web.md section 7.8, ADR-4753): the hub's items, read when the page opens and
// again on every live frame `platform_operations` and after every reconnect. The page asks for nothing by a timer
// (KONZEPT E-105): the hub sends the frame when an item changed and when it was measured again, so fresh times come by it.
// The one timer here sends no request: `now` moves at the first end of what is shown, so nothing stays in its colour past
// it. A read that failed says so beside what the page still shows, and the next frame reads again. What was read for
// another order or another search is never shown for the one asked for. An older hub does not know the search and
// refuses it with `not_found`: the page then reads the list as it is and offers no search.
import { useCallback, useEffect, useState } from 'react';
import {
  endTime,
  loadOperations,
  moment,
  nextEnd,
  type Operations,
  type OperationsOrder,
  type OperationsSearch,
} from '../../../core/platform/operations';
import { requestErrorCode } from '../../../core/requests/client';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** What the last read brought, for which order and search; a failed one keeps the items of the one before. */
interface Found {
  readonly asked: string;
  readonly answer: Operations | null;
  readonly error: string | null;
  /** The hub's time by the clock of `answer` when it was last looked at (`endTime`), 0 without one. */
  readonly now: number;
}

const NOTHING: Found = { asked: '', answer: null, error: null, now: 0 };

export interface OperationsRead {
  readonly answer: Operations | null;
  /** The code of the newest read when it failed. */
  readonly error: string | null;
  /** The time the colours are shown by, on the hub's clock like every end of the answer (Unix ms). */
  readonly now: number;
  /** False once the hub refused the search as unknown. */
  readonly searches: boolean;
  readonly reload: () => void;
}

/** The first `limit` items in the order `order` that fit `search` (a stable object, null for all of them), while `on`
 *  (the reader is a platform admin). */
export function useOperations(
  on: boolean,
  order: OperationsOrder,
  limit: number,
  search: OperationsSearch | null = null,
): OperationsRead {
  const { app } = useAppEnv();
  const pulse = useStore((state) => state.platformOperations.pulse, app.store);
  const [round, setRound] = useState(0);
  const [searches, setSearches] = useState(true);
  const [found, setFound] = useState(NOTHING);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useLiveReload(app.store, reload);
  const wanted = searches ? search : null;
  const asked = JSON.stringify([order, limit, wanted]);

  useEffect(() => {
    if (!on) return;
    let live = true;
    const settle = (next: (before: Operations | null) => Pick<Found, 'answer' | 'error'>) => {
      if (!live) return; // a newer read is on its way
      const at = moment();
      setFound((before) => {
        const { answer, error } = next(before.asked === asked ? before.answer : null);
        return { asked, answer, error, now: answer === null ? 0 : endTime(answer.clock, at) };
      });
    };
    loadOperations(app, order, limit, wanted).then(
      (answer) => settle(() => ({ answer, error: null })),
      (failure: unknown) => {
        const error = requestErrorCode(failure);
        if (live && wanted !== null && error === 'not_found') {
          setSearches(false); // an older hub: the next read asks for the whole list
          return;
        }
        // without the right nothing of an earlier answer stays
        settle((before) => ({ answer: error === 'forbidden' ? null : before, error }));
      },
    );
    return () => {
      live = false;
    };
  }, [app, on, order, limit, wanted, asked, pulse, round]);

  const shown = on && found.asked === asked;
  const answer = shown ? found.answer : null;
  const end = answer === null ? null : nextEnd(answer, found.now);
  useEffect(() => {
    if (answer === null || end === null) return;
    const passed = () => {
      const now = Math.max(end, endTime(answer.clock, moment()));
      setFound((before) => (before.answer === answer ? { ...before, now } : before));
    };
    const timer = setTimeout(passed, end - endTime(answer.clock, moment()));
    return () => clearTimeout(timer);
  }, [answer, end]);

  return { answer, error: shown ? found.error : null, now: found.now, searches, reload };
}
