// Org invitations made in the browser (06-web.md section 7.1 "Invite user", 04-crypto.md sections 4.6, 5.7, ADR-005;
// 03-api.md section 4.2). Exported for the device screen (WEB-07: device invitations use `createInvite` with
// `kind: 'device'`).
//
// The admin's browser draws a 16-byte code and derives `invite_id`, `pk_inv` and `package_key`; it appends the
// `invite` entry and uploads the sealed package in one `POST /v1/orgs/{org}/invites`. The package carries the org name,
// the names of the invited workgroups, the pinned founder, the head **after** the `invite` entry, the hub key and the
// current keys: `OK` and the `WK` of every invited workgroup (users: plus the default workgroup). The admin must hold
// those keys (`epoch_stale` otherwise), so the screens offer only workgroups whose current key the admin holds. On
// `seq_conflict` the entry and the package are rebuilt on the re-read log with the same code. The code is returned
// once (link `<origin>/invite#<code>` for users) and never stored or sent. A user invitation may carry the inviter's
// personal message (rule E-28, KOR-64) in the package; the invitee sees it where it joins.
//
// Revocation appends `invite_revoke` (`POST …/invites/{id}/revoke`); an invitation that is no longer open in the
// re-read log is done. Where each invitation stands (`status`) is computed by the hub (03-api.md §4.2); the browser
// shows it and checks only that its verified log does not contradict it (`confirmed`).
import { b64uEncode } from '../encoding/b64u';
import { formatTime } from '../encoding/time';
import { isMessageText } from '../crypto/agent';
import { formatCode, generateCode, inviteSecrets, sealPackage } from '../crypto/invite';
import { buildEntries, type LogFields } from '../log/entries';
import { type Invite, ORG, type OrgState, USER, WG } from '../log/state';
import { extendLog } from '../log/verify';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { setLog } from '../store/slices/orgs';
import type { Directory } from '../tasks/directory';
import { type Actor, keyRing, type OrgContext, refuse, verifiedPlatform, withLogRetry } from './batch';
import type { Access, Role } from './members';
import { HOUR_MS } from './expiry';
import { LIMIT, type ListPage, pageTotal, readHubPage } from './pages';

export { DEVICE_EXPIRY_HOURS, EXPIRY_HOURS, HOUR_MS, USER_EXPIRY_HOURS } from './expiry';

/** What the admin chooses. */
export type InviteRequest =
  | {
      readonly kind: 'user';
      readonly role: Role;
      /** Further workgroups (the default workgroup is always included with write). */
      readonly wgs: Readonly<Record<string, Access>>;
      readonly hours: number;
      /** The inviter's personal message for the invitee (rule E-28), sealed in the package; absent: none. */
      readonly message?: string;
    }
  | {
      readonly kind: 'device';
      /** The workgroups the device is assigned to. */
      readonly wgs: readonly string[];
      readonly hours: number;
    };

/** A created invitation: shown once, then forgotten. */
export interface CreatedInvite {
  readonly inviteId: string;
  /** `XXXXX-XXXXX-XXXXX-XXXXX-XXXXXX`. */
  readonly code: string;
  /** `<origin>/invite#<code>` (users; devices type the code into `agent-runner enroll`). */
  readonly link: string;
  readonly expires: string;
  readonly seq: number;
}

/** What `createInvite` needs besides the context. */
export interface InviteInput {
  readonly request: InviteRequest;
  /** Names for the package (`org_name`, `wg_names`) from the verified profiles. */
  readonly directory: Directory;
  /** The hub key of `/v1/config` (the invitee pins it). */
  readonly hubKey: { readonly id: string; readonly public_key: string };
  /** The page origin of the link. */
  readonly origin: string;
  /** Source of the code (default: 16 random bytes). */
  readonly code?: () => Uint8Array;
}

/** Whether the user may invite into `wg`: a writable workgroup whose current key the user holds. */
export function invitable(state: OrgState, held: (scope: string, id: string, epoch: number) => unknown, wg: string) {
  return state.writable(wg) && held(WG, wg, state.epoch(WG, wg)) !== null;
}

