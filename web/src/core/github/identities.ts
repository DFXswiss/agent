// GitHub identities (ADR-078, key model KM-35, 03-api.md section 4.8, 06-web.md section 8.1): the `github` credential
// records of the user – own accounts, verified and opened in the browser – and the company accounts of the user's
// organizations, which no browser can open (they are sealed to the organization's devices only) and are shown by
// metadata.
//
// - `loadIdentities`: `GET /v1/me/github-identities` (metadata, the defaults of organizations and workgroups, the
//   enablement and per workgroup the hub's `choices`), then
//   every own record (`GET /v1/github-identities/{id}`), checked by `openIdentity`: the header names the record
//   (`id`), the user as owner and the kind `github`; the author is the user or a device the verified logs entitle to
//   the user's `CK` (`authorKey`); it opens with the user's `CK` of the record's epoch (own self-wrap); the body is
//   exactly what `contracts/credentials/github.json` allows. Only the login, display name, source, scopes, the GitHub
//   account ID, whether the record holds a signing key, the connection time and whether the token is one the platform
//   minted leave this module – never the token or the key seed. A record that does not verify is kept as
//   `unverifiable` with its code. Company records stay `company` (organization, times); one whose newest version a
//   revoked agent wrote (ADR-082 section 9.14: a new pairing superseded the admin's agent) is marked `revokedAuthor`:
//   the devices refuse it, so it is offered to no task, and the organization's GitHub screen says "not verifiable".
//   The browser writes no company record: a company account is a GitHub App the agent tool stores (ADR-681). A company record that holds a GitHub App carries the App's ID and slug from the hub's metadata (`app`,
//   ADR-681) and is named by its bot login `<slug>[bot]` (`botLogin`). The result goes to the `githubIdentities` slice;
//   the single connection of before (`connection.ts`) stays the primary record.
// - `readIdentityPage`: the same list page by page for one owner (`owner`, `before`, `limit`), opened and checked the
//   same way, as the lists of the settings and of an organization show it; it stores nothing.
// - `makePrimary`, `removeIdentity`, `setGithubDefault`, `setTaskIdentity`: `PUT /v1/github-identities/{id}/primary`,
//   `DELETE /v1/github-identities/{id}` (`404` counts as done), `PUT /v1/github-defaults/{scope}/{scope_id}` and
//   `PUT /v1/tasks/{task}/github-identity` (the task row in the store follows); `outdatedDevices` reads the devices of a
//   `409 peer_outdated` (`detail.devices`, when the hub names them).
// - `rewrapOwnIdentities` (job `github-rewrap`, and after a `CK` rotation): own non-primary records whose epoch is
//   older than the newest own `CK` are re-sealed under it (same ID, version + 1, author the user). Records the browser
//   cannot open are left alone; a concurrent write (`version_conflict`, `epoch_stale`) waits for the next run.
// - `setEnablement`: `PUT /v1/github-identities/{id}/workgroups`, the workgroups a company account is enabled for
//   (ADR-113; admins of its organization).
// - `usableIdentities` / `automaticIdentity` / `identityName`: the identities a task may choose and the one
//   "Automatic" acts with, as the hub computes them per workgroup (`choices`, E-58; `usable` for a task the viewer
//   owns, `usable_others` for a task of another owner, ADR-628; the browser only drops what it could not verify
//   itself) and the name of an identity for the Operations tab.
import { parseJson } from '../encoding/json';
import { formatTime, parseTime } from '../encoding/time';
import { CryptoError } from '../crypto/errors';
import { openCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import type { Identity } from '../crypto/keys';
import { listOwnKeys, type OwnKey, ownKeys, sealingKey, sealRecord } from '../credentials/records';
import { ORG, USER } from '../log/state';
import { revokedAgents } from '../log/wraps';
import { HubError } from '../net/signedFetch';
import { type ListPage, pageTotal, readHubPage } from '../org/pages';
import { isRecord } from '../registry';
import { type GithubBody, isGithubBody, type Source } from '../requests/bodies';
import { RequestError, type RequestsContext } from '../requests/client';
import { forgetGithubIdentities, setGithubIdentities } from '../store/slices/githubIdentities';
import { putTasks } from '../store/slices/tasks';
import { authorKey, isRevocable, KIND, verifiedStates } from './connection';
import { moveGithubRelease } from './release';

export type OwnerKind = 'user' | 'org';
export type DefaultScope = 'org' | 'wg';

/** The public part of the GitHub App a company record holds (`github_app`, ADR-681). */
export interface GithubApp {
  readonly appId: number;
  readonly slug: string;
}

/** What the hub lists of an identity (`github_identity_meta`). */
export interface IdentityMeta {
  readonly id: string;
  readonly ownerId: string;
  readonly ownerKind: OwnerKind;
  readonly primary: boolean;
  readonly version: number;
  readonly epoch: number;
  readonly createdAt: string;
  readonly updatedAt: string;
  /** The GitHub App a company record holds (ADR-681); null without one or from a hub before. */
  readonly app: GithubApp | null;
}

/** What may be shown of an opened own identity (never the token or the key seed). */
export interface IdentityAccount {
  readonly login: string;
  readonly name: string | null;
  readonly source: Source;
  readonly scopes: readonly string[];
  /** The GitHub account ID (`user_id`). */
  readonly githubUserId: number;
  readonly signingKey: boolean;
  /** When the connection was made (the body's `created_at`). */
  readonly connectedAt: string;
  /** A GitHub App user token the devices revoke at GitHub on disconnect. */
  readonly revocable: boolean;
}

export type VerifiedIdentity = IdentityMeta & { readonly status: 'verified'; readonly account: IdentityAccount };
/** A company account: metadata only (no browser can open it, KM-35). `revokedAuthor`: its newest version was written
 *  by a revoked agent, so the devices refuse it ("not verifiable", ADR-082 section 9.14) until it is connected again. */
export type CompanyIdentity = IdentityMeta & { readonly status: 'company'; readonly revokedAuthor?: true };

export type GithubIdentity =
  VerifiedIdentity | CompanyIdentity | (IdentityMeta & { readonly status: 'unverifiable'; readonly code: string });

/** The default identity of an organization or workgroup (`github_default`). */
export interface GithubDefault {
  readonly scope: DefaultScope;
  readonly scopeId: string;
  readonly identityId: string;
  readonly setBy: string;
  readonly setAt: string;
}

/** A company record enabled for one workgroup of its organization (`github_enablement`, ADR-113). */
export interface GithubEnablement {
  readonly identityId: string;
  readonly wgId: string;
}

/** What a task of one workgroup may choose, as the hub computes it (`github_choice`, ADR-113, E-58). */
export interface GithubChoice {
  readonly wgId: string;
  /** What a task the viewer owns may choose: the own records, then the company records enabled for the workgroup
   *  (none in a private organization). */
  readonly usable: readonly string[];
  /** What a task of another owner may choose: the company records alone (ADR-628; empty from an older hub). */
  readonly usableOthers: readonly string[];
  /** The record "Automatic" acts with; null: the task owner's own account (ADR-628). */
  readonly automatic: string | null;
}

export interface IdentityList {
  readonly identities: readonly IdentityMeta[];
  readonly defaults: readonly GithubDefault[];
  /** Null from a hub before ADR-113. */
  readonly enablement: readonly GithubEnablement[] | null;
  readonly choices: readonly GithubChoice[];
}

function refuse(code: string): never {
  throw new RequestError(code);
}

const isText = (value: unknown): value is string => typeof value === 'string';
const isCount = (value: unknown, min: number): value is number =>
  Number.isSafeInteger(value) && (value as number) >= min;

/** The slug of a GitHub App (`contracts/api/objects.json` `github_app`). */
const SLUG = /^[a-z0-9][a-z0-9-]{0,33}$/;

/** `app` of `github_identity_meta`: null, missing (a hub before ADR-681) or `{app_id, slug}`. */
const isApp = (value: unknown): boolean =>
  value === undefined ||
  value === null ||
  (isRecord(value) &&
    Object.keys(value).length === 2 &&
    isCount(value.app_id, 1) &&
    isText(value.slug) &&
    SLUG.test(value.slug));

const isMeta = (value: unknown): boolean =>
  isRecord(value) &&
  isText(value.id) &&
  isText(value.owner_id) &&
  (value.owner_kind === USER || value.owner_kind === ORG) &&
  typeof value.primary === 'boolean' &&
  isCount(value.version, 1) &&
  isCount(value.epoch, 1) &&
  isText(value.created_at) &&
  isText(value.updated_at) &&
  isApp(value.app);

/** The checked `app` of a listed identity (`isApp`). */
const appOf = (value: unknown): GithubApp | null =>
  isRecord(value) ? { appId: value.app_id as number, slug: value.slug as string } : null;

/** The bot user a GitHub App acts as (ADR-681): `<slug>[bot]`. */
export const botLogin = (app: GithubApp): string => `${app.slug}[bot]`;

const isDefault = (value: unknown): boolean =>
  isRecord(value) &&
  (value.scope === 'org' || value.scope === 'wg') &&
  isText(value.scope_id) &&
  isText(value.identity_id) &&
  isText(value.set_by) &&
  isText(value.set_at);

const isEnablement = (value: unknown): boolean => isRecord(value) && isText(value.identity_id) && isText(value.wg_id);

const isChoice = (value: unknown): boolean =>
  isRecord(value) &&
  isText(value.wg_id) &&
  Array.isArray(value.usable) &&
  value.usable.every(isText) &&
  (value.usable_others === undefined || (Array.isArray(value.usable_others) && value.usable_others.every(isText))) &&
  (value.automatic === null || isText(value.automatic));

const LIST = '/v1/me/github-identities';

/** What the whole list and a page of it both say: the identities, the defaults and the enablement. */
function listed(body: Readonly<Record<string, unknown>>): Omit<IdentityList, 'choices'> {
  if (
    !Array.isArray(body.identities) ||
    !body.identities.every(isMeta) ||
    !Array.isArray(body.defaults) ||
    !body.defaults.every(isDefault) ||
    (body.enablement !== undefined && (!Array.isArray(body.enablement) || !body.enablement.every(isEnablement)))
  ) {
    throw new HubError('unavailable', 200);
  }
  return {
    identities: (body.identities as Record<string, unknown>[]).map((item) => ({
      id: item.id as string,
      ownerId: item.owner_id as string,
      ownerKind: item.owner_kind as OwnerKind,
      primary: item.primary as boolean,
      version: item.version as number,
      epoch: item.epoch as number,
      createdAt: item.created_at as string,
      updatedAt: item.updated_at as string,
      app: appOf(item.app),
    })),
    defaults: (body.defaults as Record<string, unknown>[]).map((item) => ({
      scope: item.scope as DefaultScope,
      scopeId: item.scope_id as string,
      identityId: item.identity_id as string,
      setBy: item.set_by as string,
      setAt: item.set_at as string,
    })),
    enablement: Array.isArray(body.enablement)
      ? (body.enablement as Record<string, unknown>[]).map((item) => ({
          identityId: item.identity_id as string,
          wgId: item.wg_id as string,
        }))
      : null,
  };
}

/** `GET /v1/me/github-identities`; a malformed answer is `unavailable`. */
export async function listIdentities(context: RequestsContext): Promise<IdentityList> {
  const body = await context.client.request('GET', LIST);
  if (!isRecord(body) || !Array.isArray(body.choices) || !body.choices.every(isChoice)) {
    throw new HubError('unavailable', 200);
  }
  return {
    ...listed(body),
    choices: (body.choices as Record<string, unknown>[]).map((item) => ({
      wgId: item.wg_id as string,
      usable: item.usable as string[],
      usableOthers: (item.usable_others as string[] | undefined) ?? [],
      automatic: item.automatic as string | null,
    })),
  };
}

/** `GET /v1/github-identities/{id}`: the hub's answer, or null when the record is gone. */
export async function fetchIdentity(context: RequestsContext, id: string): Promise<unknown> {
  try {
    return await context.client.request('GET', `/v1/github-identities/${encodeURIComponent(id)}`);
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
}

export interface OpenedIdentity {
  readonly header: Fields;
  readonly body: GithubBody;
}

/** Verifies and opens the hub's answer for the own identity `id` (module comment); `keys` are the user's `CK`s. */
export async function openIdentity(
  context: RequestsContext,
  id: string,
  answer: unknown,
  keys: readonly OwnKey[],
): Promise<OpenedIdentity> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const found = isRecord(answer) ? answer : {};
  const record = found.record;
  const header = isRecord(record) && isRecord(record.header) ? (record.header as Fields) : {};
  if (
    found.owner_id !== userId ||
    found.owner_kind !== USER ||
    header.id !== id ||
    header.owner !== userId ||
    header.kind !== KIND
  )
    refuse('header_invalid');
  const sigKey = authorKey(context.store, userId, identity, header.author) ?? refuse('author_not_writer');
  const checked = await verifyCredential(record, sigKey);
  const secret = keys.find((item) => item.epoch === checked.epoch)?.key ?? refuse('epoch_stale');
  const body = parseJson(await openCredential(secret, record, sigKey));
  if (!isGithubBody(body)) refuse('params_invalid');
  parseTime(body.created_at);
  return { header: checked, body };
}

/** The part of a checked body that may be shown. */
export function accountOf(body: GithubBody): IdentityAccount {
  return {
    login: body.login,
    name: body.name ?? null,
    source: body.source ?? 'device_flow',
    scopes: [...body.scopes],
    githubUserId: body.user_id,
    signingKey: body.signing_key !== undefined,
    connectedAt: body.created_at,
    revocable: isRevocable(body),
  };
}

/** The code of a record that could not be opened (crypto and refusals keep theirs). */
const openCode = (error: unknown): string =>
  error instanceof CryptoError || error instanceof RequestError ? error.code : 'unavailable';

/**
 * Whether the newest version of the company record `id` was written by a revoked agent (superseded by a new pairing or
 * removed by its user, `revokedAgents` over the verified, unblocked logs; ADR-082 section 9.14): the devices refuse it
 * (`agent_runner/credentials/identities`) and nobody but a device can open it to re-sign it. False when the record
 * cannot be read.
 */
async function companyAuthorRevoked(context: RequestsContext, id: string): Promise<boolean> {
  let answer: unknown;
  try {
    answer = await fetchIdentity(context, id);
  } catch {
    return false;
  }
  const record = isRecord(answer) ? answer.record : null;
  const author = isRecord(record) && isRecord(record.header) ? record.header.author : null;
  return typeof author === 'string' && revokedAgents(verifiedStates(context.store)).has(author);
}

/** The listed identities, each own record read, verified and opened (module comment); one that is gone is left out. */
async function openAll(
  context: RequestsContext,
  metas: readonly IdentityMeta[],
  userId: string,
  identity: Identity,
): Promise<GithubIdentity[]> {
  const own = metas.some((item) => item.ownerKind === USER);
  const keys = own ? await ownKeys(context, userId, identity) : [];
  const identities: GithubIdentity[] = [];
  for (const meta of metas) {
    if (meta.ownerKind === ORG) {
      const revoked = await companyAuthorRevoked(context, meta.id);
      identities.push({ ...meta, status: 'company', ...(revoked && { revokedAuthor: true as const }) });
      continue;
    }
    const answer = await fetchIdentity(context, meta.id);
    if (answer === null) continue;
    try {
      const opened = await openIdentity(context, meta.id, answer, keys);
      identities.push({ ...meta, status: 'verified', account: accountOf(opened.body) });
    } catch (error) {
      identities.push({ ...meta, status: 'unverifiable', code: openCode(error) });
    }
  }
  return identities;
}

/** An identity of a page of one owner, with what the page says of it. */
export interface ListedIdentity {
  readonly identity: GithubIdentity;
  /** The default of the organization that owns it. */
  readonly isDefault: boolean;
  /** The workgroups a company record is enabled for (null: not known, a hub before ADR-113). */
  readonly wgs: readonly string[] | null;
}

/** One page of the identities of `owner` - the user, or an organization of the user - below `before` (null: the first
 *  one), at most `limit`, with the hub's total. Nothing of it goes to the store: the choices and the names of a task
 *  need every identity (`loadIdentities`). */
export async function readIdentityPage(
  context: RequestsContext,
  owner: string,
  before: string | null,
  limit: number,
): Promise<ListPage<ListedIdentity>> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const page = await readHubPage(context.client, LIST, 'identities', before, limit, { owner });
  const paging = { nextBefore: page.nextBefore, truncated: page.truncated, ...pageTotal(page.body) };
  if (page.items.length === 0) return { rows: [], ...paging };
  const { identities, defaults, enablement } = listed(page.body);
  // a hub without the parameters answers with the identities of every owner
  const metas = identities.filter((item) => item.ownerId === owner);
  const opened = await openAll(context, metas, userId, identity);
  const chosen = defaults.find((item) => item.scope === 'org' && item.scopeId === owner)?.identityId;
  return {
    rows: opened.map((item) => ({
      identity: item,
      isDefault: item.id === chosen,
      wgs: enabledWorkgroups(enablement, item.id),
    })),
    ...paging,
  };
}

