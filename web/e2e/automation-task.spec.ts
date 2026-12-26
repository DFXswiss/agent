// The rules on the task page (ADR-906 sections 8 and 10; work package WM-15b) against the suite's test hub, which runs
// with every feature on and with its jobs (`scripts/hub_test_server.py`), on the desktop and both phones:
// - two rules stored through the hub's routes with their sealed names: "Close finished stories" (the ready rule "Sub-tasks
//   done, parent done") and "Offer an agent when work moves" (a status change offers to start an agent);
// - an open task's page opened first, then the task moved to "in progress": the hub's job offers an agent on it and the
//   section shows the offer without a reload, with "Start an agent" and "Dismiss" and the run with its rule by name;
//   "Start an agent" opens the start form (closed again here: the suite starts no agent), "Dismiss" answers the offer
//   and the section says who dismissed it;
// - a sub-task completed: the hub's job runs both rules, moves the story to done, which closes it, and offers an agent
//   on it; on the closed story the hub offers no start, so only "Dismiss" is offered, with the reason;
// - the full list of the story's runs, and the tab "History" naming the rule as the one who moved the story;
// - with the switch off the section is not there, the full list's address is the not-found page and nothing is read;
// - every page without an axe violation in both themes, without a layout problem and without sideways scroll, the full
//   list calm (C2, C3, C7, C8, C9, C12).
//
// With `DESIGN_ACCEPTANCE=<dir>` the tests also take the pictures of the design acceptance (rule 8 of
// work-management-work-packages.md) in the light and the dark theme into that directory, each only after the spec saw
// the state it shows.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Locator, Page, TestInfo } from '@playwright/test';
import { uuid7 } from '../src/core/encoding/ids';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations, layoutProblems } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { captureTask, putFields, writeOrgEvent } from './helpers/work.ts';
import { calmCheck } from './volume/calm.ts';

test.describe.configure({ timeout: 180_000 });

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

/** No axe violation in both themes, no layout problem, no sideways scroll. */
async function checks(page: Page): Promise<void> {
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    expect(await axeViolations(page)).toEqual([]);
  }
  await page.emulateMedia({ colorScheme: 'light' });
  expect(await layoutProblems(page)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    page.viewportSize()!.width,
  );
}

interface Seed {
  readonly user: PageUser;
  readonly org: string;
  readonly wg: string;
}

async function setUp(page: Page, baseURL: string): Promise<Seed> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  const wg = (await user.log(ada.org)).state.defaultWg;
  return { user, org: ada.org, wg };
}

/** A rule of the whole organization stored through the hub's route, with its sealed name. */
async function storeRule(seed: Seed, name: string, rule: Record<string, unknown>): Promise<string> {
  const id = uuid7();
  await seed.user.request('PUT', `/v1/orgs/${seed.org}/rules/${id}`, {
    topic_id: null,
    condition: {},
    enabled: true,
    ...rule,
  });
  await writeOrgEvent(seed.user, seed.org, 'rule.profile', id, { name });
  return id;
}

async function openTask(page: Page, seed: Seed, task: string): Promise<void> {
  await navigateInApp(page, `/o/${seed.org}/t/${task}?tab=details`);
  await expect(page.getByTestId('task.details')).toHaveAttribute('data-layout', 'columns');
}

test('with the switch off the section is not there, the full list is the not-found page and nothing is read', async ({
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
    const url = new URL(request.url());
    if (/\/v1\/tasks\/[^/]+\/(rule-runs|offers)/.test(url.pathname)) reads.push(url.pathname);
  });
  const seed = await setUp(page, baseURL!);
  const task = await captureTask(seed.user, seed.org, seed.wg, { title: 'Ship the invoice' });
  await navigateInApp(page, `/o/${seed.org}/t/${task}?tab=details`);
  await expect(page.getByTestId('task.details')).toBeVisible();
  await expect(page.getByTestId('task.automation')).toHaveCount(0);
  await navigateInApp(page, `/o/${seed.org}/t/${task}/rule-runs`);
  await expect(page.getByTestId('notfound.page')).toBeVisible();
  expect(await axeViolations(page)).toEqual([]);
  expect(reads).toEqual([]);
});

