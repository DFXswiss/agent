// The automation rules of work management (ADR-906 sections 8 and 10; work package WM-15a) against the suite's test hub,
// which runs with every feature on and with its jobs (`scripts/hub_test_server.py`), on the desktop and both phones:
// - with the switch off the automation pages are the not-found page and nothing of them is read;
// - the organization's page: an admin saves the ready rule "Sub-tasks done, parent done" with its sealed name and
//   description; the rule's page says it in words; a sub-task completed makes the hub's job run the rule, which moves
//   the parent to done, and the run is listed with its task and outcome, also on the full list of the runs;
// - the name changed, the rule switched off and on again, the full list of the rules, a topic's view with its rule,
//   and the rule archived from the destructive group of its action menu;
// - every page calm (C2, C3, C7, C8, C9, C12), without an axe violation in both themes and without sideways scroll.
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

/** The pictures of the design acceptance: the viewport, light and dark, named by the project's device. */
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
  readonly topic: string;
}

/** Ada's organization with the topic `Payments`. */
async function setUp(page: Page, baseURL: string): Promise<Seed> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  const topic = uuid7();
  await writeOrgEvent(user, ada.org, 'topic.profile', topic, { name: 'Payments' });
  const wg = (await user.log(ada.org)).state.defaultWg;
  return { user, org: ada.org, wg, topic };
}

const automation = (seed: Seed) => `/o/${seed.org}/settings/automation`;
const readPage = (page: Page, testId: string) => expect(page.getByTestId(testId)).toHaveAttribute('data-read', 'true');

test('with the switch off the automation pages are the not-found page and nothing of them is read', async ({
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
    if (/\/v1\/orgs\/[^/]+\/(rules|rule-catalog)/.test(url.pathname)) reads.push(url.pathname);
  });
  const seed = await setUp(page, baseURL!);
  const rule = uuid7();
  for (const path of [
    '/settings/automation',
    '/settings/automation/all',
    `/settings/automation/rules/${rule}`,
    `/settings/automation/rules/${rule}/runs`,
    `/topics/${seed.topic}/automation`,
    `/topics/${seed.topic}/automation/all`,
  ]) {
    await navigateInApp(page, `/o/${seed.org}${path}`);
    await expect(page.getByTestId('notfound.page')).toBeVisible();
    await expect(page.getByTestId('automation.org')).toHaveCount(0);
  }
  expect(await axeViolations(page)).toEqual([]);
  expect(reads).toEqual([]);
});

