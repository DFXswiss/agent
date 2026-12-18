// agent-resources: cpus=8
// The proof screenshots of the DFX Work design (copied by shots/run.sh into <checkout>/web/e2e/shots/ and run with
// shots.config.ts there): every page of the web client against the seeded hub of shots/hub.sh, and the same pages of
// the approved prototype from disk, at the same widths and themes.
//
//   SHOTS_MODE=app|proto   SHOTS_OUT=<dir>   SHOTS_WIDTHS=1470,1100,820,390   SHOTS_THEMES=light,dark
//   app:   SHOTS_ORIGIN=http://localhost:8790 SHOTS_DIRECTOR=http://127.0.0.1:8792
//   proto: SHOTS_PROTO=file:///root/proto/bundle/projects/dfx-work/prototype/index.html
//   SHOTS_ONLY=<page id,...> shoots only those pages.
//
// The browser user (an invented name) is onboarded with a virtual passkey, joins the seeded org as admin and writes
// its own subscriptions as the web client does; the pages are then opened in the app (client-side navigation), each
// screenshot is of the whole page (the viewport is grown to the height of the page's scrolling area).
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { type Page, test } from '@playwright/test';
import { newHeader, sealCredential } from '../../src/core/crypto/credential';
import { newHeader as newVaultHeader, sealItem } from '../../src/core/crypto/vault';
import { unwrapKey } from '../../src/core/crypto/wrap';
import { uuid7 } from '../../src/core/encoding/ids';
import { bodyJson } from '../../src/core/encoding/json';
import { formatTime } from '../../src/core/encoding/time';
import { addAuthenticator } from '../helpers/authenticator.ts';
import { joinWithCode } from '../helpers/members.ts';
import { navigateInApp, onboard } from '../helpers/onboard.ts';
import { PageUser } from '../helpers/user.ts';

const MODE = process.env.SHOTS_MODE ?? 'app';
const OUT = process.env.SHOTS_OUT ?? '/root/shots-out';
const WIDTHS = (process.env.SHOTS_WIDTHS ?? '1470,1100,820,390').split(',').map(Number);
const THEMES = (process.env.SHOTS_THEMES ?? 'light,dark').split(',') as ('light' | 'dark')[];
const ONLY = (process.env.SHOTS_ONLY ?? '').split(',').filter(Boolean);
const ORIGIN = process.env.SHOTS_ORIGIN ?? 'http://localhost:8790';
const DIRECTOR = process.env.SHOTS_DIRECTOR ?? 'http://127.0.0.1:8792';
const PROTO = process.env.SHOTS_PROTO ?? 'file:///root/proto/bundle/projects/dfx-work/prototype/index.html';
const USER_NAME = 'Robin Keller';
const MAX_HEIGHT = 7000;

interface Seed {
  readonly org: string;
  readonly wg: string;
  readonly big_task: string;
  readonly big_session: string;
  readonly tasks: Record<string, string>;
}

type Prep = (page: Page) => Promise<void>;
interface Shot {
  readonly id: string;
  readonly app: (seed: Seed) => string;
  readonly proto: string;
  /** Opens a dialog, sorts a table, chooses a tab ... after the page is shown; a failure is reported, not fatal. */
  readonly prep?: Prep;
  /** Fewer variants (1470 and 390 only) for the sub-states of a page. */
  readonly reduced?: boolean;
  /** The hub's switch `start_net_free` read as off (a page load with the configuration changed in the browser). */
  readonly netFreeOff?: boolean;
}

