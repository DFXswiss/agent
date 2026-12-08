// Opening and measuring one view of the volume org: a full page load with the passkey unlock, then `measure` (which
// also checks a view opened by its route as a calm page, ADR-796). Before the first signed-in view of a worker the
// volume user gets its own Claude subscriptions (`ownSubscriptions`): records only the user can seal.
import type { Locator, Page, TestInfo } from '@playwright/test';
import { newHeader, sealCredential } from '../../src/core/crypto/credential';
import { unwrapKey } from '../../src/core/crypto/wrap';
import { uuid7 } from '../../src/core/encoding/ids';
import { bodyJson } from '../../src/core/encoding/json';
import { formatTime } from '../../src/core/encoding/time';
import { PageUser } from '../helpers/user.ts';
import { type Measurement, measure } from './budget.ts';
import { director } from './data.ts';
import type { VolumeUser } from './fixtures.ts';
import { knownGap } from './gaps.ts';

export interface ViewSpec {
  /** The measured id (the first of the spec's `COVERS`). */
  readonly id: string;
  /** Path of the view (built from the data set). */
  readonly path: string;
  /** The primary control and what shows that the data is shown. */
  readonly primary: (page: Page) => Locator;
  readonly ready?: (page: Page) => Locator;
  readonly scroll?: (page: Page) => Locator | null;
  readonly also?: readonly string[];
  readonly live?: boolean;
  /** A page without sign-in (static): no passkey unlock. */
  readonly anonymous?: boolean;
}

const SUBSCRIPTION = 'claude_subscription';

/** The body of the volume user's subscription number `index` (`contracts/credentials/claude_subscription.json`): a
 *  name, an address of example.com, a token that is none (every twelfth is not logged in) and its use - shared with the
 *  volume org, or measured only for every sixth, which the seed leaves without reading and usage
 *  (`scripts/hub_test_volume.py` `subscriptions`: the same order, by record ID). */
export function subscriptionBody(index: number, org: string): Record<string, unknown> {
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
 * The volume user's own Claude subscriptions (`counts.subscriptions` of the seed, decisions/KOR-35.md section 20): a
 * subscription record is sealed under its owner's credential key, which only the user's browser holds, so the test's
 * own side writes them as the web client does (`createSubscription` of `core/credentials/subscriptions.ts`: sealed
 * under the user's newest own `CK`, signed by the user, `PUT /v1/subscriptions/{id}` with the mirror of the use). The
 * device double then adds what has no content - readings, usage per person and session, the subscriptions of another
 * owner (`POST /volume/subscriptions`). Records the user has already are kept (a repeat adds only the missing ones).
 */
async function ownSubscriptions(volume: VolumeUser): Promise<void> {
  const wanted = volume.data.counts.subscriptions;
  if (wanted === undefined) throw new Error('the volume seed names no `subscriptions` count');
  await volume.open('/settings');
  await volume.page.getByTestId('settings.page').waitFor({ timeout: 300_000 });
  const user = await PageUser.open(volume.page, volume.recoveryCode);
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
  // IDs in the order of the numbers (one millisecond apart), so the seed finds the same order by ID
  const first = Date.now() - wanted;
  for (let index = have; index < wanted; index += 1) {
    const id = uuid7(first + index);
    const body = subscriptionBody(index, volume.data.org);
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
    await user.request('PUT', `/v1/subscriptions/${id}`, { record, expected_version: 0, use: body.use });
  }
  await director('POST', '/volume/subscriptions', { user_id: user.userId });
}

/** One preparation per volume user (worker): a failure fails every view that needs it with the same message. */
const prepared = new WeakMap<VolumeUser, Promise<void>>();

function prepare(volume: VolumeUser): Promise<void> {
  let found = prepared.get(volume);
  if (found === undefined) {
    found = ownSubscriptions(volume);
    prepared.set(volume, found);
  }
  return found;
}

/** Opens the view with a fresh page load and measures it (a known gap of the project is marked first). */
export async function openView(volume: VolumeUser, info: TestInfo, view: ViewSpec): Promise<Measurement> {
  knownGap(info, view.id);
  if (!view.anonymous) await prepare(volume);
  const since = await volume.open(view.path, !view.anonymous);
  const page = volume.page;
  return measure(page, info, view.id, {
    primary: view.primary(page),
    since,
    ...(view.ready && { ready: view.ready(page) }),
    ...(view.scroll && { scroll: view.scroll(page) }),
    ...(view.also && { also: view.also }),
    ...(view.live && { live: true }),
  });
}

/** The same within the open page after a user action at `since` (a tab, a drawer, a section). */
export async function measureHere(
  volume: VolumeUser,
  info: TestInfo,
  since: number,
  view: Omit<ViewSpec, 'path'>,
): Promise<Measurement> {
  const page = volume.page;
  return measure(page, info, view.id, {
    primary: view.primary(page),
    since,
    ...(view.ready && { ready: view.ready(page) }),
    ...(view.scroll && { scroll: view.scroll(page) }),
    ...(view.also && { also: view.also }),
    ...(view.live && { live: true }),
  });
}