test('a ready rule saved, run by the hub on a completed sub-task, renamed, switched, listed and archived', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, automation(seed));
  await readPage(page, 'automation.org');
  await expect(page.getByTestId('automation.org.empty')).toContainText('"New rule"');
  await checks(page);

  // the ready rule, saved with a name and a description for the whole organization
  await page.getByTestId('automation.new.open').click();
  const dialog = page.getByTestId('automation.new');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByTestId('automation.new.choice')).toHaveCount(3);
  await expect(dialog.getByTestId('automation.dialog.name')).toHaveValue('Sub-tasks done, parent done');
  await dialog.getByTestId('automation.dialog.description').fill('Closes a story once its last sub-task is done.');
  await checks(page);
  await picture(page, info, '02-new-rule');
  await dialog.getByTestId('automation.new.save').click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByTestId('automation.org.notice')).toHaveText(
    'The rule "Sub-tasks done, parent done" is saved.',
  );
  await readPage(page, 'automation.org');
  const row = page.getByTestId('automation.org.list.item');
  await expect(row).toHaveCount(1);
  await expect(row.getByTestId('automation.rule.facts')).toHaveText('The whole organization · Switched on');
  // the figures are the hub's (`figures` of `GET …/rules`, #2323): the page shows exactly those the hub's answer names,
  // and none where it names none (a hub of before them) - never a count of its rows
  const told = (await seed.user.request('GET', `/v1/orgs/${seed.org}/rules`)) as {
    figures?: { enabled: number; disabled: number };
  };
  const enabled = page.getByTestId('automation.org.overview.figure.enabled');
  const disabled = page.getByTestId('automation.org.overview.figure.disabled');
  if (told.figures === undefined) {
    await expect(enabled).toHaveCount(0);
    await expect(disabled).toHaveCount(0);
  } else {
    expect(told.figures).toMatchObject({ enabled: 1, disabled: 0 });
    await expect(enabled).toContainText(String(told.figures.enabled));
    await expect(disabled).toContainText(String(told.figures.disabled));
  }
  // the way to the full list, the control the volume gate waits for (`e2e/volume/automation.spec.ts`)
  await expect(page.getByTestId('automation.org.overview.remainder')).toHaveAttribute(
    'href',
    `${automation(seed)}/all`,
  );
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/settings/automation')).toEqual([]);
  await picture(page, info, '01-automation');

  // the rule's page: what it does in words, who saved it
  await row.getByTestId('automation.rule.link').click();
  await readPage(page, 'automation.rule.page');
  await expect(page.getByTestId('automation.rule.trigger')).toHaveText(
    'When the last open sub-task of a task is completed.',
  );
  await expect(page.getByTestId('automation.rule.condition')).toHaveText('Always.');
  await expect(page.getByTestId('automation.rule.actions')).toHaveText('Move the task to "Done".');
  await expect(page.getByTestId('automation.rule.description')).toHaveText(
    'Closes a story once its last sub-task is done.',
  );
  await expect(page.getByTestId('automation.runs.empty')).toBeVisible();
  const ruleUrl = new URL(page.url()).pathname;

  // a story with a sub-task: the sub-task completed, the hub's job runs the rule and moves the story to done
  const story = await captureTask(seed.user, seed.org, seed.wg, { title: 'Ship the invoice' });
  const sub = await captureTask(seed.user, seed.org, seed.wg, { title: 'Write the totals' });
  await putFields(seed.user, story, { issue_type: 'story' });
  await putFields(seed.user, sub, { issue_type: 'subtask', parent_id: story });
  await putFields(seed.user, sub, { status: 'completed' });
  await expect
    .poll(
      async () => {
        const found = (await seed.user.request('GET', `/v1/tasks/${story}`)) as { task?: { status?: string } };
        return found.task?.status;
      },
      { timeout: 60_000 },
    )
    .toBe('completed');
  await navigateInApp(page, automation(seed));
  await navigateInApp(page, ruleUrl);
  await readPage(page, 'automation.rule.page');
  const run = page.getByTestId('automation.runs.list.item');
  await expect(run).toHaveCount(1);
  await expect(run.getByTestId('automation.run.outcome')).toHaveText('Done');
  await expect(run.getByTestId('automation.run.task')).toHaveAttribute('href', `/o/${seed.org}/t/${story}`);
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/settings/automation/rules/:rule')).toEqual([]);
  await picture(page, info, '03-rule', page.getByTestId('automation.runs'));

  // its name and description changed, from the menu of the rule's actions
  await page.getByTestId('automation.rule.tools.more').click();
  await page.getByTestId('automation.rule.rename').click();
  const profile = page.getByTestId('automation.profile');
  await expect(profile).toBeVisible();
  await profile.getByTestId('automation.dialog.name').fill('Close finished stories');
  await checks(page);
  await picture(page, info, '04-rule-name');
  await profile.getByTestId('automation.profile.save').click();
  await expect(profile).toHaveCount(0);
  await expect(page.getByTestId('automation.rule.head')).toContainText('Close finished stories');

  // switched off and on again, each on the state the hub holds
  await readPage(page, 'automation.rule.page');
  await page.getByTestId('automation.rule.switch').click();
  await expect(page.getByTestId('automation.rule.notice')).toHaveText(
    'The rule "Close finished stories" is switched off.',
  );
  await readPage(page, 'automation.rule.page');
  await expect(page.getByTestId('automation.rule.state')).toHaveAttribute('data-state', 'disabled');
  await page.getByTestId('automation.rule.switch').click();
  await expect(page.getByTestId('automation.rule.notice')).toHaveText(
    'The rule "Close finished stories" is switched on.',
  );

  // the full list of its runs
  await readPage(page, 'automation.rule.page');
  await navigateInApp(page, `${ruleUrl}/runs?workgroup=${seed.wg}`);
  await expect(page.getByTestId('automation.runs.page.read')).toHaveAttribute('data-read', 'true');
  await expect(page.getByTestId('automation.runs.page.rows').getByTestId('automation.runs.item')).toHaveCount(1);
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/settings/automation/rules/:rule/runs')).toEqual([]);
  await picture(page, info, '05-runs-all');

  // a topic's view shows the rules of the whole organization too
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/automation`);
  await readPage(page, 'automation.topic');
  await expect(page.getByTestId('automation.topic.head.title')).toHaveText('Automation of Payments');
  await expect(page.getByTestId('automation.topic.list.item')).toHaveCount(1);
  // the way to the full list, the control the volume gate waits for (`e2e/volume/automation.spec.ts`)
  await expect(page.getByTestId('automation.topic.overview.remainder')).toHaveAttribute(
    'href',
    `/o/${seed.org}/topics/${seed.topic}/automation/all`,
  );
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/automation')).toEqual([]);
  await picture(page, info, '06-topic-automation');

  // archived after its confirmation; the full list keeps it
  await navigateInApp(page, ruleUrl);
  await readPage(page, 'automation.rule.page');
  // the archive stands apart from the harmless actions: in the destructive group of the menu (C13)
  await page.getByTestId('automation.rule.tools.more').click();
  const menu = page.getByTestId('automation.rule.tools.menu');
  await expect(
    menu.getByTestId('automation.rule.tools.destructive').getByTestId('automation.rule.archive'),
  ).toBeVisible();
  await expect(menu.getByTestId('automation.rule.rename')).toHaveAttribute('data-destructive', 'false');
  // the whole menu lies inside the viewport, also on a phone where the head's actions stand at its left edge
  const box = (await menu.boundingBox())!;
  const width = page.viewportSize()!.width;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(width);
  await checks(page);
  await picture(page, info, '08-rule-actions');
  await menu.getByTestId('automation.rule.archive').click();
  const archive = page.getByTestId('automation.archive');
  await expect(archive).toBeVisible();
  await checks(page);
  await archive.getByTestId('automation.archive.confirm').click();
  await expect(page.getByTestId('automation.rule.notice')).toHaveText('The rule "Close finished stories" is archived.');
  await expect(page.getByTestId('automation.rule.archived')).toBeVisible();
  await expect(page.getByTestId('automation.rule.tools')).toHaveCount(0);
  await navigateInApp(page, `${automation(seed)}/all`);
  await expect(page.getByTestId('automation.org.all.page.read')).toHaveAttribute('data-read', 'true');
  const all = page.getByTestId('automation.org.all.page.rows').getByTestId('automation.org.all.item');
  await expect(all).toHaveCount(1);
  await expect(all.getByTestId('automation.rule.facts')).toHaveText('The whole organization · Archived');
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/settings/automation/all')).toEqual([]);
  await picture(page, info, '07-automation-all');
});
