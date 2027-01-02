// KOR-52 (ADR-095 section 5, E-02, E-19): the view by person stays small and usable with thousands of main agents of
// one person and hundreds of people. On the page of every person (`/o/:org/people`, which "By person" of the
// situations and the address of the view by person of before open) the person rows come from the hub 50 at a time, one
// page after the other without scrolling, because the browser puts them in order by name (`useWholeList`), with a bounded
// number in the DOM (the shared windowed list). An opened person shows ten agents and the way
// to the page of all of them (`/o/:org/people/:person`), which pages them from the hub while scrolling. The user's own
// 2 000 agents are created through the API (sealed titles, real tasks); the 300 further people own one open task
// each, written by the director (`seedPeople`). Every measurement is printed (`KOR-52 …`); a time over its bound is
// reported and fails no test (ADR-3753, `helpers/time-report.ts`).
import { devices, type Locator, type Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { seedPeople } from '../helpers/director.ts';
import { scrollToListEnd } from '../helpers/lists.ts';
import { freshUser } from '../helpers/tasks.ts';
import { over, reportTimes } from '../helpers/time-report.ts';
import { titlesSettled, watchTitlePulls } from '../helpers/title-pulls.ts';
import { PageUser } from '../helpers/user.ts';

/** The user's own main agents (far more than a page of the hub and the window of the view). */
const AGENTS = 2000;
/** Further people with an open main agent each. */
const PEOPLE = 300;
/** Rows of a list in the DOM at most (`WINDOW` of `core/attention/view.ts`). */
const WINDOW = 50;
/** DOM element bound of the whole page: one window of people and one of agents (~25 elements each) and the shell. */
const MAX_NODES = 4000;
/** Main-thread time in long tasks within a 2 s quiet window once everything is shown. */
const MAX_IDLE_BUSY_MS = 300;
/** The user's requests share one rate limit (600 per minute, 03-api.md section 1): the first ones at once, then at
 *  most `RATE` per second. */
const BURST = 400;
const RATE = 7;
const CHUNK = 50;

async function instrument(page: Page): Promise<void> {
  watchTitlePulls(page);
  await page.addInitScript(() => {
    const w = window as unknown as { __long: { start: number; duration: number }[] };
    w.__long = [];
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) w.__long.push({ start: entry.startTime, duration: entry.duration });
    }).observe({ type: 'longtask', buffered: true });
  });
}

async function probe(page: Page, since: number) {
  return page.evaluate((from) => {
    const w = window as unknown as { __long: { start: number; duration: number }[] };
    const busy = w.__long.filter((task) => task.start >= from).reduce((sum, task) => sum + task.duration, 0);
    return { busy, nodes: document.getElementsByTagName('*').length, now: performance.now() };
  }, since);
}

/** Creates the user's tasks through the API, paced below the rate limit. */
async function createAll(api: PageUser, org: string, wg: string): Promise<void> {
  const started = Date.now();
  for (let done = 0; done < AGENTS; done += CHUNK) {
    const titles = Array.from(
      { length: Math.min(CHUNK, AGENTS - done) },
      (_, index) => `Agent task ${done + index + 1}`,
    );
    await api.createTasks(org, wg, titles);
    const due = done + CHUNK <= BURST ? 0 : started + ((done + CHUNK - BURST) / RATE) * 1000 - Date.now();
    if (due > 0) await new Promise((resolve) => setTimeout(resolve, due));
  }
}

const number = (list: Locator, name: string) =>
  list.evaluate((node, key) => Number((node as HTMLElement).dataset[key]), name);

/** The quiet window starts once everything is shown, the titles of the shown rows too (`titlesSettled`). */
async function quiet(page: Page, label: string): Promise<void> {
  await titlesSettled(page);
  const start = await probe(page, 0);
  await page.waitForTimeout(2000);
  const end = await probe(page, start.now);
  console.log(`KOR-52 ${label}: nodes ${end.nodes}, busy ${Math.round(end.busy)} ms in 2 s`);
  expect(end.nodes).toBeLessThan(MAX_NODES);
  reportTimes(`KOR-52 ${label}`, over('busy in 2 s', end.busy, MAX_IDLE_BUSY_MS));
}

