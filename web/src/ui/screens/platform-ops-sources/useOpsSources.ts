// The read of the operations sources (06-web.md section 7.7): when the page opens, on every frame
// `platform_ops_sources` (`core/store/slices/opsSources.ts`), after a reconnect of the live channel and when the page
// is shown again. The hub sends the frame for every result it stores, also an unchanged one, so its new times come by
// the event and no timer reads anything. A hidden page reads nothing; it reads once when it is shown again.
//
// `now` moves exactly when the next result ends, by a timer that makes no request, so a result turns grey on time also
// while no read succeeds. A failed read keeps what was read before, except the one the hub refused for want of a sign-in
// or the right: who may no longer read the sources sees none of them.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { HubError } from '../../../core/net/signedFetch';
import { actionErrorCode } from '../../../core/org/batch';
import { nextEnd, type OpsSource, readOpsSources } from '../../../core/platform/ops-sources';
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
}

/** The hub refused the read for want of a sign-in or of the right. */
const accessLost = (failure: unknown): boolean =>
  failure instanceof HubError && (failure.status === 401 || failure.status === 403);

export function useOpsSources(enabled: boolean): OpsSourcesRead {
  const { app } = useAppEnv();
  const pulses = useStore((state) => state.opsSources.pulses, app.store);
  const [read, setRead] = useState<Read>({ sources: null, error: null });
  const [now, setNow] = useState(() => Date.now());
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useLiveReload(app.store, reload);
  useEffect(() => {
    document.addEventListener('visibilitychange', reload);
    return () => document.removeEventListener('visibilitychange', reload);
  }, [reload]);

  useEffect(() => {
    if (!enabled || document.visibilityState === 'hidden') return;
    let current = true;
    readOpsSources(app.client).then(
      (all) => {
        if (!current) return;
        setNow(Date.now());
        setRead({ sources: all.filter((source) => !source.retired), error: null });
      },
      (failure: unknown) => {
        if (!current) return;
        const lost = accessLost(failure);
        setRead((before) => ({ sources: lost ? null : before.sources, error: actionErrorCode(failure) }));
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
  return { sources: read.sources, error: read.error, now, reload };
}
