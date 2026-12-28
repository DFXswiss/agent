// The login of a subscription that is in no list (ADR-1892 section 6e). A record from before the rule "no subscription
// without its address" whose account nobody can name is left out of every list and count until its owner logs it in; the
// notification `subscription.attention` of its owner - for an organization's record of every active admin - leads there
// by the record's ID (`/subscriptions/all?login=<id>`). `unlistedLogin` finds how that login runs, as the row of a
// listed one says it:
//
// - `GET /v1/subscriptions/{id}` answers the own records of both providers and an organization's to its admins
//   (`readById` of `onelist.ts`): each logs in by its ID by link and code, automatically when the opened record holds
//   its own mailbox; an organization's on a device of its key.
// - any other ID - removed meanwhile, not the reader's to log in, or of no kind this version knows - is null: nothing
//   opens.
//
// A record that does not open here is logged in by link and code: the login needs its ID only.
import { orgKeys } from '../credentials/orgkeys';
import { ownKeys } from '../credentials/records';
import {
  fetchSubscription,
  isMailbox,
  loginIsPlain,
  type LoginInput,
  openSubscription,
  providerOfKind,
  takesPlainLogin,
} from '../credentials/subscriptions';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';

/** The login by link and code or from a mailbox, of an own subscription or with `org` that organization's; `name` its
 *  own name. */
export interface UnlistedLogin {
  readonly name: string | null;
  readonly org?: string;
  readonly input: LoginInput;
}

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
  const org = answer.owner_id === userId ? undefined : answer.owner_id;
  const body = await (org === undefined ? ownKeys(context, userId, identity) : orgKeys(context, org))
    .then((keys) => openSubscription(context, id, answer, keys, org))
    .then(
      (opened) => opened.body,
      () => null,
    );
  const own = body !== null && isMailbox(body.mailbox);
  // an organization's first-provider login always names its ID, and so does one that does not open
  const plain = takesPlainLogin(provider, org) && body !== null && loginIsPlain(answer.primary === true, body);
  return {
    name: nameOf(body),
    ...(org !== undefined && { org }),
    input: {
      program: provider,
      subscriptionId: id,
      mode: own ? 'automatic' : 'manual',
      ...(own && { ownMailbox: true }),
      ...(plain && { plain }),
    },
  };
}
