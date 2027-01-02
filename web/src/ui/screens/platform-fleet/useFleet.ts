// The live read of the platform overview (06-web.md section 7.6) for every page of it: now, every `POLL_MS` while the
// page is visible and when it becomes visible again. A page asks for what it shows (`target`: `overviewTarget`,
// `deviceTarget`, or the whole overview on a list page); with another target it reads at once, and what it showed stays
// until that answer comes (`asked` names the target of the answer shown).
//
// The hub keeps its answer ready and builds a new one with every read (`core/platform/fleet.ts`):
// - While it has no answer stored (before its first one, or when the stored one is gone), or a device the answer shows
//   changed and the stored one does not have it yet, it refuses with `503 unavailable` and `Retry-After`. That is no
//   failure: the page keeps what it shows (before the first answer the quiet "Loading") and reads again after the given
//   time, at most `BUILDING_READS` such answers in a row; the last one shows the failure with its code, and the poll
//   goes on. An `unavailable` without `Retry-After` and every other failure show the failure with its code at once.
// - An answer the hub marks `outdated` (built more than 5 s before the request, after a pause in reading) is shown, but
//   not as live (`LiveLine.tsx`), and read again after `OUTDATED_RETRY_MS`, at most `OUTDATED_READS` times in a row;
//   then the poll goes on. The client judges no age of its own. A current answer brings the live line back.
// - A shown answer with a `built_at` is marked not current (`notCurrent`, as `outdated`) when the page is shown again
//   after a pause, at once and before the read that follows, and with every failure of the newest read: so the line
//   says that the page is updating, with the answer's `built_at`, while that read is slow or failed, until a current
//   answer comes. An answer of a read that left before the page was shown again is shown, but never as current: the
//   number of the read decides. One without a `built_at` (an older hub) stays as it is. A page that becomes hidden
//   changes nothing and reads nothing.
// - After each new round of the live channel (`connection.round`: a reconnect, a resync) it reads at once and, since
//   that answer may have been built before what the page missed, once more after `REBUILT_MS`.
// - On every frame `platform_fleet` it reads at once (`useFleetPulse`): a device reported another state of a VM or other
//   golden images, and the hub's stored answer holds it (rule E-105); the poll is the safety net beside it.
// One timer for such a read at a time, none while the page is hidden; the poll skips its read while such a read is
// scheduled (it comes within `POLL_MS`) and while a younger read is still out, and a page shown again reads at once
// in place of the scheduled one; an answer older than the one shown is dropped, and nothing changes after the page is
// gone.
import { useCallback, useEffect, useRef, useState } from 'react';
import { HubError } from '../../../core/net/signedFetch';
import { actionErrorCode } from '../../../core/org/batch';
import { type Fleet, readFleet, WHOLE_FLEET } from '../../../core/platform/fleet';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** The overview is read again this often while the page is visible (the runners sample every 15 s). */
export const POLL_MS = 15_000;
/** An outdated answer is read again this soon: the hub builds a fresh one with the read that got it. */
export const OUTDATED_RETRY_MS = 1_000;
/** After a reconnect the answer is read a second time this soon: the first read made the hub build a new one. */
export const REBUILT_MS = 2_000;
/** The most outdated answers in a row read again that soon; then the poll goes on. */
export const OUTDATED_READS = 5;
/** The most "being built" answers in a row read again after their `Retry-After`; the last one shows the failure. */
export const BUILDING_READS = 10;

export interface Loaded {
  readonly fleet: Fleet | null;
  readonly code: string | null;
  /** The target `fleet` answers. */
  readonly asked: string | null;
}

/** The wait in ms the hub asks for while it builds its first answer (`503 unavailable` with `Retry-After`), within
 *  1 s and `POLL_MS`; null for every other failure. */
export function buildingWait(failure: unknown): number | null {
  if (!(failure instanceof HubError) || failure.code !== 'unavailable' || failure.retryAfter === null) return null;
  return Math.min(POLL_MS, Math.max(1, failure.retryAfter) * 1000);
}

/** The read of a paged list of the stored answer (`usePagedList`: the VMs and the organizations of one device), which
 *  waits as `useFleet` does: a refusal that names its wait (`buildingWait`) is no failure, the page keeps what it shows
 *  (before the first answer its loading line) and the same read is sent again after that time, at most `BUILDING_READS`
 *  in a row; the last one fails with its code, and the list's own poll goes on. A read that a newer one of the first
 *  page replaced, that of another list, or one of a page that is gone is not sent again. `read` must be stable per
 *  list. */
export function useBuiltRead<T>(read: (before: string | null) => Promise<T>): (before: string | null) => Promise<T> {
  const newest = useRef(0);
  useEffect(
    () => () => {
      newest.current += 1;
    },
    [read],
  );
  return useCallback(
    async (before: string | null) => {
      if (before === null) newest.current += 1;
      const mine = newest.current;
      for (let reads = 1; ; reads += 1) {
        try {
          return await read(before);
        } catch (failure) {
          const wait = buildingWait(failure);
          if (wait === null || reads === BUILDING_READS) throw failure;
          await new Promise((resolve) => setTimeout(resolve, wait));
          if (mine !== newest.current) throw failure;
        }
      }
    },
    [read],
  );
}