async function scenario(page: Page, baseURL: string, label: string): Promise<void> {
  test.setTimeout(900_000);
  await instrument(page);
  const user = await freshUser(page, baseURL, { poolReady: 2 });
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  const created = Date.now();
  await createAll(api, user.org, wg);
  const owners = await seedPeople(user.org, wg, PEOPLE);
  expect(owners).toHaveLength(PEOPLE);
  console.log(`KOR-52 ${label}: ${AGENTS} agents and ${PEOPLE} people in ${Date.now() - created} ms`);

  const opened = Date.now();
  // the address of the view by person of before leads to the page of every person (Home shows no person since the
  // situations moved to their sub-page): the shared windowed list
  await page.goto(`/o/${user.org}?by=person`);
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/people$`));
  const people = page.getByTestId('home.people.rows');
  const personRows = people.getByTestId('agents.person');
  await expect(personRows.first()).toBeVisible({ timeout: 60_000 });
  console.log(`KOR-52 ${label}: first page of people after ${Date.now() - opened} ms`);
  // the order by name needs every person: the page reads the hub's further pages by itself, and shows a window of them
  await expect.poll(() => number(people, 'total'), { timeout: 60_000 }).toBe(PEOPLE + 1);
  expect(await personRows.count()).toBeLessThanOrEqual(2 * WINDOW);

  // the user's own row is first, with all agents counted; opened, it shows ten of them and the way to all
  const own = personRows.first();
  await expect(own).toHaveAttribute('data-owner', api.userId);
  await expect(own.getByTestId('agents.person.count.agents')).toHaveText(/^2[,.’ ]?000$/);
  await own.getByTestId('agents.person.toggle').click();
  const preview = own.getByTestId('agents.item');
  await expect(preview).toHaveCount(10, { timeout: 60_000 });
  await expect(own.getByTestId('agents.overview.show-all')).toHaveText(/2[,.’ ]?000/);
  await own.getByTestId('agents.overview.show-all').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/people/${api.userId}$`));
  const agents = page.getByTestId('home.person.rows');
  const agentRows = agents.getByTestId('agents.item');
  await expect(agentRows.first()).toBeVisible({ timeout: 60_000 });
  // the ten agents of the preview stand first, until the page's own first read replaces them
  await expect.poll(() => number(agents, 'total'), { timeout: 60_000 }).toBe(WINDOW);
  // the page reads the hub's further pages while scrolling, with a bounded number of rows in the DOM
  for (let steps = 0; steps < 80 && (await number(agents, 'total')) < 5 * WINDOW; steps += 1) {
    await scrollToListEnd(page.locator('body'), 'home.person.rows', 'older');
    await page.waitForTimeout(200);
  }
  expect(await number(agents, 'total')).toBeGreaterThanOrEqual(5 * WINDOW);
  expect(await agentRows.count()).toBeLessThanOrEqual(2 * WINDOW);
  await quiet(page, `${label} agents`);
  await page.getByTestId('home.person.back').click();
  await expect(personRows.first()).toBeVisible({ timeout: 60_000 });

  // hundreds of people: one window in the DOM while scrolling, larger only by the rows the screen shows at once
  const older = page.getByTestId('home.people.rows.older');
  for (let steps = 0; steps < 80 && (await older.count()) > 0; steps += 1) {
    await scrollToListEnd(page.locator('body'), 'home.people.rows', 'older');
    await page.waitForTimeout(200);
    expect(await personRows.count()).toBeLessThanOrEqual(2 * WINDOW);
  }
  await expect(older).toHaveCount(0);
  expect(await number(people, 'total')).toBe(PEOPLE + 1);
  // the window moved: "Jump to the newest" returns to the first rows, the user's own first
  await expect(page.getByTestId('home.people.rows.newer')).toBeAttached();
  await page.getByTestId('home.people.rows.newest').click();
  await expect(personRows.first()).toHaveAttribute('data-owner', api.userId);
  // a seeded person's row near the top
  await page.evaluate(() => window.scrollTo(0, 0));
  const owner = (await personRows.nth(1).getAttribute('data-owner'))!;
  const other = people.locator(`[data-testid="agents.person"][data-owner="${owner}"]`);
  await other.getByTestId('agents.person.toggle').click();
  await expect(other.getByTestId('agents.item')).toHaveCount(1, { timeout: 30_000 });
  await page.evaluate(() => window.scrollTo(0, 0));
  await quiet(page, `${label} people`);
}

test('stays small and usable with thousands of agents and hundreds of people on desktop', async ({ page, baseURL }) => {
  await scenario(page, baseURL!, 'desktop');
});

test.describe('phone', () => {
  const { defaultBrowserType: _browser, ...pixel } = devices['Pixel 7'];
  test.use(pixel);

  test('stays small and usable with thousands of agents and hundreds of people on a phone', async ({
    page,
    baseURL,
  }) => {
    await scenario(page, baseURL!, 'mobile');
  });
});
