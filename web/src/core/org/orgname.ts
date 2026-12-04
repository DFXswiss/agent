// The name of an organization and of its default workgroup (twin of `agent_platform/orgname.py`). The default
// workgroup is named like its organization; the private organization of a registration and its default workgroup are
// named "Privat <own display name>" (`privateName`). The names are `org.profile` and `wg.profile` events of the org
// scope sealed with the current `OK`; the hub cannot read them, so the client that writes a name keeps them together:
//
// - `renameOrg` (admins): a new `org.profile`; the default workgroup gets the new name in the same request while its
//   name still follows the org's (`followsOrg`). A name chosen on purpose stays.
// - `ensureNames`: an org an admin opens gets the names `planNames` asks for, without a question: a default workgroup
//   still called by an earlier default name (`LEGACY_WG_NAMES`) is named like the org; a private org still called
//   "Private"/"Privat" or "Privat <an earlier own name>" – after the founder changed the own display name – is named
//   "Privat <own name>", together with its default workgroup while that still follows. Only the founder's opening
//   names the private org (its signing key is `state.founder`); for another admin only the workgroup rule applies.
//   `…Once` at most once per org and sign-in.
// Both write only after the org's profiles were pulled completely (a failed pull writes nothing).
import { LEGACY_PRIVATE_NAMES, privateName } from '../account/genesis';
import { uuid7 } from '../encoding/ids';
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { newHeader, sealEvent } from '../crypto/event';
import { ORG } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { StoreState } from '../store/store';
import { PROFILE_KINDS, selectDirectory } from '../tasks/directory';
import { assertStoreGeneration, pullOnceAtGeneration, type TasksContext } from '../tasks/pull';
import { actorOf, keyRing, refuse } from './batch';
import { workgroupName } from './workgroups';

/** The names earlier clients gave every default workgroup (per locale). */
export const LEGACY_WG_NAMES: ReadonlySet<string> = new Set(['Default', 'Standard']);

/** Whether the default workgroup's name still follows the org's: the org name or an earlier default name. */
export function followsOrg(wgName: string | null, orgName: string | null): boolean {
  return wgName !== null && (wgName === orgName || LEGACY_WG_NAMES.has(wgName));
}

/** The new names of an opening (null: unchanged). */
export interface NamePlan {
  readonly org: string | null;
  readonly wg: string | null;
}

const UNCHANGED: NamePlan = { org: null, wg: null };

/**
 * The names an opening writes (module comment). `ownNames`: the user's own display names in the org, oldest first
 * (the newest is the current one).
 */
export function planNames(
  isPrivate: boolean,
  org: string | null,
  wg: string | null,
  ownNames: readonly string[],
): NamePlan {
  const own = ownNames.at(-1);
  if (isPrivate && own !== undefined && org !== null) {
    const target = privateName(own);
    const earlier = new Set([...ownNames.map(privateName), ...LEGACY_PRIVATE_NAMES]);
    if (earlier.has(org)) {
      // the old org name is one of `earlier`, so a workgroup named like the org follows too
      const follows = wg !== null && (earlier.has(wg) || LEGACY_WG_NAMES.has(wg));
      return { org: org === target ? null : target, wg: follows && wg !== target ? target : null };
    }
  }
  if (org === null || wg === null || !LEGACY_WG_NAMES.has(wg) || wg === org) return UNCHANGED;
  return { org: null, wg: org };
}

/** The user's own display names in `org` (verified `member.profile`), oldest first. */
export const selectOwnNames =
  (org: string, user: string) =>
  (state: StoreState): string[] =>
    [...(state.events[org]?.entries.values() ?? [])]
      .filter(
        (entry) =>
          entry.status === 'verified' &&
          entry.header?.kind === 'member.profile' &&
          entry.header.ref === user &&
          entry.header.author === user,
      )
      .sort((a, b) => a.scopeSeq - b.scopeSeq)
      .map((entry) => (isRecord(entry.body) ? entry.body.display_name : null))
      .filter((name): name is string => typeof name === 'string');

type Profile =
  | { readonly kind: 'org.profile'; readonly name: string }
  | { readonly kind: 'wg.profile'; readonly wg: string; readonly name: string };

/** Seals the profile events with the current `OK`, sends them in one request and reads them into the store. */
async function send(context: TasksContext, org: string, profiles: readonly Profile[]): Promise<void> {
  const generation = context.store.generation;
  const actor = actorOf(context.store, org);
  const state = actor.log.state;
  const epoch = state.epoch(ORG, org);
  const orgKey = keyRing(context.store, org)(ORG, org, epoch) ?? refuse('epoch_stale');
  const now = context.now();
  const events = await Promise.all(
    profiles.map((profile) =>
      sealEvent(
        orgKey,
        newHeader({
          id: uuid7(now),
          org,
          scope: ORG,
          scope_id: org,
          epoch,
          author: actor.userId,
          kind: profile.kind,
          ts: formatTime(now),
          lh: actor.log.head.seq,
          ...(profile.kind === 'wg.profile' ? { wg: profile.wg } : {}),
        }),
        bodyJson({ name: profile.name }),
        actor.identity.sig.privateKey,
      ),
    ),
  );
  assertStoreGeneration(context.store, generation);
  const answer = await context.client.request('POST', '/v1/events', {
    body: { events: events.map((event) => ({ event })) },
  });
  const results = isRecord(answer) && Array.isArray(answer.results) ? answer.results : [];
  const stored = events.map((event, index) => {
    const result: unknown = results[index];
    if (!isRecord(result) || result.scope_id !== org || !Number.isSafeInteger(result.scope_seq)) {
      throw new HubError('unavailable', 200);
    }
    return { scope_seq: result.scope_seq as number, received_at: null, event };
  });
  assertStoreGeneration(context.store, generation);
  await context.ingest(org, org, stored);
}

