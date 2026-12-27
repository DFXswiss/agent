// The login of a subscription that is in no list (ADR-1892 section 6e). A record from before the rule "no subscription
// without its address" whose account nobody can name is left out of every list and count until its owner logs it in; the
// notification `subscription.attention` of its owner - for an organization's record of every active admin - leads there
// by the record's ID (`/subscriptions/all?login=<id>`). `unlistedLogin` finds how that login runs, as the row of a
// listed one says it:
//
// - `GET /v1/subscriptions/{id}` answers the own records of the first program and an organization's of both programs to
//   its admins: the own subscription logs in on "Model access" (`startLoginPath`), a further one here, automatically
//   when the opened record holds its own mailbox; an organization's on a device of its key.
// - the own login of the second program is known there only by its kind (`GET /v1/me/credentials/{kind}`): it logs in on
//   "Model access" as well.
// - any other ID - removed meanwhile, or not the reader's to log in - is null: nothing opens.
//
// A record that does not open here is logged in by link and code: the login needs its ID only.
import { orgKeys } from '../credentials/orgkeys';
import { fetchRecord, ownKeys } from '../credentials/records';
import { fetchSubscription, isMailbox, type LoginInput, openSubscription } from '../credentials/subscriptions';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';
import { PROGRAM_KIND } from './addresses';
import { openProgramRecord } from './orgs';
import { startLoginPath } from './subscriptions';

export type UnlistedLogin =
  /** It runs on another page. */
  | { readonly kind: 'page'; readonly path: string }
  /** A further subscription of the first program, own or with `org` that organization's; `name` its own name. */
  | { readonly kind: 'claude'; readonly name: string | null; readonly org?: string; readonly input: LoginInput }
  /** An organization's subscription of the second program; without `subscriptionId` its plain primary one. */
  | { readonly kind: 'openai'; readonly name: string | null; readonly org: string; readonly subscriptionId?: string };

const headerOf = (record: unknown): Record<string, unknown> =>
  isRecord(record) && isRecord(record.header) ? record.header : {};

const nameOf = (body: { readonly name?: unknown } | null): string | null =>
  typeof body?.name === 'string' ? body.name : null;

/** How the subscription `id` that no list holds is logged in (module comment), null when there is nothing to log in. */
export async function unlistedLogin(context: RequestsContext, id: string): Promise<UnlistedLogin | null> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const answer = await fetchSubscription(context, id);
  if (!isRecord(answer)) {
    const program = headerOf(await fetchRecord(context, PROGRAM_KIND));
    return program.id === id
      ? { kind: 'page', path: startLoginPath({ key: id, source: 'program', primary: false, provider: 'openai' }) }
      : null;
  }
  const { owner_id: owner, record } = answer;
  const primary = answer.primary === true;
  if (typeof owner !== 'string') return null;
  const org = owner === userId ? undefined : owner;
  if (org !== undefined && headerOf(record).kind === PROGRAM_KIND) {
    const body = await orgKeys(context, org)
      .then((keys) => openProgramRecord(context, org, record, keys))
      .then(
        (opened) => opened.body,
        () => null,
      );
    // the plain login is the primary one's without a name and a note; one that does not open is named by its ID
    const plain = primary && body !== null && body.name === undefined && body.note === undefined;
    return { kind: 'openai', name: nameOf(body), org, ...(!plain && { subscriptionId: id }) };
  }
  if (org === undefined && primary)
    return { kind: 'page', path: startLoginPath({ key: id, source: 'record', primary: true, provider: 'claude' }) };
  const body = await (org === undefined ? ownKeys(context, userId, identity) : orgKeys(context, org))
    .then((keys) => openSubscription(context, id, answer, keys, org))
    .then(
      (opened) => opened.body,
      () => null,
    );
  const own = body !== null && isMailbox(body.mailbox);
  return {
    kind: 'claude',
    name: nameOf(body),
    ...(org !== undefined && { org }),
    input: { subscriptionId: id, mode: own ? 'automatic' : 'manual', ...(own && { ownMailbox: true }) },
  };
}