/** The log fields of the `invite` entry. */
export function inviteFields(
  state: OrgState,
  request: InviteRequest,
  inviteId: string,
  pkInv: string,
  expires: string,
): LogFields {
  if (request.kind === 'device') {
    if (request.wgs.length === 0) refuse('params_invalid');
    const wgs = Object.fromEntries(request.wgs.map((wg) => [wg, 'device' as const]));
    return { type: 'invite', invite_id: inviteId, pk_inv: pkInv, kind: 'device', wgs, expires };
  }
  const wgs = Object.fromEntries(Object.entries(request.wgs).filter(([wg]) => wg !== state.defaultWg));
  return { type: 'invite', invite_id: inviteId, pk_inv: pkInv, kind: 'user', role: request.role, wgs, expires };
}

/** The workgroups whose keys the package carries: the invited ones (users: plus the default workgroup), sorted. */
export function packageWorkgroups(state: OrgState, request: InviteRequest): string[] {
  const chosen = request.kind === 'device' ? request.wgs : [state.defaultWg, ...Object.keys(request.wgs)];
  return [...new Set(chosen)].sort();
}

function checkExpiry(hours: number): void {
  if (!Number.isInteger(hours) || hours < 1 || hours > 720) refuse('params_invalid');
}

async function attemptInvite(
  context: OrgContext,
  org: string,
  input: InviteInput,
  code: Uint8Array,
  actor: Actor,
  generation: number,
) {
  const { request } = input;
  const state = actor.log.state;
  if (!state.isAdmin(actor.userId)) refuse('forbidden');
  const secrets = await inviteSecrets(code);
  const expires = formatTime(context.now() + request.hours * HOUR_MS);
  const fields = inviteFields(state, request, secrets.inviteId, secrets.pkInv, expires);
  const wgs = packageWorkgroups(state, request);
  const held = keyRing(context.store, org);
  if (!wgs.every((wg) => invitable(state, held, wg))) refuse('epoch_stale');
  const orgEpoch = state.epoch(ORG, org);
  const orgKey = held(ORG, org, orgEpoch) ?? refuse('epoch_stale');
  const signer = { id: actor.userId, key: actor.identity.sig.privateKey };
  const [entry] = await buildEntries({ org, head: actor.log.head }, signer, [fields], formatTime(context.now()));
  const after = await extendLog(actor.log, [entry], verifiedPlatform(context.store));
  const keys = [
    { scope: ORG, scope_id: org, epoch: orgEpoch, key: orgKey.reveal((raw) => b64uEncode(raw)) },
    ...wgs.map((wg) => {
      const epoch = state.epoch(WG, wg);
      return { scope: WG, scope_id: wg, epoch, key: held(WG, wg, epoch)!.reveal((raw) => b64uEncode(raw)) };
    }),
  ];
  const pkg = {
    org,
    org_name: input.directory.orgName ?? '',
    wg_names: Object.fromEntries(wgs.map((wg) => [wg, input.directory.workgroups.get(wg) ?? ''])),
    founder: state.founder,
    head: { seq: after.head.seq, hash: after.head.hash },
    keys,
    hub_key: { id: input.hubKey.id, public_key: input.hubKey.public_key },
    ...(request.kind === 'user' && request.message !== undefined ? { message: request.message } : {}),
    v: 1,
  };
  const packageCt = await sealPackage(secrets, pkg);
  const answer = await context.client.request('POST', `/v1/orgs/${encodeURIComponent(org)}/invites`, {
    body: { entry, package_ct: packageCt },
  });
  if (!isRecord(answer) || answer.invite_id !== secrets.inviteId || answer.seq !== after.head.seq) {
    throw new HubError('unavailable', 200);
  }
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation) setLog(context.store, org, after);
  const text = formatCode(code);
  return {
    inviteId: secrets.inviteId,
    code: text,
    link: `${input.origin}/invite#${text}`,
    expires,
    seq: after.head.seq,
  };
}

/** Creates an invitation (`invite` entry + sealed package); retried on `seq_conflict` with the same code. */
export async function createInvite(context: OrgContext, org: string, input: InviteInput): Promise<CreatedInvite> {
  checkExpiry(input.request.hours);
  const { request } = input;
  if (request.kind === 'user' && request.message !== undefined && !isMessageText(request.message)) {
    refuse('params_invalid');
  }
  const code = (input.code ?? generateCode)();
  const generation = context.store.generation;
  return withLogRetry(context, org, (actor) => attemptInvite(context, org, input, code, actor, generation));
}

