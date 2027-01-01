// What the page "Pull Requests" shows of the open ones at once (ADR-1516 section 17): the figures of the set filter and
// the course over time, whose last point is their total. The hub answers them to two requests, and a pull request can
// open or end between the two. So `loadOpenView` hands both out together, and only when the course ends at the total:
// otherwise it reads both again, at most `TRIES` times in all, and then leaves the course out and says so
// (`unsettled`); the live frame of the change that came between makes the page read again. The page compares the two
// numbers of the hub and derives none (rule E-58). A course that could not be read says why, beside the figures.
import type { TasksContext } from '../tasks/pull';
import { sendErrorCode } from '../tasks/send';
import { loadOpenCounts, type OpenCounts } from './openCounts';
import { type HistoryDays, loadOpenHistory, type OpenHistory } from './openHistory';

/** How often the two are read until they belong together. */
const TRIES = 3;

/** The choices both are read for. */
export interface OpenViewFilter {
  readonly person: string | null;
  readonly age: string | null;
  /** The period of the course. */
  readonly days: HistoryDays;
  /** How many repositories the figures name. */
  readonly limit: number;
}

export interface OpenView {
  readonly counts: OpenCounts;
  /** The course that ends at the total of `counts`; null when it could not be read, or changed with every try. */
  readonly history: OpenHistory | null;
  /** The code of the failed read of the course, null while none failed. */
  readonly historyError: string | null;
  /** The course ended at another number than the total with every try, so there is none. */
  readonly unsettled: boolean;
}

/** Whether the course ends at the total; one without a line has no end. */
const together = (counts: OpenCounts, history: OpenHistory): boolean =>
  history.state !== 'ready' || history.points.at(-1)?.open === counts.total;

/** The figures and the course of `org` (module comment). It fails when the figures could not be read. */
export async function loadOpenView(context: TasksContext, org: string, filter: OpenViewFilter): Promise<OpenView> {
  const { person, age, days, limit } = filter;
  for (let left = TRIES; ; left -= 1) {
    const [counts, course] = await Promise.all([
      loadOpenCounts(context, org, person, age, limit),
      loadOpenHistory(context, org, days, person, age).then(
        (history) => ({ history, historyError: null }),
        (failure: unknown) => ({ history: null, historyError: sendErrorCode(failure) }),
      ),
    ]);
    if (course.history === null || together(counts, course.history)) return { counts, ...course, unsettled: false };
    if (left === 1) return { counts, history: null, historyError: null, unsettled: true };
  }
}
