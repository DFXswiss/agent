// The one list of subscriptions as the browser reads it (PR-3381; the twin of `agent_platform/sublist.py`): both
// providers in one array and one shape, for the user (`ownList`), for an organization (`orgList`) and in the figures
// (`ownFigures`).
//
// The hub is asked with `list=one`. A hub before that form refuses the unknown parameter with `400 request_invalid`
// that names no pointer (03-api.md section 1); it is asked once more without it, and its answer of before is mapped
// here, the one place that knows it: `program_records` of an organization become rows and sealed records beside the
// others, the user's own login of the second provider comes from `GET /v1/me/credentials/openai_subscription`, and the
// source `program` of the figures is `record`. What such a hub does not say of a row is null.
// The rows of both providers stand in the one order, the newest change first (`newestFirst`), by the hub's own time of
// the change. The own login of the second provider has it in `GET /v1/me/credentials` alone (`ownChanged`), an
// organization's in its item. Where such a hub names none - its answer cannot be read, or an organization's item is the
// record alone -, the time the record was signed stands for it: the nearest one known, which is too early for a record
// that was stored late.
// What the own login of the second provider needs such a hub names in its figures alone, which it may first have to
// make: the list does not wait for them, says so in the row (`need_code` `NEED_LOADING`), and its reader asks for the
// need beside it (`needIn`). The limits of that login have no route by its ID, which the row says (`by_kind`).
//
// A subscription is read and removed by its ID (`readById`, `removeById`). A hub before this form serves the user's own
// login of the second provider by its kind alone, so with `second` its `not_found` is followed by that read. Its removal
// there takes no ID and no version and names nothing it removed: it could remove a login that replaced the chosen one, so
// it is refused (`removal_hub_outdated`).
import { fetchRecord, listCredentials } from '../credentials/records';
import { HubError } from '../net/signedFetch';
import { pageTotal, PREVIEW } from '../org/pages';
import { isRecord } from '../registry';
import { requestErrorCode, RequestError, type RequestsContext } from '../requests/client';
import { PROGRAM_KIND } from './addresses';
import { ordered } from './orders';

/** The list without the user's own use and tasks of the subscriptions of other owners (`shared=brief`,
 *  SUB-SHARED-BRIEF): no page of the browser reads them (they are on "Who used how much"), and the hub answers faster
 *  without them. */
export const OWN_LIST = '/v1/me/subscriptions?shared=brief';

/** The figures, where an older hub names what the own login of the second provider needs. */
const FIGURES = '/v1/me/subscriptions/summary';

/** `path` asking for the one list. */
export const asOne = (path: string): string => `${path}${path.includes('?') ? '&' : '?'}list=one`;

const notFound = (error: unknown): boolean => error instanceof HubError && error.code === 'not_found';

/** Whether a hub before the one list refused its query parameter (module comment). */
export const older = (error: unknown): boolean =>
  error instanceof HubError &&
  error.code === 'request_invalid' &&
  !(isRecord(error.detail) && Array.isArray(error.detail.pointers));

/** The hub's answer to `path` in the form of the one list (`one`), or from an older hub to `path` itself. */
export async function asked(
  context: Pick<RequestsContext, 'client'>,
  path: string,
): Promise<{ readonly body: unknown; readonly one: boolean }> {
  try {
    return { body: await context.client.request('GET', asOne(path)), one: true };
  } catch (error) {
    if (!older(error)) throw error;
  }
  return { body: await context.client.request('GET', path), one: false };
}

/** The header of a sealed record as the hub sent it, `{}` for a malformed one. */
const headerOf = (record: unknown): Record<string, unknown> =>
  isRecord(record) && isRecord(record.header) ? record.header : {};

/** Exactly one stored state of a record: the version of its signed header and its signature. */
export interface Seen {
  readonly version: number;
  readonly sig: string;
}

/** Whether `record`, as the hub sent it, is in the state `seen`. */
export const isSeen = (record: unknown, seen: Seen): boolean =>
  isRecord(record) && record.sig === seen.sig && headerOf(record).version === seen.version;

/** A record of the second provider of an older hub as a row of the one list; a hub that names no `primary` lists the
 *  primary one alone, one that names no time of the change leaves the time it was signed (module comment). */
