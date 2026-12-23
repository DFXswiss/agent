// Captured tasks (E-41, ADR-107) against the real hub, on the desktop and on the phones: "Capture task" on the task
// overview and on a workgroup's task list (title, description, person, a topic created inline, GitHub organisation
// and repository, urgency) creates a task without an agent; the rows show status, urgency, person and topic; the
// filters (status, urgency, person and topic at the hub, GitHub organisation and repository in the browser); the task
// page shows the fields, edits them, changes the status and starts the agent with the first prompt.
import { expect, type Locator, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { mainSession, TASK_PATH } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { closeMoreFilters, freshUser, openMoreFilters } from '../helpers/tasks.ts';
import { openPage } from '../helpers/nav.ts';

/**
 * Opens the overview the way a user does: the bottom bar on a phone, else the main navigation. "Tasks" is the full
 * list with the capture form and every filter.
 */
async function openTasks(page: Page): Promise<void> {
  const bottom = page.getByTestId('shell.bottom.tasks');
  if (await bottom.isVisible()) await bottom.click();
  else await openPage(page, 'tasks');
  // the full list itself since the DFX Work design (#1608): no landing page with a figure "All tasks" before it
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
}

/** The preview of the task `task`, opened by its row's title (beside the table from 1100 px of content, else its
 *  dialog; the card table of the DFX Work design, #1608). */
async function preview(page: Page, task: string): Promise<Locator> {
  await page.locator(`[data-testid="tasks.row"][data-task="${task}"]`).getByTestId('tasks.row.select').click();
  const shown = page.locator(`[data-testid="tasks.preview"][data-task="${task}"]`);
  await expect(shown).toBeVisible();
  return shown;
}

/** Closes the preview's dialog where it is one (below 1100 px of content). */
async function closePreview(page: Page): Promise<void> {
  const cancel = page.getByTestId('tasks.preview-dialog.cancel');
  if (await cancel.isVisible()) await cancel.click();
}

/** Opens the task `task` from the list: its preview's "Open task". */
async function openFromList(page: Page, task: string): Promise<void> {
  await preview(page, task);
  await page.getByTestId('tasks.preview.open').filter({ visible: true }).click();
}

/** The page 375 px wide (a small phone): no layout problem and no horizontal scroll; then the size of before. */
async function fitsAt375(page: Page): Promise<void> {
  const size = page.viewportSize()!;
  await page.setViewportSize({ width: 375, height: size.height });
  expect(await layoutProblems(page)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await page.setViewportSize(size);
}

// The rows and the task page name a task by its handle before its title (work management on in the suite's hub;
// 06-web.md section 12.3a): the invoices are the organization's first task, the launch its second.
const INVOICES = '#1 Review the invoices';
const OCTOBER = '#1 Review the invoices of October';
const LAUNCH = '#2 Plan the launch';

interface Ticket {
  readonly title: string;
  readonly description?: string;
  readonly person?: string;
  /** An existing topic's name, or `{ create }` a new one. */
  readonly topic?: string | { readonly create: string };
  readonly org?: string;
  readonly repo?: string;
  readonly urgency?: string;
}

/** Fills and sends "Capture task" on the current page; returns the new task's ID. */
async function capture(page: Page, ticket: Ticket): Promise<string> {
  await page.getByTestId('tickets.capture.open').click();
  const form = page.getByTestId('tickets.capture');
  await form.getByTestId('tickets.capture.title').fill(ticket.title);
  // without an agent (its agent starts later, by "Start agent"): the form preselects the organization's handling once
  // read, by default "One session", which starts one (ADR-1012 section 4); a to-do is the person's choice
  await form.getByTestId('tickets.capture.handling.todo').check();
  if (ticket.description !== undefined) await form.getByTestId('tickets.capture.description').fill(ticket.description);
  if (ticket.person !== undefined)
    await form.getByTestId('tickets.capture.person').selectOption({ label: ticket.person });
  if (typeof ticket.topic === 'string') {
    await form.getByTestId('tickets.capture.topic').selectOption({ label: ticket.topic });
  } else if (ticket.topic !== undefined) {
    await form.getByTestId('tickets.capture.topic').selectOption({ label: 'New topic …' });
    await form.getByTestId('tickets.capture.topic.name').fill(ticket.topic.create);
    await form.getByTestId('tickets.capture.topic.create').click();
    await expect(form.getByTestId('tickets.capture.topic.name')).toHaveCount(0);
    await expect(form.getByTestId('tickets.capture.topic').locator('option:checked')).toHaveText(ticket.topic.create);
  }
  if (ticket.repo !== undefined) await form.getByTestId('tickets.capture.github-repo').fill(ticket.repo);
  if (ticket.org !== undefined) await form.getByTestId('tickets.capture.github-org').fill(ticket.org);
  if (ticket.urgency !== undefined) await form.getByTestId('tickets.capture.urgency').selectOption(ticket.urgency);
  await form.getByTestId('tickets.capture.submit').click();
  await expect(page.getByTestId('tickets.capture.done')).toBeVisible();
  const href = (await page.getByTestId('tickets.capture.show').getAttribute('href'))!;
  return TASK_PATH.exec(href)![1]!;
}

test('captures tasks without an agent, filters them, edits one and starts its agent', async ({ page, baseURL }) => {
  test.setTimeout(150_000);
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const requested: string[] = [];
  page.on('request', (request) => requested.push(request.url()));
  await openTasks(page);

  // capture on the overview: nothing starts, the rows show the fields
  const invoices = await capture(page, {
    title: 'Review the invoices',
    description: 'Check the totals of October.',
    person: 'Ada Lovelace',
    topic: { create: 'Billing' },
    repo: 'DFXswiss/agent',
    urgency: 'high',
  });
  const launch = await capture(page, { title: 'Plan the launch', org: 'acme', urgency: 'low' });
  const rows = page.getByTestId('tasks.row');
  // the suite's hub has work management on: each row names its task by the handle before its title (the topic has no
  // keys; 06-web.md section 12.3a). The rows are the card table of the DFX Work design (#1608) - the title, the
  // workgroup, the state, the time -, the fields stand in the preview the title opens
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([LAUNCH, INVOICES]);
  const invoiceRow = rows.filter({ hasText: 'Review the invoices' });
  // the one state of the row in the five words of the design (#1608): captured, no agent (never "Idle" or "Ready")
  await expect(invoiceRow.getByTestId('tasks.row.state')).toHaveText('No agent');
  await expect(invoiceRow.getByTestId('tasks.row.ticket')).toHaveCount(0);
  const invoicePreview = await preview(page, invoices);
  await expect(invoicePreview.getByTestId('tasks.row.status')).toHaveText('To do');
  await expect(invoicePreview.getByTestId('tasks.row.urgency')).toHaveAttribute('data-urgency', 'high');
  await expect(invoicePreview.getByTestId('tasks.row.person')).toHaveText('Ada Lovelace');
  await expect(invoicePreview.getByTestId('tasks.row.topic')).toHaveText('Billing');
  await closePreview(page);
  await expect((await preview(page, launch)).getByTestId('tasks.row.topic')).not.toHaveAttribute('data-topic', /.+/);
  await closePreview(page);
  // the form, the filters and the rows fit the screen with touch targets of 44 px (06-web.md section 12)
  await page.getByTestId('tickets.capture.open').click();
  expect(await layoutProblems(page)).toEqual([]);
  await page.getByTestId('tickets.capture.cancel').click();
  await openMoreFilters(page);

  // the hub filters (status, urgency, person, topic) and the sealed ones in the browser (organisation, repository)
  await page.getByTestId('tickets.filter.urgency').selectOption('high');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([INVOICES]);
  expect(requested.some((url) => url.includes('/tasks?') && url.includes('urgency=high'))).toBe(true);
  await page.getByTestId('tickets.filter.urgency').selectOption('');
  await page.getByTestId('tickets.filter.topic').selectOption({ label: 'No topic' });
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([LAUNCH]);
  await page.getByTestId('tickets.filter.topic').selectOption({ label: 'Billing' });
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([INVOICES]);
  await page.getByTestId('tickets.filter.topic').selectOption('');
  await page.getByTestId('tickets.filter.assignee').selectOption({ label: 'Nobody' });
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([LAUNCH]);
  await page.getByTestId('tickets.filter.assignee').selectOption('');
  await page.getByTestId('tickets.filter.status').selectOption('completed');
  await expect(page.getByTestId('tasks.empty')).toContainText('No task matches the filters.');
  await page.getByTestId('tickets.filter.status').selectOption('todo');
  await expect(rows).toHaveCount(2);
  // the repository filled the organisation with its owner
  await page.getByTestId('tickets.filter.github-org').fill('dfxswiss');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([INVOICES]);
  await page.getByTestId('tickets.filter.github-org').fill('');
  await page.getByTestId('tickets.filter.github-repo').fill('acme/web');
  await expect(page.getByTestId('tasks.empty')).toBeVisible();
  // the filters set behind "More filters and counts" keep their values there - the DFX Work design has no chips (#1608)
  // - and the filter card's one "Reset" clears them all
  await expect(page.getByTestId('tickets.filter.status')).toHaveValue('todo');
  await closeMoreFilters(page);
  await expect(page.getByTestId('tasks.filter.reset')).toHaveCount(1);
  await page.getByTestId('tasks.filter.reset').click();
  await expect(page.getByTestId('tasks.filter.reset')).toHaveCount(0);
  await expect(rows).toHaveCount(2);
  await openMoreFilters(page);
  await expect(page.getByTestId('tickets.filter.github-repo')).toHaveValue('');
  await expect(page.getByTestId('tickets.filter.status')).toHaveValue('');
  await closeMoreFilters(page);

  // the task page opens on its tab "Details", in two columns while work management is on (06-web.md section 5.2e; the
  // suite's hub has it on): the status button with the agent's state beside it, the detail column (person, creator,
  // urgency, topic, GitHub), the content with the description, "Edit" and "Start agent"
  await openFromList(page, invoices);
  await expect(page).toHaveURL(new RegExp(`/t/${invoices}\\?tab=details$`));
  await expect(page.getByTestId('task.details')).toHaveAttribute('data-layout', 'columns');
  const status = page.getByTestId('task.details.status');
  // the agent's state stands in the card "Agent" since the DFX Work design (#1608), the ticket status among the facts
  const agentState = page.getByTestId('task.agent-lines').getByTestId('task.details.agent.state');
  await expect(agentState).toHaveAttribute('data-state', 'none');
  await expect(agentState).toHaveText('No agent started');
  await expect(status.getByTestId('task.status.lozenge')).toHaveText('To do');
  await expect(page.getByTestId('task.title')).toHaveText(INVOICES);
  const detail = page.getByTestId('task.detail');
  // a detail item's value (`dd`): beside its label (`dt`)
  const value = (id: string) => detail.getByTestId(id).locator('dd');
  await expect(value('task.detail.created-by')).toHaveText('Ada Lovelace');
  await expect(detail.getByTestId('task.detail.person.avatar')).toHaveText('AL');
  await expect(value('task.detail.person').locator('span').last()).toHaveText('Ada Lovelace');
  await expect(detail.getByTestId('task.detail.urgency').getByRole('img', { name: 'Priority: High' })).toBeVisible();
  await expect(value('task.detail.urgency').locator('span').last()).toHaveText('High');
  await expect(value('task.detail.topic')).toHaveText('Billing');
  await expect(value('task.detail.github-org')).toHaveText('DFXswiss');
  await expect(value('task.detail.github-repo')).toHaveText('DFXswiss/agent');
  // the charges total stands once, in the card "Activity" (06-web.md section 12.3b)
  await expect(page.getByTestId('task.details.charges.link')).toBeVisible();
  await expect(page.getByTestId('task.fields')).toHaveCount(1);
  expect(await layoutProblems(page)).toEqual([]);
  await fitsAt375(page);
  const fields = page.getByTestId('task.fields');
  // the fields panel as the content: no person, topic or GitHub field of its own (the facts have them)
  await expect(page.getByTestId('task.details.content').getByTestId('task.fields')).toHaveCount(1);
  // the status button is one fact of the card "About this task" (`task.details.status`, the DFX Work design, #1608),
  // never a second time on the page
  await expect(fields.getByTestId('task.status')).toHaveCount(1);
  await expect(status.getByTestId('task.status')).toHaveCount(1);
  for (const moved of ['person', 'topic', 'github-org', 'github-repo', 'urgency'])
    await expect(fields.getByTestId(`task.fields.${moved}`)).toHaveCount(0);
  await expect(fields.getByTestId('task.fields.description')).toHaveText('Check the totals of October.');
  await fields.getByTestId('task.fields.edit').click();
  expect(await layoutProblems(page)).toEqual([]);
  await fitsAt375(page);
  await fields.getByTestId('task.fields.form.title').fill('Review the invoices of October');
  await fields.getByTestId('task.fields.form.urgency').selectOption('urgent');
  await fields.getByTestId('task.fields.form.person').selectOption('');
  await fields.getByTestId('task.fields.save').click();
  await expect(fields.getByTestId('task.fields.form')).toHaveCount(0);
  await expect(page.getByTestId('task.title')).toHaveText(OCTOBER);
  await expect(detail.getByTestId('task.detail.urgency').getByRole('img', { name: 'Priority: Urgent' })).toBeVisible();
  await expect(value('task.detail.urgency').locator('span').last()).toHaveText('Urgent');
  await expect(value('task.detail.person')).toHaveText('Nobody');
  await expect(detail.getByTestId('task.detail.person.avatar')).toHaveCount(0);
  await expect(value('task.detail.github-repo')).toHaveText('DFXswiss/agent');
  // the status button moves through the hub (the moves of the shared drag and drop, section 5.2e)
  const lozenge = status.getByTestId('task.status.lozenge');
  const move = async (to: string) => {
    await status.getByTestId('task.status.button').click();
    await page.getByRole('menu').getByRole('menuitem', { name: to, exact: true }).click();
    await expect(lozenge).toHaveText(to);
    await expect(status.getByTestId('task.status.pending')).toHaveCount(0);
  };
  await move('Begun');

  await fields.getByTestId('task.start.open').click();
  await expect(fields.getByTestId('task.start.prompt')).toHaveValue(
    'Review the invoices of October\n\nCheck the totals of October.',
  );
  await fields.getByTestId('task.start.prompt').fill('Review the invoices of October and list every gap.');
  await fields.getByTestId('task.start.submit').click();
  await expect(fields.getByTestId('task.start')).toHaveCount(0);
  const session = await mainSession(invoices);
  expect(session.device_id).toBe(user.device);
  await expect(lozenge).toHaveText('Begun');

  // completed closes the task
  await move('Completed');
  await expect(page.getByTestId('task.state')).toHaveAttribute('data-state', 'closed');

  // the workgroup's task list captures too and shows the same fields
  await openTasks(page);
  const launchRow = rows.filter({ hasText: 'Plan the launch' });
  await expect(launchRow).toHaveAttribute('data-task', launch);
  const wg = (await launchRow.getByTestId('tasks.row.wg').getAttribute('data-wg'))!;
  await openFromList(page, launch);
  await expect(page.getByTestId('task.start')).toBeVisible();
  await expect(page.getByTestId('task.detail.github-org').locator('dd')).toHaveText('acme');
  // the workgroup's list is a link of its own: a reload unlocks again with the passkey
  await page.goto(`/o/${user.org}/w/${wg}`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('tasks.screen')).toBeVisible();
  // "New task" of the workgroup's landing page holds the composer and "Capture task"
  await page.getByTestId('tasks.new.toggle').click();
  await expect(page.getByTestId('composer.prompt')).toBeVisible();
  const notes = await capture(page, { title: 'Write the release notes', topic: 'Billing' });
  const listRows = page.getByTestId('tasks.row');
  // the landing page's rows are the card table with the preview as well (#1608): the topic stands in the preview
  await expect((await preview(page, notes)).getByTestId('tasks.row.topic')).toHaveText('Billing');
  await closePreview(page);
  // the summary of the workgroup: the hub's counters per ticket status
  await expect(page.getByTestId('tasks.summary.figure.total')).toContainText('3');
  await expect(page.getByTestId('tasks.summary.figure.completed')).toContainText('1');
  // the workgroup's full list holds the ticket status and the other ticket filters behind "More filters" of its bar
  await page.goto(`/o/${user.org}/w/${wg}/all`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('tasks.all')).toBeVisible();
  await expect(listRows).toHaveCount(3);
  await openMoreFilters(page);
  await page.locator('[data-testid="calm.filter.select"][data-key="status"]').selectOption('completed');
  await expect(listRows.getByTestId('tasks.row.title')).toHaveText([OCTOBER]);
  await closeMoreFilters(page);
  await page.getByTestId('calm.filter.reset').click();
  await expect(listRows).toHaveCount(3);
  await openMoreFilters(page);
  await expect(page).toHaveURL(/\/all\?filters=1$/);
  await expect(page.getByTestId('tickets.filter.status')).toHaveCount(0);
  await page.getByTestId('tickets.filter.urgency').selectOption('low');
  await expect(listRows.getByTestId('tasks.row.title')).toHaveText([LAUNCH]);
  await closeMoreFilters(page);
  const chip = page.locator('[data-testid="calm.filter.chip"][data-key="urgency"]');
  await expect(chip).toContainText('Low');
  await chip.click();
  await expect(listRows).toHaveCount(3);
  expect(await layoutProblems(page)).toEqual([]);
});
