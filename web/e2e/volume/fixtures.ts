// Fixtures of the volume specs: the data set of the project's lane (seeded by the first worker of the lane,
// decisions/HOT-21.md), one browser user per volume project (worker), onboarded with its own passkey and
// joined as admin to the volume org, kept for every view of the worker (the projects run one worker each). It signs
// in once after the join (the slow first verification of the org's logs) and writes its own Claude subscriptions
// (`ownSubscriptions`); each view is then opened with a page load and the (then fast) passkey unlock. The phone
// project runs with 4× CPU throttling (ADR-086 §4). No browser coverage here: the precise V8 counters would distort
// the measurements (the gate measures the build as it is served); the CSP listener of the suite stays.
import { type BrowserContext, type Page, test as base } from '@playwright/test';
import { newHeader, sealCredential } from '../../src/core/crypto/credential';
import { newHeader as newVaultHeader, sealItem } from '../../src/core/crypto/vault';
import { unwrapKey } from '../../src/core/crypto/wrap';
import { uuid7 } from '../../src/core/encoding/ids';
import { bodyJson } from '../../src/core/encoding/json';
import { formatTime } from '../../src/core/encoding/time';
import {
  CSP_BINDING,
  type CspViolation,
  enterLane,
  startNetFreeSwitch,
  stayOff,
  switchedBrowser,
} from '../fixtures/test.ts';
import { addAuthenticator } from '../helpers/authenticator.ts';
import { joinWithCode } from '../helpers/members.ts';
import { onboard } from '../helpers/onboard.ts';
import { memberKeyOf, writtenAddress } from '../helpers/orgsubs.ts';
import { PageUser } from '../helpers/user.ts';
import { appliedThrottle, calibrate, frozenPages, instrumentation, useCdp } from './budget.ts';
import { director, seed, type VolumeData } from './data.ts';

export interface VolumeUser {
  readonly page: Page;
  readonly userId: string;
  /** The user's own organization, made with its registration (`data.org` is the volume org it joined). */
  readonly ownOrg: string;
  readonly data: VolumeData;
  readonly violations: CspViolation[];
  /** The recovery code of the user (specs that act through the API open its identity with it). */
  readonly recoveryCode: string;
  /** Opens `path` with a page load and the unlock; returns the moment of the unlock gesture (the user's action). */
  open(path: string, unlock?: boolean): Promise<number>;
  /** The switch of the start page of net free (ADR-1189) as the next page load reads it: off, so the views measured
   *  before it keep their page; a spec that measures that start page sets it on and back (`startNetFreeSwitch`). */
  startNetFree: boolean;
}

const listener = `document.addEventListener('securitypolicyviolation', (e) => {
  window['${CSP_BINDING}']({ page: location.href, directive: e.effectiveDirective, blocked: e.blockedURI, sample: e.sample });
});`;

/** Context options of the project's device (viewport, touch, user agent …); `baseURL` from the config. */
export function contextOptions(use: Record<string, unknown>) {
  const keys = ['viewport', 'screen', 'userAgent', 'deviceScaleFactor', 'isMobile', 'hasTouch', 'baseURL', 'locale'];
  return Object.fromEntries(keys.filter((key) => use[key] !== undefined).map((key) => [key, use[key]]));
}

const SUBSCRIPTION = 'claude_subscription';

/** The body of the volume user's subscription number `index` (`contracts/credentials/claude_subscription.json`): a
 *  name, an address of example.com, a token that is none (every twelfth is not logged in) and its use - shared with the
 *  volume org, or measured only for every sixth, which the seed leaves without reading and usage
 *  (`scripts/hub_test_volume.py` `subscriptions`: the same order, by record ID). */
export function subscriptionBody(index: number, org: string): Record<string, unknown> & { readonly email: string } {
  const loggedIn = index % 12 !== 11;
  return {
    ...(loggedIn ? { token: 'volume-token-not-real' } : {}),
    email: `seat-${index + 1}@example.com`,
    kind: loggedIn ? 'setup_token' : 'oauth_login',
    name: `Volume subscription ${String(index + 1).padStart(2, '0')}`,
    ...(index % 8 === 0 ? { note: 'A further subscription of the volume data set' } : {}),
    use: { pool: false, orgs: index % 6 === 5 ? [] : [org] },
  };
}

