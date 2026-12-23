// The organization's configuration of work management (ADR-906 sections 1, 2 and 10; work package WM-19a) against the
// suite's test hub, which runs with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones:
// - with the switch off there is no entry, the four routes are the not-found page and nothing of them is read;
// - the issue types: the built-in ones and the first ten live own ones, "New type" (name, level, icon, colour) stored
//   at the hub and named, "Edit", "Archive" from the landing page with the focus on what happened, the full list with
//   the archived one and "Restore";
// - the resolutions: the live ones in the hub's order, "New resolution", "Move down" written as the hub's order,
//   "Archive" and the full list;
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

/** The test ID of the element that has the focus ("body" when it fell there). */
const focused = (page: Page): Promise<string> =>
  page.evaluate(() =>
    document.activeElement === document.body ? 'body' : (document.activeElement?.getAttribute('data-testid') ?? ''),
  );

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
}

async function setUp(page: Page, baseURL: string): Promise<Seed> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  return { user, org: ada.org };
}

/** `count` live own types `Type 01` … and one archived type `Old type`, each named. */
async function seedTypes(seed: Seed, count: number): Promise<void> {
  const icons = ['feature', 'improvement', 'spike', 'research', 'incident', 'risk'];
  for (let index = 0; index < count; index += 1) {
    const ref = uuid7();
    await seed.user.request('PUT', `/v1/orgs/${seed.org}/issue-types/${ref}`, {
      level: 'standard',
      icon: icons[index % icons.length],
      color: index % 2 === 0 ? 'blue' : null,
    });
    await writeOrgEvent(seed.user, seed.org, 'type.profile', ref, {
      name: `Type ${String(index + 1).padStart(2, '0')}`,
    });
  }
  const old = uuid7();
  await seed.user.request('PUT', `/v1/orgs/${seed.org}/issue-types/${old}`, {
    level: 'epic',
    icon: 'risk',
    color: 'red',
  });
  await writeOrgEvent(seed.user, seed.org, 'type.profile', old, { name: 'Old type' });
  await seed.user.request('POST', `/v1/orgs/${seed.org}/issue-types/${old}/archive`, {});
}

/** Resolutions named `names` in their order, and one archived resolution `Obsolete`. */
async function seedResolutions(seed: Seed, names: readonly string[]): Promise<string[]> {
  const refs: string[] = [];
  for (const [index, text] of [...names, 'Obsolete'].entries()) {
    const ref = uuid7();
    refs.push(ref);
    await seed.user.request('PUT', `/v1/orgs/${seed.org}/resolutions/${ref}`, { position: index });
    await writeOrgEvent(seed.user, seed.org, 'resolution.profile', ref, { name: text });
  }
  await seed.user.request('POST', `/v1/orgs/${seed.org}/resolutions/${refs.at(-1)!}/archive`, {});
  return refs;
}

/** Opens the menu of `row` and chooses `item`. */
async function choose(row: Locator, menu: string, item: string): Promise<void> {
  await row.getByTestId(`${menu}.more`).click();
  await row.getByTestId(item).click();
}

