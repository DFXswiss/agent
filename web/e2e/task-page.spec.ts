// The task page in two columns (ADR-906 sections 1, 2 and 10; work package WM-08) against the suite's test hub, which
// runs with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones, with the
// data of the hub's own routes (`helpers/work.ts`, `seedTaskPage`): a topic with keys, a custom workflow with own
// statuses whose moves need a person, every child completed or a resolution, a resolution, an own issue type, an epic
// with a story and sub-tasks.
// - The tab "Details" in two columns (one column on a phone, the status first): the status button with the hub's moves,
//   the type, the parent, the epic's colour, the key to copy, the children by rank with their progress.
// - Keyboard only: every move, choice and refusal keeps the focus on the control it came from - never on the body.
// - The hub's refusals in words; a resolution asked for where the hub requires one; nothing shown before the hub's
//   answer.
// - The link form accepts a key; a member's key of a task she may not read answers like an unknown key.
// - A sign-in directly on the task page with more than one page of tasks shows everything; quick navigation between two
//   tasks never shows the moves of the one before; the switch off renders the page as before and reads nothing new.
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
import { team } from './helpers/whiteboard.ts';
import { captureTask, putFields, seedTaskPage, type TaskPageSeed } from './helpers/work.ts';

// seeding through the hub's routes and two people take longer than a test's default time beside the other projects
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

/** The test ID of the element that has the focus (never the body after an outcome). */
const focused = (page: Page): Promise<string> =>
  page.evaluate(() =>
    document.activeElement === document.body ? 'body' : (document.activeElement?.getAttribute('data-testid') ?? ''),
  );

const phone = (info: TestInfo) => info.project.name.startsWith('mobile');

async function setUp(page: Page, baseURL: string): Promise<{ seed: TaskPageSeed; user: PageUser }> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  return { seed: await seedTaskPage(user, ada.org), user };
}

async function openTask(page: Page, seed: TaskPageSeed, task: string): Promise<void> {
  await navigateInApp(page, `/o/${seed.org}/t/${task}?tab=details`);
  await expect(page.getByTestId('task.details')).toHaveAttribute('data-layout', 'columns');
}

/** The page passes the checks of the app: no axe violation in both themes, no layout problem, no sideways scroll. */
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

test('the tab Details in two columns shows status, type, parent, epic, key and the children by rank', async ({
  page,
  baseURL,
}, info) => {
  // no attribute the browser refuses (the boot loader's SVG height was "auto", logged at the page's load)
  const refusedAttributes: string[] = [];
  page.on('console', (message) => {
    if (/attribute .*Expected/.test(message.text())) refusedAttributes.push(message.text());
  });
  const { seed } = await setUp(page, baseURL!);
  // the children's read answers after 400 ms: the block keeps the space of the rows the hub counted meanwhile, so the
  // page below does not jump when they arrive (calm pages)
  const childrenRead = (url: URL) => url.pathname.endsWith('/tasks') && url.searchParams.get('order') === 'rank';
  await page.route(childrenRead, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 400));
    await route.continue();
  });
  await openTask(page, seed, seed.story);
  const block = page.getByTestId('task.details.content').getByTestId('task.children');
  await expect(block.getByTestId('task.children.skeleton.row')).toHaveCount(2);
  const waiting = (await block.boundingBox())!.height;
  await expect(block.getByTestId('task.children.item')).toHaveCount(2);
  const shown = (await block.boundingBox())!.height;
  expect(Math.abs(shown - waiting)).toBeLessThanOrEqual(shown * 0.35);
  await page.unroute(childrenRead);
  await expect(page.getByTestId('task.title')).toHaveText('PAY-2 Checkout page');
  // the status and the details are the facts of the card "About this task" in the content (the DFX Work design, #1608:
  // `DetailColumn`, the status after the urgency); the cards "Agent" and "Labels" stand in the column beside it
  const content = page.getByTestId('task.details.content');
  const side = page.getByTestId('task.details.side');
  const facts = content.getByTestId('task.detail');
  const status = facts.getByTestId('task.details.status');
  await expect(status.getByTestId('task.status.lozenge')).toHaveText('In review');
  await expect(facts.getByTestId('task.type.name')).toHaveText('Story');
  await expect(facts.getByTestId('task.parent.link')).toHaveText('PAY-1 Payments revamp');
  await expect(facts.getByTestId('task.epic.badge')).toHaveText('Epic: Payments revamp');
  await expect(facts.getByTestId('task.key.value')).toHaveText('PAY-2');
  await expect(facts.getByTestId('task.detail.person')).toContainText('Ada');
  const children = content.getByTestId('task.children');
  await expect(children.getByTestId('task.children.link')).toHaveText(['PAY-3 Card form', 'PAY-4 Address form']);
  await expect(children.getByTestId('task.children.progress-all')).toHaveText(
    '1 of 2 children completed (1 to do, 0 begun, 1 completed)',
  );
  // the columns: the content on the left and the side on its right from 1100 px of content (the page's size
  // container), else one column with the side below the content; the status always inside the content
  const [s, c, d] = [(await status.boundingBox())!, (await content.boundingBox())!, (await side.boundingBox())!];
  expect(s.y).toBeGreaterThanOrEqual(c.y);
  expect(s.x + s.width).toBeLessThanOrEqual(c.x + c.width + 1);
  if (phone(info)) expect(d.y).toBeGreaterThanOrEqual(c.y + c.height - 1);
  else expect(d.x >= c.x + c.width - 1 || d.y >= c.y + c.height - 1).toBe(true);
  await checks(page);
  await picture(page, info, '01-two-columns', page.getByTestId('task.tabs'));
  await picture(page, info, '02-detail-column', side);
  await picture(page, info, '03-children', children);
  expect(refusedAttributes).toEqual([]);
});

