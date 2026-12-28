// The login of a subscription that is in no list (ADR-1892 section 6e). A record from before the rule "no subscription
// without its address" whose account nobody can name is left out of every list and count until its owner logs it in; the
// notification `subscription.attention` of its owner - for an organization's record of every active admin - leads there
// by the record's ID (`/subscriptions/all?login=<id>`). `unlistedLogin` finds how that login runs, as the row of a
// listed one says it:
//
// - `GET /v1/subscriptions/{id}` answers the own records of both providers and an organization's to its admins
//   (`readById` of `onelist.ts`): the user's own one of the second provider logs in on "Model access"
//   (`startLoginPath`), every other one here by its ID, automatically when the opened record holds its own mailbox; an
//   organization's on a device of its key. `plain` says whether an older device may log it in without the ID.
// - any other ID - removed meanwhile, or not the reader's to log in - is null: nothing opens.
//
// A record that does not open here is logged in by link and code: the login needs its ID only.
import type { ProgramLoginTarget } from '../credentials/login';
import { orgKeys } from '../credentials/orgkeys';
import { ownKeys } from '../credentials/records';
import {
  fetchSubscription,
  isMailbox,
  loginIsPlain,
  type LoginInput,
  openSubscription,
  providerOfKind,
} from '../credentials/subscriptions';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';
import { startLoginPath } from './subscriptions';

export type UnlistedLogin =
  /** It runs on another page. */
  | { readonly kind: 'page'; readonly path: string }
  /** A subscription of the first provider, own or with `org` that organization's; `name` its own name. */
  | { readonly kind: 'claude'; readonly name: string | null; readonly org?: string; readonly input: LoginInput }
  /** An organization's subscription of the second provider. */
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
  // the record the forms without an ID mean
  const unnamed = answer.primary === true;
  const org = answer.owner_id === userId ? undefined : answer.owner_id;
  const provider = providerOfKind(headerOf(answer.record).kind) ?? 'claude';
  if (org === undefined && provider === 'openai')
    return { kind: 'page', path: startLoginPath({ key: id, source: 'record', provider }) };
  const body = await (org === undefined ? ownKeys(context, userId, identity) : orgKeys(context, org))
    .then((keys) => openSubscription(context, id, answer, keys, org))
    .then(
      (opened) => opened.body,
      () => null,
    );
  // one that does not open is logged in by its ID alone
  const plain = body !== null && loginIsPlain(unnamed, body, provider);
  if (org !== undefined && provider === 'openai')
    return { kind: 'openai', name: nameOf(body), target: { org, subscriptionId: id, plain } };
  const own = body !== null && isMailbox(body.mailbox);
  return {
    kind: 'claude',
    name: nameOf(body),
    ...(org !== undefined && { org }),
    input: {
      subscriptionId: id,
      mode: own ? 'automatic' : 'manual',
      ...(own && { ownMailbox: true }),
      ...(org === undefined && { plain }),
    },
  };
}