async function loadWith(page: Page, path: string, netFreeOff: boolean): Promise<void> {
  await page.unroute('**/v1/config').catch(() => undefined);
  if (netFreeOff) {
    await page.route('**/v1/config', async (route) => {
      const response = await route.fetch();
      const body = (await response.json().catch(() => null)) as { features?: Record<string, boolean> } | null;
      if (!response.ok() || body === null) return route.fulfill({ response });
      await route.fulfill({ response, json: { ...body, features: { ...body.features, start_net_free: false } } });
    });
  }
  await page.goto(path);
  const login = page.getByTestId('login.submit');
  // the page may ask for the passkey after the load; a refusal ("Too many attempts") is tried again after a pause
  for (let attempt = 0; attempt < 4; attempt += 1) {
    if (!(await login.isVisible({ timeout: attempt === 0 ? 8000 : 2000 }).catch(() => false))) break;
    await login.click();
    await page.waitForTimeout(4000 + attempt * 4000);
  }
  await page.waitForTimeout(2000);
}

const o = (seed: Seed, rest = '') => `/o/${seed.org}${rest}`;

async function clickFirst(page: Page, selectors: readonly string[]): Promise<void> {
  for (const selector of selectors) {
    const found = page.locator(selector).filter({ visible: true }).first();
    if ((await found.count()) > 0) {
      await found.click({ timeout: 5000 });
      await page.waitForTimeout(700);
      return;
    }
  }
  throw new Error(`none of ${selectors.join(' | ')}`);
}

const tab =
  (name: string): Prep =>
  async (page) => {
    const exact = new RegExp(`^\\s*${name}\\s*(\\d+)?\\s*$`, 'i');
    // the page's own tabs (inside main), never the section's tab bar above it ("Pull requests" is in both)
    const scope = page.locator('main').first();
    for (const role of ['tab', 'link', 'button'] as const) {
      const found = scope.getByRole(role, { name: exact }).filter({ visible: true }).first();
      if ((await found.count()) > 0) {
        await found.click({ timeout: 5000 });
        await page.waitForTimeout(1200);
        return;
      }
    }
    throw new Error(`no tab ${name}`);
  };

/** A page state that does not exist at this width (no sort buttons on the phone): no screenshot, noted as skipped. */
class Skip extends Error {}

const SORT_HEADERS = 'th button, [role="columnheader"] button, button.table-sort, button[aria-sort], th[aria-sort] button';

/** Sorts a table by the column named `column` (a sort button in its header); a page that sorts with a select instead
 *  (`select`, e.g. the prototype's Tasks) chooses `option` there. Without either at this width the shot is skipped. */
const sortBy =
  (column: RegExp, select?: string, option?: string): Prep =>
  async (page) => {
    const headers = page.locator(SORT_HEADERS).filter({ visible: true });
    const named = headers.filter({ hasText: column }).first();
    if ((await named.count()) > 0 || (await headers.count()) > 0) {
      await ((await named.count()) > 0 ? named : headers.first()).click({ timeout: 5000 });
      await page.waitForTimeout(700);
      return;
    }
    if (select && (await page.locator(select).count()) > 0 && !(await page.locator(select).first().isVisible())) {
      // the select sits in a closed disclosure ("More filters and counts"): open it
      const opener = page.locator(`details:has(${select}) > summary`).first();
      if ((await opener.count()) > 0) await opener.click({ timeout: 5000 }).catch(() => undefined);
      await page.waitForTimeout(400);
    }
    const chooser = select ? page.locator(select).filter({ visible: true }).first() : null;
    if (chooser && option && (await chooser.count()) > 0) {
      await chooser.selectOption(option);
      await page.waitForTimeout(700);
      return;
    }
    throw new Skip('no sort buttons at this width');
  };

const sortTable = sortBy(/^\s*(State|Status)/i);
const sortTasks = sortBy(/^\s*(Last activity|Activity|Updated)/i, '#task-sort', 'activity');

const openInvite: Prep = async (page) =>
  clickFirst(page, [
    'button[aria-label*="Invite" i]',
    'button:has-text("Invite user")',
    'button:has-text("Invite")',
    'a:has-text("Invite")',
    '[data-act="member-invite"]',
  ]);

const openLabel: Prep = async (page) =>
  clickFirst(page, [
    'button:has-text("Add label")',
    'button[aria-label*="label" i]',
    'button:has-text("Labels")',
    '[data-testid*="label" i] button',
  ]);

