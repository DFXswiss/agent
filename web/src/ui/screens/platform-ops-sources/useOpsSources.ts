// The read of the operations sources (06-web.md section 7.7): when the page opens, on every frame
// `platform_ops_sources` (`core/store/slices/opsSources.ts`), after a reconnect of the live channel and when the page
// is shown again. A result that is measured again without a change sends no frame, but its `stale_at` moves: so the list
// is read once more shortly before the first `stale_at` it holds and once when that passes (`nextRead`). There is no
// period. A hidden page reads nothing.
//
// `now` moves exactly when the next result ends, also while no read succeeds, so a result turns grey on time.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { actionErrorCode } from '../../../core/org/batch';
import { nextEnd, nextRead, type OpsSource, readOpsSources } from '../../../core/platform/ops-sources';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

export interface OpsSourcesRead {
  /** The registered sources, null until they are read. */
  readonly sources: readonly OpsSource[] | null;
  /** The code of the newest read if it failed. */
  readonly error: string | null;
  readonly now: number;
  readonly reload: () => void;
}

interface Read {
  readonly sources: readonly OpsSource[] | null;
  readonly error: string | null;
  /** When the newest answered read left. */
  readonly at: number;
}

export function useOpsSources(enabled: boolean): OpsSourcesRead {
  const { app } = useAppEnv();
  const pulses = useStore((state) => state.opsSources.pulses, app.store);
  const [read, setRead] = useState<Read>({ sources: null, error: null, at: 0 });
  const [now, setNow] = useState(() => Date.now());
  const [round, setRound] = useState(0);
  const reload = useCallback(() => {
    if (document.visibilityState !== 'hidden') setRound((value) => value + 1);
  }, []);
  useLiveReload(app.store, reload);
  useEffect(() => {
    document.addEventListener('visibilitychange', reload);
    return () => document.removeEventListener('visibilitychange', reload);
  }, [reload]);

  useEffect(() => {
    if (!enabled) return;
    let current = true;
    const at = Date.now();
    readOpsSources(app.client).then(
      (all) => {
        if (!current) return;
        setNow(Date.now());
        setRead({ sources: all.filter((source) => !source.retired), error: null, at });
      },
      (failure: unknown) => {
        if (current) setRead((before) => ({ sources: before.sources, error: actionErrorCode(failure), at }));
      },
    );
    return () => {
      current = false;
    };
  }, [app, enabled, pulses, round]);

  const ends = useMemo(
    () => (read.sources ?? []).flatMap((source) => source.items.flatMap((item) => item.staleAt ?? [])),
    [read.sources],
  );
  const end = nextEnd(ends, now);
  useEffect(() => {
    if (end === null) return;
    // a timer may fire a moment early: the end has come all the same
    const timer = setTimeout(() => setNow(Math.max(end, Date.now())), Math.max(0, end - Date.now()));
    return () => clearTimeout(timer);
  }, [end]);
  useEffect(() => {
    const next = nextRead(ends, read.at);
    if (next === null) return;
    const timer = setTimeout(reload, Math.max(0, next - Date.now()));
    return () => clearTimeout(timer);
  }, [ends, read.at, reload]);
  return { sources: read.sources, error: read.error, now, reload };
}
