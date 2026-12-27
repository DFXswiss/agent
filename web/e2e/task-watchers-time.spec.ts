// Watchers, notifications, mentions and time tracking on the task page (ADR-906 sections 9 and 10; work package WM-17)
// against the suite's test hub, which runs with every feature on (`scripts/hub_test_server.py`), on the desktop and
// both phones, with the data of the hub's own routes (`helpers/work.ts`, `seedTaskPage`).
// - Watch and stop watching by keyboard: pending until the hub answers, the hub's state after it, said each time (also
//   for a repeated identical action), the focus on the button.
// - Log time, correct a log and void a log: a voided and a replaced log stay in the list, marked, and count nowhere;
//   the figures are the hub's. The estimates change through the hub. Every form closes with Escape and gives the focus
//   back to its opener.
// - A mention: the picker offers the people who read the workgroup, inserts the mention, the hub tells the person, and
//   the person's bell says it; a preference switched off is the hub's stored value.
// - Add a watcher in an organization of 13 people: the landing view lists nobody to choose; the picker opens on request
//   by keyboard, closes by Escape and "Cancel", and after an addition with the focus on its opener.
// - A failed read is said as a failure, never as "nothing there"; the switch off shows nothing of it and reads nothing.
//
// With `DESIGN_ACCEPTANCE=<dir>` the tests also take the pictures of the design acceptance (rule 8 of
// work-management-work-packages.md) in the light and the dark theme into that directory.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Locator, Page, TestInfo } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { addReader, team } from './helpers/whiteboard.ts';
import { seedTaskPage, type TaskPageSeed } from './helpers/work.ts';

test.describe.configure({ timeout: 150_000 });

const SHOTS = process.env.DESIGN_ACCEPTANCE ?? '';

/** The pictures of the design acceptance: the viewport with `part` in it, light and dark, named by the device. */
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

const focused = (page: Page): Promise<string> =>
  page.evaluate(() =>
    document.activeElement === document.body ? 'body' : (document.activeElement?.getAttribute('data-testid') ?? ''),
  );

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

test('watch and stop watching through the hub by keyboard, said every time', async ({ page, baseURL }, info) => {
  const { seed } = await setUp(page, baseURL!);
  await openTask(page, seed, seed.bug);
  const toggle = page.getByTestId('task.watchers.toggle');
  // the creator watches from the start (WM-16a); the label names what the button does, with no pressed state beside it
  await expect(toggle).toHaveAccessibleName('Stop watching');
  await expect(toggle).not.toHaveAttribute('aria-pressed');
  await expect(page.getByTestId('task.watchers.count')).toHaveText('Watchers: 1');
  await picture(page, info, '01-watchers', page.getByTestId('task.watchers'));

  // held at the hub: pending, the state unchanged, the focus on the button
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(`**/v1/tasks/${seed.bug}/watch`, async (route) => {
    await held;
    await route.continue();
  });
  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('task.watchers.pending')).toBeVisible();
  await expect(toggle).toHaveAccessibleName('Stop watching');
  await picture(page, info, '02-watch-pending', page.getByTestId('task.watchers'));
  release();
  await expect(toggle).toHaveAccessibleName('Watch');
  await expect(page.getByTestId('task.watchers.count')).toHaveText('Nobody watches this task.');
  await expect(page.getByTestId('task.watchers.live')).toHaveText(/You no longer watch PAY-5 Login fails on Safari\./);
  expect(await focused(page)).toBe('task.watchers.toggle');
  await page.unroute(`**/v1/tasks/${seed.bug}/watch`);

  // the reader is read again (through the client's throttle): the button keeps its state, its place and the focus,
  // marked pending, and takes no second change until the hub's reader is there
  const settled = () => expect(page.getByTestId('task.watchers.pending')).toHaveCount(0, { timeout: 15_000 });
  await settled();
  expect(await focused(page)).toBe('task.watchers.toggle');
  // watch again, stop again: the same sentence is said again (a new round of the live region)
  await page.keyboard.press('Enter');
  await expect(toggle).toHaveAccessibleName('Stop watching');
  await settled();
  await page.keyboard.press('Enter');
  await expect(toggle).toHaveAccessibleName('Watch');
  await settled();
  await expect(page.getByTestId('task.watchers.live').locator('span')).toHaveText(
    'You no longer watch PAY-5 Login fails on Safari.',
  );

  // a refusal of the hub in words, the state unchanged, the focus kept
  await page.route(`**/v1/tasks/${seed.bug}/watch`, (route) =>
    route.fulfill({ status: 403, json: { error: { code: 'forbidden', message: 'forbidden' } } }),
  );
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('task.watchers.refused')).toBeVisible();
  await expect(toggle).toHaveAccessibleName('Watch');
  expect(await focused(page)).toBe('task.watchers.toggle');
  await picture(page, info, '03-watch-refused', page.getByTestId('task.watchers'));
  await page.unroute(`**/v1/tasks/${seed.bug}/watch`);
  expect(await axeViolations(page)).toEqual([]);
  // the full list of the watchers, its own address
  await navigateInApp(page, `/o/${seed.org}/t/${seed.bug}/watchers`);
  await expect(page.getByTestId('task.watchers.page.title')).toHaveText('Watchers of PAY-5 Login fails on Safari');
  expect(await axeViolations(page)).toEqual([]);
  await picture(page, info, '04-watchers-full-list');
});

