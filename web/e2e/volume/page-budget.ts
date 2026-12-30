// The page budget of 06-web.md section 12.2a in the volume gate: a page held to it (`HELD`) is opened, after its
// measurement by its route, a second time inside the app – from a light page of the shell (`awayOf`) through the app's
// router, as a link or back and forward do – and timed in the page until its content (`HELD`'s selector) is shown, to
// the frame (`requestAnimationFrame`). Every page has its own maximum on each project, in its row of the list of the page
// times, and a request the page waits for has the maximum of its endpoint in the list of the response times
// (`maximum.ts`). A visit over its maximum, scaled by the slowdown of the test device calibrated in the tab
// (`speed.ts`), and a request over its own at the hub (`Server-Timing: hub`), as measured, are printed and annotated and
// fail no test (ADR-3753, `helpers/time-report.ts`); the line `PAGE-TIME` of each visit carries its time, as measured
// and unrounded, into the list of the page times, which judges it (`pageTimeLine`). The check fails when the content did
// not show, when the visit read nothing from the hub or when a request names no hub time.
import { expect, type Page, type Request, type TestInfo } from '@playwright/test';
import { reportTimes } from '../helpers/time-report.ts';
import { gateMaxima } from './maximum.ts';
import { slowdown } from './speed.ts';

/** The CPU throttling the phone profile applies on purpose (`budget.ts`), which is no slowdown of the test device. */
const PHONE_THROTTLE = 4;

/** The pages held to their maximum, by their measured id, each with the CSS selector of its content: a page enters with
 *  the pull request that brings it within its maximum (CONTRIBUTING.md), with its numbers before and after, and reads
 *  what it shows from the hub at the visit; none ever leaves. /community counts until the read of the visit is back
 *  (`data-read`). */
export const HELD: ReadonlyMap<string, string> = new Map([
  [
    'route:/community',
    '[data-testid="community.screen"][data-read="true"] [data-testid="community.message"][data-status="verified"]',
  ],
  // the full list of the children (WM-08): its first page by rank, read at every visit
  // (`GET /v1/workgroups/{wg}/tasks?query=parent&order=rank`). The task page in two columns (`tab:details`) is not held
  // yet (#1395)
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
  // one page with its lists 56 and 153 ms, its slowest request 32 and 30 ms at the hub; after, the figures 37 and
  // 97 ms, the slowest request 22 and 19 ms
  ['route:/o/:org/pulls', '[data-testid="pulls.one.figures"][data-counted="true"] [data-testid="pulls.count"]'],
]);

/** The light page of the shell an in-app visit starts from (never the measured page itself). */
export const awayOf = (path: string): string => (path.startsWith('/settings') ? '/notifications' : '/settings');

const phone = (info: { readonly project: { readonly name: string } }): boolean => info.project.name.endsWith('-mobile');

/** One request of a visit: its method, its address and the hub's time (null: the answer named none). */
export interface Waited {
  readonly method: string;
  readonly name: string;
  readonly hubMs: number | null;
}

/** What a visit broke, which fails its test: content that did not show (`ms` null), a request that names no hub time
 *  (the measurement would be blind to it), and a visit that read nothing from the hub (a held page reads what it shows
 *  at every visit). A time over a maximum is no such failure (`overruns`). */
export function violations(ms: number | null, waited: readonly Waited[]): string[] {
  const found: string[] = [];
  if (ms === null) found.push('the content did not show');
  if (ms !== null && waited.length === 0) found.push('the visit read nothing from the hub');
  for (const request of waited) if (request.hubMs === null) found.push(`${request.name} names no hub time`);
  return found;
}

/** The times of a visit over their maxima, reported and never a failure (ADR-3753): the visit over `pageMax`, each
 *  request over the maximum of its endpoint (`maximaOf`) at the hub. */
export function overruns(
  ms: number | null,
  waited: readonly Waited[],
  pageMax: number,
  endpointMax: (method: string, pathname: string) => number,
): string[] {
  const found: string[] = [];
  if (ms !== null && ms > pageMax) found.push(`in-app visit ${ms} ms > ${pageMax} ms`);
  for (const { method, name, hubMs } of waited) {
    const max = endpointMax(method, name);
    if (hubMs !== null && hubMs > max) found.push(`${method} ${name} ${hubMs} ms at the hub > ${max} ms`);
  }
  return found;
}

/** The line of a visit for the list of the page times (`scripts/page_times.py`, ADR-3753): the moment of the visit, the
 *  project, the page and the visit's time in ms as measured, never scaled by the slowdown of the test device; `-` when
 *  the content did not show. The list judges it at the maximum of the page's row; the requests of the visit belong to
 *  their endpoints, which the list of the response times judges. */
export const pageTimeLine = (at: Date, project: string, id: string, ms: number | null): string =>
  `PAGE-TIME ${at.toISOString()} ${project} ${id} visit=${ms ?? '-'}`;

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
 *  `agent_hub/http/headers.py`), not rounded further; null when the answer names none. The timings name no method, so it
 *  comes from `methods`, by the full address, and is `GET` for one that is not there, as `fetch` has it. */
export function waitedOf(
  entries: readonly ResourceEntry[],
  from: number,
  to: number,
  methods: ReadonlyMap<string, string>,
): Waited[] {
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
      return {
        method: methods.get(entry.name) ?? 'GET',
        name: new URL(entry.name).pathname,
        hubMs: hub === undefined ? null : hub.duration,
      };
    });
}

/** The time of a visit in ms from `since` until the content showed at `shown` (null: it did not), unrounded as well: a
 *  visit a fraction of a ms over its maximum is over it. */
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
  const methods = new Map<string, string>();
  const note = (request: Request) => void methods.set(request.url(), request.method());
  page.on('request', note);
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
  page.off('request', note);
  return { ms: visitMs(since, shown), waited: waitedOf(entries, since, shown ?? Infinity, methods) };
}

/** Measures the page `id` at `path` against its maximum when it is held (`HELD`); prints the visit and reports its times
 *  over a maximum without failing (ADR-3753). Returns whether the page shows its content after the visit (false: the
 *  caller opens it again). */
export async function checkPageBudget(page: Page, info: TestInfo, id: string, path: string): Promise<boolean> {
  const selector = HELD.get(id);
  if (selector === undefined) return true;
  const factor = await slowdown(page, phone(info) ? PHONE_THROTTLE : 1);
  const maxima = gateMaxima();
  const pageMax = Math.round(maxima.page(info.project.name, id) * factor);
  const at = new Date();
  const { ms, waited } = await inAppVisit(page, path, selector, Math.max(10_000, pageMax * 20));
  console.log(pageTimeLine(at, info.project.name, id, ms));
  const found = violations(ms, waited);
  const slow = overruns(ms, waited, pageMax, maxima.endpoint);
  const hub = waited.map((request) => `${request.method} ${request.name} ${request.hubMs ?? '-'} ms`).join(', ');
  console.log(
    `PAGE-BUDGET ${info.project.name} ${id}: in-app ${ms === null ? 'not shown' : `${ms} ms`} (maximum ${pageMax} ms), hub [${hub}]` +
      `${slow.length > 0 ? ` – over budget: ${slow.join('; ')}` : ''}` +
      `${found.length > 0 ? ` – failed: ${found.join('; ')}` : ''}`,
  );
  reportTimes(`PAGE-BUDGET ${info.project.name} ${id}`, slow, info);
  expect.soft(found, `06-web.md section 12.2a: page budget of ${id}`).toEqual([]);
  return ms !== null;
}
