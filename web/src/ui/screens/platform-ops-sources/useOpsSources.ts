// The read of the operations sources (06-web.md section 7.7): when the page opens, on every frame
// `platform_ops_sources` (`core/store/slices/opsSources.ts`), after a reconnect of the live channel and when the page
// is shown again. The hub sends the frame for every result it stores, also an unchanged one, so its new times come by
// the event and no timer reads anything. A hidden page reads nothing; it reads once when it is shown again.
//
// `now` moves exactly when the next result ends, by a timer that makes no request, so a result turns grey on time also
// while no read succeeds. A failed read keeps what was read before, except the one the hub refused for want of a sign-in
// or the right: who may no longer read the sources sees none of them. That refusal counts whichever read learns of it,
// also one that a newer one has replaced: from then on only a read that was asked for after it shows sources again.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { HubError } from '../../../core/net/signedFetch';
import { actionErrorCode } from '../../../core/org/batch';
import { endTime, type HubClock, moment } from '../../../core/platform/hub-clock';
import { nextEnd, type OpsSource, readOpsSources } from '../../../core/platform/ops-sources';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

export interface OpsSourcesRead {
  /** The registered sources, null until they are read. */
  readonly sources: readonly OpsSource[] | null;
  /** The hub's clock their times are compared with, null without them. */
  readonly clock: HubClock | null;
  /** The code of the newest read if it failed. */
  readonly error: string | null;
  /** The hub's time the colours are shown by (`endTime`). */
  readonly now: number;
  readonly reload: () => void;
}

type Read = Omit<OpsSourcesRead, 'reload'>;

const NOTHING: Read = { sources: null, clock: null, error: null, now: 0 };

/** The hub refused the read for want of a sign-in or of the right. */
const accessLost = (failure: unknown): boolean =>
  failure instanceof HubError && (failure.status === 401 || failure.status === 403);

export function useOpsSources(enabled: boolean): OpsSourcesRead {
  const { app } = useAppEnv();
  const pulses = useStore((state) => state.opsSources.pulses, app.store);
  const [read, setRead] = useState(NOTHING);
  const { sources, clock, now } = read;
  const [round, setRound] = useState(0);
  // how many reads were asked for, and how many of them when the hub last refused one: those say nothing any more
  const asked = useRef(0);
  const refused = useRef(0);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useLiveReload(app.store, reload);
  useEffect(() => {
    document.addEventListener('visibilitychange', reload);
    return () => document.removeEventListener('visibilitychange', reload);
  }, [reload]);

  useEffect(() => {
    if (!enabled || document.visibilityState === 'hidden') return;
    let current = true;
    asked.current += 1;
    const mine = asked.current;
    readOpsSources(app.client).then(
      (answer) => {
        if (!current || mine <= refused.current) return;
        const live = answer.sources.filter((source) => !source.retired);
        setRead({ sources: live, clock: answer.clock, error: null, now: endTime(answer.clock, moment()) });
      },
      (failure: unknown) => {
        if (mine <= refused.current) return;
        const error = actionErrorCode(failure);
        if (accessLost(failure)) {
          refused.current = asked.current;
          setRead({ ...NOTHING, error });
          if (!current) reload(); // the read that replaced this one was asked for before the refusal
        } else if (current) setRead((before) => ({ ...before, error }));
      },
    );
    return () => {
      current = false;
    };
  }, [app, enabled, pulses, round, reload]);

  const ends = useMemo(
    () => (sources ?? []).flatMap((source) => source.items.flatMap((item) => item.staleAt ?? [])),
    [sources],
  );
  const end = nextEnd(ends, now);
  useEffect(() => {
    if (clock === null || end === null) return;
    const passed = () => {
      // a timer may fire a moment early: the end has come all the same
      const reached = Math.max(end, endTime(clock, moment()));
      setRead((before) => (before.clock === clock ? { ...before, now: reached } : before));
    };
    const timer = setTimeout(passed, Math.max(0, end - endTime(clock, moment())));
    return () => clearTimeout(timer);
  }, [clock, end]);
  return { ...read, reload };
}
