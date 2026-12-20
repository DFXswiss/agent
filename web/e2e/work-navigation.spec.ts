// The navigation of work management (ADR-906 sections 2 and 10; work package WM-18) against the suite's test hub, which
// runs with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones, with the data of
// `helpers/work.ts` (`seedWork`: the topic "Payments" with the key prefix PAY, an epic PAY-1 with a story PAY-2):
// - the topics in the sidebar with the views of the open topic (desktop), the list of topics and the summary of a topic
//   with its page bar (phone);
// - the header search: a key opens its task, a title leads to the title search of the task overview, by keyboard;
// - "Create": the one capture form preset with the topic of the page, a story under the epic, written as one task with
//   its type and parent; the focus is never on the body.
//
// With `DESIGN_ACCEPTANCE=<dir>` the tests also take the pictures of the design acceptance (rule 8 of
// work-management-work-packages.md) in the light and the dark theme into that directory.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Locator, Page, TestInfo } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations, layoutProblems } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { seedWork, type WorkSeed } from './helpers/work.ts';

test.describe.configure({ timeout: 150_000 });

const SHOTS = process.env.DESIGN_ACCEPTANCE ?? '';

/** The pictures of the design acceptance: the viewport, light and dark, named by the project's device. */
async function picture(page: Page, info: TestInfo, name: string, part?: Locator): Promise<void> {
  if (SHOTS === '' || info.project.name === 'mobile-iphone') return;
  mkdirSync(SHOTS, { recursive: true });
  const device = info.project.name.startsWith('mobile') ? 'phone' : 'desktop';
  if (part !== undefined) await part.scrollIntoViewIfNeeded();
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await expect(page.locator('html')).toHaveAttribute('data-theme', scheme);
    await page.screenshot({ path: join(SHOTS, `${name}-${scheme}-${device}.png`) });
  }
  await page.emulateMedia({ colorScheme: 'light' });
}

const phone = (info: TestInfo) => info.project.name.startsWith('mobile');

/** The test ID of the element that has the focus ("body" when it fell there). */
const focused = (page: Page): Promise<string> =>
  page.evaluate(() =>
    document.activeElement === document.body ? 'body' : (document.activeElement?.getAttribute('data-testid') ?? ''),
  );

/** No axe violation in both themes, no layout problem, no sideways scroll. */
async function checks(page: Page): Promise<void> {
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    expect(await axeViolations(page)).toEqual([]);
  }
  await page.emulateMedia({ colorScheme: 'light' });
  expect(await layoutProblems(page)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    page.viewportSize()!.width,
  );
}

async function setUp(page: Page, baseURL: string): Promise<WorkSeed> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  return seedWork(user, ada.org);
}