test('with the switch off there is no entry and no page of the configuration, and nothing of it is read', async ({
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
    const kinds = url.searchParams.get('kinds') ?? '';
    if (request.method() !== 'GET') return;
    if (/\/issue-types|\/resolutions/.test(url.pathname) || /type\.profile|resolution\.profile/.test(kinds)) {
      reads.push(`${request.method()} ${url.pathname}`);
    }
  });
  const seed = await setUp(page, baseURL!);
  for (const path of ['issue-types', 'issue-types/all', 'resolutions', 'resolutions/all']) {
    await navigateInApp(page, `/o/${seed.org}/settings/${path}`);
    await expect(page.getByTestId('notfound.page')).toBeVisible();
    await expect(page.getByTestId('workconfig.types')).toHaveCount(0);
    await expect(page.getByTestId('workconfig.resolutions')).toHaveCount(0);
  }
  // no entry of the two pages in the navigation of the organization
  await expect(page.getByRole('link', { name: 'Issue types', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Resolutions', exact: true })).toHaveCount(0);
  expect(await axeViolations(page)).toEqual([]);
  expect(reads).toEqual([]);
});

test('the issue types: the built-in and the first ten own ones, a new type, its edit, archive and restore', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await seedTypes(seed, 11);
  await navigateInApp(page, `/o/${seed.org}/settings/issue-types`);
  await expect(page.getByTestId('workconfig.types')).toHaveAttribute('data-read', 'true');
  await expect(page.getByTestId('workconfig.built-in.item')).toHaveCount(5);
  const list = page.getByTestId('workconfig.types.list');
  await expect(list.getByTestId('workconfig.type.name')).toHaveText(
    Array.from({ length: 10 }, (_, index) => `Type ${String(index + 1).padStart(2, '0')}`),
  );
  await expect(page.getByTestId('workconfig.types.overview.show-all')).toHaveText('Show all 11');
  await expect(page.getByTestId('workconfig.types.overview.remainder')).toHaveText('Show the archived types (1)');
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/settings/issue-types')).toEqual([]);
  await picture(page, info, '01-issue-types');

  // a new type: its row at the hub, then its sealed name
  await page.getByTestId('workconfig.types.new').click();
  const dialog = page.getByTestId('workconfig.type.dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAccessibleName('New issue type');
  expect(await focused(page)).toBe('workconfig.type.name-field');
  await dialog.getByTestId('workconfig.type.name-field').fill('Spike');
  await dialog.getByTestId('workconfig.type.level').selectOption('subtask');
  await dialog.locator('[data-testid="workconfig.type.icon"][value="spike"]').check();
  await dialog.getByTestId('workconfig.type.color').selectOption('green');
  await expect(dialog.locator('[data-testid="workconfig.type.icon"][value="spike"]')).toBeChecked();
  await checks(page);
  await picture(page, info, '02-type-dialog');
  await dialog.getByTestId('workconfig.type.save').click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByTestId('workconfig.types.notice')).toHaveText('Spike is saved.');
  const answer = (await seed.user.request('GET', `/v1/orgs/${seed.org}/issue-types?archived=true`)) as {
    types: { type_id: string; level: string; icon: string; color: string | null }[];
  };
  const spike = answer.types.find((type) => type.icon === 'spike' && type.level === 'subtask')!;
  expect(spike.color).toBe('green');
  await expect(page.locator(`[data-testid="workconfig.type"][data-type="${spike.type_id}"]`)).toContainText('Spike');

  // its edit: the level stays, the icon changes
  const row = page.getByTestId('workconfig.types.list.item').filter({ hasText: 'Spike' });
  await choose(row, 'workconfig.type.menu', 'workconfig.type.edit');
  await expect(dialog).toHaveAccessibleName('Edit Spike');
  await expect(dialog.getByTestId('workconfig.type.level-fixed')).toHaveText('Sub-task level');
  await dialog.locator('[data-testid="workconfig.type.icon"][value="chore"]').check();
  await picture(page, info, '03-type-edit');
  await dialog.getByTestId('workconfig.type.save').click();
  await expect(dialog).toHaveCount(0);
  await expect(
    page.locator(`[data-testid="workconfig.type"][data-type="${spike.type_id}"] [data-testid="work.icon.chore"]`),
  ).toHaveCount(1);

  // archived from the landing page: the row leaves, the focus goes to what happened, never to the body
  await choose(
    page.getByTestId('workconfig.types.list.item').filter({ hasText: 'Spike' }),
    'workconfig.type.menu',
    'workconfig.type.archive',
  );
  await expect(page.getByTestId('workconfig.types.notice')).toHaveText(
    'Spike is archived. Tasks that hold it keep it.',
  );
  await expect(page.getByTestId('workconfig.types.list.item').filter({ hasText: 'Spike' })).toHaveCount(0);
  await expect.poll(() => focused(page)).toBe('workconfig.types.notice');
  await expect(page.getByTestId('workconfig.types.overview.remainder')).toHaveText('Show the archived types (2)');

  // the full list with the archived ones, and a restore
  await page.getByTestId('workconfig.types.overview.remainder').click();
  await expect(page.getByTestId('workconfig.types.page.read')).toHaveAttribute('data-read', 'true');
  await expect(page.getByTestId('workconfig.types.page.rows').getByTestId('workconfig.types.item')).toHaveCount(13);
  await expect(page.getByTestId('workconfig.type.archived')).toHaveCount(2);
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/settings/issue-types/all')).toEqual([]);
  await picture(page, info, '04-issue-types-all');
  await choose(
    page.getByTestId('workconfig.types.item').filter({ hasText: 'Spike' }),
    'workconfig.type.menu',
    'workconfig.type.restore',
  );
  await expect(page.getByTestId('workconfig.types.notice')).toHaveText('Spike is live again.');
  await expect(page.getByTestId('workconfig.type.archived')).toHaveCount(1);
});

test('the resolutions: the live ones in the hub order, a new one, a move, an archive and the full list', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  const refs = await seedResolutions(seed, ['Fixed', 'Won’t do', 'Duplicate']);
  await navigateInApp(page, `/o/${seed.org}/settings/resolutions`);
  await expect(page.getByTestId('workconfig.resolutions')).toHaveAttribute('data-read', 'true');
  const names = page.getByTestId('workconfig.resolutions.list').getByTestId('workconfig.resolution.name');
  await expect(names).toHaveText(['Fixed', 'Won’t do', 'Duplicate']);
  await expect(page.getByTestId('workconfig.resolutions.overview.remainder')).toHaveText(
    'Show the archived resolutions (1)',
  );
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/settings/resolutions')).toEqual([]);
  await picture(page, info, '05-resolutions');

  // a new one, at the end of the list
  await page.getByTestId('workconfig.resolutions.new').click();
  const dialog = page.getByTestId('workconfig.resolution.dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAccessibleName('New resolution');
  await dialog.getByTestId('workconfig.resolution.name-field').fill('Cannot reproduce');
  await expect(dialog.getByTestId('workconfig.resolution.name-field')).toHaveValue('Cannot reproduce');
  await checks(page);
  await picture(page, info, '06-resolution-dialog');
  await dialog.getByTestId('workconfig.resolution.save').click();
  await expect(dialog).toHaveCount(0);
  await expect(names).toHaveText(['Fixed', 'Won’t do', 'Duplicate', 'Cannot reproduce']);

  // "Fixed" one step down: the hub holds the new order
  await choose(
    page.getByTestId('workconfig.resolutions.list.item').first(),
    'workconfig.resolution.menu',
    'workconfig.resolution.down',
  );
  await expect(page.getByTestId('workconfig.resolutions.notice')).toHaveText('Fixed is now at place 2.');
  await expect(names).toHaveText(['Won’t do', 'Fixed', 'Duplicate', 'Cannot reproduce']);
  const stored = (await seed.user.request('GET', `/v1/orgs/${seed.org}/resolutions`)) as {
    resolutions: { resolution_id: string }[];
  };
  expect(stored.resolutions.slice(0, 3).map((item) => item.resolution_id)).toEqual([refs[1], refs[0], refs[2]]);
  await expect.poll(() => focused(page)).not.toBe('body');

  // archived from the landing page, then the full list with both archived ones
  await choose(
    page.getByTestId('workconfig.resolutions.list.item').filter({ hasText: 'Duplicate' }),
    'workconfig.resolution.menu',
    'workconfig.resolution.archive',
  );
  await expect(page.getByTestId('workconfig.resolutions.notice')).toHaveText(
    'Duplicate is archived. Tasks that hold it keep it.',
  );
  await expect.poll(() => focused(page)).toBe('workconfig.resolutions.notice');
  await page.getByTestId('workconfig.resolutions.overview.remainder').click();
  await expect(page.getByTestId('workconfig.resolutions.page.read')).toHaveAttribute('data-read', 'true');
  await expect(
    page.getByTestId('workconfig.resolutions.page.rows').getByTestId('workconfig.resolutions.item'),
  ).toHaveCount(5);
  await expect(page.getByTestId('workconfig.resolution.archived')).toHaveCount(2);
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/settings/resolutions/all')).toEqual([]);
  await picture(page, info, '07-resolutions-all');
});