/**
 * Where an invitation stands for the inviter (KOR-36, ADR-073), as the hub computes it (`status` of
 * `GET /v1/orgs/{org}/invites`, 03-api.md §4.2): `accepted`, `settled` (the account that registered with it is a member
 * now – admitted directly – so it is no longer needed), `registered` (an account was created with it, the join is
 * missing), `opened` (the link was opened), `open`; `revoked` and `expired` (an accepted one too, past its expiry) are
 * not listed.
 */
export type InviteStatus = 'open' | 'opened' | 'registered' | 'settled' | 'accepted';
type HubStatus = InviteStatus | 'revoked' | 'expired';

/** The statuses the inviter's list shows, and the open ones (the invitation can still be used or revoked). */
const SHOWN: readonly string[] = ['open', 'opened', 'registered', 'settled', 'accepted'];
const OPEN: readonly string[] = ['open', 'opened', 'registered', 'settled'];

/** One row of `GET /v1/orgs/{org}/invites` (the fields the browser reads). */
export interface InviteRow {
  readonly invite_id: string;
  readonly kind: 'user' | 'device';
  readonly state: 'open' | 'used' | 'revoked' | 'expired';
  /** The hub's status for the inviter. */
  readonly status: HubStatus;
  /** The member who joined with it (`accepted`: the principal its accept admitted; `settled`: the registered account). */
  readonly accepted_by: string | null;
  readonly created_at: string;
  readonly expires_at: string;
  readonly created_by: string;
  /** First lookup of the invitation (null: never opened). */
  readonly opened_at?: string | null;
}

const STATES = ['open', 'used', 'revoked', 'expired'];
const STATUSES: readonly string[] = [...SHOWN, 'revoked', 'expired'];

const isInviteRow = (value: unknown): value is InviteRow =>
  isRecord(value) &&
  typeof value.invite_id === 'string' &&
  (value.kind === 'user' || value.kind === 'device') &&
  STATES.includes(value.state as string) &&
  STATUSES.includes(value.status as string) &&
  (value.accepted_by === null || typeof value.accepted_by === 'string') &&
  typeof value.created_at === 'string' &&
  typeof value.expires_at === 'string' &&
  typeof value.created_by === 'string';

/**
 * The zero-trust check of a hub row against the verified log – the one thing the browser still checks itself (the
 * status is the hub's): the log's invitation when it confirms the row, else null and the row is not shown (a hub
 * ahead of the read log, or a lie). The log must know the invitation with the row's kind; `accepted` needs the log's
 * accept and, where the log still names the principal that accept admitted, that principal as `accepted_by` (else
 * nobody or a principal of the log: one that left and joined again keeps its ID); an open
 * status needs an invitation the log has neither revoked nor accepted, and `settled` also an `accepted_by` that is an
 * active user member of the log (the hub's status and `accepted_by` are trusted only within this membership check).
 */
function confirmed(state: OrgState, row: InviteRow): Invite | null {
  const known = state.invites.get(row.invite_id);
  if (known === undefined || known.kind !== row.kind) return null;
  if (row.status === 'accepted') {
    if (known.acceptedSeq === null) return null;
    const joined = [...state.principals.values()].find((p) => p.joinedSeq === known.acceptedSeq)?.id;
    if (joined === undefined) return row.accepted_by === null || state.principals.has(row.accepted_by) ? known : null;
    return joined === row.accepted_by ? known : null;
  }
  if (known.revokedSeq !== null || known.acceptedSeq !== null) return null;
  if (row.status !== 'settled') return known;
  const member = row.accepted_by === null ? null : state.member(row.accepted_by);
  return member?.kind === USER ? known : null;
}

/** An open invitation as the list shows it: the hub's row with the expiry and the seq of the signed entry. */
export type OpenInvite = InviteRow & { readonly seq: number };

/**
 * One page of the open invitations of `kind` below `before` (null: the newest page; `pages.ts`), newest first, asked for
 * by the hub's own filters, with its total of them: the rows the hub lists with an open status that the verified log confirms (`confirmed`), with the expiry of the signed entry
 * – a page may therefore hold fewer rows than the hub sent, or none.
 */
