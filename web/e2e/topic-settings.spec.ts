// The settings of a topic (ADR-906 sections 1, 2 and 10; work package WM-19b) against the suite's test hub, which runs
// with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones:
// - with the switch off the view and the full list of the types are the not-found page and nothing of them is read;
// - the view `settings` of a topic: the workflow it uses by name with the hub's numbers, its key (none, then the prefix
//   set through its dialog and sealed), the types it offers - the first ten of the default list, a type hidden and one
//   moved (each the whole list stored at the hub), a type added -, and the full list with the hidden one marked;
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
import { writeOrgEvent } from './helpers/work.ts';
import { calmCheck } from './volume/calm.ts';

test.describe.configure({ timeout: 150_000 });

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
  readonly topic: string;
}

/** Ada's organization with the topic `Payments` that uses the own workflow `Delivery`, and seven own types. */
async function setUp(page: Page, baseURL: string): Promise<Seed> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  const topic = uuid7();
  await writeOrgEvent(user, ada.org, 'topic.profile', topic, { name: 'Payments' });
  const flow = uuid7();
  const [todo, doing, review, done] = [uuid7(), uuid7(), uuid7(), uuid7()];
  await user.request('PUT', `/v1/orgs/${ada.org}/workflows/${flow}`, {
    expected_version: 0,
    statuses: [
      { status_id: todo, category: 'todo', category_default: true },
      { status_id: doing, category: 'inProgress', category_default: true },
      { status_id: review, category: 'inProgress' },
      { status_id: done, category: 'completed', category_default: true },
    ],
    transitions: [{ transition_id: uuid7(), from_status_id: doing, to_status_id: review, conditions: [] }],
  });
  await writeOrgEvent(user, ada.org, 'workflow.profile', flow, {
    name: 'Delivery',
    statuses: { [todo]: 'Backlog', [doing]: 'Doing', [review]: 'Review', [done]: 'Shipped' },
    transitions: {},
  });
  await user.request('PUT', `/v1/orgs/${ada.org}/topics/${topic}/workflow`, { workflow_id: flow, mapping: {} });
  for (let index = 0; index < 7; index += 1) await ownType(user, ada.org, `Type ${String(index + 1).padStart(2, '0')}`);
  return { user, org: ada.org, topic };
}

/** A live own type of the organization, named. */
async function ownType(user: PageUser, org: string, name: string): Promise<void> {
  const ref = uuid7();
  await user.request('PUT', `/v1/orgs/${org}/issue-types/${ref}`, {
    level: 'standard',
    icon: 'feature',
    color: 'green',
  });
  await writeOrgEvent(user, org, 'type.profile', ref, { name });
}

async function choose(row: Locator, item: string): Promise<void> {
  await row.getByTestId('topicconfig.type.menu.more').click();
  await row.getByTestId(item).click();
}

const read = (page: Page) => expect(page.getByTestId('topicconfig')).toHaveAttribute('data-read', 'true');

test('with the switch off the settings of a topic are the not-found page and nothing of them is read', async ({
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
    if (request.method() === 'GET' && /\/topics\/[^/]+\/(work|types)$/.test(url.pathname)) reads.push(url.pathname);
  });
  const seed = await setUp(page, baseURL!);
  for (const path of ['settings', 'settings/types']) {
    await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/${path}`);
    await expect(page.getByTestId('notfound.page')).toBeVisible();
    await expect(page.getByTestId('topicconfig')).toHaveCount(0);
  }
  expect(await axeViolations(page)).toEqual([]);
  expect(reads).toEqual([]);
});

test('the settings of a topic: the workflow, the prefix, the types offered, hidden, moved and added, the full list', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/settings`);
  await read(page);
  await expect(page.getByTestId('topicconfig.workflow.used')).toHaveText(
    'This topic uses the workflow Delivery (statuses: 4, transitions: 1).',
  );
  await expect(page.getByTestId('topicconfig.key.state')).toHaveAttribute('data-key', 'none');
  await expect(page.getByTestId('topicconfig.key.numbers')).toHaveText(
    "The numbers of this topic's keys are not started yet.",
  );
  // the default list: the five built-in types and the seven own ones, ten shown
  await expect(page.getByTestId('topicconfig.types.list.item')).toHaveCount(10);
  await expect(page.getByTestId('topicconfig.types.overview.show-all')).toHaveText('Show all 12');
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/settings')).toEqual([]);
  await picture(page, info, '01-topic-settings');

  // the prefix, sealed through its dialog
  await page.getByTestId('topicconfig.key.edit').click();
  const dialog = page.getByTestId('topicconfig.key.dialog');
  await expect(dialog).toBeVisible();
  await dialog.getByTestId('topicconfig.key.field').fill('pay');
  await expect(dialog.getByTestId('topicconfig.key.field')).toHaveValue('pay');
  await checks(page);
  await picture(page, info, '02-key-dialog');
  await dialog.getByTestId('topicconfig.key.save').click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByTestId('topicconfig.notice')).toHaveText('The key prefix is now PAY.');
  await expect(page.getByTestId('topicconfig.key.state')).toHaveText(
    'The key prefix of this topic is PAY: with the numbers of its keys started, its tasks are named PAY-1, PAY-2 and so on.',
  );

  // "Type 05" hidden (the own types follow the built-in ones, the newest first): the topic's own list starts, stored at
  // the hub
  const own = page.getByTestId('topicconfig.types.list.item').filter({ hasText: 'Type 05' });
  await choose(own, 'topicconfig.type.hide');
  await expect(page.getByTestId('topicconfig.notice')).toHaveText('Type 05 is hidden. Tasks that hold it keep it.');
  await expect(page.getByTestId('topicconfig.types.intro')).toContainText('in this order');
  const stored = (await seed.user.request('GET', `/v1/orgs/${seed.org}/topics/${seed.topic}/types`)) as {
    topic: { listed: boolean; hidden: number };
  };
  expect([stored.topic.listed, stored.topic.hidden]).toEqual([true, 1]);
  // "Epic" one step down
  await read(page);
  await choose(page.getByTestId('topicconfig.types.list.item').first(), 'topicconfig.type.down');
  await expect(page.getByTestId('topicconfig.notice')).toHaveText('Epic is now at place 2.');

  // a new own type is not in the list yet: "Add a type" offers it (read again at the next visit of the view)
  await ownType(seed.user, seed.org, 'Chore');
  await read(page);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}`);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/settings`);
  await read(page);
  await page.getByTestId('topicconfig.types.add').click();
  const add = page.getByTestId('topicconfig.add.dialog');
  await expect(add).toBeVisible();
  await expect(add.getByTestId('topicconfig.add.choice')).toHaveValue('0');
  await checks(page);
  await picture(page, info, '03-add-type');
  await add.getByTestId('topicconfig.add.save').click();
  await expect(page.getByTestId('topicconfig.notice')).toHaveText('Chore is offered now.');

  // the full list: every type of the list, the hidden one marked
  await read(page);
  await page.getByTestId('topicconfig.types.overview.show-all').click();
  await expect(page.getByTestId('topicconfig.types.page.read')).toHaveAttribute('data-read', 'true');
  const rows = page.getByTestId('topicconfig.types.page.rows').getByTestId('topicconfig.types.item');
  await expect(rows).toHaveCount(13);
  await expect(page.getByTestId('topicconfig.type.hidden')).toHaveCount(1);
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/settings/types')).toEqual([]);
  await picture(page, info, '04-topic-types-all');
});