/** Per store: the number of the newest load that started and of the newest one whose answer is stored. Several views
 *  load at once (the task page, its choice), and an answer that started earlier may land later: it never replaces the
 *  answer of a load that started after it. */
const loads = new WeakMap<object, { started: number; stored: number }>();

/** Loads, verifies and stores every identity of the user (module comment). */
export async function loadIdentities(context: RequestsContext): Promise<readonly GithubIdentity[]> {
  const generation = context.store.generation;
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const order = loads.get(context.store) ?? { started: 0, stored: 0 };
  loads.set(context.store, order);
  order.started += 1;
  const number = order.started;
  const list = await listIdentities(context);
  const identities = await openAll(context, list.identities, userId, identity);
  if (context.store.generation === generation && number > order.stored) {
    order.stored = number;
    setGithubIdentities(context.store, identities, list.defaults, list.enablement, list.choices);
  }
  return identities;
}

/** Drops what `loadIdentities` stored after a change of an account: a list of accounts reads only its own page again,
 *  and the choices are loaded by the next view that shows them (`useIdentities`), never beside the list. The answer of a
 *  load that began before the change is dropped as well. */
export function forgetIdentities(context: Pick<RequestsContext, 'store'>): void {
  const order = loads.get(context.store);
  if (order !== undefined) order.stored = order.started;
  forgetGithubIdentities(context.store);
}

