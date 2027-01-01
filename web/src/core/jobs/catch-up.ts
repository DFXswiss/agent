// Job 3 of 06-web.md section 11: catch-up wrapping (04-crypto.md section 5.11, 03-api.md section 4.3). After every log
// change (sign-in, SSE `log` frame) and every `INTERVAL_MS`: `GET /v1/orgs/{org}/catch-up` lists the slots of the
// current epochs (every epoch for an admin reading a workgroup by inheritance, ADR-058) without a wrap that the user may
// create; the browser creates and uploads (`POST /v1/wraps`) only those the verified log confirms (W1/W2, an epoch
// `catchUpEpochs` gives, recipient entitled now, not withheld by the transition rule `compatSkip`, recipient key from
// the verified log – never from the hub):
// - `org`/`wg` slots with the scope keys the user holds (`catchUpWraps` of `core/log`), including every epoch of a
//   workgroup released to DFX support for every person of the support roster of the verified platform log (ADR-096:
//   their keys come from that log's root certifications, never from the hub);
// - the user's own `cred` slots (devices entitled to the user's `CK`, 04-crypto.md section 5.2a): `CK` is opened from
//   the user's own self-wrap of the newest epoch (signature checked with the own identity); slots of another owner
//   or another epoch, and recipients the verified logs do not entitle (`mayWrapCred` over every verified org of the
//   user), are dropped;
// - the organization's own `cred` slots for an admin (`orgCredWraps`, ADR-1892): every epoch of its credential key the
//   user opens, for the admins of the verified log and their agents and never for a device (KM-35), so an admin added
//   later reads the organization's subscriptions and its KAS login.
// Nothing is sent when nothing is left; a run that started before a sign-out sends nothing. The wraps go out one request
// after another, at most `WRAPS_PER_REQUEST` each, so the hub answers each within its maximum (ADR-1191). Right before
// each request, a run checks that the identity, the organization's verified log and the platform log are still the ones it
// confirmed the wraps with; else it starts again with a new offer. The logs of the other organizations matter to the
// user's own `cred` slots alone, which are confirmed once more with the logs of that moment, so the logs that arrive one
// by one at sign-in start no run again. So nobody whose right ended meanwhile gets a key.
import { fail } from '../crypto/errors';
import type { Identity } from '../crypto/keys';
import type { Secret } from '../crypto/secret';
import { unwrapKey, verifyWrap } from '../crypto/wrap';
import { buildWraps, catchUpWraps } from '../log/catchup';
import { excludedFor } from '../log/platform';
import { DEVICE, type OrgState } from '../log/state';
import type { VerifiedLog } from '../log/verify';
import { compareSlots, CRED, mayWrapCred, slotKey, type WrapRecord, type WrapSlot } from '../log/wraps';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { selfWrapperKey } from '../github/wrapper-keys';
import { keyRing, verifiedPlatform } from '../org/batch';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { current, type JobContext, type JobRegistration, type JobRun } from './index';

/** The periodic trigger of catch-up wrapping and pending rotations (06-web.md section 11: every 10 minutes). */
export const INTERVAL_MS = 600_000;

/** How often a run confirms an offer when the organization's log changes meanwhile; that change triggers another run as
 *  well. */
const ATTEMPTS = 3;

/** The wraps of one `POST /v1/wraps` (module comment; as the agent tool's `keywraps.WRAPS_PER_REQUEST`). */
export const WRAPS_PER_REQUEST = 20;

const isSlot = (value: unknown): value is { scope: string; scope_id: string; epoch: number; recipient_id: string } =>
  isRecord(value) &&
  typeof value.scope === 'string' &&
  typeof value.scope_id === 'string' &&
  Number.isSafeInteger(value.epoch) &&
  typeof value.recipient_id === 'string';

