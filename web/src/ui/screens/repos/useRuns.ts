// The measuring runs as their pages show them: the newest page, read again on the live frame that a standstill began or
// ended or that other rows need a person (`store/slices/repos.ts`), every `REFRESH_MS` while the page is visible, after a
// reconnect and after a change of the page itself. The list of every run reads the pages after it as the reader scrolls, and an older one again that
// shows a run under way; the landing page reads the newest page and no other (06-web.md section 12.3c, C3). The hub
// sends no live frame for the counts of a run, which move with every VM. A failed read leaves what is shown and names
// its code; an answer of a read a newer one replaced is dropped.
import { useCallback, useEffect, useRef, useState } from 'react';
import { extended, loadRuns, refreshed, rereadRuns, type RunPage, type Setting } from '../../../core/measuring/runs';
import { sendErrorCode } from '../../../core/tasks/send';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useStore } from '../../hooks/useStore';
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
  /** Shows the setting the hub answered a change with, until the next read. */
  readonly showSetting: (setting: Setting) => void;
}

/** The runs of `org`, with their older pages (`all`) or the newest page alone; the caller gives the component a `key` per
 *  organization. */
export function useRuns(org: string, all: boolean): Runs {
  const { app } = useAppEnv();
  const told = useStore((state) => state.repos.measuring[org] ?? 0, app.store);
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
    (all ? rereadRuns(app.tasks, org, shown.current) : loadRuns(app.tasks, org)).then(
      (found) => {
        if (newest.current !== mine) return;
        setPage((now) => (now === null || !all ? found : refreshed(now, found)));
        setCode(null);
      },
      (failure: unknown) => {
        if (newest.current === mine) setCode(sendErrorCode(failure));
      },
    );
  }, [app, org, all]);

  useEffect(() => {
    reload();
    // an answer after the page was left changes nothing
    return () => {
      newest.current += 1;
    };
  }, [reload, told]);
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
  const showSetting = useCallback(
    (setting: Setting) => setPage((now) => (now === null ? now : { ...now, setting })),
    [],
  );
  return { page, code, more, reload, loadMore, showSetting };
}