function secondRow(item: Record<string, unknown>): Record<string, unknown> {
  const { record, ...named } = item;
  const { id, version, ts } = headerOf(record);
  return {
    primary: true,
    reading: null,
    need: null,
    version,
    updated_at: ts,
    ...named,
    id,
    kind: PROGRAM_KIND,
    provider: 'openai',
  };
}

/** The rows of both providers in the order of the one list: the newest change first, then the ID descending. */
function newestFirst(rows: readonly unknown[]): unknown[] {
  const key = (row: unknown): string => (isRecord(row) ? `${String(row.updated_at ?? '')} ${String(row.id)}` : '');
  const keyed = rows.map((row) => ({ row, at: key(row) }));
  return keyed.sort((a, b) => Number(a.at < b.at) - Number(a.at > b.at)).map(({ row }) => row);
}

/** The `need_code` of a row whose need is still to be read (`needIn`): no verdict yet, never "nothing needed". */
export const NEED_LOADING = 'loading';

/** What an older hub's figures say of the own login of the second provider: its `need` as the hub sent it, or why they
 *  could not be read. */
export type NeedFound = { readonly need: unknown } | { readonly need_code: string };

/** What the own login `id` of the second provider needs, as an older hub's figures name it: `need`, or `need_code` when
 *  they cannot be read, so a refused login never passes for one that needs nothing. The hub is asked for the figures
 *  again only while `live` (`ordered`). */
export async function needIn(context: RequestsContext, id: string, live: () => boolean): Promise<NeedFound> {
  let body: unknown;
  try {
    body = await ordered(context, FIGURES, live);
  } catch (error) {
    return { need_code: requestErrorCode(error) };
  }
  const general = isRecord(body) ? body.general : null;
  if (!isRecord(general) || !Array.isArray(general.subscriptions)) return { need_code: 'unavailable' };
  const own = general.subscriptions.filter(isRecord).find((row) => row.source === 'program' && row.key === id);
  return { need: isRecord(own?.program) ? (own.program.need ?? null) : null };
}

/** `updated_at` of the user's own login of the second provider as an older hub names it in its list of the user's
 *  records; nothing when it cannot be read, which only costs the place in the order (module comment). */
async function ownChanged(context: RequestsContext): Promise<{ readonly updated_at?: string }> {
  try {
    const own = (await listCredentials(context)).find((item) => item.kind === PROGRAM_KIND);
    return own === undefined ? {} : { updated_at: own.updatedAt };
  } catch {
    return {};
  }
}

/** `GET /v1/me/subscriptions` with every own subscription in `subscriptions` (module comment). The answer of a hub before
 *  the one list is marked `older`: its figures may take up to a minute, so no row waits for them. */
export async function ownList(context: RequestsContext): Promise<unknown> {
  const { body, one } = await asked(context, OWN_LIST);
  if (one || !isRecord(body) || !Array.isArray(body.subscriptions)) return body;
  const record = await fetchRecord(context, PROGRAM_KIND);
  if (record === null) return { ...body, older: true };
  const second = { ...secondRow({ record, ...(await ownChanged(context)) }), need_code: NEED_LOADING, by_kind: true };
  return { ...body, older: true, subscriptions: newestFirst([...body.subscriptions, second]) };
}

/** `GET /v1/orgs/{org}/subscriptions?records=sealed` with every subscription of the organization in `subscriptions` and
 *  the sealed record of each in `records` (module comment). */
export async function orgList(context: RequestsContext, org: string): Promise<unknown> {
  const { body, one } = await asked(context, `/v1/orgs/${encodeURIComponent(org)}/subscriptions?records=sealed`);
  if (one || !isRecord(body) || !Array.isArray(body.subscriptions)) return body;
  // the KAS login among them is no subscription
  const others = Array.isArray(body.program_records) ? body.program_records.filter(isRecord) : [];
  const second = others.filter((item) => item.kind === PROGRAM_KIND);
  return {
    ...body,
    subscriptions: newestFirst([...body.subscriptions, ...second.map(secondRow)]),
    records: [
      ...(Array.isArray(body.records) ? body.records : []),
      ...second.map(({ record }) => ({ id: headerOf(record).id, record })),
    ],
  };
}