test('the status button moves through the hub by keyboard: pending, accepted, refused in words, a resolution asked for', async ({
  page,
  baseURL,
}, info) => {
  const { seed, user } = await setUp(page, baseURL!);
  await openTask(page, seed, seed.story);
  const button = page.getByTestId('task.status.button');
  await expect(button).toHaveAccessibleName('Status: In review – change');
  await button.focus();
  await page.keyboard.press('Enter');
  const menu = page.getByRole('menu', { name: 'Move PAY-2 Checkout page to' });
  // the hub's moves: "Done" needs every child completed, which the story has not
  // a default status by its category, as the lozenge shows a task in it; an own transition by its name
  await expect(menu.getByRole('menuitem')).toHaveText([
    'To do',
    'Begun',
    'Completed – needs all children completed',
    'Ship it',
  ]);
  await expect(menu.getByRole('menuitem', { name: /Completed/ })).toHaveAttribute('aria-disabled', 'true');
  expect(await focused(page)).toBe('task.status.button.item');
  await picture(page, info, '04-status-menu', menu);
  // Escape closes it, the button keeps the focus
  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);
  expect(await focused(page)).toBe('task.status.button');

  // "Begun", held at the hub: pending until it answers, nothing shown as done meanwhile
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(`**/v1/tasks/${seed.story}/fields`, async (route) => {
    await held;
    await route.continue();
  });
  await page.keyboard.press('Enter');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('task.status.pending')).toHaveText('Waiting for confirmation');
  await expect(page.getByTestId('task.status.lozenge')).toHaveText('In review');
  await expect(button).toHaveAttribute('aria-disabled', 'true');
  expect(await focused(page)).toBe('task.status.button');
  await picture(page, info, '05-status-pending', page.getByTestId('task.details.status'));
  release();
  await expect(page.getByTestId('task.status.lozenge')).toHaveText('Begun');
  await expect(page.getByTestId('task.status.live')).toHaveText('PAY-2 Checkout page is now in Begun.');
  await expect(page.getByTestId('task.status.pending')).toHaveCount(0);
  expect(await focused(page)).toBe('task.status.button');
  await page.unroute(`**/v1/tasks/${seed.story}/fields`);

  // a move the page offers and the hub refuses: the menu offers "Completed" while every child is completed; a child
  // is reopened after the page read its moves (a child's change changes no field of the story), the hub judges the
  // move again and refuses it with its condition, which the page says in words
  await putFields(user, seed.open, { assignee_id: user.userId, status: 'completed' });
  await openTask(page, seed, seed.bug);
  await openTask(page, seed, seed.story);
  await button.focus();
  await page.keyboard.press('Enter');
  await expect(menu.getByRole('menuitem', { name: 'Completed' })).not.toHaveAttribute('aria-disabled');
  await page.keyboard.press('Escape');
  await putFields(user, seed.open, { status: 'todo' });
  await page.keyboard.press('Enter');
  await expect(menu.getByRole('menuitem', { name: 'Completed' })).toBeVisible();
  await menu.getByRole('menuitem', { name: 'Completed' }).focus();
  await page.keyboard.press('Enter');
  const refused = page.getByTestId('task.status.refused');
  await expect(refused).toHaveAttribute('data-reason', 'condition');
  await expect(refused).toContainText(
    'PAY-2 Checkout page was not moved to Completed: it first needs all children completed.',
  );
  await expect(page.getByTestId('task.status.lozenge')).toHaveText('Begun');
  await expect(page.getByRole('alert')).toHaveCount(0);
  expect(await focused(page)).toBe('task.status.button');
  await checks(page);
  await picture(page, info, '06-status-refused', refused);
  await refused.getByTestId('task.status.refused.dismiss').focus();
  await page.keyboard.press('Enter');
  await expect(refused).toHaveCount(0);
  expect(await focused(page)).toBe('task.status.button');

  // "Ship it" needs a resolution. While the resolutions are read the step holds the focus (never the body) and Escape
  // cancels; when their read fails, the focus is on the retry, which names what it reads
  await openTask(page, seed, seed.bug);
  await openTask(page, seed, seed.story);
  const step = page.getByTestId('task.status.resolution');
  const resolutions = `**/v1/orgs/${seed.org}/resolutions`;
  let resume: () => void = () => undefined;
  const slow = new Promise<void>((resolve) => (resume = resolve));
  let through: () => void = () => undefined;
  const passed = new Promise<void>((resolve) => (through = resolve));
  await page.route(resolutions, async (route) => {
    await slow;
    // the step was cancelled meanwhile: the page may have dropped the request
    await route.continue().catch(() => undefined);
    through();
  });
  await button.focus();
  await page.keyboard.press('Enter');
  await menu.getByRole('menuitem', { name: 'Ship it' }).focus();
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('task.status.resolution.loading')).toBeVisible();
  expect(await focused(page)).toBe('task.status.resolution.group');
  await page.keyboard.press('Escape');
  await expect(step).toHaveCount(0);
  expect(await focused(page)).toBe('task.status.button');
  // the held read goes on to the hub before the next is failed
  resume();
  await passed;
  await page.unroute(resolutions);
  await page.route(resolutions, (route) => route.abort());
  await page.keyboard.press('Enter');
  await menu.getByRole('menuitem', { name: 'Ship it' }).focus();
  await page.keyboard.press('Enter');
  const retry = page.getByTestId('task.status.resolution.retry');
  await expect(retry).toHaveText('Read the resolutions again');
  await expect.poll(() => focused(page)).toBe('task.status.resolution.retry');
  await page.keyboard.press('Escape');
  await expect(step).toHaveCount(0);
  expect(await focused(page)).toBe('task.status.button');
  await page.unroute(resolutions);

  // with the resolutions read, the page asks for one and moves with it
  await page.keyboard.press('Enter');
  await menu.getByRole('menuitem', { name: 'Ship it' }).focus();
  await page.keyboard.press('Enter');
  await expect(step.getByRole('group', { name: 'Resolution for Ship it' })).toBeVisible();
  await expect(step.getByLabel("Won't do")).toBeFocused();
  await picture(page, info, '07-resolution-asked', step);
  await page.keyboard.press('Space');
  await page.keyboard.press('Tab');
  expect(await focused(page)).toBe('task.status.resolution.move');
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('task.status.lozenge')).toHaveText('Shipped');
  expect(await focused(page)).toBe('task.status.button');
  // the move into a done status closed the task, as "completed" does (ADR-906 section 1)
  // the announcement names the status the task is in, as the lozenge shows it, never the transition "Ship it"
  await expect(page.getByTestId('task.status.live')).toHaveText('PAY-2 Checkout page is now in Shipped.');
});

