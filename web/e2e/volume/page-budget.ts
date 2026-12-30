// The page budget of 06-web.md section 12.2a in the volume gate: a page held to it (`HELD`) is opened, after its
// measurement by its route, a second time inside the app – from a light page of the shell (`awayOf`) through the app's
// router, as a link or back and forward do – and timed in the page until its content (`HELD`'s selector) is shown, to
// the frame (`requestAnimationFrame`). A visit that takes longer than the bound (100 ms on the desktop, 400 ms on the
// phone with its CPU ×4), or a request the page waited for that took longer than 50 ms at the hub (`Server-Timing:
// hub`), both scaled by the slowdown of the test device calibrated in the tab (`speed.ts`), is printed and annotated
// and fails no test (ADR-3753, `helpers/time-report.ts`); the line `PAGE-TIME` of each visit carries its times, as
// measured and unrounded, into the list of the page times, which judges them (`pageTimeLine`). The check fails when
// the content did not show, when the visit read nothing from the hub or when a request names no hub time.
import { expect, type Page, type TestInfo } from '@playwright/test';
import { reportTimes } from '../helpers/time-report.ts';
import { slowdown } from './speed.ts';

/** The bound of an in-app visit on the desktop profile (06-web.md section 12.2a). */
export const PAGE_BUDGET_MS = 100;
/** The bound of the hub's time of every request a page waits for (06-web.md section 12.2a). */
export const HUB_BUDGET_MS = 50;
/** The CPU throttling of the phone profile (`budget.ts`): its page bound is the desktop's times this. */
export const PHONE_FACTOR = 4;

/** The pages held to the bound, by their measured id, each with the CSS selector of its content: a page enters with the
 *  pull request that brings it under the bound (CONTRIBUTING.md, "Every page within 100 ms"), with its numbers before
 *  and after, and reads what it shows from the hub at the visit; none ever leaves. /community counts until the read of
 *  the visit is back (`data-read`). */
export const HELD: ReadonlyMap<string, string> = new Map([
  [
    'route:/community',
    '[data-testid="community.screen"][data-read="true"] [data-testid="community.message"][data-status="verified"]',
  ],
  // the full list of the children (WM-08): its first page by rank, read at every visit
  // (`GET /v1/workgroups/{wg}/tasks?query=parent&order=rank`). The task page in two columns (`tab:details`) is not held
  // yet: its visit reads the children beside the base's reads of the page (its links, the GitHub accounts, the scope's
  // events), and side by side at the hub each of them takes 48 to 58 ms (#1395)
  ['route:/o/:org/t/:task/children', '[data-testid="task.children.page.rows"] [data-testid="task.children.item"]'],
  // the navigation of work management (WM-18): the topics and their key prefixes, read again at every visit side by
  // side (`GET /v1/scopes/{org}/events` of `topic.profile` and of `topic.key`); each page marks the end of that read.
  // Before: none, the three pages are new (#1835). After, the in-app visit with the data set's 60 topics on the desktop
  // and on the phone, measured by this gate at 7afd315: the list 17 and 43 ms, the full list 33 and 60 ms, the shell
  // of a topic 13 and 34 ms, each request 5 to 11 ms at the hub. Since then the pages changed in their failure
  // (`ReadState`), "Show all" (`Overview`) and the order of the full list, none of it in the read of a visit
  ['route:/o/:org/topics', '[data-testid="topics"][data-read="true"] [data-testid="topics.list.item"]'],
  [
    'route:/o/:org/topics/all',
    '[data-testid="topics.page"]:has([data-testid="topics.page.read"][data-read="true"]) [data-testid="topics.item"]',
  ],
  ['route:/o/:org/topics/:topic', '[data-testid="topic.shell"][data-read="true"] [data-testid="topic.summary.prefix"]'],
  // the overview of the pull requests (ADR-1516 section 15): the hub's stored figures of the setting's repositories,
  // read at every visit, one answer per age side by side (`GET /v1/orgs/{org}/pulls/open-counts`). The in-app visit on
  // the desktop and on the phone, both measured by this gate on 2026-12-30 with the same hub and data set: before, the
  // one page with its lists 54 and 141 ms, its slowest request 29 and 51 ms at the hub; after, the figures 47 and
  // 86 ms, the slowest request 19 and 16 ms
  ['route:/o/:org/pulls', '[data-testid="pulls.one.figures"][data-counted="true"] [data-testid="pulls.count"]'],
]);

