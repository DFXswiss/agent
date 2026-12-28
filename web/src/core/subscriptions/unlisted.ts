// The login of a subscription that is in no list (ADR-1892 section 6e). A record from before the rule "no subscription
// without its address" whose account nobody can name is left out of every list and count until its owner logs it in; the
// notification `subscription.attention` of its owner - for an organization's record of every active admin - leads there
// by the record's ID (`/subscriptions/all?login=<id>`). `unlistedLogin` finds how that login runs, as the row of a
// listed one says it:
//
// - `GET /v1/subscriptions/{id}` answers the own records of both providers and an organization's to its admins
//   (`readById` of `onelist.ts`): the own subscription of either provider logs in on "Model access" (`startLoginPath`),
//   a further one here - of the first provider by link and code, automatically when the opened record holds its own
//   mailbox, of the second one on a device of the user -; an organization's on a device of its key.
// - any other ID - removed meanwhile, not the reader's to log in, or of no kind this version knows - is null: nothing
//   opens.
//
// A record that does not open here is logged in by link and code: the login needs its ID only.
import { orgKeys } from '../credentials/orgkeys';
import { ownKeys } from '../credentials/records';
import {
  fetchSubscription,
  isMailbox,
  type LoginInput,
  openSubscription,
  providerOfKind,
} from '../credentials/subscriptions';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';
import type { Subscription } from './kinds';
import { startLoginPath } from './subscriptions';

export type UnlistedLogin =
  /** It runs on another page. */
  | { readonly kind: 'page'; readonly path: string }
  /** By link and code or from a mailbox: a further subscription, own or with `org` that organization's; `name` its own
   *  name. */
  | { readonly kind: 'link'; readonly name: string | null; readonly org?: string; readonly input: LoginInput }
  /** On a device of the user, or with `org` on one of that organization's key; without `subscriptionId` the plain
   *  primary one of the organization. */
  | { readonly kind: 'device'; readonly name: string | null; readonly org?: string; readonly subscriptionId?: string };

/** How a subscription of each provider logs in here: an organization's, and a further one of the user. */
const LOGIN_BY: Readonly<Record<Subscription['family'], 'link' | 'device'>> = { claude: 'link', openai: 'device' };

const headerOf = (record: unknown): Record<string, unknown> =>
  isRecord(record) && isRecord(record.header) ? record.header : {};

const nameOf = (body: { readonly name?: unknown } | null): string | null =>
  typeof body?.name === 'string' ? body.name : null;

/** How the subscription `id` that no list holds is logged in (module comment), null when there is nothing to log in. */
export async function unlistedLogin(context: RequestsContext, id: string): Promise<UnlistedLogin | null> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const answer = await fetchSubscription(context, id, true);
  const provider = isRecord(answer) ? providerOfKind(headerOf(answer.record).kind) : null;
  if (!isRecord(answer) || typeof answer.owner_id !== 'string' || provider === null) return null;
  const primary = answer.primary === true;
  const org = answer.owner_id === userId ? undefined : answer.owner_id;
  if (org === undefined && primary)
    return { kind: 'page', path: startLoginPath({ key: id, source: 'record', primary, provider }) };
  const body = await (org === undefined ? ownKeys(context, userId, identity) : orgKeys(context, org))
    .then((keys) => openSubscription(context, id, answer, keys, org))
    .then(
      (opened) => opened.body,
      () => null,
    );
  if (LOGIN_BY[provider] === 'device') {
    // the plain login is the organization's primary one's without a name and a note; one that does not open is named by
    // its ID, as every further one is
    const plain = primary && body !== null && body.name === undefined && body.note === undefined;
    return {
      kind: 'device',
      name: nameOf(body),
      ...(org !== undefined && { org }),
      ...(!plain && { subscriptionId: id }),
    };
  }
  const own = body !== null && isMailbox(body.mailbox);
  return {
    kind: 'link',
    name: nameOf(body),
    ...(org !== undefined && { org }),
    input: { subscriptionId: id, mode: own ? 'automatic' : 'manual', ...(own && { ownMailbox: true }) },
  };
}
