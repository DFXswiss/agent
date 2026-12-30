// The task tab "Audit" (06-web.md sections 2.4 and 9.2) against the real hub and the device double: the rows of the
// task only (the task filter is fixed and not shown), each linked to the task, at most ten with the link to the audit
// log of the task, and the link to a referenced event (the prompt on the task page, a session event on the session
// detail).
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { pick } from '../helpers/picker.ts';
import { sessionEvents } from '../helpers/sessions.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';

test('the task tab shows the task rows and links the referenced events @R-7.6', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const task = await sendPrompt(page, 'Audit this task');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  // more rows than the tab shows (10) and than one page of the list page (100): every stored event of a kind that is
  // not batched has its own row (ADR-063; output, tool, hook and file records are summarised by the job
  // `audit.event_batch` instead)
  await sessionEvents(
    main.session_id,
    Array.from({ length: 110 }, () => ({ kind: 'session.error', body: { code: 'gateway_route' } })),
  );
  await page.getByTestId('task.tabs.audit').click();
  await expect(page).toHaveURL(/\?tab=audit$/);
  const rows = page.getByTestId('audit.row');
  await expect(rows).toHaveCount(10);
  await expect(page.getByTestId('audit.newest.show-all')).toHaveAttribute('href', `/o/${user.org}/audit?task=${task}`);
  await expect(page.getByTestId('audit.filter.task')).toHaveCount(0);
  const links = await rows
    .getByTestId('audit.row.task')
    .evaluateAll((items) => items.map((a) => a.getAttribute('href')));
  expect(links.length).toBeGreaterThan(0);
  expect(new Set(links)).toEqual(new Set([`/o/${user.org}/t/${task}`]));
  // the audit's task names carry the handle before the title (work management on in the suite's hub; 06-web.md
  // section 12.3a)
  await expect(rows.getByTestId('audit.row.task').first()).toHaveText('#1 Audit this task');
  // a session event of the task links to the session detail (in the row's dialog of its details); the newest rows may
  // be changes of the session's state, which have details and reference no event
  const eventRow = page.locator('[data-testid="audit.row"][data-action="event.append"]').first();
  await eventRow.getByTestId('audit.row.detail.open').click();
  await expect(page.getByTestId('audit.row.event')).toBeVisible();
  await page.getByTestId('audit.row.dialog.dismiss').click();
  // filters keep the tab
  await pick(page, 'audit.filter.action', 'event');
  await expect(page).toHaveURL(/\?action=event&tab=audit$/);
  await expect(rows.first()).toHaveAttribute('data-action', 'event.append');
  await rows.first().getByTestId('audit.row.detail.open').click();
  await page.getByTestId('audit.row.event').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/(t/${task}|s/${main.session_id})$`));
  // the list page keeps the task and reads on while it is scrolled, no control asks for more (a page loaded anew signs
  // in again)
  await page.goto(`/o/${user.org}/audit?task=${task}`);
  await page.getByTestId('login.submit').click();
  const all = page.getByTestId('audit.rows');
  await expect(rows.first()).toBeVisible();
  // the end mark stands only while older rows wait (`WindowedList`): once every row is read it is gone
  const end = page.getByTestId('audit.rows.older');
  await expect(async () => {
    if ((await end.count()) > 0) await end.scrollIntoViewIfNeeded({ timeout: 1000 });
    expect(Number(await all.getAttribute('data-total'))).toBeGreaterThan(110);
  }).toPass();
});
