// The task dashboard (ADR-108) against the real hub, on the desktop and on the phones: one click from Home and
// from the menu; the tasks of two organizations of the user in one list with "organization · workgroup"; the counters
// of the start page's hub situations, then per status and urgency behind "More filters" (a click filters, a
// second click clears; the hub counts); the filters by
// organization, person (Zuständig), urgency (Prio) and status; the order "most urgent first" and the title search.
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { closeMoreFilters, freshUser, openMoreFilters } from '../helpers/tasks.ts';
import { openSituations } from '../helpers/home.ts';
import { openPage } from '../helpers/nav.ts';

/**
 * Opens the dashboard from the menu: the bottom bar on a phone, else the main navigation. The entry "Tasks" is the
 * calm landing page (ADR-796); its figure "All tasks" leads to the full list, which is the dashboard.
 */
async function openTasks(page: Page): Promise<void> {
  const bottom = page.getByTestId('shell.bottom.tasks');
  if (await bottom.isVisible()) await bottom.click();
  else await openPage(page, 'tasks');
  await expect(page.getByTestId('tasks.landing')).toBeVisible();
  await page.getByTestId('tasks.summary.link.total').click();
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
}

/** Captures a task without an agent on the dashboard (E-41). */
async function capture(page: Page, title: string, fields: { person?: string; urgency?: string } = {}): Promise<void> {
  await page.getByTestId('tickets.capture.open').click();
  const form = page.getByTestId('tickets.capture');
  await form.getByTestId('tickets.capture.title').fill(title);
  // without an agent: the form preselects the organization's handling once read, and the default is "One session",
  // which starts an agent (ADR-1012 section 4, 06-web.md "The dialog New task"); a to-do is the person's choice
  await form.getByTestId('tickets.capture.handling.todo').check();
  if (fields.person !== undefined) {
    await form.getByTestId('tickets.capture.person').selectOption({ label: fields.person });
  }
  if (fields.urgency !== undefined) await form.getByTestId('tickets.capture.urgency').selectOption(fields.urgency);
  await form.getByTestId('tickets.capture.submit').click();
  await expect(page.getByTestId('tickets.capture.done')).toBeVisible();
}

const count = (page: Page, id: string) => page.getByTestId(`dashboard.count.${id}`);

// The rows' titles: the suite's hub has work management on, so each row names its task by the handle `#<number>`
// before the title (no topic with keys; 06-web.md section 12.3a, "The part that names a task"; WM-06). The numbers
// count per organization: the user's organization captures "Fix the payments" (#1) and "Weekly report" (#2), Acme
// AG "Write the docs" (#1); the refused captures before them create no task.
const PAYMENTS = '#1 Fix the payments';
const REPORT = '#2 Weekly report';
const DOCS = '#1 Write the docs';