test('with the switch off there is no page, entry, search or field of the navigation, and nothing of it is read', async ({
  page,
  baseURL,
}) => {
  // the hub of the suite has work management on; this browser reads its configuration with the switch off (the data
  // are seeded through the hub's routes all the same), so the client is the one of a hub that has it off
  await page.route('**/v1/config', async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as { features?: Record<string, boolean> };
    await route.fulfill({ response, json: { ...body, features: { ...body.features, work_management: false } } });
  });
  // the reads of the navigation: a topic's types, the own types, the count of a number, the topics' key prefixes
  const reads: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    const kinds = url.searchParams.get('kinds') ?? '';
    // the seed's writes go through the page as well and are no read
    if (request.method() !== 'GET') return;
    // the overview's counters read the count as before; the number search is the count grouped by workgroup
    const numberCount = url.pathname.endsWith('/tasks/counts') && url.searchParams.get('group') === 'workgroup';
    if (
      /\/topics\/[^/]+\/types|\/issue-types|\/keys\//.test(url.pathname) ||
      numberCount ||
      kinds.includes('topic.key')
    ) {
      reads.push(`${request.method()} ${url.pathname}`);
    }
  });
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/tasks`);
  await expect(page.getByTestId('tickets.capture.open')).toBeVisible();
  // no entry "Topics", no section of topics in the sidebar, no search and no "Create" in the header
  await expect(page.getByRole('link', { name: 'Topics', exact: true })).toHaveCount(0);
  await expect(page.getByTestId('shell.sidebar.topics')).toHaveCount(0);
  await expect(page.getByTestId('work.header')).toHaveCount(0);
  await expect(page.getByTestId('work.search.field')).toHaveCount(0);
  await expect(page.getByTestId('work.create')).toHaveCount(0);
  // the capture form as before: no type, no parent
  await page.getByTestId('tickets.capture.open').click();
  await expect(page.getByTestId('tickets.capture')).toBeVisible();
  await expect(page.getByTestId('tickets.capture.work')).toHaveCount(0);
  await expect(page.getByTestId('tickets.capture.type')).toHaveCount(0);
  await page.getByTestId('tickets.capture.cancel').click();
  // the routes of the navigation are no pages
  for (const path of ['topics', 'topics/all', `topics/${seed.topic}`]) {
    await navigateInApp(page, `/o/${seed.org}/${path}`);
    await expect(page.getByTestId('notfound.page')).toBeVisible();
    await expect(page.getByTestId('topics')).toHaveCount(0);
    await expect(page.getByTestId('topic.shell')).toHaveCount(0);
  }
  expect(await axeViolations(page)).toEqual([]);
  // nothing of the navigation was read
  expect(reads).toEqual([]);
});

test('the topics, the shell of a topic with its views and its summary', async ({ page, baseURL }, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/topics`);
  const list = page.getByTestId('topics.list');
  await expect(list.getByTestId('topics.link')).toHaveText(['PaymentsPAY']);
  await checks(page);
  await picture(page, info, '01-topics', list);
  // the full list in the sub-page shell, read at this visit
  await navigateInApp(page, `/o/${seed.org}/topics/all`);
  await expect(page.getByTestId('topics.page.read')).toHaveAttribute('data-read', 'true');
  await expect(page.getByTestId('topics.page.rows').getByTestId('topics.item')).toHaveCount(1);
  await checks(page);
  await picture(page, info, '02-topics-all');
  await navigateInApp(page, `/o/${seed.org}/topics`);
  await list.getByTestId('topics.link').click();
  await expect(page.getByTestId('topic.summary.head.title')).toHaveText('Payments');
  await expect(page.getByTestId('topic.summary.prefix')).toHaveText('PAY');
  if (phone(info)) {
    // below lg the views of the topic are its page bar
    await expect(page.getByTestId('topic.views.summary')).toHaveAttribute('aria-current', 'page');
  } else {
    await expect(page.getByTestId('topic.views')).toBeHidden();
    const sidebar = page.getByTestId('shell.sidebar.topics');
    await expect(sidebar.getByTestId('shell.sidebar.topic')).toHaveAttribute('aria-current', 'true');
    await expect(sidebar.getByTestId('shell.sidebar.view.summary')).toHaveAttribute('aria-current', 'page');
  }
  // the category "Tasks" is current, with its page "Topics"
  await expect(page.getByTestId('shell.subnav.topics')).toHaveAttribute('aria-current', 'page');
  await checks(page);
  await picture(page, info, '03-topic-summary');
  await page.getByTestId('topic.summary.tasks').click();
  await expect(page).toHaveURL(new RegExp(`/o/${seed.org}/tasks\\?topic=${seed.topic}`));
});

test('the header search opens a task by its key and leads a title to the task overview, by keyboard', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/topics`);
  const openSearch = async (): Promise<Locator> => {
    if (!phone(info)) return page.getByTestId('work.search.field');
    await page.getByTestId('work.search.open').click();
    return page.getByTestId('work.search.dialog').getByTestId('work.search.field');
  };
  let search = await openSearch();
  await search.focus();
  await page.keyboard.type('pay-2');
  const option = page.getByTestId('work.search.option');
  await expect(option).toHaveText('Open PAY-2 Checkout page');
  await expect(search).toHaveAttribute('aria-expanded', 'true');
  await checks(page);
  await picture(page, info, '04-search-key');
  // the checks above move the focus: back to the field, whose listbox opens again with the same option
  await search.focus();
  await expect(option).toBeVisible();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(new RegExp(`/o/${seed.org}/t/${seed.story}`));
  await expect(page.getByTestId('task.title')).toHaveText('PAY-2 Checkout page');
  expect(await focused(page)).not.toBe('body');
  search = await openSearch();
  await search.focus();
  await page.keyboard.type('Checkout');
  await expect(option).toHaveText('Search the titles of all tasks for "Checkout"');
  await picture(page, info, '05-search-title');
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(new RegExp(`/o/${seed.org}/tasks#q=Checkout`));
});

