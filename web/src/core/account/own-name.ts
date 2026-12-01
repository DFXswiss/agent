// The user's own display name for a new membership (KOR-36): the hub cannot know it (it is sealed per org in the
// user's `member.profile`, ADR-003), so the unlocked browser reads it from the user's orgs – the given order (the
// landing org first), the first verified own `member.profile` wins; profiles not in the store yet are pulled once.
// '' if no org has one (no org, nothing readable). A name an admin gave the user is never the user's own.
//
// `ensureOwnName` writes the own name into an org the user opens without having one there (ADR-073): no dialog, no
// question – a display name is no access credential. It writes only after the org's profiles were pulled completely
// (a failed pull writes nothing), only with the current org key, and at most once per org and sign-in.
import { memberProfile } from './member-profile';
import { ORG } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { actorOf, keyRing } from '../org/batch';
import { selectOwnName } from '../org/members';
import { PROFILE_KINDS } from '../tasks/directory';
import { assertStoreGeneration, pullOnceAtGeneration, type TasksContext } from '../tasks/pull';

export async function ownDisplayName(context: TasksContext, orgs: readonly string[], userId: string): Promise<string> {
  const generation = context.store.generation;
  for (const org of orgs) {
    const read = () => selectOwnName(org, userId)(context.store.getState());
    if (read() === '') {
      await pullOnceAtGeneration(context, generation, org, org, { kinds: PROFILE_KINDS }).catch(() => 0);
    }
    assertStoreGeneration(context.store, generation);
    const name = read();
    if (name !== '') return name;
  }
  return '';
}

/** What `ensureOwnName` did. */
export type OwnNameResult = 'present' | 'written' | 'unknown' | 'no-key';

/** The result of the once wrapper (`failed` is retryable; `null` means a completed attempt already exists). */
export type OwnNameOnceResult = OwnNameResult | 'failed' | null;

interface OwnNameAttempts {
  readonly done: Set<string>;
  readonly pending: Map<string, Promise<OwnNameOnceResult>>;
}

const attempted = new WeakMap<object, OwnNameAttempts>();

/**
 * Writes the user's own name into `org` if it has none there (module comment). `orgs`: the user's orgs, the own name
 * is taken from the first other one that has it. Throws the pull's or the hub's error.
 */
export async function ensureOwnName(
  context: TasksContext,
  org: string,
  orgs: readonly string[],
): Promise<OwnNameResult> {
  const generation = context.store.generation;
  const actor = actorOf(context.store, org);
  await pullOnceAtGeneration(context, generation, org, org, { kinds: PROFILE_KINDS });
  if (selectOwnName(org, actor.userId)(context.store.getState()) !== '') return 'present';
  const name = await ownDisplayName(
    context,
    orgs.filter((other) => other !== org),
    actor.userId,
  );
  assertStoreGeneration(context.store, generation);
  if (name === '') return 'unknown';
  const state = actor.log.state;
  const epoch = state.epoch(ORG, org);
  const orgKey = keyRing(context.store, org)(ORG, org, epoch);
  if (orgKey === null) return 'no-key';
  const event = await memberProfile(org, epoch, orgKey, actor, name, actor.log.head.seq, context.now());
  assertStoreGeneration(context.store, generation);
  const answer = await context.client.request('POST', '/v1/events', { body: { events: [{ event }] } });
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : null;
  if (!isRecord(result) || result.scope_id !== org || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  assertStoreGeneration(context.store, generation);
  await context.ingest(org, org, [{ scope_seq: result.scope_seq as number, received_at: null, event }]);
  return 'written';
}

/**
 * `ensureOwnName` at most once per org and store (a sign-in) once it succeeded. Concurrent callers share the same
 * attempt; a failure is reported distinctly and is tried at the next open.
 */
export function ensureOwnNameOnce(
  context: TasksContext,
  org: string,
  orgs: readonly string[],
): Promise<OwnNameOnceResult> {
  let attempts = attempted.get(context.store);
  if (attempts === undefined) {
    attempts = { done: new Set(), pending: new Map() };
    attempted.set(context.store, attempts);
  }
  const key = `${context.store.generation} ${context.store.getState().me.userId} ${org}`;
  if (attempts.done.has(key)) return Promise.resolve(null);
  const active = attempts.pending.get(key);
  if (active !== undefined) return active;
  const pending = ensureOwnName(context, org, orgs)
    .then((result) => {
      attempts!.done.add(key);
      return result;
    })
    .catch(() => 'failed' as const)
    .finally(() => attempts!.pending.delete(key));
  attempts.pending.set(key, pending);
  return pending;
}