// --- changes ---

/** `PUT /v1/github-identities/{id}/primary`: an own record becomes the primary one, and the release of the own
 *  connection goes with it (`moveGithubRelease`, KONZEPT E-72 point 1B). */
export async function makePrimary(context: RequestsContext, id: string): Promise<void> {
  await moveGithubRelease(context, id, async () => {
    await context.client.request('PUT', `/v1/github-identities/${encodeURIComponent(id)}/primary`, { body: {} });
  });
}

/** `DELETE /v1/github-identities/{id}` (`404` counts as done). */
export async function removeIdentity(context: RequestsContext, id: string): Promise<void> {
  try {
    await context.client.request('DELETE', `/v1/github-identities/${encodeURIComponent(id)}`);
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'not_found') throw error;
  }
}

/** `PUT /v1/github-defaults/{scope}/{scope_id}` with `identityId` (null clears the default). */
export async function setGithubDefault(
  context: RequestsContext,
  scope: DefaultScope,
  scopeId: string,
  identityId: string | null,
): Promise<void> {
  await context.client.request('PUT', `/v1/github-defaults/${scope}/${encodeURIComponent(scopeId)}`, {
    body: { identity_id: identityId },
  });
}

/** `PUT /v1/github-identities/{id}/workgroups`: the complete list of workgroups a company record is enabled for. */
export async function setEnablement(context: RequestsContext, id: string, wgIds: readonly string[]): Promise<void> {
  await context.client.request('PUT', `/v1/github-identities/${encodeURIComponent(id)}/workgroups`, {
    body: { wg_ids: [...new Set(wgIds)].sort() },
  });
}

