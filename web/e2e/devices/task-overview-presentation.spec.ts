// Focused browser contract for the two approved task-overview presentations: the List is a framed, labelled table
// view and the Board carries only purposeful task facts. The task and its automatic agent deliberately share a name;
// the overview must not print that name twice, replace the real task with fixture data or cover its sticky preview.
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { horizontalOverflow, layoutProblems } from '../helpers/layout-checks.ts';
import { operation } from '../helpers/operations.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

interface ChevronStyle {
  appearance: string;
  backgroundImage: string;
  backgroundPosition: string;
  backgroundRepeat: string;
  backgroundSize: string;
  paddingRight: string;
}

function chevronStyle(element: Element): ChevronStyle {
  const style = getComputedStyle(element);
  return {
    appearance: style.appearance,
    backgroundImage: style.backgroundImage,
    backgroundPosition: style.backgroundPosition,
    backgroundRepeat: style.backgroundRepeat,
    backgroundSize: style.backgroundSize,
    paddingRight: style.paddingRight,
  };
}

async function taskSelectStyles(page: Page): Promise<ChevronStyle[]> {
  const selects = page.getByTestId('tasks.overview').locator('select:visible');
  const count = await selects.count();
  return Promise.all(Array.from({ length: count }, (_, index) => selects.nth(index).evaluate(chevronStyle)));
}

