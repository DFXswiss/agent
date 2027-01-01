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
import { writesFor } from '../github/wrapper-keys';
import { ORG } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { StoreState } from '../store/store';
import { PROFILE_KINDS, selectDirectory } from '../tasks/directory';
import { pullOnce, type TasksContext } from '../tasks/pull';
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

/** The verified display names of `user` in `org`, whoever signed them. */
const namesOf = (state: StoreState, org: string, user: string) =>
  [...(state.events[org]?.entries.values() ?? [])].filter(
    (entry) => entry.status === 'verified' && entry.header?.kind === 'member.profile' && entry.header.ref === user,
  );

/** The user's own display names in `org` (verified `member.profile`), oldest first: the ones the user signed and the
 *  ones an active, not revoked agent of `fullAccess` signed for the user (ADR-4749), nobody else's. */
export const selectOwnNames =
  (org: string, user: string, fullAccess: ReadonlySet<unknown>) =>
  (state: StoreState): string[] =>
    namesOf(state, org, user)
      .filter((entry) => writesFor(state, user, entry.header?.author, fullAccess))
      .sort((a, b) => a.scopeSeq - b.scopeSeq)
      .map((entry) => (isRecord(entry.body) ? entry.body.display_name : null))
      .filter((name): name is string => typeof name === 'string');

/** The IDs of the user's active agents with full access: the ones of no session (`GET /v1/me/agents`) and the one of the
 *  hosted orchestrator (`GET /v1/me/orchestrator`). An agent of another session is none. */
async function loadFullAccess(client: TasksContext['client']): Promise<ReadonlySet<unknown>> {
  const [list, hosted] = await Promise.all([
    client.request('GET', '/v1/me/agents'),
    client.request('GET', '/v1/me/orchestrator'),
  ]);
  if (!isRecord(list) || !Array.isArray(list.agents) || !isRecord(hosted)) throw new HubError('unavailable', 200);
  const main = isRecord(hosted.orchestrator) && isRecord(hosted.orchestrator.agent) ? hosted.orchestrator.agent : null;
  return new Set(
    list.agents
      .filter(isRecord)
      .filter((row) => row.state === 'active' && (row.session_id === null || row.agent_id === main?.agent_id))
      .map((row) => row.agent_id),
  );
}

type Profile =
  | { readonly kind: 'org.profile'; readonly name: string }
  | { readonly kind: 'wg.profile'; readonly wg: string; readonly name: string };

/** Seals the profile events with the current `OK`, sends them in one request and reads them into the store (not after
 *  a sign-out: `generation` is the store's when the caller started). */
async function send(
  context: TasksContext,
  org: string,
  profiles: readonly Profile[],
  generation: number,
): Promise<void> {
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
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return;
  await context.ingest(org, org, stored);
}

/** What `renameOrg` did with the default workgroup. */
export interface OrgRenamed {
  readonly defaultWgRenamed: boolean;
}

/** Renames the organization (admins); its default workgroup follows while its name follows the org's. */
export async function renameOrg(context: TasksContext, org: string, input: string): Promise<OrgRenamed> {
  const name = workgroupName(input) ?? refuse('params_invalid');
  const generation = context.store.generation;
  const actor = actorOf(context.store, org);
  const state = actor.log.state;
  if (!state.isAdmin(actor.userId)) refuse('forbidden');
  await pullOnce(context, org, org, { kinds: PROFILE_KINDS });
  // the names below come from the store: never from the next person's
  if (context.store.generation !== generation) refuse('unauthorized');
  const directory = selectDirectory(org)(context.store.getState());
  const current = directory.workgroups.get(state.defaultWg) ?? null;
  const defaultWgRenamed = followsOrg(current, directory.orgName) && current !== name;
  await send(
    context,
    org,
    [
      { kind: 'org.profile', name },
      ...(defaultWgRenamed ? [{ kind: 'wg.profile' as const, wg: state.defaultWg, name }] : []),
    ],
    generation,
  );
  return { defaultWgRenamed };
}

/** What `ensureNames` did. */
export type EnsureNamesResult = 'renamed' | 'kept' | 'not-admin';

/** Writes the names `planNames` asks for when an admin opens `org` (module comment). */
export async function ensureNames(context: TasksContext, org: string): Promise<EnsureNamesResult> {
  const generation = context.store.generation;
  const actor = actorOf(context.store, org);
  const state = actor.log.state;
  if (!state.isAdmin(actor.userId)) return 'not-admin';
  await pullOnce(context, org, org, { kinds: PROFILE_KINDS });
  // the plan below comes from the store: never from the next person's
  if (context.store.generation !== generation) refuse('unauthorized');
  // the private org is named after its founder: another admin's own names never name it (only the workgroup rule)
  const founder = state.member(actor.userId)!.sig === state.founder; // an admin is a member
  // which agents speak for the founder is asked only when a name was signed by another key than the founder's
  const asked =
    founder &&
    state.private &&
    namesOf(context.store.getState(), org, actor.userId).some((entry) => entry.header?.author !== actor.userId);
  const fullAccess = asked ? await loadFullAccess(context.client) : new Set();
  if (context.store.generation !== generation) refuse('unauthorized');
  const store = context.store.getState();
  const directory = selectDirectory(org)(store);
  const plan = planNames(
    state.private,
    directory.orgName,
    directory.workgroups.get(state.defaultWg) ?? null,
    founder ? selectOwnNames(org, actor.userId, fullAccess)(store) : [],
  );
  if (plan.org === null && plan.wg === null) return 'kept';
  await send(
    context,
    org,
    [
      ...(plan.org === null ? [] : [{ kind: 'org.profile' as const, name: plan.org }]),
      ...(plan.wg === null ? [] : [{ kind: 'wg.profile' as const, wg: state.defaultWg, name: plan.wg }]),
    ],
    generation,
  );
  return 'renamed';
}

const attempted = new WeakMap<object, Set<string>>();

/** `ensureNames` at most once per org and store (a sign-in) once it succeeded; a failure is tried at the next open. */
export function ensureNamesOnce(context: TasksContext, org: string): Promise<unknown> {
  let done = attempted.get(context.store);
  if (done === undefined) {
    done = new Set();
    attempted.set(context.store, done);
  }
  const key = `${context.store.getState().me.userId} ${org}`;
  if (done.has(key)) return Promise.resolve(null);
  done.add(key);
  return ensureNames(context, org).catch(() => {
    done!.delete(key);
    return null;
  });
}
