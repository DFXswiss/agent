// The measuring runs as their page shows them: the newest page, read again every `REFRESH_MS` while the page is visible,
// after a reconnect and after a change of the page itself - with it an older page that shows a run under way -, and the
// pages after it as the reader scrolls. The hub sends
// no live frame for a run, whose counts move with every VM. A failed read leaves what is shown and names its code; an
// answer of a read a newer one replaced is dropped.
import { useCallback, useEffect, useRef, useState } from 'react';
import { extended, loadRuns, refreshed, rereadRuns, type RunPage } from '../../../core/measuring/runs';
import { sendErrorCode } from '../../../core/tasks/send';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useAppEnv } from '../../shell/context';

export const REFRESH_MS = 20_000;

export interface Runs {
  /** Null until the first read is answered. */
  readonly page: RunPage | null;
  /** The code of the last read of the newest page when it failed. */
  readonly code: string | null;
  /** A further page is being read, or its last read failed. */
  readonly more: 'idle' | 'reading' | 'failed';
  readonly reload: () => void;
  readonly loadMore: () => void;
}

/** The runs of `org`; the caller gives the component a `key` per organization. */
export function useRuns(org: string): Runs {
  const { app } = useAppEnv();
  const [page, setPage] = useState<RunPage | null>(null);
  const [code, setCode] = useState<string | null>(null);
  const [more, setMore] = useState<Runs['more']>('idle');
  const newest = useRef(0);
  const reading = useRef(false);
  const shown = useRef<RunPage | null>(null);
  useEffect(() => {
    shown.current = page;
  }, [page]);

  const reload = useCallback(() => {
    const mine = (newest.current += 1);
    rereadRuns(app.tasks, org, shown.current).then(
      (found) => {
        if (newest.current !== mine) return;
        setPage((now) => (now === null ? found : refreshed(now, found)));
        setCode(null);
      },
      (failure: unknown) => {
        if (newest.current === mine) setCode(sendErrorCode(failure));
      },
    );
  }, [app, org]);

  useEffect(() => {
    reload();
    // an answer after the page was left changes nothing
    return () => {
      newest.current += 1;
    };
  }, [reload]);
  useFreshReload(app.store, reload, REFRESH_MS);

  const before = page?.next ?? null;
  const loadMore = useCallback(() => {
    if (before === null || reading.current) return;
    reading.current = true;
    setMore('reading');
    loadRuns(app.tasks, org, before).then(
      (found) => {
        reading.current = false;
        setMore('idle');
        // the list may have begun anew meanwhile: then this page follows none of its rows
        setPage((now) => (now === null || now.next !== before ? now : extended(now, found)));
      },
      () => {
        reading.current = false;
        setMore('failed');
      },
    );
  }, [app, org, before]);
  return { page, code, more, reload, loadMore };
}
