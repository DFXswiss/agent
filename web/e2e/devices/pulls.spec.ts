// Pull requests at a glance (KOR-48, ADR-084, 06-web.md section 5.6) against the real hub, on the desktop and both
// phones: a person pastes a pull-request address in the workgroup's "Pull requests" view and links it to a task (the
// hub stores an opaque tag and a sealed body only). The state of a pull request comes from the hub alone (ADR-1137,
// ADR-1316 work package P2): no device is asked; the hub of these tests keeps no core repository for a fresh
// organization, so it cannot tie the link to a pull request: the link's state is unknown, and the row says why. The fix
// of a conflict, its instruction and "Conflicts fixed, branch updated" are covered by the unit tests of `core/pulls` and
// `ui/pulls`. The history of the open pull requests spans its card below 861 px and is drawn by uPlot above it
// (ADR-3670).
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { expectSpansItsCard } from '../helpers/charts.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { seedOpenHistory } from '../helpers/open-history.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';
import { navigateInApp } from '../helpers/onboard.ts';
import { visit } from '../helpers/whiteboard.ts';
import { openPage } from '../helpers/nav.ts';

const REF = { repo: 'example-org/example-repo', number: 12 };
/** Opens a navigation entry the way a user does: the bottom bar or "More" on a phone, else the main navigation. */
async function openNav(page: Page, id: string): Promise<void> {
  const bar = page.getByTestId(`shell.bottom.${id}`);
  const more = page.getByTestId('shell.bottom.more');
  if (await bar.isVisible()) {
    await bar.click();
  } else if (await more.isVisible()) {
    // the category "Tasks" is the bar's Tasks; its pages are its sub-navigation (ADR-642)
    await page.getByTestId('shell.bottom.tasks').click();
    await page.getByTestId(`shell.subnav.${id}`).click();
  } else {
    await openPage(page, id);
  }
}

