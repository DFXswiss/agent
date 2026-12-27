// The shared parts of work management (ADR-906 section 10; work package WM-06) against the suite's test hub, which runs
// with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones, with the
// data of the hub's own routes (`helpers/work.ts`): a topic with keys, a workflow with an own status and a condition,
// an own issue type, an epic with a story and sub-tasks, a bug and a task without a topic.
// - The task list names every task by its key before its title (the handle where its topic has no keys) and shows the
//   ticket parts of the row: type icon, priority icon, status lozenge (the own status by its name), the person's
//   avatar, the epic badge and the progress of the children from the hub's per-reader object.
// - Grouped by status, a row moves by keyboard, pointer and "Move to …": it waits at its drop place with a pending mark
//   until the hub answers and changes no count meanwhile; the hub's refusal (a condition of the workflow) puts it back
//   with the reason in words.
//   A move into a collapsed group keeps the focus on that group's header, which names the waiting row.
// - A key in a task's description is a link that opens the task it names; the task page names the task by its key.
// - A notification, a toast and the audit name a task by its key also when no list holds its row: a sign-in directly
//   on the page, with more than one page of tasks, and a second member.
// - With the switch off (the browser reads the hub's configuration with `work_management` false; the suite's hub has
//   it on) the list, the status groups and the task page are as before, and nothing of the parts is read;
//   `tests/ui/work/*.test.tsx` render every part and the existing places against a hub with the switch off too.
//
// With `DESIGN_ACCEPTANCE=<dir>` the test also takes the pictures of the design acceptance (rule 8 of
// work-management-work-packages.md) in the light and the dark theme into that directory.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Locator, Page, TestInfo } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations, layoutProblems } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { openMoreFilters, closeMoreFilters } from './helpers/tasks.ts';
import { PageUser } from './helpers/user.ts';
import { uuid7 } from '../src/core/encoding/ids';
import { boardEvent, team } from './helpers/whiteboard.ts';
import { BUG_DESCRIPTION, captureTask, seedWork, type WorkSeed } from './helpers/work.ts';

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

const row = (page: Page, task: string) => page.locator(`[data-testid="tasks.row"][data-task="${task}"]`).first();

/** Opens the full task list of the organization with every task. */
async function openList(page: Page, seed: WorkSeed): Promise<void> {
  await navigateInApp(page, `/o/${seed.org}/tasks/all`);
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
  await expect(row(page, seed.plain)).toBeVisible();
}

/** Groups the list by status (the choice stands in "More filters"); `close` false leaves "More filters" open. */
async function groupByStatus(page: Page, close = true): Promise<void> {
  const select = page.getByTestId('tasks.group.by');
  const more = !(await select.isVisible());
  if (more) await openMoreFilters(page);
  await select.selectOption('status');
  if (more && close) await closeMoreFilters(page);
  await expect(page.getByTestId('tasks.groups')).toHaveAttribute('data-group-by', 'status');
}

/** `part` stands whole in the viewport, above a phone's bottom navigation (the refusal brings itself into view). */
async function expectAboveBottomNav(page: Page, part: Locator): Promise<void> {
  await expect
    .poll(async () => {
      const box = await part.boundingBox();
      const nav = page.getByTestId('shell.bottom');
      const bottom = (await nav.isVisible()) ? (await nav.boundingBox())!.y : page.viewportSize()!.height;
      return box !== null && box.y >= 0 && box.y + box.height <= bottom;
    })
    .toBe(true);
}

const group = (page: Page, status: string) =>
  page.locator(`[data-testid="tasks.group.section"][data-group="${status}"]`);
const header = (page: Page, status: string) => group(page, status).getByTestId('tasks.group.header');