test('the type, the parent and the epic colour change through the hub, by keyboard, and the hub refusals are words', async ({
  page,
  baseURL,
}, info) => {
  const { seed } = await setUp(page, baseURL!);

  // the type of the bug: the menu of the types the topic offers, with icons; the story keeps its level with children
  await openTask(page, seed, seed.story);
  const type = page.getByTestId('task.type.button');
  await type.focus();
  await page.keyboard.press('Enter');
  const types = page.getByTestId('task.type.button.menu');
  await expect(types.getByRole('menuitemradio', { name: 'Story' })).toHaveAttribute('aria-checked', 'true');
  expect(await focused(page)).toBe('task.type.button.choice');
  await picture(page, info, '08-type-menu', types);
  await types.getByRole('menuitemradio', { name: 'Epic' }).focus();
  await page.keyboard.press('Enter');
  const typeRefused = page.getByTestId('task.type.refused');
  await expect(typeRefused).toHaveText(
    /PAY-2 Checkout page keeps its type: as Epic it would break the hierarchy of its parent and children\./,
  );
  await expect(page.getByTestId('task.type.name')).toHaveText('Story');
  expect(await focused(page)).toBe('task.type.button');
  await typeRefused.getByTestId('task.type.refused.dismiss').click();
  expect(await focused(page)).toBe('task.type.button');

  // the bug becomes a story of the epic: the parent picker, found by the epic's key
  await openTask(page, seed, seed.bug);
  await page.getByTestId('task.parent.change').focus();
  await page.keyboard.press('Enter');
  expect(await focused(page)).toBe('task.parent.search');
  await expect(page.getByTestId('task.parent.candidate')).toHaveText(['PAY-1 Payments revamp']);
  await page.keyboard.type('pay-1');
  await expect(page.getByTestId('task.parent.candidate')).toHaveText(['PAY-1 Payments revamp']);
  await checks(page);
  await picture(page, info, '09-parent-picker', page.getByTestId('task.parent.picker'));
  await page.getByTestId('task.parent.candidate').focus();
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('task.parent.link')).toHaveText('PAY-1 Payments revamp');
  await expect(page.getByTestId('task.parent.live')).toHaveText(
    'PAY-1 Payments revamp is now the parent of PAY-5 Login fails on Safari.',
  );
  expect(await focused(page)).toBe('task.parent.change');
  // the epic now has the bug as a child: its epic badge follows the hub's derived epic
  await expect(page.getByTestId('task.epic.badge')).toHaveText('Epic: Payments revamp');
  // Escape closes the picker, the button keeps the focus
  await page.keyboard.press('Enter');
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('task.parent.picker')).toHaveCount(0);
  expect(await focused(page)).toBe('task.parent.change');

  // the epic's colour: one of the closed list, named in words
  await openTask(page, seed, seed.epic);
  const colours = page.getByRole('group', { name: 'Colour of the epic' });
  await expect(colours.getByRole('button', { name: 'Green', pressed: true })).toBeVisible();
  await colours.getByRole('button', { name: 'Blue' }).focus();
  await page.keyboard.press('Enter');
  await expect(colours.getByRole('button', { name: 'Blue', pressed: true })).toBeVisible();
  expect(await focused(page)).toBe('task.color.choices.blue');
  await checks(page);
  await picture(page, info, '10-epic-colour', colours);
  // the epic lists its children by rank; a story moves up by anchor and keeps the focus on its control
  const children = page.getByTestId('task.children');
  await expect(children.getByTestId('task.children.link')).toHaveText([
    'PAY-2 Checkout page',
    'PAY-5 Login fails on Safari',
  ]);
  await children.getByTestId('task.children.up').nth(1).focus();
  await page.keyboard.press('Enter');
  await expect(children.getByTestId('task.children.link')).toHaveText([
    'PAY-5 Login fails on Safari',
    'PAY-2 Checkout page',
  ]);
  await expect(children.getByTestId('task.children.up').first()).toBeFocused();
  await picture(page, info, '11-children-moved', children);
});