const openAccountMenu: Prep = async (page) =>
  clickFirst(page, [
    '#account-btn',
    'button[aria-label*="Account" i]',
    'header button[aria-haspopup="menu"]:last-of-type',
    'header button:has(svg):right-of(:text("Live"))',
  ]);

const openConfirm: Prep = async (page) => {
  // the remove action of the second member (the first is the user itself): a button of its own, or in its row menu
  const direct = page.locator('button:has-text("Remove")').filter({ visible: true });
  if ((await direct.count()) > 0) {
    await direct.first().click({ timeout: 5000 });
    await page.waitForTimeout(700);
    return;
  }
  await page.locator('button[aria-label^="Actions for"]').filter({ visible: true }).nth(1).click({ timeout: 5000 });
  await page.waitForTimeout(400);
  await clickFirst(page, [
    '[role="menuitem"]:has-text("Remove")',
    'button:has-text("Remove")',
    '[role="menuitem"]:has-text("Revoke")',
    '[role="menuitem"]:has-text("Pause")',
  ]);
};

const SHOTS: readonly Shot[] = [
  { id: 'home', app: (s) => o(s), proto: '#/o/dfx' },
  { id: 'tasks', app: (s) => o(s, '/tasks'), proto: '#/o/dfx/tasks' },
  { id: 'tasks-all', app: (s) => o(s, '/tasks/all'), proto: '#/o/dfx/tasks/all' },
  // the Tasks table with an active sort (the prototype sorts with its Sort select)
  { id: 'tasks-sorted', app: (s) => o(s, '/tasks/all'), proto: '#/o/dfx/tasks/all', prep: sortTasks, reduced: true },
  { id: 'task-details', app: (s) => o(s, `/t/${s.big_task}`), proto: '#/o/dfx/t/t1661' },
  ...[
    'Claude Code',
    'Chat',
    'Sessions',
    'Pull requests',
    'CI',
    'Operations',
    'Consumption',
    'Costs',
    'People',
    'Whiteboard',
    'History',
    'Audit',
  ].map(
    (name): Shot => ({
      id: `task-${name.toLowerCase().replace(/ /g, '-')}`,
      app: (s) => o(s, `/t/${s.big_task}`),
      proto: '#/o/dfx/t/t1661',
      prep: tab(name),
      reduced: true,
    }),
  ),
  { id: 'task-label-dialog', app: (s) => o(s, `/t/${s.big_task}`), proto: '#/o/dfx/t/t1661', prep: openLabel, reduced: true },
  { id: 'session', app: (s) => o(s, `/s/${s.big_session}`), proto: '#/o/dfx/s/s1600m0' },
  { id: 'members', app: (s) => o(s, '/members'), proto: '#/o/dfx/members' },
  { id: 'members-invite-dialog', app: (s) => o(s, '/members'), proto: '#/o/dfx/members', prep: openInvite, reduced: true },
  { id: 'members-confirm-dialog', app: (s) => o(s, '/members'), proto: '#/o/dfx/members', prep: openConfirm, reduced: true },
  { id: 'workgroups', app: (s) => o(s, '/workgroups'), proto: '#/o/dfx/workgroups' },
  { id: 'devices', app: (s) => o(s, '/devices'), proto: '#/o/dfx/devices' },
  { id: 'platform-fleet', app: () => '/platform/fleet', proto: '#/platform/fleet' },
  // a table with an active sort arrow: the devices of the platform sorted by their state
  { id: 'platform-fleet-sorted', app: () => '/platform/fleet', proto: '#/platform/fleet', prep: sortTable, reduced: true },
  { id: 'pulls', app: (s) => o(s, '/pulls'), proto: '#/o/dfx/pulls' },
  { id: 'open-pulls', app: (s) => o(s, '/open-pulls'), proto: '#/o/dfx/repos' },
  { id: 'audit', app: (s) => o(s, '/audit'), proto: '#/o/dfx/audit' },
  { id: 'credit-usage', app: (s) => o(s, '/billing'), proto: '#/o/dfx/billing' },
  { id: 'costs', app: (s) => o(s, '/costs'), proto: '#/o/dfx/costs' },
  { id: 'subscriptions', app: () => '/subscriptions', proto: '#/subscriptions' },
  { id: 'monitoring', app: (s) => o(s, '/monitoring'), proto: '#/o/dfx/monitoring' },
  { id: 'community', app: () => '/community', proto: '#/community' },
  { id: 'orchestrator', app: () => '/orchestrator', proto: '#/orchestrator' },
  { id: 'starts', app: (s) => o(s, '/starts'), proto: '#/o/dfx/starts' },
  { id: 'notifications', app: () => '/notifications', proto: '#/notifications' },
  { id: 'settings-account', app: () => '/settings', proto: '#/settings' },
  { id: 'settings-preferences', app: () => '/settings/preferences', proto: '#/settings/preferences' },
  { id: 'settings-connections', app: () => '/settings/connections', proto: '#/settings/connections' },
  { id: 'settings-vault', app: () => '/settings/connections/vault', proto: '#/settings/connections/vault' },
  { id: 'security', app: () => '/security', proto: '#/security' },
  { id: 'repos', app: (s) => o(s, '/repos'), proto: '#/o/dfx/repos' },
  { id: 'platform-invites', app: () => '/platform/invites', proto: '#/platform/invites' },
  { id: 'github-accounts', app: (s) => o(s, '/github'), proto: '#/o/dfx/github' },
  { id: 'wg-settings', app: (s) => o(s, `/w/${s.wg}/settings`), proto: '#/o/dfx/w/standard/settings' },
  { id: 'milestones', app: (s) => o(s, '/milestones'), proto: '#/o/dfx/milestones' },
  { id: 'monitors', app: () => '/monitors', proto: '#/monitors' },
  { id: 'messages', app: (s) => o(s, '/messages'), proto: '#/o/dfx/messages' },
  { id: 'whiteboard', app: (s) => o(s, '/whiteboard'), proto: '#/o/dfx/whiteboard' },
  { id: 'support', app: () => '/support', proto: '#/support' },
  { id: 'account-menu', app: (s) => o(s), proto: '#/o/dfx', prep: openAccountMenu, reduced: true },
  // Home as the design draws it: the hub's start page of net free switched off (it is on in production)
  { id: 'home-net-free-off', app: (s) => o(s), proto: '#/o/dfx', netFreeOff: true },
];