test('the task list names each task by its key and shows the ticket parts of the hub', async ({
  page,
  baseURL,
}, info) => {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL! });
  const user = await PageUser.open(page, ada.recoveryCode);
  const seed = await seedWork(user, ada.org);
  await openList(page, seed);

  // the key before the title, the handle where the topic has no keys - once, not beside the agent's handle again
  await expect(row(page, seed.story).getByTestId('tasks.row.title')).toHaveText('PAY-2 Checkout page');
  await expect(row(page, seed.bug).getByTestId('tasks.row.title')).toHaveText('PAY-5 Login fails on Safari');
  const plain = row(page, seed.plain);
  await expect(plain.getByTestId('tasks.row.key')).toHaveAttribute('data-kind', 'handle');
  await expect(plain.getByTestId('tasks.row.agent.handle')).toHaveCount(0);

  // the ticket parts: type, priority, the own status by its name, the person, the epic, the children's progress - in the
  // rows of the list grouped by status; the plain list is the card table of the DFX Work design (#1608), whose rows
  // show only the title, the workgroup, the state and the activity (`TaskCardTable`)
  await groupByStatus(page);
  const story = row(page, seed.story);
  await expect(story.getByRole('img', { name: 'Type: Story' })).toBeVisible();
  await expect(story.getByRole('img', { name: 'Priority: High' })).toBeVisible();
  await expect(story.getByTestId('tasks.row.ticket.status')).toHaveText('Status: In review');
  await expect(story.getByTestId('tasks.row.ticket.avatar')).toHaveText('AL');
  await expect(story.getByTestId('tasks.row.ticket.epic')).toHaveText('Epic: Payments revamp');
  await expect(story.getByTestId('tasks.row.ticket.epic')).toHaveAttribute('data-color', 'green');
  await expect(story.getByTestId('tasks.row.ticket.progress')).toHaveText(
    '1 of 2 children completed (1 to do, 0 begun, 1 completed)',
  );
  await expect(row(page, seed.epic).getByRole('img', { name: 'Type: Epic' })).toBeVisible();
  await expect(row(page, seed.bug).getByRole('img', { name: 'Type: Bug' })).toBeVisible();
  await expect(row(page, seed.bug).getByRole('img', { name: 'Priority: Urgent' })).toBeVisible();
  await expect(row(page, seed.bug).getByTestId('tasks.row.ticket.status')).toHaveText('Status: To do');
  const research = row(page, seed.research);
  await expect(research.getByRole('img', { name: 'Type: Research spike' })).toHaveAttribute('data-icon', 'research');
  await expect(research.getByRole('img', { name: 'Priority: Low' })).toBeVisible();
  await expect(row(page, seed.done).getByTestId('tasks.row.ticket.status')).toHaveText('Status: Completed');
  expect(await axeViolations(page)).toEqual([]);
  expect(await layoutProblems(page)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    page.viewportSize()!.width,
  );
  await picture(page, info, '01-task-list-ticket-parts', story);

  // a key in the description is a link to the task it names; the task page names the task by its key
  await navigateInApp(page, `/o/${seed.org}/t/${seed.bug}?tab=details`);
  await expect(page.getByTestId('task.title')).toHaveText('PAY-5 Login fails on Safari');
  await picture(page, info, '02a-task-page-heading-with-key', page.getByTestId('task.title'));
  const description = page.getByTestId('task.fields.description');
  // the keys of the text are links - not the one inside the address
  await expect(description.getByTestId('work.keyref')).toHaveText(['PAY-2', 'PAY-999']);
  await expect(description).toHaveText(BUG_DESCRIPTION('PAY'));
  await picture(page, info, '02b-task-page-key-link-in-description', description);
  // a key that names no task: said beside it, inside the sentence (one period), and the link keeps the focus - also
  // while it resolves - so "Try again" is one more Enter
  const missing = description.getByTestId('work.keyref').nth(1);
  await missing.focus();
  await page.keyboard.press('Enter');
  await expect(description.getByTestId('work.keyref.state')).toHaveText('(PAY-999 names no task you can read)');
  await expect(missing).toBeFocused();
  await expect(description).toContainText('PAY-999(PAY-999 names no task you can read). Log:');
  const link = description.getByTestId('work.keyref').first();
  await link.click();
  await expect(page).toHaveURL(new RegExp(`/t/${seed.story}`));
  await expect(page.getByTestId('task.title')).toHaveText('PAY-2 Checkout page');
  expect(await axeViolations(page)).toEqual([]);
  // its history names the move into the own status by that status's name, not by its category
  await navigateInApp(page, `/o/${seed.org}/t/${seed.story}?tab=history`);
  await expect(page.getByTestId('task.history')).toContainText('→ In review');
});