test('the link form accepts a key, and the full list of children is one step away', async ({ page, baseURL }, info) => {
  const { seed, user } = await setUp(page, baseURL!);
  // an epic with twelve stories: the tab shows ten and "Show all 12 children"
  const big = await captureTask(user, seed.org, seed.wg, { title: 'Billing' }, { topic_id: seed.topic });
  await putFields(user, big, { issue_type: 'epic' });
  for (let n = 1; n <= 12; n += 1) {
    const story = await captureTask(user, seed.org, seed.wg, { title: `Invoice step ${n}` }, { topic_id: seed.topic });
    await putFields(user, story, { issue_type: 'story', parent_id: big });
  }
  await openTask(page, seed, big);
  await expect(page.getByTestId('task.children.item')).toHaveCount(10);
  const all = page.getByTestId('task.children.all');
  await expect(all).toHaveText('Show all 12 children');
  await all.click();
  await expect(page.getByTestId('task.children.page.title')).toHaveText(/^Children of PAY-\d+ Billing$/);
  await expect(page.getByTestId('task.children.page.rows').getByTestId('task.children.item')).toHaveCount(12);
  await checks(page);
  await picture(page, info, '12-children-full-list');
  await page.getByTestId('task.children.page.back').click();
  await expect(page.getByTestId('task.details')).toBeVisible();

  // the link form: a key picks the task it names through the hub
  await openTask(page, seed, seed.bug);
  await page.getByTestId('task.links.open').click();
  await page.getByTestId('task.links.search').fill('pay-2');
  const candidate = page.getByTestId('task.links.candidate');
  await expect(candidate).toHaveText('PAY-2 Checkout page');
  await picture(page, info, '13-link-by-key', page.getByTestId('task.links.add'));
  await candidate.click();
  await expect(page.getByTestId('task.links.other')).toHaveText('PAY-2 Checkout page');
  // a key of no task says so
  await page.getByTestId('task.links.open').click();
  await page.getByTestId('task.links.search').fill('PAY-999');
  await expect(page.getByTestId('task.links.key')).toHaveText('PAY-999 names no task you can read.');
});