/**
 * The volume user's own Claude subscriptions (`counts.subscriptions` of the seed, decisions/KOR-35.md section 20),
 * written once per worker while the user is signed in. A subscription record is sealed under its owner's credential
 * key, which only the user's browser holds, so the test's own side writes them as the web client does: sealed under
 * the user's newest own `CK`, signed by the user, `PUT /v1/subscriptions/{id}` with the mirror of the use and the
 * account's address, sealed for the user and for the members of the volume org (ADR-1892 section 6e). In the app a
 * device stores a new record at the end of its login, which this data set has none of; the test acts through
 * `PageUser`, like the suite's other writes through the API. The device double then adds what has no content -
 * readings, usage per person and session, the subscriptions of another owner (`POST /volume/subscriptions`). Records
 * the user has already are kept (a repeat adds only the missing ones).
 */
async function ownSubscriptions(user: PageUser, data: VolumeData): Promise<void> {
  const wanted = data.counts.subscriptions;
  if (wanted === undefined) throw new Error('the volume seed names no `subscriptions` count');
  const listed = (await user.request('GET', '/v1/me/subscriptions')) as { subscriptions: { primary: boolean }[] };
  const have = listed.subscriptions.filter((item) => !item.primary).length;
  const wraps = (await user.request('GET', `/v1/wraps?scope=cred&scope_id=${user.userId}`)) as {
    wraps: { scope: string; scope_id: string; epoch: number; recipient_id: string; wrap: string }[];
  };
  const own = wraps.wraps
    .filter((wrap) => wrap.scope === 'cred' && wrap.scope_id === user.userId && wrap.recipient_id === user.userId)
    .sort((a, b) => b.epoch - a.epoch)[0];
  if (own === undefined) throw new Error('the volume user has no credential key');
  const slot = { scope: 'cred', scope_id: user.userId, epoch: own.epoch, recipient: user.userId };
  const key = await unwrapKey(user.identity.kem, slot, own.wrap);
  const members = have < wanted ? [await memberKeyOf(user, data.org)] : [];
  // IDs in the order of the numbers (one millisecond apart), so the seed finds the same order by ID
  const first = Date.now() - wanted;
  for (let index = have; index < wanted; index += 1) {
    const id = uuid7(first + index);
    const body = subscriptionBody(index, data.org);
    const header = newHeader({
      id,
      owner: user.userId,
      kind: SUBSCRIPTION,
      version: 1,
      epoch: own.epoch,
      author: user.userId,
      ts: formatTime(Date.now()),
    });
    const record = await sealCredential(key, header, bodyJson(body), user.identity.sig.privateKey);
    const written = await writtenAddress({ id, owner: user.userId, epoch: own.epoch, key }, body.email, members);
    await user.request('PUT', `/v1/subscriptions/${id}`, { record, expected_version: 0, use: body.use, ...written });
  }
  await director('POST', '/volume/subscriptions', { user_id: user.userId });
}

/** The body of the volume user's vault item number `index` (`contracts/vault/<kind>.json`): an API key, a login or a
 *  secure note in turn, with a name, a purpose and a tag - values that are none. */
export function vaultBody(index: number): { kind: string; body: Record<string, unknown> } {
  const number = String(index + 1).padStart(2, '0');
  const shared = { name: `Volume item ${number}`, purpose: `Item ${number} of the volume data set`, tags: ['volume'] };
  const kinds = [
    { kind: 'api_key', fields: { key: `volume-key-not-real-${number}`, url: 'https://api.example.com' } },
    { kind: 'login', fields: { password: `volume-password-not-real-${number}`, username: 'volume' } },
    { kind: 'secure_note', fields: { text: `Volume note ${number}` } },
  ];
  const { kind, fields } = kinds[index % kinds.length]!;
  return { kind, body: { ...shared, fields } };
}