test('with the switch off the existing pages are exactly as before and nothing of the parts is read', async ({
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
  // the reads of the parts (the seed's writes go through the page as well and are no read)
  const reads: string[] = [];
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname;
    if (request.method() === 'GET' && /\/issue-types|\/keys\/|\/readers?\b/.test(path)) reads.push(path);
  });
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL! });
  const user = await PageUser.open(page, ada.recoveryCode);
  const seed = await seedWork(user, ada.org);
  await openList(page, seed);

  // the rows by their titles alone: no key, no handle of the parts, no ticket part
  await expect(row(page, seed.story).getByTestId('tasks.row.title')).toHaveText('Checkout page');
  await expect(row(page, seed.bug).getByTestId('tasks.row.title')).toHaveText('Login fails on Safari');
  await expect(page.getByTestId('tasks.row.key')).toHaveCount(0);
  await expect(page.locator('[data-testid^="tasks.row.ticket."]')).toHaveCount(0);
  await expect(page.locator('[data-testid^="work."]')).toHaveCount(0);
  expect(await axeViolations(page)).toEqual([]);
  expect(await layoutProblems(page)).toEqual([]);

  // grouped by status: the groups as before, without a handle to move a row or "Move to …"
  await groupByStatus(page);
  await expect(header(page, 'todo')).toBeVisible();
  await expect(page.getByTestId('tasks.move.handle')).toHaveCount(0);
  await expect(page.getByTestId('tasks.move.menu')).toHaveCount(0);

  // the task page: the title alone, a key in the description stays plain text
  await navigateInApp(page, `/o/${seed.org}/t/${seed.bug}?tab=details`);
  await expect(page.getByTestId('task.title')).toHaveText('Login fails on Safari');
  await expect(page.getByTestId('task.fields.description')).toHaveText(BUG_DESCRIPTION('PAY'));
  await expect(page.getByTestId('work.keyref')).toHaveCount(0);
  expect(await axeViolations(page)).toEqual([]);
  // nothing of the parts was read: no own types, no key, no per-reader object
  expect(reads).toEqual([]);
});