test('the offer and the runs of the rules on a task, the offer dismissed, the full list and the history', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await storeRule(seed, 'Close finished stories', {
    trigger: { kind: 'children_done' },
    actions: [{ kind: 'status', status: 'completed' }],
  });
  await storeRule(seed, 'Offer an agent when work moves', {
    trigger: { kind: 'status_changed' },
    actions: [{ kind: 'offer' }],
  });

  // an open task, its page open before any offer: moved to "in progress", the hub's job offers an agent on it, and the
  // section shows the offer without a reload (the reader's notification, or the read every minute)
  const notes = await captureTask(seed.user, seed.org, seed.wg, { title: 'Write the release notes' });
  await openTask(page, seed, notes);
  const section = page.getByTestId('task.automation');
  await expect(section).toBeVisible();
  await expect(section.getByTestId('task.automation.offer')).toHaveCount(0);
  await putFields(seed.user, notes, { status: 'inProgress' });
  await expect(section.getByTestId('task.automation.offer.text')).toHaveText(
    /The rule "Offer an agent when work moves" offers to start an agent on this task\./,
    { timeout: 90_000 },
  );
  await expect(section.getByTestId('task.automation.offer.dismiss')).toBeVisible();
  const runs = section.getByTestId('task.automation.run');
  await expect(runs.first()).toBeVisible();
  await expect(
    section.getByTestId('task.automation.run.rule').filter({ hasText: 'Offer an agent when work moves' }),
  ).toHaveCount(1);
  await checks(page);
  await picture(page, info, '01-task-automation', section);

  // the task is open and has no agent, so the hub offers its start: "Start an agent" opens the start form of the task
  // page, its prompt preset with the title; the suite starts no agent
  const start = section.getByTestId('task.automation.offer.start');
  await expect(start).toBeVisible();
  await start.click();
  await expect(section.getByTestId('task.automation.offer.prompt')).toHaveValue(/^Write the release notes/);
  await expect(section.getByTestId('task.automation.offer.prompt')).toBeFocused();
  await checks(page);
  await picture(page, info, '02-offer-start', section.getByTestId('task.automation.offer.form'));
  await section.getByTestId('task.automation.offer.cancel').click();
  await expect(start).toBeFocused();

  // "Dismiss": answered at once, said, and the offer shown as the hub holds it
  await section.getByTestId('task.automation.offer.dismiss').click();
  await expect(section.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'dismissed');
  await expect(section.getByTestId('task.automation.offer.text')).toHaveText(/was dismissed by/);
  await expect(section.getByTestId('task.automation.offer.live')).toHaveText(/The offer is dismissed\./);
  expect(await page.evaluate(() => document.activeElement === document.body)).toBe(false);
  await checks(page);
  await picture(page, info, '03-offer-dismissed', section);

  // a story with a sub-task: the sub-task completed, the hub's job moves the story to done, which closes it, and offers
  // an agent on it; on a closed task the hub offers no start of an agent, so only "Dismiss" is offered, with the reason
  const story = await captureTask(seed.user, seed.org, seed.wg, { title: 'Ship the invoice' });
  const sub = await captureTask(seed.user, seed.org, seed.wg, { title: 'Write the totals' });
  await putFields(seed.user, story, { issue_type: 'story' });
  await putFields(seed.user, sub, { issue_type: 'subtask', parent_id: story });
  await putFields(seed.user, sub, { status: 'completed' });
  await expect
    .poll(
      async () => {
        const found = (await seed.user.request('GET', `/v1/tasks/${story}/offers?limit=1`)) as {
          offers?: { state: string }[];
        };
        return found.offers?.[0]?.state;
      },
      { timeout: 60_000 },
    )
    .toBe('open');
  await openTask(page, seed, story);
  await expect(
    section.getByTestId('task.automation.run.rule').filter({ hasText: 'Close finished stories' }),
  ).toHaveCount(1);
  await expect(section.getByTestId('task.automation.offer.has-agent')).toBeVisible();
  await expect(section.getByTestId('task.automation.offer.start')).toHaveCount(0);

  // the full list of the story's runs
  await navigateInApp(page, `/o/${seed.org}/t/${story}/rule-runs`);
  const rows = page.getByTestId('task.rule-runs.page.rows').getByTestId('task.rule-runs.item');
  await expect(rows.first()).toBeVisible();
  await expect(page.getByTestId('task.rule-runs.page.back')).toHaveAttribute('href', `/o/${seed.org}/t/${story}`);
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/t/:task/rule-runs')).toEqual([]);
  await picture(page, info, '04-rule-runs-all');

  // the history names the rule that moved the story
  await navigateInApp(page, `/o/${seed.org}/t/${story}?tab=history`);
  const who = page.getByTestId('task.history.who').filter({ hasText: 'Rule “Close finished stories”' });
  await expect(who.first()).toBeVisible();
  await checks(page);
  await picture(page, info, '05-history-rule', who.first());
});
