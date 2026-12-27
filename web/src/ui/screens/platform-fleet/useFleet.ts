// The live read of the platform overview (06-web.md section 7.6) for every page of it: now, every `POLL_MS` while the
// page is visible and when it becomes visible again.
//
// The hub keeps its answer ready and builds a new one with every read (`core/platform/fleet.ts`):
// - While it has no answer stored (before its first one, or when the stored one is gone) it refuses with
//   `503 unavailable` and `Retry-After`. That is no failure: the page keeps what it shows (before the first answer the
//   quiet "Loading") and reads again after the given time, at most `BUILDING_READS` such answers in a row; the last one
//   shows the failure with its code, and the poll goes on. A shown answer with a `built_at` is marked `outdated` from
//   the first such answer on, also after the last one, so it no longer reads as live; one without it (an older hub)
//   stays as it is. An `unavailable` without `Retry-After` and every other failure show the failure with its code at
//   once.
// - An answer the hub marks `outdated` (built more than 5 s before the request, after a pause in reading) is shown, but
//   not as live (`LiveLine.tsx`), and read again after `OUTDATED_RETRY_MS`, at most `OUTDATED_READS` times in a row;
//   then the poll goes on. The client judges no age of its own. A current answer brings the live line back.
// One timer for such a read at a time, none while the page is hidden; the poll skips its read while such a read is
// scheduled (it comes within `POLL_MS`) and while a younger read is still out, and a page shown again reads at once
// in place of the scheduled one; an answer older than the one shown is dropped, and nothing changes after the page is
// gone.
import { useEffect, useState } from 'react';
import { HubError } from '../../../core/net/signedFetch';
import { actionErrorCode } from '../../../core/org/batch';
import { type Fleet, readFleet } from '../../../core/platform/fleet';
import { useAppEnv } from '../../shell/context';

/** The overview is read again this often while the page is visible (the runners sample every 15 s). */
export const POLL_MS = 15_000;
/** An outdated answer is read again this soon: the hub builds a fresh one with the read that got it. */
export const OUTDATED_RETRY_MS = 1_000;
/** The most outdated answers in a row read again that soon; then the poll goes on. */
export const OUTDATED_READS = 5;
/** The most "being built" answers in a row read again after their `Retry-After`; the last one shows the failure. */
export const BUILDING_READS = 10;

export interface Loaded {
  readonly fleet: Fleet | null;
  readonly code: string | null;
}

/** The wait in ms the hub asks for while it builds its first answer (`503 unavailable` with `Retry-After`), within
 *  1 s and `POLL_MS`; null for every other failure. */
export function buildingWait(failure: unknown): number | null {
  if (!(failure instanceof HubError) || failure.code !== 'unavailable' || failure.retryAfter === null) return null;
  return Math.min(POLL_MS, Math.max(1, failure.retryAfter) * 1000);
}

/** The shown answer marked as not current while the hub has none stored; unchanged without a `built_at` to name. */
function notCurrent(fleet: Fleet | null): Fleet | null {
  if (fleet === null || fleet.built_at === undefined || fleet.outdated === true) return fleet;
  return { ...fleet, outdated: true };
}

/** The overview, read as the module comment says. */
export function useFleet(enabled: boolean): Loaded {
  const { app } = useAppEnv();
  const [loaded, setLoaded] = useState<Loaded>({ fleet: null, code: null });
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    let started = 0; // the number of the newest read
    let answered = 0; // the number of the newest read whose answer was taken
    let out = 0; // reads not answered yet
    let startedAt = 0; // when the newest read left
    let building = 0; // "being built" answers in a row
    let outdated = 0; // outdated answers read again in a row
    let timer: ReturnType<typeof setTimeout> | null = null;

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
      readFleet(app.client).then(
        (next) => {
          out -= 1;
          if (!alive || mine < answered) return;
          answered = mine;
          building = 0;
          setLoaded({ fleet: next, code: null });
          if (next.outdated !== true) outdated = 0;
          else if (outdated < OUTDATED_READS) {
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
          if (wait !== null) {
            // the hub has no answer stored: what the page shows is no longer live
            setLoaded((before) => {
              const fleet = notCurrent(before.fleet);
              return fleet === before.fleet ? before : { ...before, fleet };
            });
            if (building < BUILDING_READS) {
              again(mine, wait);
              return;
            }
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
      // back on the page after a pause: the hub's answer may be outdated, and is read again as soon as it says so
      building = 0;
      outdated = 0;
      read();
    };
    read();
    const interval = setInterval(poll, POLL_MS);
    document.addEventListener('visibilitychange', shown);
    return () => {
      alive = false;
      cancel();
      clearInterval(interval);
      document.removeEventListener('visibilitychange', shown);
    };
  }, [app, enabled]);
  return loaded;
}