test('a row moves between the status groups and waits for the hub, which may refuse it', async ({
  page,
  baseURL,
}, info) => {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL! });
  const user = await PageUser.open(page, ada.recoveryCode);
  const seed = await seedWork(user, ada.org);
  await openList(page, seed);
  await groupByStatus(page);
  await expect(header(page, 'todo')).toContainText('(5)');
  await expect(header(page, 'inProgress')).toContainText('(1)');
  await expect(header(page, 'completed')).toContainText('(1)');
  await picture(page, info, '03-status-groups', group(page, 'todo'));

  // by keyboard: the bug to "Completed", which the workflow allows only with a person
  const bugRow = row(page, seed.bug);
  const handle = bugRow.getByTestId('tasks.move.handle');
  await expect(handle).toHaveAccessibleName('Move PAY-5 Login fails on Safari');
  // the focus order of a row: the handle first, then the row's own controls in their order, "Move to …" among them,
  // before the focus leaves the row
  await handle.focus();
  const order: string[] = [];
  for (let step = 0; step < 12; step += 1) {
    await page.keyboard.press('Tab');
    const inRow = await bugRow.evaluate((node) => node.contains(document.activeElement));
    if (!inRow) break;
    order.push(await page.evaluate(() => document.activeElement?.getAttribute('data-testid') ?? ''));
  }
  expect(order).toContain('tasks.move.menu');
  // the focus stays with the moved row's control after every step (the focus rule of the shared drag and drop)
  const control = (status: string, task: string, id: string) =>
    group(page, status).locator(`[data-task="${task}"]`).first().getByTestId(id);
  // Escape puts it back: the handle keeps the focus
  await handle.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('tasks.move.live')).toHaveText('PAY-5 Login fails on Safari put back.');
  await expect(handle).toBeFocused();
  await page.keyboard.press('Space');
  await expect(page.getByTestId('tasks.move.live')).toHaveText('PAY-5 Login fails on Safari picked up, over To do.');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('ArrowDown');
  await expect(group(page, 'completed')).toHaveAttribute('data-drop-over', 'true');
  await picture(page, info, '04-move-by-keyboard-over-a-target', group(page, 'completed'));
  // the hub's answer waits until the test lets it go: the row holds its drop place with the pending mark
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(`**/v1/tasks/${seed.bug}/fields`, async (route) => {
    await held;
    await route.continue();
  });
  await page.keyboard.press('Enter');
  const pending = group(page, 'completed').getByTestId('tasks.move.pending');
  await expect(pending).toHaveText('Waiting for confirmation');
  await expect(group(page, 'completed').locator(`[data-task="${seed.bug}"]`).first()).toBeVisible();
  // no count changes before the hub's answer
  await expect(header(page, 'todo')).toContainText('(5)');
  await expect(header(page, 'completed')).toContainText('(1)');
  // the row was mounted anew at its drop place: its handle there has the focus, marked as waiting, not disabled
  await expect(control('completed', seed.bug, 'tasks.move.handle')).toBeFocused();
  await expect(control('completed', seed.bug, 'tasks.move.handle')).toHaveAttribute('aria-disabled', 'true');
  await picture(page, info, '05-move-pending', pending);
  // the pending mark pulses, and stands still where the system asks for reduced motion
  const dot = pending.locator('[aria-hidden="true"]').first();
  expect(await dot.evaluate((node) => getComputedStyle(node).animationName)).not.toBe('none');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  expect(await dot.evaluate((node) => getComputedStyle(node).animationName)).toBe('none');
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  release();
  // refused: back at its place with the reason in words
  const refused = page.getByTestId('tasks.move.refused');
  await expect(refused).toHaveAttribute('data-reason', 'condition');
  await expect(refused).toContainText(
    'PAY-5 Login fails on Safari was not moved to Completed: it first needs a person.',
  );
  await expect(group(page, 'todo').locator(`[data-task="${seed.bug}"]`).first()).toBeVisible();
  // in view, whole, above a phone's bottom navigation
  await expectAboveBottomNav(page, refused);
  await expect(page.getByTestId('tasks.move.live')).toHaveText(
    'PAY-5 Login fails on Safari was not moved to Completed: it first needs a person.',
  );
  // said once: the refusal is shown beside the row and said by the live region, not by an alert as well
  await expect(page.getByRole('alert')).toHaveCount(0);
  // back at its old place: the handle there has the focus
  await expect(control('todo', seed.bug, 'tasks.move.handle')).toBeFocused();
  expect(await axeViolations(page)).toEqual([]);
  await picture(page, info, '06-move-refused', refused);
  await page.unroute(`**/v1/tasks/${seed.bug}/fields`);
  await refused.getByTestId('tasks.move.refused.dismiss').click();
  await expect(refused).toHaveCount(0);
  await expect(control('todo', seed.bug, 'tasks.move.handle')).toBeFocused();

  // by the menu "Move to …": the same move, accepted - the row and the counts follow the hub's answer
  await bugRow.getByTestId('tasks.move.menu').click();
  const menu = page.getByRole('menu', { name: 'Move PAY-5 Login fails on Safari to' });
  await expect(menu.getByRole('menuitem')).toHaveText(['Begun', 'Completed']);
  await picture(page, info, '07-move-menu', menu);
  await menu.getByRole('menuitem', { name: 'Begun' }).click();
  await expect(group(page, 'inProgress').locator(`[data-task="${seed.bug}"]`).first()).toBeVisible();
  await expect(header(page, 'inProgress')).toContainText('(2)');
  await expect(header(page, 'todo')).toContainText('(4)');
  await expect(page.getByTestId('tasks.move.live')).toHaveText('PAY-5 Login fails on Safari is now in Begun.');
  await expect(row(page, seed.bug).getByTestId('tasks.row.ticket.status')).toHaveText('Status: Begun');
  // the move came from the menu: "Move to …" of the row at its new place has the focus
  await expect(control('inProgress', seed.bug, 'tasks.move.menu')).toBeFocused();

  // a failed write (the network): the row is back in "Begun" with the reason, its handle has the focus
  await page.route(`**/v1/tasks/${seed.bug}/fields`, (route) => route.abort('failed'));
  const begun = control('inProgress', seed.bug, 'tasks.move.handle');
  await begun.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('tasks.move.refused')).toHaveAttribute('data-reason', 'failed');
  await expect(control('inProgress', seed.bug, 'tasks.move.handle')).toBeFocused();
  await page.unroute(`**/v1/tasks/${seed.bug}/fields`);
  await page.getByTestId('tasks.move.refused.dismiss').click();

  // by pointer (a mouse; a finger on the phone): the open sub-task to "Begun"
  if (!info.project.name.startsWith('mobile')) {
    const source = row(page, seed.open).getByTestId('tasks.move.handle');
    await expect(page.getByTestId('tasks.move.refused')).toHaveCount(0);
    await source.scrollIntoViewIfNeeded();
    const box = (await source.boundingBox())!;
    const target = (await header(page, 'inProgress').boundingBox())!;
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(target.x + 40, target.y + target.height / 2, { steps: 8 });
    await expect(page.getByTestId('work.dnd.ghost')).toHaveText('PAY-4 Address form');
    await expect(group(page, 'inProgress')).toHaveAttribute('data-drop-over', 'true');
    await picture(page, info, '08-move-by-pointer');
    await page.mouse.up();
    await expect(group(page, 'inProgress').locator(`[data-task="${seed.open}"]`).first()).toBeVisible();
    await expect(header(page, 'inProgress')).toContainText('(3)');
    // dropped by pointer: the handle of the row at its new place has the focus
    await expect(control('inProgress', seed.open, 'tasks.move.handle')).toBeFocused();
  }
  expect(await layoutProblems(page)).toEqual([]);
});