test('a linked pull request takes its state from the hub, which names a repository it does not keep', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(180_000);
  const user = await freshUser(page, baseURL!);
  const task = await sendPrompt(page, 'Write the release notes');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working']);
  await expect.poll(async () => (await mainSession(task)).state, { timeout: 20_000 }).toBe('working');
  // the entry "Pull Requests" opens the overview (ADR-1516 section 15; the suite's hub has every feature on), with the
  // figures of the default workgroup's linked pull requests and no pull request itself
  await openNav(page, 'pulls');
  await expect(page.getByTestId('open-pulls.title')).toBeVisible();
  const figure = (id: string) => page.getByTestId(`pulls.summary.link.${id}`);
  await expect(figure('open')).toHaveAttribute('data-count', '0');
  // it starts with the person's own pull requests older than 24 hours; a pull request linked now is younger, so the page
  // shows all before it
  await expect(page.getByTestId('open-pulls.filter.select')).toHaveValue('mine');
  await expect(page.getByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '24h');
  await navigateInApp(page, `/o/${user.org}/pulls?person=all&age=all`);
  await expect(page.getByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '');
  // the figure leads to its list, with the same filters
  await figure('open').click();
  await expect(page).toHaveURL(/\/pulls\/all\?person=all&age=all$/);
  await expect(page.getByTestId('pulls.empty')).toBeVisible();
  // "Link a pull request" is one control that opens the form in a dialog (calm pages WP-6)
  await expect(page.getByTestId('pulls.link')).toHaveCount(0);
  await page.getByTestId('pulls.link.open').click();
  await expect(page.getByTestId('pulls.link.sheet')).toBeVisible();
  // an address that is none
  await page.getByTestId('pulls.link.input').fill('not an address');
  await page.getByTestId('pulls.link.task').selectOption(task);
  await page.getByTestId('pulls.link.submit').click();
  await expect(page.getByTestId('pulls.link.invalid')).toBeVisible();
  await page.getByTestId('pulls.link.input').fill(`https://github.com/${REF.repo}/pull/${REF.number}`);
  await page.getByTestId('pulls.link.submit').click();
  await expect(page.getByTestId('pulls.link.created')).toBeVisible();
  await page.getByTestId('pulls.link.close').click();
  await expect(page.getByTestId('pulls.link.sheet')).toHaveCount(0);
  // the hub cannot tie the link to a pull request it reads, so it stands in no open list and no open figure but in the
  // list of the unknown ones, once the hub's job stored its state (some seconds later): the page reads again when opened
  await expect(page.getByTestId('pulls.empty')).toBeVisible();
  const row = page.getByTestId('pulls.item');
  await expect(async () => {
    await page.getByTestId('pulls.all.back').click();
    await figure('unknown').click();
    await expect(row).toBeVisible({ timeout: 5_000 });
  }).toPass({ timeout: 60_000 });
  await expect(page).toHaveURL(/held=unknown/);
  await expect(row).toHaveAttribute('data-pull', `${REF.repo}#${REF.number}`);
  // the hub holds no repository or number in clear
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  const listed = JSON.stringify(await api.request('GET', `/v1/workgroups/${wg}/pr-links?state=unknown`));
  expect(listed).not.toContain('example-repo');
  expect(listed).toContain(task);
  // the state comes from the hub alone, with its reason: no device is asked
  await expect(row).toHaveAttribute('data-state', 'unknown');
  await expect(row.getByTestId('pulls.unknown-reason')).toHaveAttribute('data-reason', 'not_tied');
  // the row names its task by the handle before the title (work management on in the suite's hub; 06-web.md section
  // 12.3a: the pull-request rows)
  await expect(row.getByTestId('pulls.task')).toHaveText('Task: #1 Write the release notes');
  const asked = JSON.stringify(await api.request('GET', `/v1/orgs/${user.org}/pulls/summary`));
  expect(asked).not.toContain('example-repo');
  // the task's own list holds every link: the state comes from the hub alone, no device is asked
  await navigateInApp(page, `/o/${user.org}/t/${task}/pulls/linked`);
  const own = page.getByTestId('task.pulls.page').getByTestId('pulls.item');
  await expect(own).toHaveAttribute('data-pull', `${REF.repo}#${REF.number}`);
  await expect(own).toHaveAttribute('data-state', 'unknown');
  expect(await layoutProblems(page)).toEqual([]);
});

test('a pull request the hub does not keep is named as such in the row', async ({ page, baseURL }) => {
  test.setTimeout(120_000);
  await freshUser(page, baseURL!);
  await sendPrompt(page, 'Check the open pull request');
  await page.getByTestId('task.tabs.pulls').click();
  const panel = page.getByTestId('task.pulls');
  await expect(panel.getByTestId('pulls.empty')).toBeVisible();
  await panel.getByTestId('pulls.link.input').fill(`${REF.repo}#${REF.number}`);
  await panel.getByTestId('pulls.link.submit').click();
  await expect(panel.getByTestId('pulls.link.created')).toBeVisible();
  const row = panel.getByTestId('pulls.item');
  // the read by hand fails; once the hub's job stored that it cannot tie the link, a new read of the list says so
  const unread = /^(failed|unknown)$/;
  await expect(row).toHaveAttribute('data-state', unread);
  // linking the same pull request again shows the task it is linked to, by its handle and title (06-web.md section
  // 12.3a: the link form)
  await panel.getByTestId('pulls.link.input').fill(`https://github.com/${REF.repo}/pull/${REF.number}`);
  await panel.getByTestId('pulls.link.submit').click();
  await expect(panel.getByTestId('pulls.link.exists.task')).toHaveText('#1 Check the open pull request');
  // "Check again" (in the row's menu) reads the hub once more; a person's link can be removed (apart in the same menu)
  await row.getByTestId('pulls.actions.more').click();
  await row.getByTestId('pulls.recheck').click();
  await expect(row).toHaveAttribute('data-state', unread);
  await row.getByTestId('pulls.actions.more').click();
  await expect(row.getByTestId('pulls.unlink')).toHaveAttribute('data-destructive', 'true');
  await row.getByTestId('pulls.unlink').click();
  await expect(panel.getByTestId('pulls.empty')).toBeVisible();
});

