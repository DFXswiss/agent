// The settings of a topic (ADR-906 sections 1, 2 and 10; work package WM-19b) against the suite's test hub, which runs
// with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones:
// - with the switch off the view and the full list of the types are the not-found page and nothing of them is read;
// - the view `settings` of a topic: the workflow it uses by name with the hub's numbers, its key (none, then the prefix
//   set through its dialog and sealed), the types it offers - the first ten of the default list, a type hidden and one
//   moved (each the whole list stored at the hub), a type added -, and the full list with the hidden one marked;
// - its section "Boards" (WM-19d): the computed default board, a board added (stored with one column per status, its
//   name sealed), a second board stored without a name, a change refused calmly because another writer
//   changed the board meanwhile, the columns renamed and limited, and the quick filters - one with an order refused;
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
import { explained } from './helpers/explained';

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
    if (request.method() === 'GET' && /\/topics\/[^/]+\/(work|types|boards)$/.test(url.pathname)) {
      reads.push(url.pathname);
    }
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
  await expect(page.getByTestId('topicconfig.key.state')).toHaveText('The key prefix of this topic is PAY.');

  // "Type 05" hidden (the own types follow the built-in ones, the newest first): the topic's own list starts, stored at
  // the hub
  const own = page.getByTestId('topicconfig.types.list.item').filter({ hasText: 'Type 05' });
  await choose(own, 'topicconfig.type.hide');
  await expect(page.getByTestId('topicconfig.notice')).toHaveText('Type 05 is hidden. Tasks that hold it keep it.');
  // the notice may stand before the list is read again
  await expect.poll(() => explained(page, 'topicconfig.types.info')).toContain('in this order');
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

interface HubBoard {
  readonly board_id: string;
  readonly computed: boolean;
  readonly mode: string;
  readonly swimlane: string;
  readonly estimate_unit: string;
  readonly version: number;
  readonly columns: { column_id: string; statuses: string[]; wip_max: number | null; archived_at: string | null }[];
}

const hubBoards = async (seed: Seed) =>
  (await seed.user.request('GET', `/v1/orgs/${seed.org}/topics/${seed.topic}/boards`)) as {
    boards: HubBoard[];
    live: number;
  };

