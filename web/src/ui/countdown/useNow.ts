// A clock for the countdown panels: the browser time, re-read every `interval` ms while `active` (the panel stops it
// once the start is over, so a finished panel causes no renders). `read` is another clock than the browser time, such as
// the one that only runs forward (`performance.now`); a function that stays the same between the renders.
import { useEffect, useState } from 'react';

export const TICK_MS = 100;

const browserTime = (): number => Date.now();

export function useNow(active: boolean, interval: number = TICK_MS, read: () => number = browserTime): number {
  const [now, setNow] = useState(read);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(read()), interval);
    return () => clearInterval(timer);
  }, [active, interval, read]);
  return now;
}
