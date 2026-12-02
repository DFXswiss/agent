// Focused browser contract for the two approved task-overview presentations: the List is a framed, labelled table
// view and the Board carries only purposeful task facts. The task and its automatic agent deliberately share a name;
// the overview must not print that name twice, replace the real task with fixture data or cover its sticky preview.
import { expect } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { operation } from '../helpers/operations.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

test('the live task overview matches the list and board presentations', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  const title = 'Review the launch plan';
  await sendPrompt(page, title);
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = ((await api.request('GET', `/v1/orgs/${user.org}`)) as { default_wg: string }).default_wg;
  await api.createTasks(
    user.org,
    wg,
    Array.from({ length: 18 }, (_, index) => `Review follow-up ${index + 1}`),
  );
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/o/${user.org}/tasks`);
  await page.getByTestId('login.submit').click();

  const frame = page.getByTestId('tasks.list.frame');
  await expect(frame).toBeVisible();
  await expect(page.getByTestId('tasks.row')).toHaveCount(19);
  await expect(frame.locator('.dw-task-list-head > span')).toHaveText([
    'Title',
    'Workgroup',
    'Status',
    'Last activity',
  ]);
  const row = page.getByTestId('tasks.row').filter({ hasText: title });
  await expect(row.getByText(title, { exact: true })).toHaveCount(1);
  await expect(row.getByTestId('tasks.row.agent')).toHaveCount(0);
  await expect(row.getByTestId('tasks.row.wg')).toBeVisible();
  await expect(row.getByTestId('tasks.row.state')).toBeVisible();
  await expect(row.getByTestId('tasks.row.activity')).toBeVisible();
  await expect(row.getByTestId('tasks.row.open')).toHaveAccessibleName('Open full task');
  await expect(page.getByTestId('tasks.preview.question-heading')).toHaveCount(0);
  await expect(page.getByTestId('tasks.preview.question')).toHaveCount(0);
  expect(await layoutProblems(page)).toEqual([]);

  const maxScroll = await page.evaluate(() => document.documentElement.scrollHeight - window.innerHeight);
  expect(maxScroll).toBeGreaterThan(600);
  await page.evaluate(() => window.scrollTo(0, 600));
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThanOrEqual(600);
  const sticky = await page.locator('.dw-task-preview').evaluate((preview) => {
    const band = document.querySelector<HTMLElement>('.dw-desktop-band');
    if (band === null) return null;
    const root = getComputedStyle(document.documentElement);
    return {
      bandBottom: band.getBoundingClientRect().bottom,
      previewTop: preview.getBoundingClientRect().top,
      spacing: Number.parseFloat(root.getPropertyValue('--sp-4')),
    };
  });
  expect(sticky).not.toBeNull();
  expect(sticky!.previewTop - sticky!.bandBottom).toBeCloseTo(sticky!.spacing, 1);

  await page.getByTestId('tasks.view.board').click();
  const card = page.getByTestId('tasks.board.card').filter({ hasText: title });
  await expect(card.getByText(title, { exact: true })).toHaveCount(1);
  await expect(card.getByTestId('tasks.row.agent')).toHaveCount(0);
  await expect(card.getByTestId('tasks.row.state')).toHaveCount(0);
  await expect(card.getByTestId('tasks.row.status')).toHaveCount(0);
  await expect(card.getByTestId('tasks.row.urgency')).toHaveCount(0);
  await expect(card.getByTestId('tasks.row.open')).toHaveCount(0);
  await expect(card.getByTestId('tasks.row.wg')).toBeVisible();
  await expect(card.getByTestId('tasks.row.owner')).toBeVisible();
  await expect(card.getByTestId('tasks.row.activity')).toBeVisible();
  await expect(card.getByTestId('tasks.board.question')).toHaveCount(0);
  await expect(page.locator('[data-testid^="tasks.board.loaded."]')).toHaveCount(0);
  await card.getByTestId('tasks.board.card.title').click();
  await expect(page.getByTestId('tasks.preview.modal').getByTestId('tasks.preview.open')).toBeVisible();
  await expect(page.getByTestId('tasks.preview.modal').getByTestId('tasks.preview.question-heading')).toHaveCount(0);
  await expect(page.getByTestId('tasks.preview.modal').getByTestId('tasks.preview.question')).toHaveCount(0);
  expect(await layoutProblems(page)).toEqual([]);

  await page.getByTestId('tasks.preview.close').click();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await layoutProblems(page)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('a board card shows an already verified unresolved question without loading it per card', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!);
  const title = 'Prepare the release notes';
  const question = 'Which version should the notes cover?';
  const task = await sendPrompt(page, title);
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working']);
  await expect.poll(async () => (await mainSession(task)).state, { timeout: 20_000 }).toBe('working');
  await operation(main.session_id, 'human.question', { question }, { state: 'succeeded', result: {} });
  await walk(main.session_id, ['idle']);

  // Home owns the canonical signed read. The Board only reuses the verified text that is already in the store.
  await page.goto(`/o/${user.org}`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('attention.question')).toHaveText(question);
  await page
    .getByTestId('shell.bottom.tasks')
    .or(page.getByTestId('shell.nav.tasks'))
    .filter({ visible: true })
    .click();

  const listPreview = page.getByTestId('tasks.preview');
  await expect(listPreview.getByTestId('tasks.preview.question-heading')).toHaveText('Specific question');
  await expect(listPreview.getByTestId('tasks.preview.question')).toHaveText(question);
  await page.getByTestId('tasks.view.board').click();

  const card = page.getByTestId('tasks.board.card').filter({ hasText: title });
  await expect(card.getByTestId('tasks.board.question')).toHaveText(question);
  await card.getByTestId('tasks.board.card.title').click();
  const sheet = page.getByTestId('tasks.preview.modal');
  await expect(sheet.getByTestId('tasks.preview.state')).toHaveAttribute('data-agent', 'question');
  await expect(sheet.getByTestId('tasks.preview.created')).toBeVisible();
  await expect(sheet.getByTestId('tasks.preview.question-heading')).toHaveCount(0);
  await expect(sheet.getByTestId('tasks.preview.question')).toHaveCount(0);
  await expect(sheet.getByText(title, { exact: true })).toHaveCount(0);
});