/** `PUT /v1/tasks/{task}/github-identity` (null clears the choice); the task row in the store follows. */
export async function setTaskIdentity(
  context: RequestsContext,
  task: string,
  identityId: string | null,
): Promise<void> {
  const generation = context.store.generation;
  await context.client.request('PUT', `/v1/tasks/${encodeURIComponent(task)}/github-identity`, {
    body: { identity_id: identityId },
  });
  const row = context.store.getState().tasks.tasks[task];
  if (row !== undefined && context.store.generation === generation) {
    putTasks(context.store, [{ ...row, github_identity: identityId }]);
  }
}

/** The devices a `409 peer_outdated` names (`detail.devices`), or null for another error or without names. */
export function outdatedDevices(error: unknown): readonly string[] | null {
  if (!(error instanceof HubError) || error.code !== 'peer_outdated' || !isRecord(error.detail)) return null;
  const devices = error.detail.devices;
  return Array.isArray(devices) && devices.length > 0 && devices.every(isText) ? devices : null;
}

// --- writing own records ---

/** `PUT /v1/github-identities/{id}`; checks the stored version. */
async function putIdentity(
  context: RequestsContext,
  id: string,
  body: Record<string, unknown>,
  expected: number,
): Promise<number> {
  const answer = await context.client.request('PUT', `/v1/github-identities/${encodeURIComponent(id)}`, {
    body: { ...body, expected_version: expected },
  });
  if (!isRecord(answer) || answer.version !== expected + 1) throw new HubError('unavailable', 200);
  return expected + 1;
}