test('the dashboard lists, counts, filters and sorts the tasks of every organization', async ({ page, baseURL }) => {
  test.setTimeout(150_000);
  const user = await freshUser(page, baseURL!);

  // from Home: the situations (their sub-page, "Situations") link the dashboard
  await openSituations(page);
  await expect(page.getByTestId('home.dashboard')).toBeVisible();
  await page.getByTestId('home.dashboard').click();
  await expect(page.getByTestId('tasks.landing')).toBeVisible();
  await expect(page.getByTestId('tasks.landing.title')).toBeVisible();
  // "Capture task" of the landing page opens the capture form of the full list (`?capture=1`)
  await page.getByTestId('tasks.landing.capture').click();
  await expect(page).toHaveURL(/\/tasks\/all\?capture=1$/);
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
  await expect(page.getByTestId('tasks.overview.title')).toHaveText('All tasks');
  // a refused capture says why (E-41): a field that is no GitHub login, then a hub that cannot be reached
  const form = page.getByTestId('tickets.capture');
  await form.getByTestId('tickets.capture.title').fill('Not captured');
  await form.getByTestId('tickets.capture.github-org').fill('-bad');
  await form.getByTestId('tickets.capture.submit').click();
  await expect(form.getByTestId('tickets.capture.error')).toHaveAttribute('data-code', 'request_invalid');
  await form.getByTestId('tickets.capture.github-org').fill('');
  await page.route('**/v1/tasks', (route) => route.abort());
  await form.getByTestId('tickets.capture.submit').click();
  await expect(form.getByTestId('tickets.capture.error')).not.toHaveAttribute('data-code', 'request_invalid');
  await page.unroute('**/v1/tasks');
  await form.getByTestId('tickets.capture.cancel').click();
  await capture(page, 'Fix the payments', { urgency: 'urgent', person: 'Ada Lovelace' });
  await capture(page, 'Weekly report');

  // a second organization with a task of its own
  await page.getByTestId('org-switcher.current').click();
  await page.getByTestId('org-switcher.create.open').click();
  await page.getByTestId('org-switcher.create.name').fill('Acme AG');
  await page.getByTestId('org-switcher.create.confirm').click();
  await expect(page.getByTestId('org-switcher.current')).toHaveText('Acme AG');
  const acme = /\/o\/([0-9a-f-]{36})$/.exec(page.url())![1]!;
  await openTasks(page);
  await capture(page, 'Write the docs', { urgency: 'high' });
  await openMoreFilters(page);

  // both organizations in one list, newest activity first, with their place
  const rows = page.getByTestId('tasks.row');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([DOCS, REPORT, PAYMENTS]);
  await expect(rows.first().getByTestId('tasks.row.wg')).toContainText('Acme AG · ');
  // the counters of both organizations
  await expect(count(page, 'status.todo')).toHaveAttribute('data-count', '3');
  await expect(count(page, 'status.inProgress')).toHaveAttribute('data-count', '0');
  await expect(count(page, 'urgency.urgent')).toHaveAttribute('data-count', '1');
  await expect(count(page, 'urgency.high')).toHaveAttribute('data-count', '1');
  await expect(count(page, 'urgency.normal')).toHaveAttribute('data-count', '1');
  await expect(page.getByTestId('dashboard.counts.total')).toHaveText('Tasks: 3');
  // the start page's tiles of the open tasks (HOT-53, 06-web.md section 4.0): captured and never started, so nobody
  // started an agent on any of them - "No agent started" (`done/unstarted`), not "Result ready"
  await expect(count(page, 'overview.todo')).toHaveAttribute('data-count', '3');
  await expect(count(page, 'overview.result')).toHaveAttribute('data-count', '0');
  await expect(count(page, 'overview.working')).toHaveAttribute('data-count', '0');
  await expect(count(page, 'overview.answer')).toHaveAttribute('data-count', '0');
  await count(page, 'overview.todo').click();
  await expect(rows).toHaveCount(3);
  await expect(page.getByTestId('tickets.filter.overview')).toHaveValue('todo');
  await count(page, 'overview.working').click();
  await expect(page.getByTestId('tasks.empty')).toContainText('No task matches the filters.');
  await count(page, 'overview.working').click();
  await expect(rows).toHaveCount(3);
  // the counters, filters and rows fit the screen with touch targets of 44 px (06-web.md section 12)
  expect(await layoutProblems(page)).toEqual([]);

  // a click on a counter filters, a second click clears
  await count(page, 'urgency.urgent').click();
  await expect(count(page, 'urgency.urgent')).toHaveAttribute('aria-pressed', 'true');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([PAYMENTS]);
  await expect(page.getByTestId('tickets.filter.urgency')).toHaveValue('urgent');
  // the status counters count under the urgency filter
  await expect(count(page, 'status.todo')).toHaveAttribute('data-count', '1');
  await count(page, 'urgency.urgent').click();
  await expect(rows).toHaveCount(3);
  await count(page, 'status.completed').click();
  await expect(page.getByTestId('tasks.empty')).toContainText('No task matches the filters.');
  await count(page, 'status.completed').click();
  await expect(rows).toHaveCount(3);

  // the person (Zuständig)
  await page.getByTestId('tickets.filter.assignee').selectOption({ label: 'Ada Lovelace' });
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([PAYMENTS]);
  await expect(count(page, 'status.todo')).toHaveAttribute('data-count', '1');
  await page.getByTestId('tickets.filter.assignee').selectOption('');

  // one organization
  await page.getByTestId('tasks.filter.org').selectOption(acme);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([DOCS]);
  await expect(page.getByTestId('dashboard.counts.total')).toHaveText('Tasks: 1');
  await page.getByTestId('tasks.filter.org').selectOption(user.org);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([REPORT, PAYMENTS]);
  await page.getByTestId('tasks.filter.org').selectOption('');
  await closeMoreFilters(page);

  // most urgent first, and the title search
  await page.getByTestId('tasks.overview.sort').selectOption('urgency');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([PAYMENTS, DOCS, REPORT]);
  await page.getByTestId('calm.filter.search').fill('REPORT');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([REPORT]);
  await page.getByTestId('calm.filter.search').fill('');
  await openMoreFilters(page);
  await page.getByTestId('tickets.filter.status').selectOption('todo');
  await expect(rows).toHaveCount(3);

  // a changed status moves the counters (the row frame reaches the dashboard)
  await page.getByTestId('tickets.filter.status').selectOption('');
  await closeMoreFilters(page);
  // the row's link, as a person taps it: a row below the fold renders its content (`content-visibility: auto`) only
  // once scrolled into view, and a click on the bare row before that follows no link (the views, grouping and labels
  // controls of ADR-455 put this row below the fold of a phone)
  await rows.filter({ hasText: 'Weekly report' }).getByRole('link').first().click();
  // the task's fields are in the header of every tab but "Claude Code", the first one (KONZEPT E-43)
  await page.getByTestId('task.tabs.chat').click();
  // with work management on (the suite's hub has every feature on) the status is the status button with the hub's
  // moves, not a select (06-web.md section 5.2e, WM-08): "Begun" is the default status of the category inProgress
  await page.getByTestId('task.status.button').click();
  await page.getByRole('menuitem', { name: 'Begun' }).click();
  await expect(page.getByTestId('task.status.lozenge')).toHaveText('Begun');
  // the landing page's summary counts the same (the hub's figures over both organizations); a figure leads to the
  // full list with its filter set
  const bottom = page.getByTestId('shell.bottom.tasks');
  if (await bottom.isVisible()) await bottom.click();
  else await openPage(page, 'tasks');
  await expect(page.getByTestId('tasks.summary.link.total')).toHaveText('3');
  await expect(page.getByTestId('tasks.summary.link.todo')).toHaveText('2');
  await expect(page.getByTestId('tasks.summary.link.urgent')).toHaveText('1');
  await expect(page.getByTestId('tasks.list').getByTestId('tasks.row')).toHaveCount(3);
  await page.getByTestId('tasks.summary.link.inProgress').click();
  await expect(page).toHaveURL(/\/tasks\/all\?status=inProgress$/);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([REPORT]);
  await expect(page.getByTestId('calm.filter.chip')).toHaveAttribute('data-key', 'status');
  await page.getByTestId('calm.filter.chip').click();
  await expect(rows).toHaveCount(3);
  await openMoreFilters(page);
  await expect(count(page, 'status.inProgress')).toHaveAttribute('data-count', '1');
  await expect(count(page, 'status.todo')).toHaveAttribute('data-count', '2');
  // a status set by hand starts no agent: still nobody started an agent on any of them
  await expect(count(page, 'overview.todo')).toHaveAttribute('data-count', '3');
});