/** What `renameOrg` did with the default workgroup. */
export interface OrgRenamed {
  readonly defaultWgRenamed: boolean;
}

/** Renames the organization (admins); its default workgroup follows while its name follows the org's. */
export async function renameOrg(context: TasksContext, org: string, input: string): Promise<OrgRenamed> {
  const generation = context.store.generation;
  const name = workgroupName(input) ?? refuse('params_invalid');
  const actor = actorOf(context.store, org);
  const state = actor.log.state;
  if (!state.isAdmin(actor.userId)) refuse('forbidden');
  await pullOnceAtGeneration(context, generation, org, org, { kinds: PROFILE_KINDS });
  const directory = selectDirectory(org)(context.store.getState());
  const current = directory.workgroups.get(state.defaultWg) ?? null;
  const defaultWgRenamed = followsOrg(current, directory.orgName) && current !== name;
  await send(context, org, [
    { kind: 'org.profile', name },
    ...(defaultWgRenamed ? [{ kind: 'wg.profile' as const, wg: state.defaultWg, name }] : []),
  ]);
  return { defaultWgRenamed };
}

/** What `ensureNames` did. */
export type EnsureNamesResult = 'renamed' | 'kept' | 'not-admin';

/** `all` also applies the founder's private-org name; the fallback applies only the independent workgroup rule. */
export type EnsureNamesMode = 'all' | 'default-workgroup';

/** Writes the names `planNames` asks for when an admin opens `org` (module comment). */
export async function ensureNames(
  context: TasksContext,
  org: string,
  mode: EnsureNamesMode = 'all',
): Promise<EnsureNamesResult> {
  const generation = context.store.generation;
  const actor = actorOf(context.store, org);
  const state = actor.log.state;
  if (!state.isAdmin(actor.userId)) return 'not-admin';
  await pullOnceAtGeneration(context, generation, org, org, { kinds: PROFILE_KINDS });
  const store = context.store.getState();
  const directory = selectDirectory(org)(store);
  // the private org is named after its founder: another admin's own names never name it (only the workgroup rule)
  const founder = state.member(actor.userId)!.sig === state.founder; // an admin is a member
  const workgroup = directory.workgroups.get(state.defaultWg) ?? null;
  const plan =
    mode === 'all'
      ? planNames(state.private, directory.orgName, workgroup, founder ? selectOwnNames(org, actor.userId)(store) : [])
      : planNames(false, directory.orgName, workgroup, []);
  if (plan.org === null && plan.wg === null) return 'kept';
  await send(context, org, [
    ...(plan.org === null ? [] : [{ kind: 'org.profile' as const, name: plan.org }]),
    ...(plan.wg === null ? [] : [{ kind: 'wg.profile' as const, wg: state.defaultWg, name: plan.wg }]),
  ]);
  return 'renamed';
}

interface NameAttempt {
  allDone: boolean;
  defaultWorkgroupDone: boolean;
  pending: { readonly mode: EnsureNamesMode; readonly promise: Promise<EnsureNamesResult | null> } | null;
}

const attempted = new WeakMap<object, Map<string, NameAttempt>>();

/**
 * Runs one naming mode at a time per org and store. A successful full attempt is authoritative for the fallback;
 * failures set no once marker, so a waiting attempt or the next opening may retry.
 */
export function ensureNamesOnce(
  context: TasksContext,
  org: string,
  mode: EnsureNamesMode = 'all',
): Promise<EnsureNamesResult | null> {
  let attempts = attempted.get(context.store);
  if (attempts === undefined) {
    attempts = new Map();
    attempted.set(context.store, attempts);
  }
  const generation = context.store.generation;
  const key = `${generation} ${context.store.getState().me.userId} ${org}`;
  let attempt = attempts.get(key);
  if (attempt === undefined) {
    attempt = { allDone: false, defaultWorkgroupDone: false, pending: null };
    attempts.set(key, attempt);
  }
  if (attempt.allDone || (mode === 'default-workgroup' && attempt.defaultWorkgroupDone)) {
    return Promise.resolve(null);
  }
  if (attempt.pending !== null) {
    if (attempt.pending.mode === mode) return attempt.pending.promise;
    return attempt.pending.promise.then(() =>
      context.store.generation === generation ? ensureNamesOnce(context, org, mode) : null,
    );
  }
  const pending = (async () => {
    try {
      const result = await ensureNames(context, org, mode);
      if (mode === 'all') attempt!.allDone = true;
      else attempt!.defaultWorkgroupDone = true;
      return result;
    } catch {
      return null;
    } finally {
      attempt!.pending = null;
    }
  })();
  attempt.pending = { mode, promise: pending };
  return pending;
}