test('log time, correct and void a log, set the estimates: the figures are the hub, nothing is removed', async ({
  page,
  baseURL,
}, info) => {
  const { seed } = await setUp(page, baseURL!);
  await openTask(page, seed, seed.bug);
  const time = page.getByTestId('task.time');
  await expect(time.getByTestId('task.time.logs.empty')).toBeVisible();

  // the estimates: 1d original, 6h remaining
  await time.getByTestId('task.time.estimate.open').focus();
  await page.keyboard.press('Enter');
  expect(await focused(page)).toBe('task.time.estimate.original');
  await page.keyboard.type('1d');
  await time.getByTestId('task.time.estimate.remaining').fill('6h');
  await picture(page, info, '05-estimates-form', time.getByTestId('task.time.estimate.form'));
  await time.getByTestId('task.time.estimate.save').click();
  await expect(time.getByTestId('task.time.original')).toContainText('1d');
  await expect(time.getByTestId('task.time.remaining')).toContainText('6h');
  await expect.poll(() => focused(page)).toBe('task.time.estimate.open');

  // Escape closes the form of a log and gives the focus back to its opener
  await time.getByTestId('task.time.log.open').focus();
  await page.keyboard.press('Enter');
  expect(await focused(page)).toBe('task.time.log.form.duration');
  await page.keyboard.press('Escape');
  await expect.poll(() => focused(page)).toBe('task.time.log.open');

  // a log of 1h 30m with a sealed note lowers the remaining estimate (auto)
  await page.keyboard.press('Enter');
  await page.keyboard.type('1h 30m');
  await time.getByTestId('task.time.log.form.note').fill('Reproduced on Safari 18');
  await picture(page, info, '06-log-form', time.getByTestId('task.time.log.form'));
  await time.getByTestId('task.time.log.form.save').click();
  await expect(time.getByTestId('task.time.spent')).toContainText('1h 30m');
  await expect(time.getByTestId('task.time.remaining')).toContainText('4h 30m');
  const item = time.getByTestId('task.time.log.item');
  await expect(item).toHaveCount(1);
  await expect(item.getByTestId('task.time.log.note')).toHaveText('Reproduced on Safari 18');
  await expect(page.getByTestId('task.time.log.live')).toHaveText(/1h 30m logged on PAY-5 Login fails on Safari\./);
  await expect.poll(() => focused(page)).toBe('task.time.log.open');
  // the note went to the hub sealed: no request carries it in the clear
  const clear: string[] = [];
  page.on('request', (request) => {
    if ((request.postData() ?? '').includes('Safari 18')) clear.push(request.url());
  });

  // a correction: a new log replaces the old one, which stays, marked as replaced
  await item.getByTestId('task.time.log.menu.more').click();
  await item.getByTestId('task.time.log.correct').click();
  // the correction starts from the log and its note
  await expect(time.getByTestId('task.time.correct.form.note')).toHaveValue('Reproduced on Safari 18');
  await time.getByTestId('task.time.correct.form.duration').fill('2h');
  await time.getByTestId('task.time.correct.form.save').click();
  await expect(time.getByTestId('task.time.log.item')).toHaveCount(2);
  await expect(time.locator('[data-testid="task.time.log.item"][data-state="replaced"]')).toHaveCount(1);
  await expect(time.getByTestId('task.time.spent')).toContainText('2h');

  // a void, by keyboard: the row's menu, "Void" last and in red, then the confirmation; the log stays, marked as
  // voided, and counts nowhere
  const live = time.locator('[data-testid="task.time.log.item"][data-state="live"]');
  await live.getByTestId('task.time.log.menu.more').focus();
  await page.keyboard.press('Enter');
  await page.keyboard.press('End');
  expect(await focused(page)).toBe('task.time.log.void');
  await page.keyboard.press('Enter');
  const dialog = page.getByTestId('task.time.void');
  await expect(dialog.getByTestId('task.time.void.question')).toContainText('This cannot be undone.');
  await picture(page, info, '14-void-confirm', dialog);
  await dialog.getByTestId('task.time.void.confirm').click();
  await expect(time.locator('[data-testid="task.time.log.item"][data-state="voided"]')).toHaveCount(1);
  await expect(time.getByTestId('task.time.log.item')).toHaveCount(2);
  await expect(time.getByTestId('task.time.spent')).toContainText('0m');
  await expect.poll(() => focused(page)).toBe('task.time.log.item');
  expect(clear).toEqual([]);
  expect(await axeViolations(page)).toEqual([]);
  await picture(page, info, '07-time-with-logs', time);
  // the full list of the work logs, its own address: the replaced and the voided log stay, marked
  await navigateInApp(page, `/o/${seed.org}/t/${seed.bug}/worklogs`);
  await expect(page.getByTestId('task.worklogs.item')).toHaveCount(2);
  expect(await axeViolations(page)).toEqual([]);
  await picture(page, info, '08-worklogs-full-list');
});