/** The first rows of a list as a page that shows more than the list asks for them, with the hub's numbers of all. */
export interface FirstRows {
  /** The hub's answer with at most `PREVIEW` rows in `subscriptions`. */
  readonly body: unknown;
  /** Every row of the list. */
  readonly total: number | null;
  /** How many of all wait for a login or a check of a person, null from a hub that names no such number. */
  readonly waiting: number | null;
  /** The IDs of the stored subscriptions no list shows yet (ADR-1892 section 6d), null from a hub that names none: only
   *  so does a page know that a new login is listed behind its first rows. */
  readonly unlisted: readonly string[] | null;
}

/** The order of the first rows: what waits for a person, then what the platform settles by itself, then the rest, each
 *  newest change first. The hub knows no status that only an opened record says. */
const FIRST = `sort=attention&limit=${PREVIEW}`;

const asksPerson = (row: unknown): boolean =>
  isRecord(row) && isRecord(row.need) && row.need.blocker !== null && row.need.blocker !== undefined;

/** The place of a row among the first ones: 0 what waits for a person, 1 what may do so - an older hub says it later
 *  (`NEED_LOADING`), and a cut row would never tell -, 2 the rest. */
const placeOf = (row: unknown): number => {
  if (asksPerson(row)) return 0;
  return isRecord(row) && row.need_code === NEED_LOADING ? 1 : 2;
};

/** The first rows of `path`; a hub that has no pages of the one list refuses them or answers with the whole list
 *  (`whole` reads it), whose first rows are then the same ones, those that wait for a person first (`placeOf`). */
async function firstRows(
  context: RequestsContext,
  path: string,
  total: 'total' | 'subscriptions_total',
  whole: () => Promise<unknown>,
): Promise<FirstRows> {
  let body: unknown;
  try {
    body = await context.client.request('GET', path);
  } catch (error) {
    if (!(error instanceof HubError && error.code === 'request_invalid')) throw error;
    body = await whole();
  }
  if (!isRecord(body) || !Array.isArray(body.subscriptions))
    return { body, total: null, waiting: null, unlisted: null };
  const named = pageTotal({ total: body[total] }).total;
  const waiting = Number.isInteger(body.waiting_total) ? (body.waiting_total as number) : null;
  const unlisted = Array.isArray(body.unlisted)
    ? body.unlisted.filter((id): id is string => typeof id === 'string')
    : null;
  if (named !== undefined) return { body, total: named, waiting, unlisted };
  const rows: readonly unknown[] = body.subscriptions;
  const first = [...rows].sort((a, b) => placeOf(a) - placeOf(b)).slice(0, PREVIEW);
  return { body: { ...body, subscriptions: first }, total: rows.length, waiting: null, unlisted: null };
}

/** The first own subscriptions of both providers. */
export const ownFirst = (context: RequestsContext): Promise<FirstRows> =>
  firstRows(context, `${asOne(OWN_LIST)}&part=subscriptions&${FIRST}`, 'total', () => ownList(context));

/** The first subscriptions of an organization with the sealed record of each. */
export const orgFirst = (context: RequestsContext, org: string): Promise<FirstRows> =>
  firstRows(
    context,
    `${asOne(`/v1/orgs/${encodeURIComponent(org)}/subscriptions?records=sealed`)}&${FIRST}`,
    'subscriptions_total',
    () => orgList(context, org),
  );

/** The sealed records of an answer of `orgList`, by ID. */
export function sealedRecords(body: Record<string, unknown>): ReadonlyMap<string, unknown> {
  const records = Array.isArray(body.records) ? body.records.filter(isRecord) : [];
  return new Map(records.flatMap(({ id, record }) => (typeof id === 'string' ? [[id, record] as const] : [])));
}

/** The figures of an older hub (`GET /v1/me/subscriptions/summary`) with the user's own login of the second provider as
 *  the own record it is: source `record` instead of `program`. */
export function ownSources(body: unknown): unknown {
  if (!isRecord(body)) return body;
  const variant = (value: unknown): unknown => {
    if (!isRecord(value) || !Array.isArray(value.subscriptions)) return value;
    const subscriptions = value.subscriptions.map((item: unknown): unknown => {
      if (!isRecord(item) || item.source !== 'program') return item;
      const { program: _program, ...account } = item;
      return { ...account, source: 'record' };
    });
    return { ...value, subscriptions };
  };
  return { ...body, general: variant(body.general), fable: variant(body.fable) };
}

/** The figures of `target` (`ordered`) in the form of the one list, with the first `PREVIEW` organizations that hold a
 *  task by its urgency (`holds`; `/subscriptions/paused` lists every one); an older hub is asked without both and its
 *  answer is mapped (`ownSources`). */