test('the full list of the children pages by the opaque cursor, by keyboard, and never lists a child the reader cannot read', async ({
  page,
  baseURL,
  newContext,
}, info) => {
  test.setTimeout(400_000);
  const { org, ada, bob } = await team(page, newContext, baseURL!);
  const seed = await seedTaskPage(ada.user, org);
  // an epic with 205 stories: more than one page of the hub (200 a page)
  const big = await captureTask(ada.user, org, seed.wg, { title: 'Billing' }, { topic_id: seed.topic });
  await putFields(ada.user, big, { issue_type: 'epic' });
  const stories: string[] = [];
  for (let n = 1; n <= 205; n += 1) {
    const story = await captureTask(
      ada.user,
      org,
      seed.wg,
      { title: `Step ${String(n).padStart(3, '0')}` },
      { topic_id: seed.topic },
    );
    await putFields(ada.user, story, { issue_type: 'story', parent_id: big });
    stories.push(story);
  }
  // an epic of a workgroup Bob does not read, with a child
  const hiddenWg = await ada.user.createWorkgroup(org, 'Private');
  const secret = await captureTask(ada.user, org, hiddenWg, { title: 'Secret epic' });
  await putFields(ada.user, secret, { issue_type: 'epic' });
  const secretChild = await captureTask(ada.user, org, hiddenWg, { title: 'Secret step' });
  await putFields(ada.user, secretChild, { issue_type: 'story', parent_id: secret });

  // Bob, by keyboard: the first page by rank, the next one by the cursor the hub answered
  const pages: string[] = [];
  bob.page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname.endsWith('/tasks') && url.searchParams.has('query')) pages.push(url.search);
  });
  await navigateInApp(bob.page, `/o/${org}/t/${big}/children`);
  const rows = bob.page.getByTestId('task.children.page.rows').getByTestId('task.children.item');
  await expect(bob.page.getByTestId('task.children.page.title')).toHaveText(/^Children of PAY-\d+ Billing$/);
  await expect(rows.first()).toBeVisible();
  // on the desktop a row's parts stand on one line: type icon, key and title, status
  if (!phone(info)) {
    const row = rows.first();
    const boxes = await Promise.all(
      ['task.children.type', 'task.children.link', 'task.children.status'].map(
        async (id) => (await row.getByTestId(id).boundingBox())!,
      ),
    );
    const middles = boxes.map((box) => box.y + box.height / 2);
    expect(Math.max(...middles) - Math.min(...middles)).toBeLessThan(12);
    expect(boxes[0]!.x).toBeLessThan(boxes[1]!.x);
    expect(boxes[1]!.x).toBeLessThan(boxes[2]!.x);
  }
  const first = new URLSearchParams(pages[0]);
  expect(first.get('order')).toBe('rank');
  expect(first.get('limit')).toBe('200');
  expect(first.has('before')).toBe(false);
  // by keyboard: the focus on the last row brings the rows behind it, those of the next page too, and stays on its row
  for (let step = 0; step < 60 && pages.length < 2; step += 1) {
    await rows.last().getByTestId('task.children.link').focus();
    await bob.page.waitForTimeout(100);
    expect(await focused(bob.page)).not.toBe('body');
  }
  await expect.poll(() => pages.length).toBe(2);
  // the cursor is opaque: the ID of the last child of the first page, never a rank
  const cursor = new URLSearchParams(pages[1]).get('before')!;
  expect(JSON.parse(Buffer.from(cursor, 'base64url').toString())).toEqual({ id: stories[199] });
  // the second page is the last: once every row is shown there is nothing further, and the focus is still on a row
  const further = bob.page.getByTestId('task.children.page.rows.older');
  for (let step = 0; step < 10 && (await further.count()) > 0; step += 1) {
    await rows.last().getByTestId('task.children.link').focus();
    await bob.page.waitForTimeout(100);
  }
  await expect(further).toHaveCount(0);
  await expect.poll(() => focused(bob.page)).not.toBe('body');
  // the search over key and title, typed: the last child is there
  await bob.page.getByTestId('calm.filter.search').focus();
  await bob.page.keyboard.type('Step 205');
  await expect(rows).toHaveCount(1);
  await expect(rows.first().getByTestId('task.children.link')).toContainText('Step 205');
  await checks(bob.page);
  await picture(bob.page, info, '16-children-full-list-searched');
  await bob.page.getByTestId('calm.filter.search').fill('');
  // the order by status keeps every child, the way back leads to the task
  await bob.page.getByTestId('task.children.page.sort').selectOption('status');
  await expect(rows.first()).toBeVisible();
  // the picture shows the list from its start
  const newest = bob.page.getByTestId('task.children.page.rows.newest');
  if (await newest.isVisible()) await newest.click();
  await bob.page.evaluate(() => window.scrollTo(0, 0));
  await picture(bob.page, info, '17-children-full-list-by-status');
  // a task Bob cannot read: no child of it is ever listed, the page says what an unknown task says
  await navigateInApp(bob.page, `/o/${org}/t/${secret}/children`);
  await expect(bob.page.getByTestId('task.children.page.error')).toBeVisible();
  await expect(bob.page.getByText('Secret step')).toHaveCount(0);
  await expect(bob.page.getByTestId('task.children.item')).toHaveCount(0);
  const unknown = uuidLike(secret);
  await navigateInApp(bob.page, `/o/${org}/t/${unknown}/children`);
  await expect(bob.page.getByTestId('task.children.page.error')).toBeVisible();
  expect(pages.some((search) => search.includes(secret))).toBe(false);
});