/** Codes of a concurrent write (another browser or device wrote in between). */
const CONCURRENT: ReadonlySet<string> = new Set(['version_conflict', 'epoch_stale']);

// --- re-sealing under the newest own key ---

/** Re-seals one own record under `latest` (same ID, version + 1, author the user); false when skipped. */
async function reseal(
  context: RequestsContext,
  meta: IdentityMeta,
  keys: readonly OwnKey[],
  latest: OwnKey,
): Promise<boolean> {
  const { userId, identity } = context.store.getState().me;
  const answer = await fetchIdentity(context, meta.id);
  if (answer === null) return false;
  let opened: OpenedIdentity;
  try {
    opened = await openIdentity(context, meta.id, answer, keys);
  } catch {
    return false;
  }
  const version = opened.header.version as number;
  const record = await sealRecord({
    id: meta.id,
    owner: userId!,
    kind: KIND,
    version: version + 1,
    epoch: latest.epoch,
    author: userId!,
    ts: formatTime(context.now()),
    key: latest.key,
    body: opened.body,
    signer: identity!.sig.privateKey,
  });
  try {
    await putIdentity(context, meta.id, { owner_id: userId, record }, version);
    return true;
  } catch (error) {
    if (error instanceof HubError && CONCURRENT.has(error.code)) return false;
    throw error;
  }
}