export async function openInvites(
  context: OrgContext,
  org: string,
  kind: 'user' | 'device',
  before: string | null = null,
  limit: number = LIMIT,
): Promise<ListPage<OpenInvite>> {
  const page = await inviteHints(context, org, before, { limit, filters: { kind, state: 'open' } });
  const state = context.store.getState().orgs.byId[org]?.log?.state ?? refuse('log_empty');
  const rows = page.rows
    .flatMap((row): OpenInvite[] => {
      const known = row.kind === kind && OPEN.includes(row.status) ? confirmed(state, row) : null;
      return known === null ? [] : [{ ...row, expires_at: known.expires, seq: known.seq }];
    })
    .sort((a, b) => b.seq - a.seq);
  return { ...page, rows };
}

export interface InviteStatusRow {
  readonly inviteId: string;
  readonly status: InviteStatus;
  readonly expires: string;
  readonly seq: number;
  /** The hub's `accepted_by`: the member who joined with it (`accepted`) or was admitted directly (`settled`). */
  readonly acceptedBy: string | undefined;
  readonly openedAt: string | null;
}

/**
 * One page of the hub's invitation list below `before` (null: the newest page; `pages.ts`), newest first, with the
 * hub's status of every row (`unavailable` for a malformed answer): the invitations `filters` of the hub keep (`kind`,
 * `state`), every one without, at most `limit` a page.
 */
export async function inviteHints(
  context: Pick<OrgContext, 'client'>,
  org: string,
  before: string | null = null,
  query: { readonly limit?: number; readonly filters?: Readonly<Record<string, string>> } = {},
): Promise<ListPage<InviteRow>> {
  const path = `/v1/orgs/${encodeURIComponent(org)}/invites`;
  const page = await readHubPage(context.client, path, 'invites', before, query.limit ?? LIMIT, query.filters);
  if (!page.items.every(isInviteRow)) throw new HubError('unavailable', 200);
  return {
    rows: [...page.items],
    nextBefore: page.nextBefore,
    truncated: page.truncated,
    ...pageTotal(page.body),
  };
}

/**
 * The user invitations of the hub's rows read so far (`listed`, pages of `inviteHints`) with the hub's status, newest
 * first by the log's seq: open ones and accepted ones until their expiry ("did they accept?"); revoked and expired ones
 * are not listed. Only rows the verified log confirms are shown (`confirmed`); rows of hub pages not read yet wait for
 * their page (ADR-086 section 2).
 */
export function inviteStatuses(state: OrgState, listed: readonly InviteRow[]): InviteStatusRow[] {
  return listed
    .flatMap((row): InviteStatusRow[] => {
      const known = row.kind === USER && SHOWN.includes(row.status) ? confirmed(state, row) : null;
      if (known === null) return [];
      return [
        {
          inviteId: row.invite_id,
          status: row.status as InviteStatus,
          expires: known.expires,
          seq: known.seq,
          acceptedBy: row.accepted_by ?? undefined,
          openedAt: row.opened_at ?? null,
        },
      ];
    })
    .sort((a, b) => b.seq - a.seq);
}

/** Revokes an open invitation; done if the re-read log no longer has it open. */
export async function revokeInvite(context: OrgContext, org: string, inviteId: string): Promise<void> {
  const generation = context.store.generation;
  await withLogRetry(context, org, async (actor) => {
    const state = actor.log.state;
    if (!state.isAdmin(actor.userId)) refuse('forbidden');
    const known = state.invites.get(inviteId) ?? refuse('not_found');
    if (known.revokedSeq !== null || known.acceptedSeq !== null) return;
    const signer = { id: actor.userId, key: actor.identity.sig.privateKey };
    const fields: LogFields = { type: 'invite_revoke', invite_id: inviteId };
    const [entry] = await buildEntries({ org, head: actor.log.head }, signer, [fields], formatTime(context.now()));
    const after = await extendLog(actor.log, [entry], verifiedPlatform(context.store));
    const target = `/v1/orgs/${encodeURIComponent(org)}/invites/${encodeURIComponent(inviteId)}/revoke`;
    const answer = await context.client.request('POST', target, { body: { entry } });
    if (!isRecord(answer) || answer.seq !== after.head.seq) throw new HubError('unavailable', 200);
    // an answer after a sign-out writes nothing into the next person's store
    if (context.store.generation === generation) setLog(context.store, org, after);
  });
}
