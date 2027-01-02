// One read at a time, each to its end (KONZEPT E-105). Whatever asks for a read while one runs, however often, is at
// most the one read that `next` names after it: so frames that come faster than the hub answers never keep an answer
// from the page, and the last frame is always followed by a read that began after it.
import { useCallback, useEffect, useRef } from 'react';

/** Starts what is due: the read of `next`, or null where none is. It never rejects, and it shows its answer only while
 *  `current` holds: after another `next` (another filter) or the end of the page its answer is of no use. */
export type NextRead = (current: () => boolean) => Promise<void> | null;

/** `go` starts the read that is due now, or right after the one that runs. Another `next` starts afresh at once. */
export function useSerial(next: NextRead): () => void {
  const lane = useRef({ running: false });
  // declared before the effects of the caller, whose reads of the new `next` start in the new lane
  useEffect(
    () => () => {
      lane.current = { running: false };
    },
    [next],
  );
  return useCallback(() => {
    const mine = lane.current;
    const current = () => mine === lane.current;
    const start = () => {
      if (mine.running || !current()) return;
      const read = next(current);
      if (read === null) return;
      mine.running = true;
      void read.then(() => {
        mine.running = false;
        start();
      });
    };
    start();
  }, [next]);
}