/** Own non-primary records under an older `CK` epoch, re-sealed under the newest (module comment); returns the count. */
export async function rewrapOwnIdentities(context: RequestsContext): Promise<number> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) return 0;
  const listed = await listIdentities(context);
  const own = listed.identities.filter((item) => item.ownerKind === USER && item.ownerId === userId && !item.primary);
  if (own.length === 0) return 0;
  const owned = await listOwnKeys(context, userId, identity);
  let latest: OwnKey;
  try {
    latest = sealingKey(context.store, owned);
  } catch {
    // no own key, or one only an agent wrapped while a log is missing or blocked: a later run re-seals
    return 0;
  }
  let count = 0;
  for (const meta of own) {
    if (meta.epoch < latest.epoch && (await reseal(context, meta, owned.keys, latest))) count += 1;
  }
  return count;
}

// --- views ---

/** Where a task acts: its workgroup, and whether its organization is a private one by the verified log (an
 *  organization whose log is not verified yet counts as private). */
export interface TaskScope {
  readonly wg: string;
  readonly private: boolean;
  /** A task of another owner than the viewer: the hub's `usable_others` apply (ADR-628). */
  readonly others?: boolean;
}

/** The workgroups a company record is enabled for (null: not known, a hub before ADR-113). */
export const enabledWorkgroups = (enablement: readonly GithubEnablement[] | null, id: string): string[] | null =>
  enablement === null ? null : enablement.filter((item) => item.identityId === id).map((item) => item.wgId);