test('a refusal kept while the person was away is in view on return, and its dismissal keeps the focus off the body', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(90_000);
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL! });
  const user = await PageUser.open(page, ada.recoveryCode);
  const seed = await seedWork(user, ada.org);
  // the list opens again without its grouping, then once grouped by status again
  for (const regroup of [false, true]) {
    await openList(page, seed);
    await groupByStatus(page);
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route(`**/v1/tasks/${seed.bug}/fields`, async (route) => {
      await held;
      await route.continue();
    });
    // by keyboard: the bug to "Completed", which the workflow allows only with a person
    const handle = group(page, 'todo').locator(`[data-task="${seed.bug}"]`).first().getByTestId('tasks.move.handle');
    await handle.focus();
    await page.keyboard.press('Space');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    await expect(group(page, 'completed').getByTestId('tasks.move.pending')).toBeVisible();
    // the person goes to the organization's home; the hub refuses meanwhile
    await navigateInApp(page, `/o/${seed.org}`);
    const answered = page.waitForResponse((response) => response.url().includes(`/v1/tasks/${seed.bug}/fields`));
    release();
    expect((await answered).status()).toBe(409);
    await page.unroute(`**/v1/tasks/${seed.bug}/fields`);
    // back on the list: the kept refusal is shown, in view above a phone's bottom navigation
    await openList(page, seed);
    // "More filters" stays open: a press on its control above the list scrolls back up to it, and the refusal follows
    // the page no longer once the person presses or scrolls
    if (regroup) await groupByStatus(page, false);
    const refused = page.getByTestId('tasks.move.refused');
    await expect(refused).toHaveAttribute('data-reason', 'condition');
    await expectAboveBottomNav(page, refused);
    // dismissed by keyboard: the row's handle (grouped by status), else the row's link has the focus - never the body
    await refused.getByTestId('tasks.move.refused.dismiss').focus();
    await page.keyboard.press('Enter');
    await expect(refused).toHaveCount(0);
    expect(await page.evaluate(() => document.activeElement === document.body)).toBe(false);
    if (regroup) {
      await expect(
        group(page, 'todo').locator(`[data-task="${seed.bug}"]`).first().getByTestId('tasks.move.handle'),
      ).toBeFocused();
    } else {
      // the row's control: its link, or on the Tasks page the title's button that shows the task in the preview (the
      // card table of the DFX Work design, #1608; `rowControl` of TaskTable.tsx)
      await expect(row(page, seed.bug).locator('a[href], [data-testid="tasks.row.select"]').first()).toBeFocused();
    }
  }
  expect(await axeViolations(page)).toEqual([]);
});