/** An ID of the form of `id` that names no task. */
const uuidLike = (id: string): string => `${id.slice(0, -4)}${id.endsWith('ffff') ? '0000' : 'ffff'}`;

test('a member: a key of a task she may not read answers like a key of no task, and she sees what the hub answers her', async ({
  page,
  baseURL,
  newContext,
}) => {
  const { org, ada, bob } = await team(page, newContext, baseURL!);
  const seed = await seedTaskPage(ada.user, org);
  const hiddenWg = await ada.user.createWorkgroup(org, 'Private');
  const hidden = await captureTask(ada.user, org, hiddenWg, { title: 'Secret plan' }, { topic_id: seed.topic });
  const answer = (await ada.user.request('GET', `/v1/tasks/${hidden}`)) as { task: { key: { number: number } } };
  const hiddenKey = `PAY-${answer.task.key.number}`;
  // Bob reads the default workgroup and writes it (a member); he reads no task of "Private"
  await navigateInApp(bob.page, `/o/${org}/t/${seed.bug}?tab=details`);
  await expect(bob.page.getByTestId('task.details')).toHaveAttribute('data-layout', 'columns');
  await expect(bob.page.getByTestId('task.title')).toHaveText('PAY-5 Login fails on Safari');
  await bob.page.getByTestId('task.links.open').click();
  const search = bob.page.getByTestId('task.links.search');
  await search.fill(hiddenKey);
  const said = bob.page.getByTestId('task.links.key');
  await expect(said).toHaveText(`${hiddenKey} names no task you can read.`);
  await search.fill('PAY-999');
  await expect(said).toHaveText('PAY-999 names no task you can read.');
  await expect(bob.page.getByText('Secret plan')).toHaveCount(0);
  // the parent picker offers the epics of the task's workgroup only
  await bob.page.getByTestId('task.parent.change').click();
  await expect(bob.page.getByTestId('task.parent.candidate')).toHaveText(['PAY-1 Payments revamp']);
  expect(await axeViolations(bob.page)).toEqual([]);
});