/** The light page of the shell an in-app visit starts from (never the measured page itself). */
export const awayOf = (path: string): string => (path.startsWith('/settings') ? '/notifications' : '/settings');

const phone = (info: { readonly project: { readonly name: string } }): boolean => info.project.name.endsWith('-mobile');

/** The page bound of a project in ms, before the slowdown. */
export const boundOf = (info: { readonly project: { readonly name: string } }): number =>
  phone(info) ? PAGE_BUDGET_MS * PHONE_FACTOR : PAGE_BUDGET_MS;

/** One request of a visit: its address and the hub's time (null: the answer named none). */
export interface Waited {
  readonly name: string;
  readonly hubMs: number | null;
}

/** What a visit broke, which fails its test: content that did not show (`ms` null), a request that names no hub time
 *  (the measurement would be blind to it), and a visit that read nothing from the hub (a held page reads what it shows
 *  at every visit). A time over a bound is no such failure (`overruns`). */
export function violations(ms: number | null, waited: readonly Waited[]): string[] {
  const found: string[] = [];
  if (ms === null) found.push('the content did not show');
  if (ms !== null && waited.length === 0) found.push('the visit read nothing from the hub');
  for (const request of waited) if (request.hubMs === null) found.push(`${request.name} names no hub time`);
  return found;
}

/** The times of a visit over their bounds, reported and never a failure (ADR-3753): the visit over `bound`, each
 *  request over `hubBound` at the hub. */
export function overruns(ms: number | null, waited: readonly Waited[], bound: number, hubBound: number): string[] {
  const found: string[] = [];
  if (ms !== null && ms > bound) found.push(`in-app visit ${ms} ms > ${bound} ms`);
  for (const request of waited)
    if (request.hubMs !== null && request.hubMs > hubBound)
      found.push(`${request.name} ${request.hubMs} ms at the hub > ${hubBound} ms`);
  return found;
}

/** The line of a visit for the list of the page times (`scripts/page_times.py`, ADR-3753): the moment of the visit, the
 *  project, the page, the visit's time and the slowest hub time of its requests, both in ms as measured, never scaled
 *  by the slowdown of the test device; `-` where the visit gives none (the content did not show, or no request names a
 *  hub time). When another request of the visit names no hub time, the slowest known one carries `+` (`hub=61+`): the
 *  true value is at least that, so the list enters it over its bound and takes it for no proof within it. The list
 *  judges them at the bounds of 06-web.md section 12.2a. */
export function pageTimeLine(
  at: Date,
  project: string,
  id: string,
  ms: number | null,
  waited: readonly Waited[],
): string {
  const known = waited.flatMap((request) => (request.hubMs === null ? [] : [request.hubMs]));
  const hub = known.length === 0 ? '-' : `${Math.max(...known)}${known.length < waited.length ? '+' : ''}`;
  return `PAGE-TIME ${at.toISOString()} ${project} ${id} visit=${ms ?? '-'} hub=${hub}`;
}

/** A resource timing of the page as the tab hands it over: its address, its start and end on the page's clock, and
 *  the entries of its `Server-Timing`. */
export interface ResourceEntry {
  readonly name: string;
  readonly startTime: number;
  readonly responseEnd: number;
  readonly serverTiming: readonly { readonly name: string; readonly duration: number }[];
}

/** The API requests of a visit among the resource timings: those of `/v1/` but the stream that started at `from` or
 *  later and ended by `to`, each with the hub's time as the hub sends it (one decimal, `Server-Timing` of
 *  `agent_hub/http/headers.py`), not rounded further: 50.4 ms at the hub is over 50 ms (the list judges the value as
 *  it arrives); null when the answer names none. */
export function waitedOf(entries: readonly ResourceEntry[], from: number, to: number): Waited[] {
  return entries
    .filter(
      (entry) =>
        entry.name.includes('/v1/') &&
        !entry.name.includes('/v1/stream') &&
        entry.startTime >= from &&
        entry.responseEnd <= to,
    )
    .map((entry) => {
      const hub = entry.serverTiming.find((timing) => timing.name === 'hub');
      return { name: new URL(entry.name).pathname, hubMs: hub === undefined ? null : hub.duration };
    });
}