test('a move into a collapsed group keeps the focus on its header, which names the row, until the hub accepted', async ({
  page,
  baseURL,
}, info) => {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL! });
  const user = await PageUser.open(page, ada.recoveryCode);
  const seed = await seedWork(user, ada.org);
  await openList(page, seed);
  await groupByStatus(page);
  // "Begun" collapsed: its rows are hidden
  await header(page, 'inProgress').click();
  await expect(header(page, 'inProgress')).toHaveAttribute('aria-expanded', 'false');
  // the hub's answer waits until the test lets it go
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(`**/v1/tasks/${seed.bug}/fields`, async (route) => {
    await held;
    await route.continue();
  });
  // by keyboard from "To do" into "Begun": Space, ArrowDown, Enter
  const handle = group(page, 'todo').locator(`[data-task="${seed.bug}"]`).first().getByTestId('tasks.move.handle');
  await handle.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('ArrowDown');
  await expect(group(page, 'inProgress')).toHaveAttribute('data-drop-over', 'true');
  await page.keyboard.press('Enter');
  // waiting: the row is named below the collapsed header, and the header has the focus and names the row
  const waiting = group(page, 'inProgress').getByTestId('tasks.group.pending');
  await expect(waiting).toContainText('PAY-5 Login fails on Safari');
  await expect(header(page, 'inProgress')).toBeFocused();
  expect(await page.evaluate(() => document.activeElement === document.body)).toBe(false);
  const described = await header(page, 'inProgress').getAttribute('aria-describedby');
  expect(await waiting.getAttribute('id')).toBe(described);
  await picture(page, info, '09-move-into-a-collapsed-group', group(page, 'inProgress'));
  // accepted: the focus stays on the header
  release();
  await expect(page.getByTestId('tasks.move.live')).toHaveText('PAY-5 Login fails on Safari is now in Begun.');
  await expect(waiting).toHaveCount(0);
  await expect(header(page, 'inProgress')).toBeFocused();
  await expect(header(page, 'inProgress')).toContainText('(2)');
  expect(await axeViolations(page)).toEqual([]);
});

test('a sign-in directly on the notifications, the audit and a toast name a task beyond the first page by its key', async ({
  page,
  baseURL,
  newContext,
}) => {
  // two people and more than one page of tasks to seed: longer than a test's default time, also beside the other
  // projects of a run
  test.setTimeout(120_000);
  // Ada's organization with Bob; the work data, then more than one page of newer tasks (a list loads 50 at a time), so
  // no list Bob or Ada opens holds the bug's row
  const { org, ada, bob } = await team(page, newContext, baseURL!);
  const seed = await seedWork(ada.user, org);
  for (let n = 0; n < 55; n += 1) await captureTask(ada.user, org, seed.wg, { title: `Filler ${n}` });
  const log = await ada.user.log(org);
  const notify = async (text: string) => {
    const event = await boardEvent(ada.user, log, { org, wg: seed.wg, task: seed.bug }, 'whiteboard.entry', uuid7(), {
      level: 'task',
      text,
    });
    await ada.user.request('POST', '/v1/events', { events: [{ event, notify: true }] });
  };
  await notify('A first note.');
  const keyed = 'New whiteboard entry in task “PAY-5 Login fails on Safari”';

  // Bob reloads the browser directly on the notifications: a cold store, no list loaded
  await bob.page.goto(`${baseURL}/notifications`);
  await bob.page.getByTestId('login.submit').click();
  const notified = bob.page.locator('[data-testid="notifications.item"][data-kind="whiteboard.entry"]');
  await expect(notified.getByTestId('notifications.text')).toHaveText(keyed);

  // Ada reloads directly on the audit of the organization, filtered to the bug: its rows name it by its key
  await page.goto(`${baseURL}/o/${org}/audit?task=${seed.bug}`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('audit.row.task').first()).toHaveText('PAY-5 Login fails on Safari');

  // Bob on the organization's home: a live notification's toast names the task by its key
  await navigateInApp(bob.page, `/o/${org}`);
  await notify('A second note.');
  await expect(bob.page.getByTestId('bell.toast.open').first()).toHaveText(keyed);
  expect(await axeViolations(bob.page)).toEqual([]);
});