test('a sign-in directly on the task page with more than one page of tasks shows everything, and a quick change of the task shows its own moves', async ({
  page,
  baseURL,
}) => {
  const { seed, user } = await setUp(page, baseURL!);
  for (let n = 0; n < 55; n += 1) await captureTask(user, seed.org, seed.wg, { title: `Filler ${n}` });
  // a cold store: the browser reloads directly on the story's page
  await page.goto(`${baseURL}/o/${seed.org}/t/${seed.story}?tab=details`);
  await page.getByTestId('login.submit').click();
  // a cold start: the logs, the keys and the first pages are read before the page can name the task
  await expect(page.getByTestId('task.title')).toHaveText('PAY-2 Checkout page', { timeout: 30_000 });
  await expect(page.getByTestId('task.status.lozenge')).toHaveText('In review');
  await expect(page.getByTestId('task.parent.link')).toHaveText('PAY-1 Payments revamp');
  await expect(page.getByTestId('task.children.link')).toHaveText(['PAY-3 Card form', 'PAY-4 Address form']);
  await expect(page.getByTestId('task.key.value')).toHaveText('PAY-2');

  // the story's moves are held while the person goes on to the bug: they never land on the bug
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(`**/v1/tasks/${seed.story}/transitions`, async (route) => {
    await held;
    await route.continue();
  });
  await openTask(page, seed, seed.epic);
  await openTask(page, seed, seed.story);
  await openTask(page, seed, seed.bug);
  release();
  await page.getByTestId('task.status.button').click();
  // the bug has no person: its "Completed" needs one; the story's would need its children
  await expect(page.getByRole('menuitem', { name: /Completed/ })).toHaveText('Completed – needs a person');
});

test('with the switch off the task page is as before and reads nothing of work management', async ({
  page,
  baseURL,
}) => {
  await page.route('**/v1/config', async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as { features?: Record<string, boolean> };
    await route.fulfill({ response, json: { ...body, features: { ...body.features, work_management: false } } });
  });
  const reads: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (
      request.method() === 'GET' &&
      (/\/transitions$|\/resolutions$|\/topics\/[^/]+\/types$|\/issue-types/.test(url.pathname) ||
        url.searchParams.has('query'))
    )
      reads.push(url.pathname);
  });
  const { seed } = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/t/${seed.story}?tab=details`);
  await expect(page.getByTestId('task.details')).toBeVisible();
  await expect(page.getByTestId('task.details')).not.toHaveAttribute('data-layout');
  await expect(page.getByTestId('task.fields.status')).toBeVisible();
  await expect(page.getByTestId('task.title')).toHaveText('Checkout page');
  await expect(page.locator('[data-testid^="task.status"]')).toHaveCount(0);
  await expect(page.locator('[data-testid^="task.children"]')).toHaveCount(0);
  // the design's page frame, the whole content column, with the switch on and off alike (the DFX Work design, #1608;
  // tests/ui/task-page/layout.test.tsx)
  expect(await page.getByTestId('task.screen').getAttribute('class')).not.toContain('max-w');
  // the full list of the children is no page of a hub with the switch off
  await navigateInApp(page, `/o/${seed.org}/t/${seed.story}/children`);
  await expect(page.getByTestId('notfound.title')).toHaveText('Page not found');
  expect(reads).toEqual([]);
});

test('the German page says everything in German', async ({ page, baseURL }, info) => {
  const { seed } = await setUp(page, baseURL!);
  await navigateInApp(page, '/settings/preferences');
  await page.getByTestId('settings.language.select').selectOption('de');
  await expect(page.getByTestId('settings.language.saved')).toHaveText('Gespeichert');
  await openTask(page, seed, seed.story);
  await expect(page.getByTestId('task.children').getByRole('heading')).toHaveText('Unter-Tasks');
  await expect(page.getByTestId('task.status.button')).toHaveAccessibleName('Status: In review – ändern');
  await expect(page.getByTestId('task.parent')).toContainText('Eltern-Task');
  await checks(page);
  await picture(page, info, '14-two-columns-de', page.getByTestId('task.tabs'));
  await page.getByTestId('task.status.button').click();
  // a default status by its category in the reader's language (the unit test holds the menu at "Loading" until then)
  await expect(page.getByRole('menu').getByRole('menuitem')).toHaveText([
    'Offen',
    'In Arbeit',
    'Erledigt – braucht erledigte Unter-Tasks',
    'Ship it',
  ]);
  await picture(page, info, '15-status-menu-de', page.getByRole('menu'));
});