/** The time of a visit in ms from `since` until the content showed at `shown` (null: it did not), unrounded as well:
 *  a visit of 100.4 ms is over 100 ms. */
export const visitMs = (since: number, shown: number | null): number | null => (shown === null ? null : shown - since);

/** Opens `to` through the app's router (the history and its `popstate`, as back and forward do); the page's clock at
 *  that moment. */
const route = (page: Page, to: string): Promise<number> =>
  page.evaluate((target) => {
    const at = performance.now();
    history.pushState({}, '', target);
    dispatchEvent(new PopStateEvent('popstate', { state: {} }));
    return at;
  }, to);

/** The visit of `path` from `awayOf(path)`: its time in ms until `selector` is visible (null: not within `waitMs`) and
 *  the API requests that started and ended within it. */
export async function inAppVisit(
  page: Page,
  path: string,
  selector: string,
  waitMs: number,
): Promise<{ ms: number | null; waited: Waited[] }> {
  await route(page, awayOf(path));
  // the start page settles first: its own reads are not the measured page's (`__pending` of `instrumentation`)
  await page
    .waitForFunction(() => (window as unknown as { __pending?: number }).__pending === 0, null, { timeout: 10_000 })
    .catch(() => undefined);
  await page.waitForTimeout(300);
  // a full buffer of resource timings would drop the visit's requests
  await page.evaluate(() => performance.clearResourceTimings());
  const since = await route(page, path);
  const shown = await page
    .waitForFunction(
      (css) => {
        const found = [...document.querySelectorAll(css)].at(-1);
        return found !== undefined && found.getBoundingClientRect().height > 0 ? performance.now() : null;
      },
      selector,
      { polling: 'raf', timeout: waitMs },
    )
    .then((handle) => handle.jsonValue() as Promise<number>)
    .catch(() => null);
  // the tab hands the timings over as they are; which of them the visit waited for, and their hub times, says
  // `waitedOf` (Infinity does not survive the hand-over, so the end applies here)
  const entries = await page.evaluate(() =>
    performance.getEntriesByType('resource').map((entry) => {
      const timing = entry as PerformanceResourceTiming;
      return {
        name: timing.name,
        startTime: timing.startTime,
        responseEnd: timing.responseEnd,
        serverTiming: timing.serverTiming.map((server) => ({ name: server.name, duration: server.duration })),
      };
    }),
  );
  return { ms: visitMs(since, shown), waited: waitedOf(entries, since, shown ?? Infinity) };
}

/** Measures the page `id` at `path` against the budget when it is held (`HELD`); prints the visit and reports its times
 *  over a bound without failing (ADR-3753). Returns whether the page shows its content after the visit (false: the
 *  caller opens it again). */
export async function checkPageBudget(page: Page, info: TestInfo, id: string, path: string): Promise<boolean> {
  const selector = HELD.get(id);
  if (selector === undefined) return true;
  const factor = await slowdown(page, phone(info) ? PHONE_FACTOR : 1);
  const bound = Math.round(boundOf(info) * factor);
  const hubBound = Math.round(HUB_BUDGET_MS * factor);
  const at = new Date();
  const { ms, waited } = await inAppVisit(page, path, selector, Math.max(10_000, bound * 20));
  console.log(pageTimeLine(at, info.project.name, id, ms, waited));
  const found = violations(ms, waited);
  const slow = overruns(ms, waited, bound, hubBound);
  const hub = waited.map((request) => `${request.name} ${request.hubMs ?? '-'} ms`).join(', ');
  console.log(
    `PAGE-BUDGET ${info.project.name} ${id}: in-app ${ms === null ? 'not shown' : `${ms} ms`} (bound ${bound} ms), hub [${hub}]` +
      `${slow.length > 0 ? ` – over budget: ${slow.join('; ')}` : ''}` +
      `${found.length > 0 ? ` – failed: ${found.join('; ')}` : ''}`,
  );
  reportTimes(`PAGE-BUDGET ${info.project.name} ${id}`, slow, info);
  expect.soft(found, `06-web.md section 12.2a: page budget of ${id}`).toEqual([]);
  return ms !== null;
}
