// The task dashboard by responsible person (06-web.md section 5.1a, owner order of 2026-12-12) against the real hub,
// which has work management switched on (a hub on `localhost` is the environment `local`), on the desktop: one click
// from Home opens the dashboard grouped by person with only the open tasks; the responsible person is
// the task's person, else the person who opened it - also for captured tasks nobody started -; every header carries the
// hub's figures of the person (open, active now), which count every open task, also beyond the one page of the list
// that is loaded; a closed task counts nowhere, and there is no group without a person.
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { addAuthenticator } from '../helpers/authenticator.ts';
import { joinWithCode } from '../helpers/members.ts';
import { openPage } from '../helpers/nav.ts';
import { onboard } from '../helpers/onboard.ts';
import { closeMoreFilters, freshUser, openMoreFilters, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

/** More open tasks of one person than one page of the list holds (`PAGE_SIZE` 50 of `core/tasks/list.ts`). */
const CAPTURED = 52;

/** The task's main session, started and working (as the runner reports it). */
async function working(task: string): Promise<void> {
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working']);
  await expect.poll(async () => (await mainSession(task)).state, { timeout: 20_000 }).toBe('working');
}

const header = (page: Page, person: string) =>
  page.locator(`[data-testid="tasks.group.header"][data-group="${person}"]`);

test('one click from Home groups the open tasks by responsible person with the hub figures beyond a page', async ({
  page,
  baseURL,
  newContext,
}) => {
  test.setTimeout(240_000);
  const origin = baseURL!;
  // Ada: her first task from the composer places the workgroup on the new platform device; its agent works now
  const ada = await freshUser(page, origin);
  const running = await sendPrompt(page, 'Run the nightly build');
  const adaUser = await PageUser.open(page, ada.recoveryCode);
  await openPage(page, 'members');
  await page.getByTestId('members.invite.open').click();
  await page.getByTestId('members.invite.name').fill('Invited person');
  await page.getByTestId('members.invite.submit').click();
  const code = (await page.getByTestId('members.invite.code').textContent())!;
  await page.getByTestId('members.invite.done').click();
  // Bob joins Ada's org as a member
  const bobPage = await (
    await newContext({ viewport: { width: 1280, height: 720 }, isMobile: false, hasTouch: false })
  ).newPage();
  await addAuthenticator(bobPage);
  const bob = await onboard(bobPage, { origin, name: 'Bob Builder' });
  const bobUser = await PageUser.open(bobPage, bob.recoveryCode);
  await joinWithCode(bobUser, origin, code, 'Bob Builder');
  const wg = (await adaUser.log(ada.org)).state.defaultWg;
  // Ada captures more tasks than one page holds (nobody starts an agent on them), one she hands to Bob (the person
  // wins over the opener) and one that is completed (it counts nowhere)
  const titles = Array.from({ length: CAPTURED }, (_, index) => `Captured idea ${index + 1}`);
  await adaUser.captureTasks(ada.org, wg, titles);
  await adaUser.captureTasks(ada.org, wg, ['Handed to Bob'], { assignee_id: bobUser.userId });
  const [done] = await adaUser.captureTasks(ada.org, wg, ['Already done']);
  await adaUser.request('PUT', `/v1/tasks/${done}/fields`, { status: 'completed' });
  await working(running);

  // one click from Home: grouped by person, only the open tasks
  await openPage(page, 'home');
  await page.getByTestId('home.dashboard.people').click();
  // the link names the full list of the tasks (the landing page of "Tasks" shows no grouping, ADR-796)
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/tasks/all\\?group=person$`));
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
  await expect(page.getByTestId('tasks.group.by')).toHaveValue('person');
  // "Only open tasks" is set: named as a chip of the filter bar above the list, its control stands behind "More
  // filters"
  await expect(page.locator('[data-testid="calm.filter.chip"][data-key="open"]')).toBeVisible();
  await openMoreFilters(page);
  await expect(page.getByTestId('tasks.filter.open')).toBeChecked();
  await closeMoreFilters(page);
  // the hub's figures: every open task of Ada (the captured ones and the agent task), Bob's one; the agent works now
  const adas = header(page, adaUser.userId);
  await expect(adas).toHaveAttribute('data-open', String(CAPTURED + 1), { timeout: 20_000 });
  await expect(adas).toHaveAttribute('data-active', '1');
  await expect(adas).toContainText(`Ada Lovelace: ${CAPTURED + 1} open, 1 active now`);
  const bobs = header(page, bobUser.userId);
  await expect(bobs).toHaveAttribute('data-open', '1');
  await expect(bobs).toHaveAttribute('data-active', '0');
  await expect(bobs).toContainText('Bob Builder: 1 open, 0 active now');
  // one page of the list is loaded: the figure counts beyond it, and the header says how many are shown
  await expect(adas.getByTestId('tasks.group.header.shown')).toBeVisible();
  // no group without a person, and the completed task is not among the open ones
  await expect(page.locator('[data-testid="tasks.group.header"][data-group="none"]')).toHaveCount(0);
  await expect(page.getByTestId('tasks.row.title').filter({ hasText: 'Already done' })).toHaveCount(0);
  const bobSection = page.locator(`[data-testid="tasks.group.section"][data-group="${bobUser.userId}"]`);
  await expect(bobSection.getByTestId('tasks.row.title')).toHaveText(['Handed to Bob']);
  // the next page: every open task of Ada is shown, the figure stays the hub's
  await page.getByTestId('tasks.more').click();
  await expect(adas.getByTestId('tasks.group.header.shown')).toHaveCount(0, { timeout: 20_000 });
  await expect(adas).toHaveAttribute('data-open', String(CAPTURED + 1));
  // a filter of the browser narrows the rows, never the hub's figures, and the page says so; a person without a
  // passing row is no group then
  const mine = page.locator('[data-testid="calm.filter.select"][data-key="mine"]');
  await openMoreFilters(page);
  await mine.selectOption('1');
  await expect(page.getByTestId('tasks.group.person.narrowed')).toBeVisible();
  await expect(adas).toHaveAttribute('data-open', String(CAPTURED + 1));
  await mine.selectOption('');
  await closeMoreFilters(page);
  await page.getByTestId('calm.filter.search').fill('Captured idea 1');
  await expect(bobs).toHaveCount(0, { timeout: 20_000 });
  await expect(page.getByTestId('tasks.group.person.narrowed')).toBeVisible();
  await page.getByTestId('calm.filter.search').fill('');
  await expect(bobs).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId('tasks.group.person.narrowed')).toHaveCount(0);
  // no task here lacks a known opener: no alert (the hub refuses a task.meta of an author it does not know)
  await expect(page.getByTestId('tasks.group.person.unresolved')).toHaveCount(0);
  // every task again: the completed one stands under its opener, the figures still count the open ones
  await openMoreFilters(page);
  await page.getByTestId('tasks.filter.open').uncheck();
  await closeMoreFilters(page);
  await expect(page.locator('[data-testid="calm.filter.chip"][data-key="open"]')).toHaveCount(0);
  const adaSection = page.locator(`[data-testid="tasks.group.section"][data-group="${adaUser.userId}"]`);
  await expect(adaSection.getByTestId('tasks.row.title').filter({ hasText: 'Already done' })).toHaveCount(1, {
    timeout: 20_000,
  });
  await expect(adas).toHaveAttribute('data-open', String(CAPTURED + 1));
});