const height = (width: number) => (width <= 430 ? 844 : 900);

/** Grows the viewport to the height of the page's tallest scrolling area (the app scrolls inside its frame), so one
 *  screenshot holds the whole page; back to the normal height afterwards. */
async function shoot(page: Page, width: number, file: string): Promise<void> {
  const base = height(width);
  const extra = await page.evaluate(() => {
    let most = document.documentElement.scrollHeight - window.innerHeight;
    for (const element of Array.from(document.querySelectorAll<HTMLElement>('body *'))) {
      const style = getComputedStyle(element);
      if (!/(auto|scroll)/.test(style.overflowY) || element.clientHeight < 200) continue;
      if (element.closest('dialog[open], [role="dialog"]')) continue;
      most = Math.max(most, element.scrollHeight - element.clientHeight);
    }
    return Math.max(0, most);
  });
  const tall = Math.min(MAX_HEIGHT, base + extra);
  if (tall > base) {
    await page.setViewportSize({ width, height: tall });
    await page.waitForTimeout(600);
  }
  await page.screenshot({ path: file, animations: 'disabled', caret: 'hide' });
  if (tall > base) await page.setViewportSize({ width, height: base });
}

async function settle(page: Page): Promise<void> {
  await page.waitForTimeout(900);
  await page
    .waitForFunction(() => !document.querySelector('[aria-busy="true"], [data-loading="true"]'), null, {
      timeout: 8000,
    })
    .catch(() => undefined);
  // titles and names are opened in the browser after the rows: wait until no placeholder is left
  await page
    .waitForFunction(() => !/Loading (title|the name)|Loading…|Loading\.\.\./.test(document.body.innerText), null, {
      timeout: 8000,
    })
    .catch(() => undefined);
  await page.waitForTimeout(500);
}