/**
 * The volume user's personal vault items (`counts.vault_items` of the seed, ADR-904 S1e), written once per worker while
 * the user is signed in. A personal item is sealed under its owner's credential key, which only the user's browser
 * holds, so the test's own side writes them in the record format the agent tool and the web client share
 * (`core/crypto/vault.ts`, 04-crypto.md section 4.4a, vectors `vault.json`): sealed under the user's newest own `CK`,
 * signed by the user, `PUT /v1/vault/items/{id}` with `expected_version` 0 - the job of `addItem`
 * (`core/vault/items.ts`), which needs the app's store and request client, as `ownSubscriptions` explains. Items the
 * user has already are kept (a repeat adds only the missing ones).
 */
async function ownVaultItems(user: PageUser, data: VolumeData): Promise<void> {
  const wanted = data.counts.vault_items;
  if (wanted === undefined) throw new Error('the volume seed names no `vault_items` count');
  const query = new URLSearchParams({ scope: 'cred', scope_id: user.userId, limit: '200' });
  const listed = (await user.request('GET', `/v1/vault/items?${query.toString()}`)) as { items: unknown[] };
  const wraps = (await user.request('GET', `/v1/wraps?scope=cred&scope_id=${user.userId}`)) as {
    wraps: { scope: string; scope_id: string; epoch: number; recipient_id: string; wrap: string }[];
  };
  const own = wraps.wraps
    .filter((wrap) => wrap.scope === 'cred' && wrap.scope_id === user.userId && wrap.recipient_id === user.userId)
    .sort((a, b) => b.epoch - a.epoch)[0];
  if (own === undefined) throw new Error('the volume user has no credential key');
  const slot = { scope: 'cred', scope_id: user.userId, epoch: own.epoch, recipient: user.userId };
  const key = await unwrapKey(user.identity.kem, slot, own.wrap);
  const first = Date.now() - wanted;
  for (let index = listed.items.length; index < wanted; index += 1) {
    const id = uuid7(first + index);
    const { kind, body } = vaultBody(index);
    const header = newVaultHeader({
      id,
      scope: 'cred',
      scope_id: user.userId,
      kind,
      version: 1,
      epoch: own.epoch,
      author: user.userId,
      ts: formatTime(Date.now()),
    });
    const record = await sealItem(key, header, bodyJson(body), user.identity.sig.privateKey);
    await user.request('PUT', `/v1/vault/items/${id}`, { record, expected_version: 0 });
  }
}