/** The shown answer marked as not current (after a pause, a failed read, or while the hub has none stored);
 *  unchanged without a `built_at` to name. */
function notCurrent(fleet: Fleet | null): Fleet | null {
  if (fleet === null || fleet.built_at === undefined || fleet.outdated === true) return fleet;
  return { ...fleet, outdated: true };
}

/** Calls `reload` on every frame `platform_fleet` (`core/store/slices/platformFleet.ts`) while the page is visible: the
 *  hub's stored answer holds what a device reported. A hidden page reads when it is shown again. */
export function useFleetPulse(reload: () => void): void {
  const { app } = useAppEnv();
  const pulses = useStore((state) => state.platformFleet.pulses, app.store);
  const seen = useRef(pulses);
  const latest = useRef(reload);
  useEffect(() => {
    latest.current = reload;
  });
  useEffect(() => {
    if (seen.current === pulses) return;
    seen.current = pulses;
    if (document.visibilityState !== 'hidden') latest.current();
  }, [pulses]);
}

/** The overview, read as the module comment says. */
export function useFleet(enabled: boolean, target: string = WHOLE_FLEET): Loaded {
  const { app } = useAppEnv();
  const reread = useRef<(() => void) | null>(null);
  useFleetPulse(() => reread.current?.());
  const [loaded, setLoaded] = useState<Loaded>({ fleet: null, code: null, asked: null });
  const round = useStore((state) => state.connection.round, app.store);
  const opened = useRef(round);
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    let started = 0; // the number of the newest read
    let answered = 0; // the number of the newest read whose answer was taken
    let out = 0; // reads not answered yet
    let startedAt = 0; // when the newest read left
    let building = 0; // "being built" answers in a row
    let outdated = 0; // outdated answers read again in a row
    let resumed = 0; // the number of the first read after the page was shown again
    let missed = round > opened.current; // frames may have been missed: the first answer may be from before them
    let timer: ReturnType<typeof setTimeout> | null = null;

    /** What the page shows is no longer known as current (`notCurrent`). */
    const stale = () => {
      setLoaded((before) => {
        const fleet = notCurrent(before.fleet);
        return fleet === before.fleet ? before : { ...before, fleet };
      });
    };
    const cancel = () => {
      if (timer !== null) clearTimeout(timer);
      timer = null;
    };
    /** Reads again after `ms`, unless a younger read is out: its answer decides. */
    const again = (mine: number, ms: number) => {
      if (mine !== started) return;
      timer = setTimeout(() => {
        timer = null;
        read();
      }, ms);
    };
    const read = () => {
      if (document.visibilityState === 'hidden') return;
      cancel();
      started += 1;
      const mine = started;
      out += 1;
      startedAt = Date.now();
      readFleet(app.client, target).then(
        (next) => {
          out -= 1;
          if (!alive || mine < answered) return;
          answered = mine;
          building = 0;
          // a read that left before the page was shown again tells nothing about now: shown, but not as live
          setLoaded({ fleet: mine < resumed ? notCurrent(next) : next, code: null, asked: target });
          if (next.outdated !== true) {
            outdated = 0;
            if (missed) {
              missed = false;
              again(mine, REBUILT_MS);
            }
          } else if (outdated < OUTDATED_READS) {
            outdated += 1;
            again(mine, OUTDATED_RETRY_MS);
          }
        },
        (failure: unknown) => {
          out -= 1;
          if (!alive || mine < answered) return;
          answered = mine;
          const wait = buildingWait(failure);
          building = wait === null ? 0 : building + 1;
          // no current answer came (also when the hub has none stored): what the page shows is no longer live
          stale();
          if (wait !== null && building < BUILDING_READS) {
            again(mine, wait);
            return;
          }
          setLoaded((before) => ({ ...before, code: actionErrorCode(failure) }));
        },
      );
    };
    const poll = () => {
      // a scheduled read comes within the interval and is not cut short
      if (timer !== null) return;
      // a read that left within the interval answers for this one (a read that hangs longer does not stop the poll)
      if (out > 0 && Date.now() - startedAt < POLL_MS) return;
      read();
    };
    const shown = () => {
      // hidden: the poll and every scheduled read stop by themselves, and what the page shows stays as it is
      if (document.visibilityState === 'hidden') return;
      // back on the page after a pause: what it shows is not current until the read below brings a current answer,
      // and the hub's answer may be outdated, read again as soon as it says so
      building = 0;
      outdated = 0;
      stale();
      read();
      resumed = started;
    };
    read();
    reread.current = read;
    const interval = setInterval(poll, POLL_MS);
    document.addEventListener('visibilitychange', shown);
    return () => {
      alive = false;
      reread.current = null;
      cancel();
      clearInterval(interval);
      document.removeEventListener('visibilitychange', shown);
    };
  }, [app, enabled, target, round]);
  return loaded;
}