test('the boards of a topic: the default board, a board added, its settings, columns and quick filters', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/settings`);
  await read(page);
  const section = page.getByTestId('topicconfig.boards');
  const rows = section.getByTestId('topicconfig.board');

  // the computed default board while the topic has no board of its own: one column per status
  await expect(rows).toHaveCount(1);
  await expect(rows.first().getByTestId('topicconfig.board.name')).toHaveText('Default board');
  await expect(section.getByTestId('topicconfig.boards.intro')).toContainText('no board of its own yet');
  await checks(page);
  await picture(page, info, '05-boards-default', section);

  // a board added: named, Scrum, counted in points; its row stored with one column per status of the default board
  await section.getByTestId('topicconfig.boards.add').click();
  const dialog = page.getByTestId('topicconfig.board.dialog');
  await expect(dialog).toBeVisible();
  await dialog.getByTestId('topicconfig.board.name-field').fill('Delivery board');
  await dialog.getByTestId('topicconfig.board.mode').selectOption('scrum');
  await dialog.getByTestId('topicconfig.board.unit').selectOption('points');
  expect(await explained(page, 'topicconfig.board.start')).toContain('one column per status');
  await checks(page);
  await picture(page, info, '06-board-new');
  await dialog.getByTestId('topicconfig.board.save').click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByTestId('topicconfig.boards.notice')).toHaveText('The board Delivery board is added.');
  const added = await hubBoards(seed);
  expect(added.live).toBe(1);
  const delivery = added.boards[0]!;
  expect([delivery.computed, delivery.mode, delivery.estimate_unit, delivery.columns.length]).toEqual([
    false,
    'scrum',
    'points',
    4,
  ]);

  // a second board stored through the hub's route without a sealed name (as a save whose name failed leaves it)
  const unnamed = uuid7();
  await seed.user.request('PUT', `/v1/orgs/${seed.org}/boards/${unnamed}`, {
    expected_version: 0,
    topic_id: seed.topic,
    mode: 'kanban',
    swimlane: 'assignee',
    estimate_unit: 'tasks',
    columns: [{ column_id: uuid7(), statuses: ['todo'], wip_max: null }],
  });
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}`);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/settings`);
  await read(page);
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0).getByTestId('topicconfig.board.name')).toHaveText('Delivery board');
  await expect(rows.nth(0).getByTestId('topicconfig.board.words')).toHaveText(
    'Scrum, counts in points, swimlanes: none',
  );
  await expect(rows.nth(1).getByTestId('topicconfig.board.name')).toHaveText('Board without a name');
  await expect(section.getByTestId('topicconfig.boards.intro')).toHaveText('Live boards: 2. Archived boards: 0.');
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/settings')).toEqual([]);
  await picture(page, info, '07-boards', section);

  // name and mode of the Scrum board: Kanban stays the agent tool's
  const act = async (row: Locator, item: string) => {
    await row.getByTestId('topicconfig.board.menu.more').click();
    await row.getByTestId(item).click();
  };
  await act(rows.nth(0), 'topicconfig.board.edit');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByTestId('topicconfig.board.name-field')).toHaveValue('Delivery board');
  await expect(dialog.getByTestId('topicconfig.board.scrum')).toContainText('with the agent tool');
  await dialog.getByTestId('topicconfig.board.swimlane').selectOption('epic');
  await checks(page);
  await picture(page, info, '08-board-settings');

  // another writer changes the board meanwhile (a limit of its first column): the save is refused calmly with Reload
  const before = (await hubBoards(seed)).boards[0]!;
  await seed.user.request('PUT', `/v1/orgs/${seed.org}/boards/${before.board_id}`, {
    expected_version: before.version,
    mode: before.mode,
    swimlane: before.swimlane,
    estimate_unit: before.estimate_unit,
    columns: before.columns.map((item, index) => ({
      column_id: item.column_id,
      statuses: item.statuses,
      wip_max: index === 0 ? 5 : item.wip_max,
    })),
  });
  await dialog.getByTestId('topicconfig.board.save').click();
  const failed = dialog.getByTestId('topicconfig.board.failed');
  await expect(failed).toHaveAttribute('data-code', 'version_conflict');
  await expect(failed).toContainText('changed meanwhile, so nothing was saved');
  await checks(page);
  await picture(page, info, '09-board-conflict');
  await failed.getByTestId('topicconfig.board.failed.reload').click();
  await expect(dialog).toHaveCount(0);
  await read(page);
  expect((await hubBoards(seed)).boards[0]!.swimlane).toBe('none');

  // the columns: the first renamed, the second limited
  await act(rows.nth(0), 'topicconfig.board.columns');
  const columns = page.getByTestId('topicconfig.columns.dialog');
  await expect(columns).toBeVisible();
  const column = columns.getByTestId('topicconfig.column');
  await expect(column).toHaveCount(4);
  await expect(column.nth(0).getByTestId('topicconfig.column.wip')).toHaveValue('5');
  await column.nth(0).getByTestId('topicconfig.column.name').fill('Ready');
  await column.nth(1).getByTestId('topicconfig.column.wip').fill('3');
  await checks(page);
  await picture(page, info, '10-board-columns');
  await columns.getByTestId('topicconfig.columns.save').click();
  await expect(columns).toHaveCount(0);
  await expect(page.getByTestId('topicconfig.boards.notice')).toHaveText('The columns are saved.');
  expect((await hubBoards(seed)).boards[0]!.columns[1]!.wip_max).toBe(3);

  // the quick filters: one with an order is refused, one without is kept
  await read(page);
  await act(rows.nth(0), 'topicconfig.board.filters');
  const filters = page.getByTestId('topicconfig.filters.dialog');
  await expect(filters).toBeVisible();
  await filters.getByTestId('topicconfig.filters.add').click();
  const filter = filters.getByTestId('topicconfig.filter').first();
  await filter.getByTestId('topicconfig.filter.name').fill('Mine');
  await filter.getByTestId('topicconfig.filter.query').fill('assignee = currentUser()');
  await filter.getByTestId('topicconfig.filter.pinned').check();
  await filters.getByTestId('topicconfig.filters.add').click();
  const second = filters.getByTestId('topicconfig.filter').nth(1);
  await second.getByTestId('topicconfig.filter.name').fill('Newest');
  await second.getByTestId('topicconfig.filter.query').fill('status = todo order by created');
  await checks(page);
  await picture(page, info, '11-board-filters');
  await filters.getByTestId('topicconfig.filters.save').click();
  await expect(second.getByTestId('topicconfig.filter.problem')).toHaveText('A quick filter takes no order.');
  await checks(page);
  await picture(page, info, '12-filter-refused');
  await second.getByTestId('topicconfig.filter.query').fill('status = todo');
  await filters.getByTestId('topicconfig.filters.save').click();
  await expect(filters).toHaveCount(0);
  await expect(page.getByTestId('topicconfig.boards.notice')).toHaveText('The quick filters are saved.');

  // the board without a name: its quick filters wait for its name, which keeps them
  await read(page);
  await act(rows.nth(1), 'topicconfig.board.filters');
  await expect(filters).toBeVisible();
  await expect(filters.getByTestId('topicconfig.filters.unnamed')).toContainText('Name this board first');
  await expect(filters.getByTestId('topicconfig.filters.save')).toHaveCount(0);
  await checks(page);
  await picture(page, info, '13-board-unnamed');
  await filters.getByTestId('topicconfig.filters.cancel').click();
  await expect(filters).toHaveCount(0);
});