const choiceOf = (choices: readonly GithubChoice[], wg: string): GithubChoice | undefined =>
  choices.find((item) => item.wgId === wg);

/** The records the hub lets a task of the workgroup choose, in its order (none for a workgroup it does not list): for
 *  a task of another owner the hub's `usable_others` (ADR-628). */
export const usableIn = (choices: readonly GithubChoice[], wg: string, others = false): readonly string[] => {
  const found = choiceOf(choices, wg);
  return (others ? found?.usableOthers : found?.usable) ?? [];
};

/**
 * The identities a task may choose, in the hub's order (`choices` of `GET /v1/me/github-identities`, ADR-078 section 3,
 * ADR-113, E-58: the hub decides which accounts a workgroup may use). The browser keeps only its own checks against
 * what it verified itself (zero trust): an own account only when its record verified, a company account only when the
 * verified log names a team organization and no revoked agent wrote its newest version.
 */
export function usableIdentities(
  identities: readonly GithubIdentity[],
  choices: readonly GithubChoice[],
  scope: TaskScope,
): (VerifiedIdentity | CompanyIdentity)[] {
  return usableIn(choices, scope.wg, scope.others === true).flatMap((id) =>
    identities.filter(
      (item): item is VerifiedIdentity | CompanyIdentity =>
        item.id === id &&
        (item.status === 'verified' || (item.status === 'company' && !scope.private && item.revokedAuthor !== true)),
    ),
  );
}

/**
 * The company record "Automatic" acts with in a task, as the hub computes it (`choices`, ADR-078 section 3, ADR-113,
 * E-58); null – the task owner's own account (ADR-628) – without one, and while the verified log does not name a team
 * organization.
 */
export function automaticIdentity(choices: readonly GithubChoice[], scope: TaskScope): string | null {
  return scope.private ? null : (choiceOf(choices, scope.wg)?.automatic ?? null);
}

/** How an identity reads in a task (Operations tab, task header). */
export type IdentityName =
  | { readonly kind: 'login'; readonly login: string }
  | { readonly kind: 'company'; readonly org: string; readonly login: string | null }
  | { readonly kind: 'other' };

/** The name of identity `id`: an own login, a company account of an organization (a GitHub App by its bot login,
 *  ADR-681), or another account. */
export function identityName(identities: readonly GithubIdentity[], id: string): IdentityName {
  const found = identities.find((item) => item.id === id);
  if (found?.status === 'verified') return { kind: 'login', login: found.account.login };
  if (found?.status === 'company')
    return { kind: 'company', org: found.ownerId, login: found.app !== null ? botLogin(found.app) : null };
  return { kind: 'other' };
}
