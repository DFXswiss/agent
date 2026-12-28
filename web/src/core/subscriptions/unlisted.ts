// The login of a subscription that is in no list (ADR-1892 section 6e). A record from before the rule "no subscription
// without its address" whose account nobody can name is left out of every list and count until its owner logs it in; the
// notification `subscription.attention` of its owner - for an organization's record of every active admin - leads there
// by the record's ID (`/subscriptions/all?login=<id>`). `unlistedLogin` finds how that login runs, as the row of a
// listed one says it:
//
// - `GET /v1/subscriptions/{id}` answers the own records of both providers and an organization's to its admins
//   (`readById` of `onelist.ts`): one of either provider logs in here by its ID, the first provider's automatically when
//   the opened record holds its own mailbox; an own one on a device of the user, an organization's on one of its key.
// - any other ID - removed meanwhile, or not the reader's to log in - is null: nothing opens.
//
// A record that does not open here is logged in by link and code: the login needs its ID only. A login of the second
// provider names the account itself, so an older device may take it without the ID (`plain`); the first one's relay
// without an ID asks for the address nobody knows here, so it always goes by the ID.
import type { ProgramLoginTarget } from '../credentials/login';
import { orgKeys } from '../credentials/orgkeys';
import { ownKeys } from '../credentials/records';
import {
  fetchSubscription,
  isMailbox,
  type LoginInput,
  loginIsPlain,
  openSubscription,
  providerOfKind,
} from '../credentials/subscriptions';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';

export type UnlistedLogin =
  /** A subscription of the first provider, own or with `org` that organization's; `name` its own name. */
  | { readonly kind: 'claude'; readonly name: string | null; readonly org?: string; readonly input: LoginInput }
  /** One of the second provider, own or with `org` in the target that organization's. */
  | { readonly kind: 'openai'; readonly name: string | null; readonly target: ProgramLoginTarget };

const headerOf = (record: unknown): Record<string, unknown> =>
  isRecord(record) && isRecord(record.header) ? record.header : {};

const nameOf = (body: { readonly name?: unknown } | null): string | null =>
  typeof body?.name === 'string' ? body.name : null;

/** How the subscription `id` that no list holds is logged in (module comment), null when there is nothing to log in. */
export async function unlistedLogin(context: RequestsContext, id: string): Promise<UnlistedLogin | null> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const answer = await fetchSubscription(context, id, true);
  if (!isRecord(answer) || typeof answer.owner_id !== 'string') return null;
  const org = answer.owner_id === userId ? undefined : answer.owner_id;
  const provider = providerOfKind(headerOf(answer.record).kind) ?? 'claude';
  const body = await (org === undefined ? ownKeys(context, userId, identity) : orgKeys(context, org))
    .then((keys) => openSubscription(context, id, answer, keys, org))
    .then(
      (opened) => opened.body,
      () => null,
    );
  if (provider === 'openai') {
    const plain = body !== null && loginIsPlain(answer.primary === true, body, provider);
    return {
      kind: 'openai',
      name: nameOf(body),
      target: { ...(org !== undefined && { org }), subscriptionId: id, plain },
    };
  }
  const own = body !== null && isMailbox(body.mailbox);
  return {
    kind: 'claude',
    name: nameOf(body),
    ...(org !== undefined && { org }),
    input: { subscriptionId: id, mode: own ? 'automatic' : 'manual', ...(own && { ownMailbox: true }) },
  };
}