test('"Create" captures a story under the epic in the topic of the page, with its type and parent', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}`);
  await expect(page.getByTestId('topic.summary')).toBeVisible();
  await page.getByTestId('work.create').click();
  const dialog = page.getByTestId('work.create.dialog');
  await expect(dialog).toHaveAccessibleName('Create a task');
  await expect(dialog.getByTestId('tickets.capture.topic')).toHaveValue(seed.topic);
  await dialog.getByTestId('tickets.capture.title').fill('Pay by card');
  await expect(dialog.getByTestId('tickets.capture.type').locator('option')).toContainText(['Epic', 'Story', 'Task']);
  await checks(page);
  await picture(page, info, '06-create-form', dialog.getByTestId('tickets.capture.work'));
  await dialog.getByTestId('tickets.capture.type').selectOption('story ');
  await dialog.getByTestId('tickets.capture.parent.change').click();
  await dialog.getByTestId('tickets.capture.parent.search').fill('PAY-1');
  const candidate = dialog.getByTestId('tickets.capture.parent.candidate');
  await expect(candidate).toHaveText('PAY-1 Payments revamp');
  await checks(page);
  await picture(page, info, '07-create-parent', candidate);
  await candidate.click();
  await expect(dialog.getByTestId('tickets.capture.parent.name')).toHaveText('PAY-1 Payments revamp');
  expect(await focused(page)).toBe('tickets.capture.parent.change');
  await dialog.getByTestId('tickets.capture.submit').click();
  await expect(dialog.getByTestId('work.create.done')).toHaveText('The task is captured.');
  expect(await focused(page)).toBe('work.create.show');
  await picture(page, info, '08-create-done', dialog);
  const first = (await dialog.getByTestId('work.create.show').getAttribute('href'))!;
  // "Create another": a sub-task needs a parent and takes its parent's topic
  await dialog.getByTestId('work.create.another').click();
  // the new form takes the focus at its first field, never the body
  await expect(dialog.getByTestId('tickets.capture.title')).toBeFocused();
  await dialog.getByTestId('tickets.capture.title').fill('Card validation');
  await dialog.getByTestId('tickets.capture.type').selectOption('subtask ');
  await expect(dialog.getByTestId('tickets.capture.parent.none')).toHaveText('A sub-task needs a parent.');
  await expect(dialog.getByTestId('tickets.capture.submit')).toBeDisabled();
  await dialog.getByTestId('tickets.capture.parent.change').click();
  await dialog.getByTestId('tickets.capture.parent.search').fill('PAY-2');
  await dialog.getByTestId('tickets.capture.parent.candidate').click();
  await expect(dialog.getByTestId('tickets.capture.topic')).toBeDisabled();
  await expect(dialog.getByTestId('tickets.capture.topic.locked')).toHaveText(
    'A sub-task takes the topic of its parent.',
  );
  await checks(page);
  await picture(page, info, '09-create-subtask', dialog.getByTestId('tickets.capture.parent.name'));
  await dialog.getByTestId('tickets.capture.cancel').click();
  await expect(page.getByTestId('work.create.dialog')).toHaveCount(0);
  // "Cancel" gives the focus back to "Create", never to the body
  expect(await focused(page)).toBe('work.create');
  await navigateInApp(page, `${first}?tab=details`);
  // what the hub holds: the task's type and parent, as its page shows them
  await expect(page.getByTestId('task.type.name')).toHaveText('Story');
  await expect(page.getByTestId('task.parent.link')).toHaveText('PAY-1 Payments revamp');
  await expect(page.getByTestId('task.title')).toHaveText(/^PAY-\d+ Pay by card$/);
});