test('a member reads a notification by the key of its task, and a key she may not read says what an unknown one says', async ({
  page,
  baseURL,
  newContext,
}) => {
  // two people, a second workgroup and the work data: longer than a test's default time beside the other projects
  test.setTimeout(120_000);
  // Ada's organization with Bob, a member of its default workgroup; a task in "Private", a workgroup Bob is not in
  const { org, ada, bob } = await team(page, newContext, baseURL!);
  const seed = await seedWork(ada.user, org);
  const hiddenWg = await ada.user.createWorkgroup(org, 'Private');
  const hidden = await captureTask(ada.user, org, hiddenWg, { title: 'Secret plan' }, { topic_id: seed.topic });
  const answer = (await ada.user.request('GET', `/v1/tasks/${hidden}`)) as { task: { key: { number: number } } };
  const hiddenKey = `PAY-${answer.task.key.number}`;
  // Ada writes on the bug's whiteboard and notifies its readers
  const log = await ada.user.log(org);
  const text = `See PAY-2, ${hiddenKey} and PAY-999.`;
  const event = await boardEvent(ada.user, log, { org, wg: seed.wg, task: seed.bug }, 'whiteboard.entry', uuid7(), {
    level: 'task',
    text,
  });
  await ada.user.request('POST', '/v1/events', { events: [{ event, notify: true }] });

  // Bob's notification names the task by its key - the page pulls the names itself (a cold start on this page)
  await navigateInApp(bob.page, '/notifications');
  const notified = bob.page.locator('[data-testid="notifications.item"][data-kind="whiteboard.entry"]');
  await expect(notified.getByTestId('notifications.text')).toHaveText(
    'New whiteboard entry in task “PAY-5 Login fails on Safari”',
  );
  expect(await axeViolations(bob.page)).toEqual([]);

  // on the whiteboard every key of the topic is a link; the one of the task Bob may not read answers as one of no task
  await navigateInApp(bob.page, `/o/${org}/t/${seed.bug}?tab=whiteboard`);
  const entry = bob.page.getByTestId('whiteboard.item').filter({ hasText: 'See PAY-2' });
  const links = entry.getByTestId('work.keyref');
  // the board's list shows an entry's text only near the viewport (`Near`, its own list, outside the parts)
  await entry.scrollIntoViewIfNeeded();
  await expect(links).toHaveText(['PAY-2', hiddenKey, 'PAY-999']);
  const said = async (key: string): Promise<string> => {
    const link = entry.locator(`[data-testid="work.keyref"][data-key="${key}"]`);
    const state = link.locator('xpath=following-sibling::*[@data-testid="work.keyref.state"][1]');
    // one press: each key link is mounted once (the text shown while the Markdown loads links no key)
    await link.focus();
    await bob.page.keyboard.press('Enter');
    await expect(state).toHaveAttribute('data-state', 'not_found');
    await expect(link).toBeFocused();
    return ((await state.textContent()) ?? '').replace(key, 'KEY');
  };
  const forHidden = await said(hiddenKey);
  const forUnknown = await said('PAY-999');
  expect(forHidden).toBe('(KEY names no task you can read)');
  expect(forHidden).toBe(forUnknown);
  // nothing of the task leaks: not its title, and no page of it opened
  await expect(bob.page.getByText('Secret plan')).toHaveCount(0);
  await expect(bob.page).toHaveURL(new RegExp(`/t/${seed.bug}\\?tab=whiteboard$`));
});
