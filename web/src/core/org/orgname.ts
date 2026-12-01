// The name of an organization and of its default workgroup (twin of `agent_platform/orgname.py`). The default
// workgroup is named like its organization. Both names are `org.profile` and `wg.profile` events of the org scope
// sealed with the current `OK`; the hub cannot read them, so the client that writes a name keeps the two together:
//
// - `renameOrg` (admins): a new `org.profile`; the default workgroup gets the new name in the same request while its
//   name is still the old name of the organization or one of the names earlier clients gave every default workgroup
//   (`LEGACY_WG_NAMES`). A name chosen on purpose stays.
// - `ensureDefaultWorkgroupName`: an org an admin opens whose default workgroup is still called by such an earlier
//   name gets the organization's name for it, without a question; `…Once` at most once per org and sign-in.
// Both write only after the org's profiles were pulled completely (a failed pull writes nothing).
import { uuid7 } from '../encoding/ids';
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { newHeader, sealEvent } from '../crypto/event';
import { ORG } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { PROFILE_KINDS, selectDirectory } from '../tasks/directory';
import { pullOnce, type TasksContext } from '../tasks/pull';
import { actorOf, keyRing, refuse } from './batch';
import { workgroupName } from './workgroups';

/** The names earlier clients gave every default workgroup (per locale). */
export const LEGACY_WG_NAMES: ReadonlySet<string> = new Set(['Default', 'Standard']);

/** Whether the default workgroup's name still follows the org's: the old org name or an earlier default name. */
export function followsOrg(wgName: string | null, orgName: string | null): boolean {
  return wgName !== null && (wgName === orgName || LEGACY_WG_NAMES.has(wgName));
}

type Profile = { readonly kind: 'org.profile' } | { readonly kind: 'wg.profile'; readonly wg: string };

/** Seals the profile events with the current `OK`, sends them in one request and reads them into the store. */
async function send(context: TasksContext, org: string, name: string, profiles: readonly Profile[]): Promise<void> {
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
        bodyJson({ name }),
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
  await context.ingest(org, org, stored);
}

/** What `renameOrg` did with the default workgroup. */
export interface OrgRenamed {
  readonly defaultWgRenamed: boolean;
}

/** Renames the organization (admins); its default workgroup follows while its name follows the org's. */
export async function renameOrg(context: TasksContext, org: string, input: string): Promise<OrgRenamed> {
  const name = workgroupName(input) ?? refuse('params_invalid');
  const actor = actorOf(context.store, org);
  const state = actor.log.state;
  if (!state.isAdmin(actor.userId)) refuse('forbidden');
  await pullOnce(context, org, org, { kinds: PROFILE_KINDS });
  const directory = selectDirectory(org)(context.store.getState());
  const current = directory.workgroups.get(state.defaultWg) ?? null;
  const defaultWgRenamed = followsOrg(current, directory.orgName) && current !== name;
  await send(context, org, name, [
    { kind: 'org.profile' },
    ...(defaultWgRenamed ? [{ kind: 'wg.profile' as const, wg: state.defaultWg }] : []),
  ]);
  return { defaultWgRenamed };
}

/** What `ensureDefaultWorkgroupName` did. */
export type DefaultWgNameResult = 'renamed' | 'kept' | 'not-admin';

/** Names the default workgroup of `org` like the org if it still has an earlier default name (module comment). */
export async function ensureDefaultWorkgroupName(context: TasksContext, org: string): Promise<DefaultWgNameResult> {
  const actor = actorOf(context.store, org);
  const state = actor.log.state;
  if (!state.isAdmin(actor.userId)) return 'not-admin';
  await pullOnce(context, org, org, { kinds: PROFILE_KINDS });
  const directory = selectDirectory(org)(context.store.getState());
  const current = directory.workgroups.get(state.defaultWg) ?? null;
  const orgName = directory.orgName;
  if (orgName === null || current === null || !LEGACY_WG_NAMES.has(current) || current === orgName) return 'kept';
  await send(context, org, orgName, [{ kind: 'wg.profile', wg: state.defaultWg }]);
  return 'renamed';
}

const attempted = new WeakMap<object, Set<string>>();

/** `ensureDefaultWorkgroupName` at most once per org and store (a sign-in) once it succeeded; a failure is tried at
 * the next open. */
export function ensureDefaultWorkgroupNameOnce(context: TasksContext, org: string): Promise<unknown> {
  let done = attempted.get(context.store);
  if (done === undefined) {
    done = new Set();
    attempted.set(context.store, done);
  }
  const key = `${context.store.getState().me.userId} ${org}`;
  if (done.has(key)) return Promise.resolve(null);
  done.add(key);
  return ensureDefaultWorkgroupName(context, org).catch(() => {
    done!.delete(key);
    return null;
  });
}