test('a failed read of the logs and the watchers is said as a failure, never as nothing there', async ({
  page,
  baseURL,
}, info) => {
  const { seed } = await setUp(page, baseURL!);
  await page.route(`**/v1/tasks/${seed.bug}/worklogs?*`, (route) => route.abort());
  await page.route(`**/v1/tasks/${seed.bug}/watchers?*`, (route) => route.abort());
  await openTask(page, seed, seed.bug);
  await expect(page.getByTestId('task.time.logs.failed')).toBeVisible();
  await expect(page.getByTestId('task.time.logs.empty')).toHaveCount(0);
  await expect(page.getByTestId('task.watchers.failed')).toBeVisible();
  await expect(page.getByTestId('task.watchers.count')).toHaveCount(0);
  await picture(page, info, '09-failed-reads', page.getByTestId('task.time'));
  await page.unroute(`**/v1/tasks/${seed.bug}/worklogs?*`);
  await page.unroute(`**/v1/tasks/${seed.bug}/watchers?*`);
  await page.getByTestId('task.time.logs.retry').click();
  await expect(page.getByTestId('task.time.logs.empty')).toBeVisible();
  await page.getByTestId('task.watchers.retry').click();
  await expect(page.getByTestId('task.watchers.count')).toHaveText('Watchers: 1');
});

test('a mention tells the person, whose bell says it; a preference switched off is the hub stored value', async ({
  page,
  baseURL,
  newContext,
}, info) => {
  const { org, ada, bob } = await team(page, newContext, baseURL!);
  const seed = await seedTaskPage(ada.user, org);
  await navigateInApp(page, `/o/${org}/t/${seed.bug}?tab=chat`);
  const prompt = page.getByTestId('chat.composer.prompt');
  await prompt.fill('Please look at this, ');
  await page.getByTestId('chat.mention.open').click();
  expect(await focused(page)).toBe('chat.mention.search');
  await page.keyboard.type('Bob');
  await expect(page.getByTestId('chat.mention.person')).toHaveText(['Bob Member']);
  // the picker stands whole in the viewport, on a phone as on a desktop
  const box = (await page.getByTestId('chat.mention.panel').boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width);
  await picture(page, info, '10-mention-picker', page.getByTestId('chat.mention.panel'));
  await page.keyboard.press('Enter');
  await expect(prompt).toHaveValue(new RegExp(`@\\[Bob Member\\]\\(user:${bob.user.userId}\\)`));
  expect(await focused(page)).toBe('chat.composer.prompt');
  await page.getByTestId('chat.composer.send').click();
  await expect(page.getByTestId('chat.mention.mentioned')).toHaveText('Mentioned: Bob Member.');
  await expect(page.getByTestId('chat.mention.inline').first()).toHaveText('@Bob Member');
  await picture(page, info, '11-mention-sent', page.getByTestId('chat.composer'));

  // Bob's bell names the mention; Bob switches the mentions off, the hub keeps the choice
  await navigateInApp(bob.page, '/notifications');
  await expect(bob.page.getByTestId('notifications.text').first()).toHaveText(
    /Ada Admin mentioned you in task “PAY-5 Login fails on Safari”/,
  );
  await picture(bob.page, info, '12-notification');
  await navigateInApp(bob.page, '/settings/preferences');
  const mentioned = bob.page.getByTestId('settings.work-notifications.mentioned.switch');
  await expect(mentioned).toHaveAttribute('aria-checked', 'true');
  await picture(bob.page, info, '13-preferences', bob.page.getByTestId('settings.work-notifications.switches'));
  await mentioned.focus();
  await bob.page.keyboard.press('Enter');
  await expect(mentioned).toHaveAttribute('aria-checked', 'false');
  expect(await focused(bob.page)).toBe('settings.work-notifications.mentioned.switch');
  await bob.page.reload();
  await bob.page.getByTestId('login.submit').click();
  await expect(bob.page.getByTestId('settings.work-notifications.mentioned.switch')).toHaveAttribute(
    'aria-checked',
    'false',
  );
});

