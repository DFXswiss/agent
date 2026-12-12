// The sealed texts of a milestone (ADR-1049 section 2): its title and goal (`milestone.profile`, `ref` = the
// milestone) and the text of each checklist item (`milestone.item`, `ref` = the item), sealed under the key of the
// milestone's scope - the organization's for a milestone of the organization, its workgroup's otherwise. The hub stores
// the events and never opens them; it hands the newest one of each `ref` back with its answers (`profiles`,
// `item_texts`).
//
// - `sealText` seals a body for the hub request that writes it in the same transaction (create, edit, add an item): the
//   event is not posted on its own.
// - `openText` opens one event of an answer the way the event reader opens a streamed one (04-crypto.md section 5.12):
//   the reader checks against the verified log, the header must name the kind, the scope and the `ref` it was handed
//   for, and the scope key of its epoch opens it. Anything else - no log, no key, a refused check, a body of another
//   form - is null: the page shows the neutral label and the hub's figures (ADR-906 invariant 16), never an ID.
// Nothing is kept: every load opens what its answer holds (CONTRIBUTING.md, "The frontend shows what the database
// holds").
import { b64uDecode } from '../encoding/b64u';
import { fromUtf8 } from '../encoding/bytes';
import { uuid7 } from '../encoding/ids';
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { newHeader, openEvent, sealEvent } from '../crypto/event';
import { checkEvent } from '../log/events';
import { excludedFor } from '../log/platform';
import { epochKey, ORG, WG } from '../log/state';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { Store } from '../store/store';
import { authorsOf } from '../support/names';
import type { TasksContext } from '../tasks/pull';
import { SendError } from '../tasks/send';
import { MILESTONE_ITEM, MILESTONE_PROFILE } from '../work/kinds';

/** The most characters of a title (one line), a goal and a checklist item (section 2). */
export const TITLE_MAX = 120;
export const GOAL_MAX = 500;
export const ITEM_MAX = 300;

/** The scope a milestone's texts are sealed in. */
export interface TextScope {
  readonly scope: typeof ORG | typeof WG;
  readonly id: string;
}

export const textScope = (org: string, wg: string | null): TextScope =>
  wg === null ? { scope: ORG, id: org } : { scope: WG, id: wg };

/** The title and goal of a milestone. */
export interface Profile {
  readonly title: string;
  readonly goal: string;
}

const length = (value: string): number => [...value].length;
const within = (value: string, max: number): boolean => value.trim() !== '' && length(value) <= max;

/** A title of one line of 1-120 characters. */
export const titleValid = (value: string): boolean => within(value, TITLE_MAX) && !/[\r\n]/.test(value);
/** A goal of 1-500 characters. */
export const goalValid = (value: string): boolean => within(value, GOAL_MAX);
/** A checklist text of 1-300 characters. */
export const itemValid = (value: string): boolean => within(value, ITEM_MAX);

function fail(code: string): never {
  throw new SendError(code);
}

/** The key of the scope's current epoch, asking the log job once when it is not in memory yet. */
async function currentKey(context: TasksContext, org: string, scope: TextScope) {
  const lookup = () => {
    const entry = orgEntry(context.store.getState().orgs, org);
    const log = entry.log ?? fail('log_empty');
    const epoch = log.state.epoch(scope.scope, scope.id);
    const key = entry.keys.get(epochKey(scope.scope, scope.id, epoch));
    return key === undefined ? null : { log, epoch, key };
  };
  const known = lookup();
  if (known !== null) return known;
  await context.refreshLog(org);
  return lookup() ?? fail('epoch_stale');
}

/** Seals `body` as an event of `kind` with `ref` in `scope` (module comment). */
async function seal(context: TasksContext, org: string, scope: TextScope, kind: string, ref: string, body: unknown) {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) fail('unauthorized');
  const blocked = orgEntry(context.store.getState().orgs, org).blocked;
  if (blocked !== null) fail(blocked.code);
  const { log, epoch, key } = await currentKey(context, org, scope);
  const now = context.now();
  const header = newHeader({
    id: uuid7(now),
    org,
    scope: scope.scope,
    scope_id: scope.id,
    ...(scope.scope === WG && { wg: scope.id }),
    epoch,
    author: userId,
    kind,
    ts: formatTime(now),
    lh: log.head.seq,
    ref,
  });
  return sealEvent(key, header, bodyJson(body), identity.sig.privateKey);
}

/** The sealed `milestone.profile` of a milestone. */
export const sealProfile = (
  context: TasksContext,
  org: string,
  scope: TextScope,
  milestone: string,
  profile: Profile,
) => seal(context, org, scope, MILESTONE_PROFILE, milestone, { title: profile.title, goal: profile.goal });

/** The sealed `milestone.item` of a checklist item. */
export const sealItem = (context: TasksContext, org: string, scope: TextScope, item: string, value: string) =>
  seal(context, org, scope, MILESTONE_ITEM, item, { text: value });

/** The body of one event of an answer (module comment), or null. */
async function open(store: Store, org: string, scope: TextScope, kind: string, ref: string, raw: unknown) {
  // the hub may hand the event itself or a stored entry around it (`{scope_seq, received_at, event}`)
  const event = isRecord(raw) && isRecord(raw.event) ? raw.event : raw;
  const state = store.getState();
  const entry = orgEntry(state.orgs, org);
  if (entry.log === null || entry.blocked !== null) return null;
  try {
    const platform = state.orgs.platform?.state ?? null;
    const found = await checkEvent(event, entry.log, {
      excluded: excludedFor(platform, entry.log.state),
      support: authorsOf(platform),
    });
    const { header } = found;
    if (header.kind !== kind || header.scope !== scope.scope || header.scope_id !== scope.id || header.ref !== ref) {
      return null;
    }
    const key = entry.keys.get(epochKey(scope.scope, scope.id, header.epoch as number));
    if (key === undefined) return null;
    const body: unknown = JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(found.authorSig))));
    return isRecord(body) ? body : null;
  } catch {
    return null;
  }
}

function textOf(body: Record<string, unknown> | null, field: string): string | null {
  const value = body?.[field];
  return typeof value === 'string' ? value : null;
}

/** The title and goal a `milestone.profile` of the answer holds, null when it does not open. */
export async function openProfile(
  store: Store,
  org: string,
  scope: TextScope,
  milestone: string,
  raw: unknown,
): Promise<Profile | null> {
  if (raw === undefined || raw === null) return null;
  const body = await open(store, org, scope, MILESTONE_PROFILE, milestone, raw);
  const title = textOf(body, 'title');
  const goal = textOf(body, 'goal');
  return title === null || goal === null ? null : { title, goal };
}

/** The text a `milestone.item` of the answer holds, null when it does not open. */
export async function openItem(
  store: Store,
  org: string,
  scope: TextScope,
  item: string,
  raw: unknown,
): Promise<string | null> {
  if (raw === undefined || raw === null) return null;
  return textOf(await open(store, org, scope, MILESTONE_ITEM, item, raw), 'text');
}
