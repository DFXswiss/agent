// Jira-like tickets (ADR-455) against the real hub, on the desktop and on the phones: the fields of a topic defined
// on the task page ("ID" unique text, "Dringlichkeit" 1-10, "Aktiv" yes/no), their values edited per field and in
// "Capture task" (a unique value another task holds is refused), the organization's labels on a task and as a
// dashboard filter, a link between two tasks shown on both, the history of a task (captured, fields, labels, links),
// and the table view of the dashboard reproducing the list "ID, Repo, Name, Dringlichkeit, Zuständig, Status, Aktiv"
// (columns chosen and moved, sorted, filtered, a cell edited, grouped by status), saved as a shared view and applied
// again after a reload, and the list grouped by topic in one click.
// A second test: an integer, a date, a single-choice and a unique text field (its uniqueness checked on request), their
// range filters (one cleared in the list's active filters), a custom cell edited inline and a read-only cell, the
// grouping by label, by person and by the single-choice field (the group without a value last), a column made wider
// and dragged wider by its edge, kept in a private view (saved, changed and saved again, renamed, applied after a
// reload, deleted), a link removed
// again, an option archived (the value stays with its hint), and the history's status change, link and unlink.
// On a phone the table scrolls sideways inside its frame, never the page.
import { expect, type Locator, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { TASK_PATH } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { navigateInApp } from '../helpers/navigate.ts';
import { closeMoreFilters, freshUser, openMoreFilters } from '../helpers/tasks.ts';
import { openPage } from '../helpers/nav.ts';

/** Opens the dashboard the way a user does: the bottom bar on a phone, else the main navigation. */
async function openTasks(page: Page): Promise<void> {
  const bottom = page.getByTestId('shell.bottom.tasks');
  if (await bottom.isVisible()) await bottom.click();
  // the main navigation shows Tasks as a page of its category (ADR-642)
  else await openPage(page, 'tasks');
  // "Tasks" is the full list, the dashboard, since the DFX Work design (#1608): no landing page with a figure "All
  // tasks" before it
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
}

/** Runs `step` with "More filters and counts" open, where the grouping stands since the DFX Work design (#1608). */
async function inMoreFilters(page: Page, step: () => Promise<void>): Promise<void> {
  const shown = await page.getByTestId('tasks.group.by').isVisible();
  if (!shown) await openMoreFilters(page);
  await step();
  if (!shown) await closeMoreFilters(page);
}

/** No layout problem and no horizontal scroll of the page. */
async function fits(page: Page): Promise<void> {
  expect(await layoutProblems(page)).toEqual([]);
  const width = page.viewportSize()!.width;
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
}

/** Captures a task on the dashboard; returns its ID. */
async function capture(
  page: Page,
  title: string,
  options: { readonly topic?: string | { readonly create: string }; readonly repo?: string } = {},
  custom: (form: Locator) => Promise<void> = async () => undefined,
): Promise<string> {
  await page.getByTestId('tickets.capture.open').click();
  const form = page.getByTestId('tickets.capture');
  await form.getByTestId('tickets.capture.title').fill(title);
  // a to-do: the form preselects the organization's handling once read, and the default is "One session", which starts
  // an agent (ADR-1012 section 4, 06-web.md "The dialog New task"); these tasks are captured to-dos, so say so
  await form.getByTestId('tickets.capture.handling.todo').check();
  if (typeof options.topic === 'string') {
    await form.getByTestId('tickets.capture.topic').selectOption({ label: options.topic });
  } else if (options.topic !== undefined) {
    await form.getByTestId('tickets.capture.topic').selectOption({ label: 'New topic …' });
    await form.getByTestId('tickets.capture.topic.name').fill(options.topic.create);
    await form.getByTestId('tickets.capture.topic.create').click();
    await expect(form.getByTestId('tickets.capture.topic.name')).toHaveCount(0);
  }
  if (options.repo !== undefined) await form.getByTestId('tickets.capture.github-repo').fill(options.repo);
  await custom(form);
  await form.getByTestId('tickets.capture.submit').click();
  await expect(page.getByTestId('tickets.capture.done')).toBeVisible();
  const href = (await page.getByTestId('tickets.capture.show').getAttribute('href'))!;
  return TASK_PATH.exec(href)![1]!;
}

/** The saved view of the views Picker named `text` exactly. */
const view = (page: Page, text: string) =>
  page.getByTestId('views.option').filter({ hasText: new RegExp(`^${text.replace(/[()]/g, '\\$&')}$`) });
/** The applied saved view. */
const applied = (page: Page) => page.getByTestId('views.applied');

/** The custom field `name` of the task page's panel. */
const field = (page: Page, name: string) => page.getByTestId('task.custom.field').filter({ hasText: name });

/** Sets a custom field on the task page. */
async function setField(page: Page, name: string, set: (input: Locator) => Promise<void>): Promise<void> {
  const line = field(page, name);
  await line.getByTestId('task.custom.edit').click();
  await set(line.getByTestId('task.custom.input'));
  await line.getByTestId('task.custom.save').click();
  await expect(line.getByTestId('task.custom.input')).toHaveCount(0);
}

test('defines fields, labels and links, shows the history and the table of the list, saves a view', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(300_000);
  await freshUser(page, baseURL!);
  await openTasks(page);

  // a task in the new topic "Security"; its page defines the topic's fields
  const keys = await capture(page, 'Rotate the keys', { topic: { create: 'Security' }, repo: 'acme/vault' });
  await page.getByTestId('tickets.capture.show').click();
  await expect(page).toHaveURL(new RegExp(`/t/${keys}`));
  await page.getByTestId('task.tabs.details').click();
  const custom = page.getByTestId('task.custom');
  await expect(custom.getByTestId('task.custom.empty')).toBeVisible();
  await custom.getByTestId('task.custom.define').click();
  const dialog = page.getByTestId('fields.dialog');
  // the modal dialog of the screens (focus trapped inside, labelled by its title)
  await expect(page.getByRole('dialog', { name: 'Fields of the topic Security' })).toHaveAttribute(
    'aria-modal',
    'true',
  );
  for (const [name, type] of [
    ['ID', 'text'],
    ['Dringlichkeit', 'integer'],
    ['Aktiv', 'bool'],
  ] as const) {
    await dialog.getByTestId('fields.new.name').fill(name);
    await dialog.getByTestId('fields.new.type').selectOption(type);
    await dialog.getByTestId('fields.new.add').click();
  }
  const fieldsOf = dialog.getByTestId('fields.field');
  await fieldsOf.nth(0).getByTestId('fields.field.unique').check();
  await fieldsOf.nth(1).getByTestId('fields.field.min').fill('1');
  await fieldsOf.nth(1).getByTestId('fields.field.max').fill('10');
  await fits(page);
  await dialog.getByTestId('fields.save').click();
  await expect(dialog).toHaveCount(0);

  // the values, one field at a time; a number outside 1-10 is refused
  await setField(page, 'ID', (input) => input.fill('SEC-001'));
  await field(page, 'Dringlichkeit').getByTestId('task.custom.edit').click();
  await field(page, 'Dringlichkeit').getByTestId('task.custom.input').fill('12');
  await field(page, 'Dringlichkeit').getByTestId('task.custom.save').click();
  await expect(field(page, 'Dringlichkeit').getByTestId('task.custom.error')).toHaveAttribute(
    'data-code',
    'request_invalid',
  );
  await field(page, 'Dringlichkeit').getByTestId('task.custom.cancel').click();
  await setField(page, 'Dringlichkeit', (input) => input.fill('7'));
  await setField(page, 'Aktiv', async (input) => {
    await input.selectOption('true');
  });
  await expect(field(page, 'ID').getByTestId('task.custom.value')).toHaveText('SEC-001');
  await expect(field(page, 'Dringlichkeit').getByTestId('task.custom.value')).toHaveText('7');
  await expect(field(page, 'Aktiv').getByTestId('task.custom.value')).toHaveText('Yes');

  // a label of the organization on the task: "Manage labels" in the dialog "Labels" creates it, "Add" puts it on
  await page.getByTestId('task.labels.edit').click();
  await page.getByTestId('task.labels.manage').click();
  const labels = page.getByTestId('labels.dialog');
  await expect(page.getByRole('dialog', { name: 'Labels' })).toHaveAttribute('aria-modal', 'true');
  await labels.getByTestId('labels.new.name').fill('Backend');
  await labels.getByTestId('labels.new.color').selectOption('blue');
  await labels.getByTestId('labels.new.save').click();
  await expect(labels.getByTestId('labels.item.name')).toHaveValue('Backend');
  await labels.getByTestId('labels.close').click();
  await page.getByTestId('task.labels.edit').click();
  await page.getByTestId('task.labels.offered').getByTestId('task.labels.add').click();
  await expect(page.getByTestId('task.labels.current')).toHaveText(/Backend/);
  await page.getByTestId('task.labels.save').click();
  await expect(page.getByTestId('task.labels.chips.chip')).toHaveText(['Backend']);
  await fits(page);

  // a second task: its unique ID is checked against the topic before the capture
  await openTasks(page);
  const fill = (id: string) => async (form: Locator) => {
    const custom = form.getByTestId('tickets.capture.field');
    await expect(custom).toHaveCount(3);
    await custom.nth(0).getByTestId('tickets.capture.field.input').fill(id);
    await custom.nth(1).getByTestId('tickets.capture.field.input').fill('3');
    await custom.nth(2).getByTestId('tickets.capture.field.input').selectOption('false');
  };
  await page.getByTestId('tickets.capture.open').click();
  let form = page.getByTestId('tickets.capture');
  await form.getByTestId('tickets.capture.title').fill('Audit the logs');
  await form.getByTestId('tickets.capture.topic').selectOption({ label: 'Security' });
  await fill('sec-001 ')(form);
  await form.getByTestId('tickets.capture.submit').click();
  await expect(form.getByTestId('tickets.capture.error')).toHaveAttribute('data-code', 'duplicate');
  await form.getByTestId('tickets.capture.cancel').click();
  const logs = await capture(page, 'Audit the logs', { topic: 'Security', repo: 'acme/logs' }, fill('SEC-002'));
  form = page.getByTestId('tickets.capture');
  await expect(form).toHaveCount(0);

  // a link: "Audit the logs" blocks "Rotate the keys", shown on both tasks
  await page.getByTestId('tickets.capture.show').click();
  await page.getByTestId('task.tabs.details').click();
  await page.getByTestId('task.links.open').click();
  await page.getByTestId('task.links.kind').selectOption('blocks');
  await page.getByTestId('task.links.search').fill('Rotate');
  await page.getByTestId('task.links.candidate').filter({ hasText: 'Rotate the keys' }).click();
  await expect(page.getByTestId('task.links.item')).toHaveAttribute('data-side', 'blocks');
  await expect(page.getByTestId('task.links.item')).toHaveAttribute('data-task', keys);
  await page.getByTestId('task.links.other').click();
  await expect(page).toHaveURL(new RegExp(`/t/${keys}`));
  await page.getByTestId('task.tabs.details').click();
  await expect(page.getByTestId('task.links.item')).toHaveAttribute('data-side', 'blocked-by');
  await expect(page.getByTestId('task.links.item')).toHaveAttribute('data-task', logs);

  // the history of "Rotate the keys": captured, the fields, the label and the link, newest first, by the person: the
  // tab shows the ten newest entries, the full list every one
  await page.getByTestId('task.tabs.history').click();
  await expect(page.getByTestId('task.history.entry').first()).toBeVisible();
  await navigateInApp(page, `${new URL(page.url()).pathname}/history`);
  const history = page.getByTestId('task.history.page.rows').getByTestId('task.history.entry');
  const captured = history.filter({ hasText: 'Captured the task' });
  await expect(captured).toHaveAttribute('data-field', /^captured /);
  await expect(page.getByTestId('task.history.what').filter({ hasText: 'ID: – → SEC-001' })).toHaveCount(1);
  await expect(page.getByTestId('task.history.what').filter({ hasText: 'Labels: – → Backend' })).toHaveCount(1);
  await expect(page.locator('[data-testid="task.history.entry"][data-field="linked"]')).toHaveCount(1);
  await expect(captured.getByTestId('task.history.who')).toHaveText('Ada Lovelace');
  await fits(page);

  // the dashboard filters by label
  await openTasks(page);
  await openMoreFilters(page);
  const rows = page.getByTestId('tasks.row');
  const labelFilter = page.getByTestId('tasks.filter.label');
  const backend = page.getByTestId('tasks.filter.label.picker.option').and(page.getByLabel('Backend'));
  await labelFilter.click();
  await backend.check();
  // by its handle before its title (work management on in the suite's hub; the topic "Security" has no keys started,
  // 06-web.md section 12.3a): the organization's first task
  await expect(rows.getByTestId('tasks.row.title')).toHaveText(['#1 Rotate the keys']);
  // the chosen label stands in the address by its ID (the list's state, ADR-796 C4), and leaves it with the filter
  await expect(page).toHaveURL(/[?&]labels=[0-9a-f-]{36}(&|$)/);
  await backend.uncheck();
  await expect(page).not.toHaveURL(/[?&]labels=/);
  await labelFilter.click();

  // the table of the list: ID, Repo, Name, Dringlichkeit, Zuständig, Status, Aktiv
  await page.getByTestId('tickets.filter.topic').selectOption({ label: 'Security' });
  await closeMoreFilters(page);
  await page.getByTestId('tasks.mode.table').click();
  await expect(page.getByTestId('table')).toBeVisible();
  await page.getByTestId('table.columns').click();
  // a built-in column by its ID: since the DFX Work design (#1608) the column "Ticket status" (`status`) stands beside
  // the page's own column "Status" of the task's state (`STATE_COLUMN` of TableView.tsx, always after the title, never
  // chosen), so a name no longer tells them apart
  const byColumn = (column: string) => page.locator(`[data-testid="table.columns.item"][data-column="${column}"]`);
  const item = (name: string) => page.getByTestId('table.columns.item').filter({ hasText: name });
  // the columns stand ten at a time: a name typed into the search brings the others
  const find = (name: string) => page.getByTestId('table.columns.picker.search').fill(name);
  for (const column of ['number', 'urgency']) {
    await byColumn(column).getByTestId('table.columns.toggle').uncheck();
  }
  await find('Last activity');
  await byColumn('activity').getByTestId('table.columns.toggle').uncheck();
  await find('');
  await byColumn('github_repo').getByTestId('table.columns.toggle').check();
  for (const name of ['ID', 'Dringlichkeit', 'Aktiv']) {
    await find(name);
    await item(name).getByTestId('table.columns.toggle').check();
  }
  // now: Title, Ticket status, Person, Repository, ID, Dringlichkeit, Aktiv → move into the order of the list
  await find('ID');
  for (let step = 0; step < 4; step += 1) await item('ID').getByTestId('table.columns.left').click();
  await find('');
  for (let step = 0; step < 3; step += 1) await byColumn('github_repo').getByTestId('table.columns.left').click();
  await find('Dringlichkeit');
  for (let step = 0; step < 2; step += 1) await item('Dringlichkeit').getByTestId('table.columns.left').click();
  await find('');
  await byColumn('status').getByTestId('table.columns.right').click();
  // the column names of the list: Repo, Name, Zuständig (kept in the view)
  await byColumn('github_repo').getByTestId('table.columns.title').fill('Repo');
  await byColumn('title').getByTestId('table.columns.title').fill('Name');
  await byColumn('assignee').getByTestId('table.columns.title').fill('Zuständig');
  await page.getByTestId('table.columns').click();
  const headers = page.getByTestId('table.header');
  await expect(headers).toHaveText([
    'ID',
    'Repo',
    'Name',
    'Status',
    'Dringlichkeit',
    'Zuständig',
    'Ticket status',
    'Aktiv',
  ]);
  const table = page.getByTestId('table.row');
  await expect(table).toHaveCount(2);
  // sort by Dringlichkeit ascending, then descending
  const sortBy = (name: string) => headers.filter({ hasText: name }).getByTestId('table.sort').click();
  await sortBy('Dringlichkeit');
  await expect(table.first()).toHaveAttribute('data-task', logs);
  await sortBy('Dringlichkeit');
  await expect(table.first()).toHaveAttribute('data-task', keys);
  // filter Aktiv: yes
  const active = page.locator('[data-testid^="table.filter.field:"]').last();
  await active.selectOption('yes');
  await expect(table).toHaveCount(1);
  await expect(table.first()).toHaveAttribute('data-task', keys);
  await active.selectOption('');
  await expect(table).toHaveCount(2);
  // a cell edited inline: the status of "Audit the logs"
  const logsRow = page.locator(`[data-testid="table.row"][data-task="${logs}"]`);
  const status = logsRow.locator('[data-testid="table.cell"][data-column="status"]');
  await status.getByTestId('table.edit.open').click();
  await status.getByTestId('table.edit.input').selectOption('inProgress');
  await status.getByTestId('table.edit.save').click();
  await expect(status.getByTestId('table.value')).toHaveText('Begun');
  await expect(logsRow.locator('[data-column="github_repo"]').getByTestId('table.value')).toHaveText('acme/logs');
  await fits(page);

  // grouped by status (ADR-455 section 5a): one body per group, a group collapses and expands again
  await inMoreFilters(page, () =>
    page
      .getByTestId('tasks.group.by')
      .selectOption('status')
      .then(() => undefined),
  );
  const groups = page.getByTestId('tasks.group.header');
  await expect(groups).toHaveText(['▾To do (1)', '▾Begun (1)']);
  await groups.first().click();
  await expect(groups.first()).toHaveAttribute('aria-expanded', 'false');
  await expect(table).toHaveCount(1);
  await expect(table.first()).toHaveAttribute('data-task', logs);
  await groups.first().click();
  await expect(table).toHaveCount(2);
  await fits(page);

  // saved as a shared view, applied again after a reload (kept on the hub, not in the browser); the saved views stand
  // behind "More filters and counts" (the DFX Work design, #1608)
  await openMoreFilters(page);
  await page.getByTestId('views.save-as').click();
  await page.getByTestId('views.name').fill('Security list');
  await page.getByTestId('views.shared').check();
  await page.getByTestId('views.submit').click();
  await expect(applied(page)).toHaveText('Applied view: Security list (shared)');
  // opened anew without the view in the address: chosen from the views kept on the hub
  await page.goto(new URL(page.url()).pathname);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
  await expect(page.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'list');
  await openMoreFilters(page);
  await view(page, 'Security list (shared)').click();
  await expect(page.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table');
  // the view kept the column names and the order too: Dringlichkeit descending
  await expect(page.getByTestId('table.header')).toHaveText([
    'ID',
    'Repo',
    'Name',
    'Status',
    'Dringlichkeit',
    'Zuständig',
    'Ticket status',
    'Aktiv',
  ]);
  // the order as the head's state (the shared arrow of the design is an icon, #1608)
  await expect(page.locator('[data-testid="table.header"][aria-sort="descending"]')).toHaveText('Dringlichkeit');
  await expect(page.getByTestId('table.row')).toHaveCount(2);
  // and the grouping
  await inMoreFilters(page, () => expect(page.getByTestId('tasks.group.by')).toHaveValue('status'));
  await expect(page.getByTestId('table.group')).toHaveCount(2);
  // the frame scrolls sideways when the columns are wider than the screen, the page never does
  await fits(page);

  // the list grouped by topic in one click: the security tasks stand apart from every other task
  await page.getByTestId('tasks.mode.list').click();
  await openMoreFilters(page);
  await page.getByTestId('tickets.filter.topic').selectOption('');
  await closeMoreFilters(page);
  await inMoreFilters(page, () => page.getByTestId('tasks.group.topic').click());
  await expect(page.getByTestId('tasks.group.header').first()).toHaveText('▾Security (2)');
  await expect(page.getByTestId('tasks.group.section').first().getByTestId('tasks.row')).toHaveCount(2);
  await fits(page);
});

test('edits custom cells, filters a range and a date, groups by label and person, keeps a private view', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(300_000);
  await freshUser(page, baseURL!);
  await openTasks(page);

  // the topic "Ops" with an integer and a date field, one task with a label
  const patch = await capture(page, 'Patch the server', { topic: { create: 'Ops' } });
  await page.getByTestId('tickets.capture.show').click();
  await page.getByTestId('task.tabs.details').click();
  await page.getByTestId('task.custom.define').click();
  const dialog = page.getByTestId('fields.dialog');
  for (const [name, type] of [
    ['Points', 'integer'],
    ['Due', 'date'],
    ['Phase', 'single'],
    ['Key', 'text'],
  ] as const) {
    await dialog.getByTestId('fields.new.name').fill(name);
    await dialog.getByTestId('fields.new.type').selectOption(type);
    await dialog.getByTestId('fields.new.add').click();
  }
  await dialog.getByTestId('fields.field').nth(3).getByTestId('fields.field.unique').check();
  // the options of the single-choice field
  const phase = dialog.getByTestId('fields.field').nth(2);
  for (const option of ['Plan', 'Build']) {
    await phase.getByTestId('fields.option.new').fill(option);
    await phase.getByTestId('fields.option.add').click();
  }
  await expect(phase.getByTestId('fields.option.label').nth(0)).toHaveValue('Plan');
  await expect(phase.getByTestId('fields.option.label').nth(1)).toHaveValue('Build');
  await dialog.getByTestId('fields.save').click();
  await expect(dialog).toHaveCount(0);
  await setField(page, 'Points', (input) => input.fill('5'));
  await setField(page, 'Due', (input) => input.fill('2026-12-24'));
  await setField(page, 'Phase', async (input) => {
    await input.selectOption({ label: 'Plan' });
  });
  await expect(field(page, 'Phase').getByTestId('task.custom.value')).toHaveText('Plan');
  // a unique value checked against the topic on request ("Check uniqueness")
  await setField(page, 'Key', (input) => input.fill('OPS-1'));
  await field(page, 'Key').getByTestId('task.custom.check').click();
  await expect(field(page, 'Key').getByTestId('task.custom.checked')).toHaveText(
    'No other task of the topic holds this value.',
  );
  await page.getByTestId('task.labels.edit').click();
  await page.getByTestId('task.labels.manage').click();
  const labels = page.getByTestId('labels.dialog');
  await labels.getByTestId('labels.new.name').fill('Infra');
  await labels.getByTestId('labels.new.save').click();
  await expect(labels.getByTestId('labels.item.name')).toHaveValue('Infra');
  await labels.getByTestId('labels.close').click();
  await page.getByTestId('task.labels.edit').click();
  await page.getByTestId('task.labels.offered').getByTestId('task.labels.add').click();
  await page.getByTestId('task.labels.save').click();
  await expect(page.getByTestId('task.labels.chips.chip')).toHaveText(['Infra']);

  // a second task of the topic, its values given in "Capture task"
  await openTasks(page);
  const runbook = await capture(page, 'Write the runbook', { topic: 'Ops' }, async (form) => {
    const custom = form.getByTestId('tickets.capture.field');
    await expect(custom).toHaveCount(4);
    await custom.nth(0).getByTestId('tickets.capture.field.input').fill('2');
    await custom.nth(1).getByTestId('tickets.capture.field.input').fill('2027-01-15');
  });

  // the table of the topic with both fields and the creation time
  await openMoreFilters(page);
  await page.getByTestId('tickets.filter.topic').selectOption({ label: 'Ops' });
  await closeMoreFilters(page);
  await page.getByTestId('tasks.mode.table').click();
  await page.getByTestId('table.columns').click();
  const item = (name: string) => page.getByTestId('table.columns.item').filter({ hasText: name });
  // the columns stand ten at a time: a name typed into the search brings the others
  const find = (name: string) => page.getByTestId('table.columns.picker.search').fill(name);
  for (const name of ['Points', 'Due', 'Created']) {
    await find(name);
    await item(name).getByTestId('table.columns.toggle').check();
  }
  await page.getByTestId('table.columns').click();
  const table = page.getByTestId('table.row');
  await expect(table).toHaveCount(2);
  const rowOf = (task: string) => page.locator(`[data-testid="table.row"][data-task="${task}"]`);
  const cellOf = (task: string, column: string) =>
    rowOf(task).locator(`[data-testid="table.cell"][data-column${column.endsWith(':') ? '^' : ''}="${column}"]`);

  // an integer range and a date range filter the opened values
  const min = page.locator('[data-testid^="table.filter.field:"][data-testid$=".min"]');
  await min.nth(0).fill('3');
  await expect(table).toHaveCount(1);
  await expect(table.first()).toHaveAttribute('data-task', patch);
  // the list keeps the table's filter, named above it, and clears it there
  await page.getByTestId('tasks.mode.list').click();
  // (the DFX Work design has no chips, #1608: the topic stays chosen in its field behind "More filters and counts", the
  // range of the field, which has no field of its own in the list, is named in words above it; a click removes it)
  await openMoreFilters(page);
  await expect(page.getByTestId('tickets.filter.topic').locator('option:checked')).toHaveText('Ops');
  await closeMoreFilters(page);
  const activeFilters = page.locator('[data-testid="tasks.filter.active"][data-key^="field:"]');
  await expect(activeFilters).toHaveCount(1);
  await expect(activeFilters).toContainText('Points');
  await expect(page.getByTestId('tasks.row')).toHaveCount(1);
  await activeFilters.click();
  await expect(activeFilters).toHaveCount(0);
  await expect(page.getByTestId('tasks.row')).toHaveCount(2);
  await page.getByTestId('tasks.mode.table').click();
  await expect(min.nth(0)).toHaveValue('');
  await expect(table).toHaveCount(2);
  await min.nth(1).fill('2027-01-01');
  await expect(table).toHaveCount(1);
  await expect(table.first()).toHaveAttribute('data-task', runbook);
  await min.nth(1).fill('');
  await expect(table).toHaveCount(2);

  // a custom cell edited inline; the creation time is read-only
  const points = cellOf(runbook, 'field:').first();
  await points.getByTestId('table.edit.open').click();
  await points.getByTestId('table.edit.input').fill('4');
  await points.getByTestId('table.edit.save').click();
  await expect(points.getByTestId('table.value')).toHaveText('4');
  await expect(cellOf(runbook, 'created').getByTestId('table.edit.open')).toHaveCount(0);
  // captured moments ago: a relative time without milliseconds (ADR-796 C7); a click on it shows the exact local date
  // and time to the minute beside it (the date of the locale, for example 12/07/2026 or 07.12.2026, then the time)
  const created = cellOf(runbook, 'created').getByTestId('table.value');
  await expect(created.getByTestId('table.value.toggle')).toHaveText(/^(now|\d+ min ago)$/);
  await expect(created.getByTestId('table.value.exact')).toBeHidden();
  await created.getByTestId('table.value.toggle').click();
  await expect(created.getByTestId('table.value.exact')).toHaveText(/^\d{1,4}[./-]\d{1,2}[./-]\d{1,4},? \d{2}:\d{2}$/);
  await created.getByTestId('table.value.toggle').click();
  await expect(created.getByTestId('table.value.exact')).toBeHidden();
  // the status of "Patch the server" and its person, for the history and the grouping
  const status = cellOf(patch, 'status');
  await status.getByTestId('table.edit.open').click();
  await status.getByTestId('table.edit.input').selectOption('inProgress');
  await status.getByTestId('table.edit.save').click();
  await expect(status.getByTestId('table.value')).toHaveText('Begun');
  const person = cellOf(patch, 'assignee');
  await person.getByTestId('table.edit.open').click();
  await person.getByTestId('table.edit.input').selectOption({ label: 'Ada Lovelace' });
  await person.getByTestId('table.edit.save').click();
  await expect(person.getByTestId('table.value')).toHaveText('Ada Lovelace');

  // on a phone the table scrolls sideways inside its frame, the page never does
  const frame = page.getByTestId('table.frame');
  if (page.viewportSize()!.width < 640) {
    const scrolled = await frame.evaluate((node) => {
      node.scrollLeft = 120;
      return { left: node.scrollLeft, wider: node.scrollWidth > node.clientWidth };
    });
    expect(scrolled.wider).toBe(true);
    expect(scrolled.left).toBeGreaterThan(0);
  }
  await fits(page);

  // grouped by label and by person: the group without a value comes last. A further page (50 rows) and the
  // move of the window (past 200 rows) need more tasks than can be captured here in minutes: the unit tests of
  // `TableView` and of the grouping cover them
  const groups = page.getByTestId('tasks.group.header');
  // (the grouping stands in "More filters and counts", kept open meanwhile)
  await openMoreFilters(page);
  await page.getByTestId('tasks.group.by').selectOption('labels');
  await expect(groups).toHaveText(['▾Infra (1)', '▾No label (1)']);
  await page.getByTestId('tasks.group.by').selectOption('assignee');
  await expect(groups).toHaveText(['▾Ada Lovelace (1)', '▾No person (1)']);
  // by the single-choice field of the topic filter: its option, then the task without a value
  await page.getByTestId('tasks.group.by').selectOption({ label: 'Phase' });
  await expect(groups).toHaveText(['▾Plan (1)', '▾No value (1)']);
  await expect(page.getByTestId('table.group').first().getByTestId('table.row')).toHaveAttribute('data-task', patch);
  await page.getByTestId('tasks.group.by').selectOption('');
  await closeMoreFilters(page);

  // a column made wider is kept in a private view: saved, renamed, applied again after a reload, deleted
  const grid = page.locator('[data-testid="table.grid"] col');
  const pointsColumn = page.locator('[data-testid="table.header"][data-column^="field:"]').first();
  const pointsIndex = await page
    .getByTestId('table.header')
    .evaluateAll((nodes) => nodes.findIndex((node) => node.getAttribute('data-column')!.startsWith('field:')));
  await expect(pointsColumn).toHaveText('Points');
  await page.getByTestId('table.columns').click();
  await find('Points');
  await item('Points').getByTestId('table.columns.wider').click();
  await item('Points').getByTestId('table.columns.wider').click();
  await page.getByTestId('table.columns').click();
  await expect(grid.nth(pointsIndex)).toHaveAttribute('style', 'width: 240px;');
  // the saved views stand behind "More filters and counts" (the DFX Work design, #1608)
  await openMoreFilters(page);
  const chosen = applied(page);
  await page.getByTestId('views.save-as').click();
  await page.getByTestId('views.name').fill('Mine');
  await expect(page.getByTestId('views.shared')).not.toBeChecked();
  await page.getByTestId('views.submit').click();
  await expect(chosen).toHaveText('Applied view: Mine');
  // the column dragged 40 pixels wider by its edge, the change saved into the applied view
  const handle = pointsColumn.getByTestId('table.resize');
  // in the middle of the screen: at its lower end a phone's bottom bar covers the edge, and the mouse does not scroll on
  await handle.evaluate((node) => node.scrollIntoView({ block: 'center', inline: 'nearest' }));
  const edge = (await handle.boundingBox())!;
  await page.mouse.move(edge.x + edge.width / 2, edge.y + edge.height / 2);
  await page.mouse.down();
  await page.mouse.move(edge.x + edge.width / 2 + 40, edge.y + edge.height / 2, { steps: 4 });
  await page.mouse.up();
  await expect(grid.nth(pointsIndex)).toHaveAttribute('style', 'width: 280px;');
  await page.getByTestId('views.save').click();
  await expect(chosen).toHaveText('Applied view: Mine');
  await page.getByTestId('views.rename').click();
  await page.getByTestId('views.name').fill('Ops board');
  await page.getByTestId('views.submit').click();
  await expect(chosen).toHaveText('Applied view: Ops board');
  // a reload keeps the view in the address (`?view=`) and applies it again
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
  await openMoreFilters(page);
  await expect(chosen).toHaveText('Applied view: Ops board');
  await expect(page.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table');
  await expect(grid.nth(pointsIndex)).toHaveAttribute('style', 'width: 280px;');
  await expect(table).toHaveCount(2);
  await page.getByTestId('views.delete').click();
  await page.getByTestId('views.delete.yes').click();
  await expect(view(page, 'Ops board')).toHaveCount(0);
  await expect(page.getByTestId('views.none')).toHaveAttribute('aria-pressed', 'true');

  // a link, then the history of "Patch the server": the status from old to new and the link
  await cellOf(runbook, 'title').getByTestId('table.value').click();
  await expect(page).toHaveURL(new RegExp(`/t/${runbook}`));
  await page.getByTestId('task.tabs.details').click();
  await page.getByTestId('task.links.open').click();
  await page.getByTestId('task.links.kind').selectOption('blocks');
  await page.getByTestId('task.links.search').fill('Patch');
  await page.getByTestId('task.links.candidate').filter({ hasText: 'Patch the server' }).click();
  await expect(page.getByTestId('task.links.item')).toHaveAttribute('data-task', patch);
  await page.getByTestId('task.links.other').click();
  await expect(page).toHaveURL(new RegExp(`/t/${patch}`));
  // the link removed again on the other task
  await page.getByTestId('task.tabs.details').click();
  await expect(page.getByTestId('task.links.item')).toHaveAttribute('data-side', 'blocked-by');
  await page.getByTestId('task.links.remove').click();
  await expect(page.getByTestId('task.links.empty')).toBeVisible();
  await expect(page.getByTestId('task.links.item')).toHaveCount(0);
  // an option archived: the value the task holds stays shown, with the hint
  await page.getByTestId('task.custom.define').click();
  // the fields in their order (Points, Due, Phase): the name is an input's value, no text to filter by
  const phaseField = page.getByTestId('fields.dialog').getByTestId('fields.field').nth(2);
  await expect(phaseField.getByTestId('fields.field.name')).toHaveValue('Phase');
  await expect(page.getByTestId('fields.loading')).toHaveCount(0);
  await phaseField.getByTestId('fields.option').first().getByTestId('fields.option.archive').click();
  await page.getByTestId('fields.save').click();
  await expect(page.getByTestId('fields.dialog')).toHaveCount(0);
  await expect(field(page, 'Phase').getByTestId('task.custom.value')).toHaveText('Plan');
  await expect(field(page, 'Phase').getByTestId('task.custom.hint')).toHaveAttribute('data-hint', 'archived-option');
  await expect(field(page, 'Phase').getByTestId('task.custom.hint')).toHaveText('archived option');
  // the history: the status, the link added and removed, the label
  await page.getByTestId('task.tabs.history').click();
  await expect(page.getByTestId('task.history.entry').first()).toBeVisible();
  await navigateInApp(page, `${new URL(page.url()).pathname}/history`);
  const what = page.getByTestId('task.history.what');
  await expect(what.filter({ hasText: 'Ticket status: To do → Begun' })).toHaveCount(1);
  await expect(what.filter({ hasText: 'Added the link: is blocked by' })).toHaveCount(1);
  await expect(what.filter({ hasText: 'Removed the link: is blocked by' })).toHaveCount(1);
  await expect(page.locator('[data-testid="task.history.entry"][data-field="unlinked"]')).toHaveCount(1);
  await expect(what.filter({ hasText: 'Labels: – → Infra' })).toHaveCount(1);
  await fits(page);
});