/** Eleven more people beside Ada and Bob (13 in the organization): names no other name contains. */
const READERS = ['Cleo', 'Dana', 'Emil', 'Finn', 'Gina', 'Hugo', 'Ines', 'Jona', 'Kira', 'Lars', 'Mira'];

test('add a watcher in an organization of 13 people: the picker opens on request, by keyboard, and closes', async ({
  page,
  baseURL,
  newContext,
}, info) => {
  // thirteen people onboard one after the other
  test.setTimeout(600_000);
  const { org, ada } = await team(page, newContext, baseURL!);
  for (const name of READERS) {
    const reader = await addReader(page, newContext, baseURL!, org, `${name} Reader`);
    await reader.page.context().close();
  }
  const seed = await seedTaskPage(ada.user, org);
  await openTask(page, seed, seed.bug);
  // the landing view lists nobody to choose (calm pages C3/C6): the button "Add a watcher" only
  const opener = page.getByTestId('task.watchers.add.open');
  await expect(opener).toHaveText('Add a watcher');
  await expect(opener).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByTestId('task.watchers.add.person.choice')).toHaveCount(0);
  await picture(page, info, '15-add-watcher-closed', page.getByTestId('task.watchers'));
  // opened by keyboard: ten of the twelve people who read the workgroup (Ada, the writer, left out), the search focused
  await opener.focus();
  await page.keyboard.press('Enter');
  const choices = page.getByTestId('task.watchers.add.person.choice');
  await expect(choices).toHaveCount(10);
  await expect(page.getByTestId('task.watchers.add.person.more')).toContainText('Showing 10 of 12');
  expect(await focused(page)).toBe('task.watchers.add.person.search');
  expect(await axeViolations(page)).toEqual([]);
  await picture(page, info, '16-add-watcher-open', page.getByTestId('task.watchers.add.panel'));
  // Escape closes it, the opener takes the focus
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('task.watchers.add.panel')).toHaveCount(0);
  expect(await focused(page)).toBe('task.watchers.add.open');
  // open, search the last one by name, choose, add: the picker closes, the opener keeps the focus, the addition is said
  await page.keyboard.press('Enter');
  await expect(choices).toHaveCount(10);
  await expect(page.getByTestId('task.watchers.add.person').getByText('Mira Reader')).toHaveCount(0);
  await page.keyboard.type('mira');
  await expect(choices).toHaveCount(1);
  await page.getByTestId('task.watchers.add.person').getByText('Mira Reader').click();
  await page.getByTestId('task.watchers.add.submit').click();
  await expect(page.getByTestId('task.watchers.add.live')).toHaveText(
    /Mira Reader now watches PAY-5 Login fails on Safari\./,
  );
  await expect(page.getByTestId('task.watchers.add.panel')).toHaveCount(0);
  expect(await focused(page)).toBe('task.watchers.add.open');
  await expect(page.getByTestId('task.watchers.count')).toHaveText('Watchers: 2');
  // Cancel closes it as well
  await page.keyboard.press('Enter');
  await page.getByTestId('task.watchers.add.cancel').click();
  await expect(page.getByTestId('task.watchers.add.panel')).toHaveCount(0);
  expect(await focused(page)).toBe('task.watchers.add.open');
});

test('with the switch off the task page and the preferences show nothing of it and read nothing new', async ({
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
    if (/\/(watchers|worklogs|watch|mentions)(\?|$)/.test(new URL(request.url()).pathname + '?'))
      reads.push(request.url());
  });
  const { seed } = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/t/${seed.bug}?tab=details`);
  await expect(page.getByTestId('task.details')).toBeVisible();
  await expect(page.locator('[data-testid^="task.watchers"]')).toHaveCount(0);
  await expect(page.locator('[data-testid^="task.time"]')).toHaveCount(0);
  await navigateInApp(page, `/o/${seed.org}/t/${seed.bug}/worklogs`);
  await expect(page.getByTestId('notfound.title')).toHaveText('Page not found');
  await navigateInApp(page, '/settings/preferences');
  await expect(page.getByTestId('settings.language.select')).toBeVisible();
  await expect(page.locator('[data-testid^="settings.work-notifications"]')).toHaveCount(0);
  // the chat's prompt: no mention picker, and a written mention form is plain text that tells nobody
  await navigateInApp(page, `/o/${seed.org}/t/${seed.bug}?tab=chat`);
  await expect(page.getByTestId('chat.composer.prompt')).toBeVisible();
  await expect(page.locator('[data-testid^="chat.mention"]')).toHaveCount(0);
  expect(reads).toEqual([]);
});