test('the view lists the readable workgroups, offers the form only where the user writes, and hides the rest', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  const research = await api.createWorkgroup(user.org, 'Research', 'write');
  const watch = await api.createWorkgroup(user.org, 'Watch', 'read');
  const me = (await api.request('GET', '/v1/me')) as { orgs: { org_id: string; default_wg: string }[] };
  const home = me.orgs.find((item) => item.org_id === user.org)!.default_wg;
  // the overview with the default workgroup, where its former page `/o/:org/w/:wg/pulls` leads (ADR-1516 section 9)
  await visit(page, `/o/${user.org}/pulls?wg=${home}`);
  await expect(page.getByTestId('pulls.screen')).toBeVisible();
  const levels = page.getByTestId('pulls.level');
  await expect(levels).toHaveCount(3);
  await expect(levels.first()).toHaveAttribute('aria-current', 'page');
  await page.locator(`[data-testid="pulls.level"][data-wg="${research}"]`).click();
  await expect(page.getByTestId('pulls.screen')).toHaveAttribute('data-wg', research);
  // the list of its open linked pull requests offers "Link a pull request" to a writer
  await page.getByTestId('pulls.summary.link.open').click();
  await expect(page.getByTestId('pulls.empty')).toBeVisible();
  await expect(page.getByTestId('pulls.link.open')).toBeVisible();
  await page.locator(`[data-testid="pulls.level"][data-wg="${watch}"]`).click();
  await expect(page).toHaveURL(new RegExp(`/w/${watch}/pulls/all`));
  await expect(page.getByTestId('pulls.empty')).toBeVisible();
  await expect(page.getByTestId('pulls.link.open')).toHaveCount(0);
  await expect(page.getByTestId('pulls.link.input')).toHaveCount(0);
  // in-app navigation: a page load would drop the coverage of the page before
  await navigateInApp(page, `/o/${user.org}/w/${'0'.repeat(8)}-0000-7000-8000-${'0'.repeat(12)}/pulls`);
  await expect(page.getByTestId('pulls.not-found')).toBeVisible();
  // an organisation the user does not belong to is "not found" as a whole (ADR-2813)
  await navigateInApp(page, `/o/${'1'.repeat(8)}-0000-7000-8000-${'0'.repeat(12)}/w/${home}/pulls`);
  await expect(page.getByTestId('notfound.page')).toBeVisible();
  await expect(page.getByTestId('pulls.screen')).toHaveCount(0);
});

test('the history of the open pull requests spans its card below the wide breakpoint and is the uPlot chart above it', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!);
  // two days of snapshots with a gap and a count between two gaps (a fresh organization has none)
  seedOpenHistory(user.org);
  await visit(page, `/o/${user.org}/pulls?person=all&age=all`);
  const chart = page.getByTestId('open-pulls.history');
  if (test.info().project.name !== 'devices') {
    // a phone keeps its own width: the drawing spans its card there (a skipped case would leave the run without a
    // result, scripts/due_tests.py)
    await expectSpansItsCard(chart);
    await expect(chart.getByTestId('monitoring.chart.scale.values')).toHaveText(/^0.+[0-9]+$/);
    expect(await layoutProblems(page)).toEqual([]);
    return;
  }
  // below 861 px the drawing spans its card with its value range above and its time range below (ADR-3670), on a
  // phone and on a tablet
  for (const width of [360, 735]) {
    await page.setViewportSize({ width, height: 900 });
    await expectSpansItsCard(chart);
    await expect(chart.getByTestId('monitoring.chart.scale.values')).toHaveText(/^0.+[0-9]+$/);
    expect(await layoutProblems(page)).toEqual([]);
  }
  // from 861 px uPlot draws it
  await page.setViewportSize({ width: 1280, height: 900 });
  await expect(chart.getByTestId('monitoring.chart.sparkline')).toHaveCount(0);
  await expect(chart.locator('[data-testid="monitoring.chart.canvas"] canvas').first()).toBeVisible();
});