async function director(method: string, path: string, body?: unknown): Promise<unknown> {
  const response = await fetch(`${DIRECTOR}${path}`, {
    method,
    headers: { 'content-type': 'application/json' },
    ...(body !== undefined && { body: JSON.stringify(body) }),
  });
  const data = (await response.json()) as unknown;
  if (!response.ok) throw new Error(`director ${method} ${path}: ${JSON.stringify(data)}`);
  return data;
}

/** The user's own subscriptions, sealed under its credential key as the web client writes them (the pattern of
 *  `e2e/volume/fixtures.ts` `ownSubscriptions`), then the readings and usage of the device double. */
async function ownSubscriptions(user: PageUser, org: string): Promise<void> {
  const listed = (await user.request('GET', '/v1/me/subscriptions')) as { subscriptions: { primary: boolean }[] };
  const have = listed.subscriptions.filter((item) => !item.primary).length;
  const wraps = (await user.request('GET', `/v1/wraps?scope=cred&scope_id=${user.userId}`)) as {
    wraps: { scope: string; scope_id: string; epoch: number; recipient_id: string; wrap: string }[];
  };
  const own = wraps.wraps
    .filter((wrap) => wrap.scope === 'cred' && wrap.scope_id === user.userId && wrap.recipient_id === user.userId)
    .sort((a, b) => b.epoch - a.epoch)[0];
  if (own === undefined) throw new Error('the user has no credential key');
  const key = await unwrapKey(
    user.identity.kem,
    { scope: 'cred', scope_id: user.userId, epoch: own.epoch, recipient: user.userId },
    own.wrap,
  );
  const names = ['Team Max 1', 'Team Max 2', 'Team Pro', 'Design seat', 'Night builds'];
  const first = Date.now() - names.length;
  for (let index = have; index < names.length; index += 1) {
    const id = uuid7(first + index);
    const body = {
      token: 'not-a-real-token',
      email: `seat-${index + 1}@example.com`,
      kind: 'setup_token',
      name: names[index],
      use: { pool: false, orgs: index === 3 ? [] : [org] },
    };
    const header = newHeader({
      id,
      owner: user.userId,
      kind: 'claude_subscription',
      version: 1,
      epoch: own.epoch,
      author: user.userId,
      ts: formatTime(Date.now()),
    });
    const record = await sealCredential(key, header, bodyJson(body), user.identity.sig.privateKey);
    await user.request('PUT', `/v1/subscriptions/${id}`, { record, expected_version: 0, use: body.use });
  }
  await director('POST', '/volume/subscriptions', { user_id: user.userId });
  // and three items of the personal vault (invented values that are none), sealed as the web client seals them
  const items = [
    { kind: 'api_key', body: { name: 'Maps key', purpose: 'Geocoding in the app', tags: [], fields: { key: 'not-a-real-key', url: 'https://api.example.com' } } },
    { kind: 'login', body: { name: 'Staging admin', purpose: 'Release checks', tags: [], fields: { username: 'robin', password: 'not-a-real-password' } } },
    { kind: 'secure_note', body: { name: 'Release checklist', purpose: 'Steps before a release', tags: [], fields: { text: 'Tag, notes, deploy.' } } },
  ];
  const vaultFirst = Date.now() - items.length;
  for (const [index, item] of items.entries()) {
    const id = uuid7(vaultFirst + index);
    const header = newVaultHeader({
      id,
      scope: 'cred',
      scope_id: user.userId,
      kind: item.kind,
      version: 1,
      epoch: own.epoch,
      author: user.userId,
      ts: formatTime(Date.now()),
    });
    const record = await sealItem(key, header, bodyJson(item.body), user.identity.sig.privateKey);
    await user.request('PUT', `/v1/vault/items/${id}`, { record, expected_version: 0 }).catch((error: unknown) => {
      console.log(`vault item ${index}: ${String(error)}`);
    });
  }
}