/** The hub's offer (`{missing: [slot]}`); a malformed answer fails the run. */
export async function fetchMissing(context: JobContext, org: string): Promise<WrapSlot[]> {
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/catch-up`);
  if (!isRecord(body) || !Array.isArray(body.missing) || !body.missing.every(isSlot)) {
    throw new HubError('unavailable', 200);
  }
  return body.missing.map((slot) => ({
    scope: slot.scope,
    scope_id: slot.scope_id,
    epoch: slot.epoch,
    recipient: slot.recipient_id,
  }));
}

/** What reading the user's own keys needs of the signed-in browser. */
type KeyContext = Pick<JobContext, 'store' | 'client'>;

interface OwnKey {
  readonly epoch: number;
  readonly key: Secret;
}

/** The user's `CK` of the newest epoch the user (or its active agent) wrapped for the user and that opens (`own`), and
 *  whether the hub keeps any wrap for the user at all (`wrapped`: without one the user has no `CK`). */
async function readOwnKey(
  context: KeyContext,
  userId: string,
  identity: Identity,
): Promise<{ readonly wrapped: boolean; readonly own: OwnKey | null }> {
  const body = await context.client.request('GET', `/v1/wraps?scope=cred&scope_id=${encodeURIComponent(userId)}`);
  const wraps = isRecord(body) && Array.isArray(body.wraps) ? body.wraps.filter(isRecord) : [];
  const own = wraps
    .filter((w) => w.scope === CRED && w.scope_id === userId && w.recipient_id === userId)
    .filter((w) => Number.isSafeInteger(w.epoch) && typeof w.wrap === 'string')
    .sort((a, b) => (b.epoch as number) - (a.epoch as number));
  for (const found of own) {
    const slot = { scope: CRED, scope_id: userId, epoch: found.epoch as number, recipient: userId };
    try {
      const wrapper = selfWrapperKey(context.store, userId, identity, found.wrapped_by) ?? fail('author_not_writer');
      await verifyWrap(wrapper, slot, found.wrap as string, found.sig);
      const key = await unwrapKey(identity.kem, slot, found.wrap as string);
      return { wrapped: true, own: { epoch: slot.epoch, key } };
    } catch {
      // a wrap that does not verify or open is skipped (an older one may)
    }
  }
  return { wrapped: own.length > 0, own: null };
}

/** The user's `CK` of the newest epoch the user (or its active agent) wrapped for the user and that opens, or null. */
export async function ownCredentialKey(
  context: KeyContext,
  userId: string,
  identity: Identity,
): Promise<OwnKey | null> {
  return (await readOwnKey(context, userId, identity)).own;
}

/**
 * Hands the user's current `CK` to one more reader, a device that was just assigned: the newest one that opens
 * (`readOwnKey`), and only where the verified logs entitle the device to it, as for the hub's offer. Nothing is sent
 * where the user has no `CK` or the device may not have it; everything else that keeps the device without it is thrown
 * (`decrypt_failed` where no wrap of the user opens).
 */
export async function handOwnKey(
  context: KeyContext,
  userId: string,
  identity: Identity,
  recipient: string,
): Promise<void> {
  const { wrapped, own } = await readOwnKey(context, userId, identity);
  if (own === null) {
    if (wrapped) fail('decrypt_failed');
    return;
  }
  const slot = { scope: CRED, scope_id: userId, epoch: own.epoch, recipient };
  const wraps = await ownCredWraps(context, userId, identity, own, [slot]);
  if (wraps.length > 0) await context.client.request('POST', '/v1/wraps', { body: { wraps } });
}

/** The states of the user's verified, unblocked logs. */
function verifiedStates(context: KeyContext): OrgState[] {
  return Object.values(context.store.getState().orgs.byId).flatMap((entry) =>
    entry.log === null || entry.blocked !== null ? [] : [entry.log.state],
  );
}

/** The slots of the user's own `cred` scope the verified logs of all the user's orgs confirm as they are now. */
function ownCredConfirmed<T>(
  context: KeyContext,
  userId: string,
  items: readonly T[],
  slotOf: (item: T) => WrapSlot,
): T[] {
  const states = verifiedStates(context);
  const platform = verifiedPlatform(context.store);
  const excluded = states.flatMap((state) => excludedFor(platform, state));
  return items.filter((item) => mayWrapCred(states, slotOf(item), userId, slotOf(item).epoch, excluded));
}

/** The wraps of the user's `CK` for the slots the verified logs confirm. */
function ownCredWraps(
  context: KeyContext,
  userId: string,
  identity: Identity,
  own: OwnKey,
  offered: readonly WrapSlot[],
): Promise<WrapRecord[]> {
  const slots = ownCredConfirmed(context, userId, offered, (slot) => slot).sort(compareSlots);
  return buildWraps(identity, slots, () => own.key, verifiedStates(context));
}

/** The `cred` wraps of the offer that the verified logs of all the user's orgs confirm. */
export async function credWraps(
  context: JobContext,
  userId: string,
  identity: Identity,
  offered: readonly WrapSlot[],
): Promise<WrapRecord[]> {
  const mine = offered.filter((slot) => slot.scope === CRED && slot.scope_id === userId);
  if (mine.length === 0) return [];
  const own = await ownCredentialKey(context, userId, identity);
  if (own === null) return [];
  const unique = new Map(mine.filter((slot) => slot.epoch === own.epoch).map((slot) => [slotKey(slot), slot]));
  return ownCredWraps(context, userId, identity, own, [...unique.values()]);
}

/** The wraps of the organization's own credential key the verified log confirms (module comment); a slot of a device is
 *  dropped, whatever the hub offers. */
export async function orgCredWraps(
  context: JobContext,
  log: VerifiedLog,
  userId: string,
  identity: Identity,
  offered: readonly WrapSlot[],
): Promise<WrapRecord[]> {
  const { state } = log;
  const shared = offered.filter((slot) => slot.scope === CRED && slot.scope_id === state.org);
  if (shared.length === 0) return [];
  const held = await import('../credentials/orgkeys').then((orgkeys) => orgkeys.orgKeys(context, state.org));
  const keys = new Map(held.map(({ epoch, key }) => [epoch, key]));
  const excluded = excludedFor(verifiedPlatform(context.store), state);
  const persons = shared.filter((slot) => state.principals.get(slot.recipient)?.kind !== DEVICE);
  const unique = new Map(persons.map((slot) => [slotKey(slot), slot]));
  const slots = [...unique.values()]
    .filter((slot) => keys.has(slot.epoch) && mayWrapCred([state], slot, userId, slot.epoch, excluded))
    .sort(compareSlots);
  return buildWraps(identity, slots, (_scope, _scopeId, epoch) => keys.get(epoch)!, [state]);
}

/** Whether what the wraps were confirmed with still holds: the identity, the verified log of `org` and the platform's. */
function unchanged(before: StoreState, now: StoreState, org: string): boolean {
  if (before.me.userId !== now.me.userId || before.me.identity !== now.me.identity) return false;
  if (before.orgs.platform !== now.orgs.platform) return false;
  const [then, today] = [orgEntry(before.orgs, org), orgEntry(now.orgs, org)];
  return then.log === today.log && then.blocked === today.blocked;
}

/** The wraps the logs of the user's other organizations still confirm (module comment). */
function stillConfirmed(context: JobContext, userId: string, wraps: readonly WrapRecord[]): WrapRecord[] {
  const isOwn = (wrap: WrapRecord) => wrap.scope === CRED && wrap.scope_id === userId;
  const own = wraps.filter(isOwn);
  if (own.length === 0) return [...wraps];
  const slotOf = (wrap: WrapRecord): WrapSlot => ({
    scope: CRED,
    scope_id: userId,
    epoch: wrap.epoch,
    recipient: wrap.recipient_id,
  });
  const confirmed = new Set(ownCredConfirmed(context, userId, own, slotOf));
  return wraps.filter((wrap) => !isOwn(wrap) || confirmed.has(wrap));
}

/** Sends the wraps in requests of at most `WRAPS_PER_REQUEST`; `complete` is false when `still` ended it before. */
async function sendWraps(
  context: JobContext,
  userId: string,
  wraps: readonly WrapRecord[],
  still: () => boolean,
): Promise<{ readonly sent: number; readonly complete: boolean }> {
  let sent = 0;
  for (let start = 0; start < wraps.length; start += WRAPS_PER_REQUEST) {
    if (!still()) return { sent, complete: false };
    const part = stillConfirmed(context, userId, wraps.slice(start, start + WRAPS_PER_REQUEST));
    if (part.length === 0) continue;
    await context.client.request('POST', '/v1/wraps', { body: { wraps: part } });
    sent += part.length;
  }
  return { sent, complete: true };
}

/** One run for `org`, the number of wraps sent; a log of it that changes while the run reads keys or sends starts it
 *  again, at most `ATTEMPTS` times. */
export async function catchUp(context: JobContext, run: JobRun): Promise<number> {
  const { store } = context;
  let sent = 0;
  for (let attempt = 1; attempt <= ATTEMPTS; attempt += 1) {
    const before = store.getState();
    const { userId, identity } = before.me;
    const { log, blocked } = orgEntry(before.orgs, run.org);
    if (userId === null || identity === null || log === null || blocked !== null) return sent;
    const offered = await fetchMissing(context, run.org);
    if (offered.length === 0) return sent;
    const wraps = [
      ...(await catchUpWraps(log, userId, identity, offered, keyRing(store, run.org), verifiedPlatform(store))),
      ...(await credWraps(context, userId, identity, offered)),
      ...(await orgCredWraps(context, log, userId, identity, offered)),
    ];
    const still = () => current(context, run) && unchanged(before, store.getState(), run.org);
    const done = await sendWraps(context, userId, wraps, still);
    sent += done.sent;
    if (!current(context, run) || (wraps.length > 0 ? done.complete : still())) return sent;
  }
  return sent;
}

export const job: JobRegistration = {
  name: 'catch-up',
  order: 30,
  triggers: ['login', 'log', 'interval'],
  run: async (context: JobContext, run: JobRun) => {
    await catchUp(context, run);
  },
};