export const test = base.extend<{ volume: VolumeUser }, { lane: string; volumeUser: VolumeUser }>({
  // every context of the worker's browser reads the start page of net free off (ADR-1189), also one a spec opens itself
  // (`anonymous.spec.ts`); the volume user's context sets it per view (`startNetFree` below)
  browser: [async ({ browser }, use) => use(switchedBrowser(browser, () => false)), { scope: 'worker' }],
  // every test of a volume project waits for its lane, also one without a signed-in user (`anonymous.spec.ts`)
  lane: [
    async ({ browserName: _browserName }, use, info) => {
      await use(await enterLane(info.project.name));
    },
    { scope: 'worker', auto: true, timeout: 26 * 60_000 },
  ],
  volumeUser: [
    async ({ browser, lane: _lane }, use, info) => {
      const data = await seed(info.project.name);
      const use_ = info.project.use as Record<string, unknown>;
      const context: BrowserContext = await browser.newContext(contextOptions(use_));
      // the measured sign-in flows of the volume gate are those of a browser that does not stay signed in (rule E-40)
      await stayOff(context);
      // the switch as the spec sets it for the next page load (it wins over the browser's: the newer route)
      let startNetFree = false;
      await startNetFreeSwitch(context, () => startNetFree);
      const violations: CspViolation[] = [];
      await context.exposeBinding(CSP_BINDING, (_source, violation: CspViolation) => {
        violations.push(violation);
      });
      await context.addInitScript({ content: listener });
      await context.addInitScript(instrumentation);
      let page = await context.newPage();
      let authenticator = await addAuthenticator(page);
      useCdp(page, authenticator.cdp);
      const origin = String(use_.baseURL);
      const onboarded = await onboard(page, { origin, name: 'Volume tester' });
      const user = await PageUser.open(page, onboarded.recoveryCode);
      const { code } = (await director('POST', '/volume/invite', {})) as { code: string };
      await joinWithCode(user, origin, code, 'Volume tester');
      await director('POST', '/volume/joined', { user_id: user.userId });
      // the first sign-in after the join (the app learns the new org and the platform role) on a light page
      await page.goto('/settings');
      const started = Date.now();
      await page.getByTestId('login.submit').click({ timeout: 60_000 });
      await page.getByTestId('settings.page').waitFor({ timeout: 300_000 });
      console.log(`KOR-35 ${info.project.name} first sign-in after the join: ${Date.now() - started} ms`);
      // the user's own subscriptions, while it is signed in and before any view is measured
      await ownSubscriptions(user, data);
      // and its personal vault items (ADR-904 S1e)
      await ownVaultItems(user, data);
      const throttle = async () => {
        // measurements only: the set-up above runs at full speed
        const rate = appliedThrottle(info);
        if (rate > 1) await authenticator.cdp.send('Emulation.setCPUThrottlingRate', { rate });
      };
      await throttle();
      /** A frozen tab cannot navigate: a new tab with the same passkey (copied into its own authenticator); if that
       *  passkey gives no PRF there, the recovery code unlocks. */
      let replaced = false;
      const replace = async () => {
        replaced = true;
        const { credentials } = await authenticator.cdp
          .send('WebAuthn.getCredentials', { authenticatorId: authenticator.id })
          .catch(() => ({ credentials: [] }));
        const old = page;
        page = await context.newPage();
        void old.close({ runBeforeUnload: false }).catch(() => undefined);
        authenticator = await addAuthenticator(page);
        for (const credential of credentials)
          await authenticator.cdp.send('WebAuthn.addCredential', { authenticatorId: authenticator.id, credential });
        useCdp(page, authenticator.cdp);
        await throttle();
      };
      // each view: a page load and the passkey unlock (fast once the logs are verified and cached), so a view that
      // breaks the page cannot spoil the next one
      const open = async (path: string, unlock = true): Promise<number> => {
        if (frozenPages.has(page)) await replace();
        if (!unlock) {
          const since = Date.now();
          await page.goto(path, { timeout: 60_000 }).catch(() => page.goto(path));
          return since;
        }
        await page.goto(path, { timeout: 60_000 }).catch(() => page.goto(path));
        await page.getByTestId('login.submit').waitFor({ timeout: 60_000 });
        await calibrate(page, info);
        const since = Date.now();
        await page.getByTestId('login.submit').click();
        const recovery = page.getByTestId('prf-missing.recovery.input');
        const needsCode =
          replaced &&
          (await Promise.race([
            recovery.waitFor({ timeout: 15_000 }).then(() => true),
            page
              .getByTestId('login.page')
              .waitFor({ state: 'detached', timeout: 15_000 })
              .then(() => false),
          ]).catch(() => false));
        if (needsCode) {
          await recovery.fill(onboarded.recoveryCode);
          await page.getByTestId('prf-missing.recovery.submit').click();
        }
        return since;
      };
      await use({
        get page() {
          return page;
        },
        userId: user.userId,
        ownOrg: onboarded.org,
        data,
        violations,
        recoveryCode: onboarded.recoveryCode,
        open,
        get startNetFree() {
          return startNetFree;
        },
        set startNetFree(on: boolean) {
          startNetFree = on;
        },
      });
      await context.close();
    },
    // the seed (about 3 minutes alone, longer beside the other lanes) and the first sign-in after the join
    { scope: 'worker', timeout: 40 * 60_000 },
  ],
  volume: async ({ volumeUser }, use) => {
    const before = volumeUser.violations.length;
    await use(volumeUser);
    const added = volumeUser.violations.slice(before);
    if (added.length) throw new Error(`Content-Security-Policy violations: ${JSON.stringify(added)}`);
  },
});

export { expect } from '@playwright/test';

/** The path of the volume org. */
export const orgPath = (data: VolumeData, rest = ''): string => `/o/${data.org}${rest}`;