async function signInApp(page: Page): Promise<Seed> {
  const seed = ((await director('GET', '/volume/seed')) as { data: Seed }).data;
  await addAuthenticator(page);
  const onboarded = await onboard(page, { origin: ORIGIN, name: USER_NAME });
  const user = await PageUser.open(page, onboarded.recoveryCode);
  const { code } = (await director('POST', '/volume/invite', {})) as { code: string };
  await joinWithCode(user, ORIGIN, code, USER_NAME);
  await director('POST', '/volume/joined', { user_id: user.userId });
  // the first sign-in after the join (the app learns the new org)
  await page.goto('/settings');
  const login = page.getByTestId('login.submit');
  if (await login.isVisible({ timeout: 15_000 }).catch(() => false)) await login.click();
  await page.getByTestId('settings.page').waitFor({ timeout: 300_000 });
  await ownSubscriptions(user, seed.org);
  await navigateInApp(page, `/o/${seed.org}`);
  await page.waitForTimeout(4000);
  return seed;
}

test.describe.configure({ mode: 'serial' });
test.setTimeout(4 * 60 * 60_000);

test(`shots ${MODE}`, async ({ browser }) => {
  mkdirSync(OUT, { recursive: true });
  const context = await browser.newContext({
    viewport: { width: WIDTHS[0]!, height: height(WIDTHS[0]!) },
    deviceScaleFactor: 1,
    ...(MODE === 'app' && { baseURL: ORIGIN }),
  });
  const page = await context.newPage();
  const report: string[] = [];
  let seed: Seed | null = null;
  if (MODE === 'app') seed = await signInApp(page);
  const shots = SHOTS.filter((shot) => ONLY.length === 0 || ONLY.includes(shot.id));
  for (const theme of THEMES) {
    await page.emulateMedia({ colorScheme: theme });
    if (MODE === 'proto') {
      await context.addInitScript(`try { localStorage.setItem('proto-theme', '${theme}'); } catch {}`);
    }
    for (const width of WIDTHS) {
      await page.setViewportSize({ width, height: height(width) });
      for (const shot of shots) {
        if (shot.reduced && width !== WIDTHS[0] && width !== WIDTHS[WIDTHS.length - 1]) continue;
        const file = join(OUT, `${shot.id}-${width}-${theme}.png`);
        try {
          if (MODE === 'app' && shot.netFreeOff) {
            await loadWith(page, shot.app(seed!), true);
          } else if (MODE === 'app') {
            await navigateInApp(page, shot.app(seed!));
          } else {
            await page.goto(`${PROTO}${shot.proto}`);
            await page.evaluate((mode) => {
              try {
                localStorage.setItem('proto-theme', mode);
              } catch {
                /* file pages without storage */
              }
            }, theme);
            await page.reload();
          }
          await settle(page);
          if (shot.prep) await shot.prep(page);
          await shoot(page, width, file);
          report.push(`${file}\tok`);
        } catch (error) {
          if (error instanceof Skip) {
            report.push(`${file}\tskipped: ${error.message}`);
            continue;
          }
          report.push(`${file}\tfailed: ${String(error).split('\n')[0]}`);
          await page.screenshot({ path: file }).catch(() => undefined);
        } finally {
          await page.keyboard.press('Escape').catch(() => undefined);
          // back to the hub's own configuration for the next page
          if (MODE === 'app' && shot.netFreeOff) await loadWith(page, shot.app(seed!), false).catch(() => undefined);
        }
      }
    }
  }
  writeFileSync(join(OUT, 'report.tsv'), `${report.join('\n')}\n`);
  await context.close();
});