export async function ownFigures(context: RequestsContext, target: string, live: () => boolean): Promise<unknown> {
  try {
    return await ordered(context, `${asOne(target)}&holds=${PREVIEW}`, live);
  } catch (error) {
    if (!older(error)) throw error;
  }
  return ownSources(await ordered(context, target, live));
}

/** The user's own login of the second provider by its kind when it is the record `id`, null otherwise. */
async function secondById(context: RequestsContext, id: string): Promise<unknown> {
  const record = await fetchRecord(context, PROGRAM_KIND);
  return headerOf(record).id === id ? record : null;
}

/** `GET /v1/subscriptions/{id}`; `second`: it may be the user's own login of the second provider, which an older hub
 *  serves by its kind (module comment). A record that is gone is `not_found`. */
export async function readById(context: RequestsContext, id: string, second: boolean): Promise<unknown> {
  try {
    return await context.client.request('GET', `/v1/subscriptions/${encodeURIComponent(id)}`);
  } catch (error) {
    const record = second && notFound(error) ? await secondById(context, id) : null;
    if (record === null) throw error;
    return { owner_id: headerOf(record).owner, primary: true, record };
  }
}

/** Whether a hub refused a field of the body it does not know: it points at the body, never at the field's name. */
const unknownField = (error: unknown): boolean =>
  error instanceof HubError &&
  error.code === 'request_invalid' &&
  isRecord(error.detail) &&
  Array.isArray(error.detail.pointers) &&
  error.detail.pointers.length === 1 &&
  error.detail.pointers[0] === '';

/** Writes `body` with the fields of `newer`, the oldest first; a hub that does not know one is asked once more without
 *  the newest. */
async function write(
  context: RequestsContext,
  target: string,
  body: Readonly<Record<string, unknown>>,
  newer: readonly Readonly<Record<string, unknown>>[],
): Promise<void> {
  try {
    await context.client.request('PUT', target, { body: Object.assign({}, body, ...newer) as Record<string, unknown> });
  } catch (error) {
    if (newer.length === 0 || !unknownField(error)) throw error;
    await write(context, target, body, newer.slice(0, -1));
  }
}

/** The word of a write whose login is the stored one: only the owner's words or the use changed, which the hub cannot
 *  see in the sealed record. */
const kept = (sameLogin: boolean) => (sameLogin ? [{ same_login: true }] : []);

/** Writes a new version of a subscription by its ID; `sig`: only over the record with this signature, which a hub from
 *  before compares by its version alone. */
export const writeById = (
  context: RequestsContext,
  id: string,
  body: Readonly<Record<string, unknown>>,
  sameLogin: boolean,
  sig?: string,
): Promise<void> =>
  write(context, `/v1/subscriptions/${encodeURIComponent(id)}`, body, [
    ...(sig === undefined ? [] : [{ expected_sig: sig }]),
    ...kept(sameLogin),
  ]);

/** Writes a new version of the user's own login of the second provider by its `kind`, the one route the hub takes it on.
 *  There the hub takes every new version for a new login unless the write says `same_login` (only the owner's words
 *  changed). */
export const writeSecond = (
  context: RequestsContext,
  kind: string,
  body: Readonly<Record<string, unknown>>,
  sameLogin: boolean,
): Promise<void> => write(context, `/v1/me/credentials/${kind}`, body, kept(sameLogin));

/** `DELETE /v1/subscriptions/{id}`, `not_found` counts as done; `second` as `readById` has it: the own login of the
 *  second provider an older hub still holds is refused, and nothing is removed (module comment). With `only` the hub
 *  removes the record in this state alone (`version_conflict` for any other); an older one refuses that (`older`). */
export async function removeById(context: RequestsContext, id: string, second: boolean, only?: Seen): Promise<void> {
  const record = encodeURIComponent(id);
  const state = only === undefined ? '' : `version=${only.version}&sig=${encodeURIComponent(only.sig)}`;
  try {
    if (state === '') await context.client.request('DELETE', `/v1/subscriptions/${record}`);
    else await context.client.request('DELETE', `/v1/subscriptions/${record}?${state}`);
  } catch (error) {
    if (!notFound(error)) throw error;
    if (second && (await secondById(context, id)) !== null) throw new RequestError('removal_hub_outdated');
  }
}
