// The hub's clock in the browser, for a page that keeps an answer open and counts ages and ends of it (06-web.md section
// 7.7): the hub's time at the answer (`as_of`) and what has passed here since the answer was asked for. That is measured
// on the clock that only runs forward (`performance.now`), so neither a wrong clock of the browser nor one that is set
// while the page stands open moves an age or an end.

/** A moment on both clocks of this browser (ms): the one that only runs forward, and the one that can be set. */
export interface Moment {
  readonly steady: number;
  readonly wall: number;
}

/** The hub's clock as an answer brought it: its time at the answer (Unix ms), and when the browser asked. */
export interface HubClock {
  readonly asOf: number;
  readonly asked: Moment;
}

export const steadyNow = (): number => performance.now();
export const moment = (): Moment => ({ steady: steadyNow(), wall: Date.now() });

/** The hub's time at `steady`, which an age counts to; never before the answer. */
export const hubTime = ({ asOf, asked }: HubClock, steady: number): number => asOf + Math.max(0, steady - asked.steady);

/** The hub's time at `now` for an end. The steady clock may stand still while the device sleeps, so the other one counts
 *  where it says that more time has passed: an end may come too early then, never too late. */
export const endTime = (clock: HubClock, now: Moment): number =>
  Math.max(hubTime(clock, now.steady), clock.asOf + now.wall - clock.asked.wall);

/** Whether a time of the hub lies in its future at `now`, by more than the second two clocks may differ: it has no age. */
export const isAhead = (at: number, now: number): boolean => at > now + 1000;