test('task selects keep the established chevron inset without narrow-screen overflow', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  const homeSelect = page.getByTestId('home.wg');
  await expect(homeSelect).toBeVisible();
  const homeStyle = await homeSelect.evaluate(chevronStyle);

  const longOrg = 'Internationale Kundenbetreuung und operative Abstimmung';
  const longWorkgroup = 'Cross-border Reconciliation and Regulatory Follow-up Workgroup';
  const api = await PageUser.open(page, user.recoveryCode);
  await page.goto(`/o/${user.org}/workgroups`);
  await page.getByTestId('login.submit').click();
  await page.getByTestId('workgroups.org-rename.open').click();
  await page.getByTestId('workgroups.org-rename.name').fill(longOrg);
  await page.getByTestId('workgroups.org-rename.confirm').click();
  await expect(page.getByTestId('workgroups.org-rename')).toHaveCount(0);
  await api.createWorkgroup(user.org, longWorkgroup, 'write', { assignDevices: true });

  await page.goto(`/o/${user.org}/tasks`);
  await page.getByTestId('login.submit').click();
  await page.getByTestId('tasks.filters.more').click();
  await page.getByTestId('tickets.capture.open').click();
  await expect(page.getByTestId('tasks.filter.wg').locator('option')).toHaveText([
    'All workgroups',
    longOrg,
    longWorkgroup,
  ]);
  const selects = page.getByTestId('tasks.overview').locator('select:visible');
  expect(await selects.count()).toBeGreaterThan(3);
  for (let index = 0; index < (await selects.count()); index += 1) {
    expect((await selects.nth(index).boundingBox())?.height).toBeGreaterThanOrEqual(44);
  }
  for (const style of await taskSelectStyles(page)) expect(style).toEqual(homeStyle);

  for (const width of [320, 390, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await horizontalOverflow(page)).toBeNull();
  }

  await page.getByTestId('tasks.view.board').click();
  await page.setViewportSize({ width: 390, height: 844 });
  const stage = page.getByTestId('tasks.board.stage-select');
  await expect(stage).toBeVisible();
  expect(await stage.evaluate(chevronStyle)).toEqual(homeStyle);
  await stage.selectOption('closed');
  await expect(stage).toHaveValue('closed');
  await expect(page.getByTestId('tasks.board.stage.closed')).toBeVisible();
  await stage.focus();
  await expect(stage).toBeFocused();
  expect(await horizontalOverflow(page)).toBeNull();

  await page.goto(`/o/${user.org}/tasks?situation=mine`);
  await page.getByTestId('login.submit').click();
  const situation = page.getByTestId('tasks.filter.situation');
  await expect(situation).toBeVisible();
  expect(await situation.evaluate(chevronStyle)).toEqual(homeStyle);
  expect(await horizontalOverflow(page)).toBeNull();
});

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
  await expect(row.getByTestId('tasks.row.status')).toHaveCount(0);
  await expect(row.getByTestId('tasks.row.urgency')).toHaveCount(0);
  await expect(row.getByTestId('tasks.row.open')).toHaveCount(0);
  await expect(row.getByTestId('tasks.row.wg')).toBeVisible();
  await expect(row.getByTestId('tasks.row.state')).toBeVisible();
  await expect(row.getByTestId('tasks.row.activity')).toBeVisible();
  await expect(row.getByTestId('tasks.row.activity')).not.toHaveText(/\d{2}:\d{2}:\d{2}/);
  await row.getByTestId('tasks.row.preview').click();
  const preview = page.getByTestId('tasks.preview');
  await expect(preview.getByRole('heading', { level: 2 })).toHaveText(title);
  await expect(preview.getByTestId('tasks.row.agent.name')).toHaveCount(0);
  await expect(preview.getByTestId('tasks.row.agent.handle')).toHaveText(/^#\d+$/);
  await expect(preview.getByTestId('tasks.row.status')).toBeVisible();
  await expect(preview.getByTestId('tasks.row.urgency')).toHaveText('Normal');
  await expect(preview.getByTestId('tasks.preview.open')).toHaveAccessibleName('Open full task');
  await expect(preview.getByTestId('tasks.preview.question-heading')).toHaveCount(0);
  await expect(preview.getByTestId('tasks.preview.question')).toHaveCount(0);
  expect(await layoutProblems(page)).toEqual([]);

  await expect(row.getByTestId('tasks.row.preview')).toHaveAttribute('aria-current', 'true');
  const scrolled = await page.evaluate(() => {
    const layout = document.querySelector<HTMLElement>('.dw-task-list-layout');
    const frame = document.querySelector<HTMLElement>('[data-testid="tasks.list.frame"]');
    const preview = document.querySelector<HTMLElement>('.dw-task-preview');
    const head = document.querySelector<HTMLElement>('.dw-task-list-head');
    if (layout === null || frame === null || preview === null || head === null) return null;
    const layoutStyle = getComputedStyle(layout);
    const frameStyle = getComputedStyle(frame);
    const previewStyle = getComputedStyle(preview);
    const headStyle = getComputedStyle(head);
    return {
      columns: layoutStyle.gridTemplateColumns,
      gap: layoutStyle.columnGap,
      previewWidth: preview.getBoundingClientRect().width,
      previewPosition: previewStyle.position,
      previewTop: previewStyle.top,
      previewInView: preview.getBoundingClientRect().bottom <= window.innerHeight + 1,
      frameOverflow: frameStyle.overflowY,
      frameScrolls: frame.scrollHeight - frame.clientHeight > 0,
      headPosition: headStyle.position,
    };
  });
  expect(scrolled).not.toBeNull();
  expect(scrolled!.columns).toMatch(/360px$/);
  expect(scrolled!.gap).toBe('24px');
  expect(scrolled!.previewWidth).toBeCloseTo(360, 0);
  expect(scrolled!.previewPosition).toBe('sticky');
  expect(scrolled!.previewTop).toBe('0px');
  expect(scrolled!.previewInView).toBe(true);
  expect(scrolled!.frameOverflow).toBe('auto');
  expect(scrolled!.frameScrolls).toBe(true);
  expect(scrolled!.headPosition).toBe('sticky');

  await page.setViewportSize({ width: 800, height: 900 });
  const opener = page.getByTestId('tasks.row.preview').first();
  await expect(opener).toHaveAttribute('aria-haspopup', 'dialog');
  await opener.click();
  const dialog = page.getByTestId('tasks.preview.modal');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByTestId('tasks.preview.close')).toHaveAccessibleName('Close preview');
  await dialog.getByTestId('tasks.preview.close').click();
  await expect(page.getByTestId('tasks.preview.modal')).toHaveCount(0);
  await expect(opener).toBeFocused();
  await page.setViewportSize({ width: 1440, height: 900 });

  await page.getByTestId('tasks.view.board').click();
  await expect(page.getByTestId('tasks.filter')).toHaveCount(0);
  await expect(page.locator('.dw-board-stage > header h2')).toHaveText([
    'Needs a decision',
    'Running',
    'No agent',
    'Closed',
  ]);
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
  await expect(card.getByTestId('tasks.row.activity')).not.toHaveText(/\d{2}:\d{2}[.,]\d{3}/);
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

  await expect(page.getByTestId('tasks.filter')).toHaveCount(0);
  const card = page.getByTestId('tasks.board.card').filter({ hasText: title });
  await expect(card.getByTestId('tasks.board.question')).toHaveText(question);
  await expect(card.getByTestId('tasks.row.owner')).toHaveCount(0);
  await expect(card.getByTestId('tasks.row.activity')).toBeVisible();
  await expect(card.getByTestId('tasks.row.activity')).not.toHaveText(/\d{2}:\d{2}[.,]\d{3}/);
  await card.getByTestId('tasks.board.card.title').click();
  const sheet = page.getByTestId('tasks.preview.modal');
  await expect(sheet.getByTestId('tasks.preview.state')).toHaveAttribute('data-agent', 'question');
  await expect(sheet.getByTestId('tasks.preview.created')).toBeVisible();
  await expect(sheet.getByRole('heading', { level: 2 })).toHaveText(title);
  await expect(sheet.getByTestId('tasks.preview.question-heading')).toHaveText('Specific question');
  await expect(sheet.getByTestId('tasks.preview.question')).toHaveText(question);
});

test('a closed list row shows the closed stage and the done phrase', async ({ page, baseURL }) => {
  await freshUser(page, baseURL!);
  const title = 'Close the finished task';
  await sendPrompt(page, title);
  // Ticket status "completed" closes the task, the same control as devices/tickets.spec.ts.
  await page.getByTestId('task.fields.status').selectOption('completed');
  await expect(page.getByTestId('task.state')).toHaveAttribute('data-state', 'closed');

  await page
    .getByTestId('shell.bottom.tasks')
    .or(page.getByTestId('shell.nav.tasks'))
    .filter({ visible: true })
    .click();
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
  await page.getByTestId('tasks.filter').selectOption('closed');
  const row = page.getByTestId('tasks.row').filter({ hasText: title });
  await expect(row.getByTestId('tasks.row.state')).toHaveAttribute('data-stage', 'closed');
  await expect(row.getByTestId('tasks.row.activity')).toHaveText(/^(Done at|Done on)/);
});
