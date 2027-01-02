// What the agents with full access of the signed-in person made for production with their own keys (ADR-5312 section
// 12; 03-api.md section 4.1b): the deploy devices bound to an agent, the approvals of a release an agent gave and the
// signatures of a deploy an agent stored, each attributed to its agent and to the person the agent belongs to.
//
// - `loadMade`: one read of `GET /v1/me/approval-passkeys?limit=1&agent_keys=true&agent_acts=true`, checked strictly
//   (a malformed answer is `unavailable`, never a guess). The hub answers only rows of the person's own agents that
//   are active with the generation of the row, at most `ACTS_MOST` of each kind, and says whether more exist.
// - An approval or a signature counts (`standing: 'counts'`) only after the reader's own check: its fingerprint is the
//   one of the key the row's agent holds, computed here from the key itself, and the verified log of the row's
//   organization says that this key belongs to an agent with full access that no log of the reader revokes
//   (`agentsOf` of `core/deploy/approval.ts`, the rule the approval page counts by). Every other row is shown with
//   the reason it does not count. One signature per agent key and request: a second row of the same key for the same
//   request of the same target is not listed again.
// - `takeOver`: `PUT /v1/deploy-targets/{id}/ask {ask: [], expected_version, take_over: true}` at the version the
//   list read. The device is then the person's own and no longer ends with the agent. The request is the person's
//   own, signed by their session; nothing an agent made is ever recorded as the person's gesture.
//
// Nothing here reads anything but the Agent API, and a failure keeps the code the client gave it: `unavailable` and
// `rate_limited` stay what they are and are never `forbidden`.
import { fail } from '../crypto/errors';
import * as F from '../crypto/fields';
import { agentsOf } from '../deploy/approval';
import { ed25519KeyBlob, fingerprint, parseEd25519Line } from '../deploy/sshsig';
import { isPlainObject } from '../encoding/json';
import { HubError } from '../net/signedFetch';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';

/** The most rows of each kind the hub answers (`agent_hub.auth.approval_agent.ACTS_MOST`). */
export const ACTS_MOST = 50;
/** The most keys of agents the hub lists (`agent_hub.agents.production.KEYS_MOST`). */
export const KEYS_MOST = 100;

const MADE = '/v1/me/approval-passkeys?limit=1&agent_keys=true&agent_acts=true';
const BODY_KEYS = [
  'rp_id',
  'approval_passkeys',
  'sign_in_passkeys',
  'sign_in_unusable',
  'next_after',
  'agent_keys',
  'agent_acts',
];
const ACT_KEYS = ['devices', 'devices_more', 'approvals', 'approvals_more', 'signatures', 'signatures_more'];
const KEY_KEYS = ['agent_id', 'credential_id', 'key', 'fingerprint', 'created_at'];
const DEVICE_KEYS = ['agent_id', 'target_id', 'org_id', 'wg_id', 'created_at', 'version'];
const PLACE_KEYS = ['agent_id', 'org_id', 'wg_id', 'request_id', 'fingerprint', 'at'];
const APPROVAL_KEYS = [...PLACE_KEYS, 'number', 'state'];
const SIGNATURE_KEYS = [...PLACE_KEYS, 'target_id', 'seq'];
const REQUEST_RE = /^[0-9a-f]{64}$/;
const FINGERPRINT_RE = /^SHA256:[A-Za-z0-9+/]{43}$/;
const RELEASE_STATES = ['open', 'ordered', 'void'] as const;

/** Whether a row counts, or why not: its fingerprint is not the one of its agent's key (`key_unknown`), no verified
 *  log proves the agent (`agent_unproven`), or a log of the reader could not be read (`log_unavailable`). */
export type Standing = 'counts' | 'key_unknown' | 'agent_unproven' | 'log_unavailable';

/** The approval key of one agent: its own signing key. */
export interface AgentKey {
  readonly agentId: string;
  /** The `ssh-ed25519` line an operator lists. */
  readonly line: string;
  /** `SHA256:<base64 without padding>` of the key's OpenSSH blob, computed here from the key. */
  readonly fingerprint: string;
  readonly raw: Uint8Array;
  readonly createdAt: string;
}

/** A deploy device an agent registered and that is bound to it. */
export interface MadeDevice {
  readonly agentId: string;
  readonly targetId: string;
  readonly org: string;
  readonly wg: string;
  readonly createdAt: string;
  readonly version: number;
}

/** An approval of a release an agent gave. */
export interface MadeApproval {
  readonly agentId: string;
  readonly org: string;
  readonly wg: string;
  /** The number of the pull request of the release. */
  readonly number: number;
  readonly requestId: string;
  readonly fingerprint: string;
  readonly at: string;
  readonly state: (typeof RELEASE_STATES)[number];
  readonly standing: Standing;
}

/** A signature of a deploy an agent stored. */
export interface MadeSignature {
  readonly agentId: string;
  readonly targetId: string;
  readonly org: string;
  readonly wg: string;
  readonly requestId: string;
  readonly fingerprint: string;
  readonly at: string;
  readonly seq: number;
  readonly standing: Standing;
}

/** What one agent made. */
export interface AgentMade {
  readonly agentId: string;
  /** The agent's approval key, null while it has registered none. */
  readonly key: AgentKey | null;
  readonly devices: readonly MadeDevice[];
  readonly approvals: readonly MadeApproval[];
  readonly signatures: readonly MadeSignature[];
}

/** What the person's agents made, per agent in the hub's order, and of which kinds the hub has more rows. */
export interface Made {
  readonly agents: readonly AgentMade[];
  readonly more: { readonly devices: boolean; readonly approvals: boolean; readonly signatures: boolean };
}

type Context = Pick<TasksContext, 'store' | 'client' | 'refreshLog'>;

function flag(value: unknown): boolean {
  if (typeof value !== 'boolean') fail('header_invalid');
  return value;
}

function matching(value: unknown, form: RegExp): string {
  const text = F.text(value);
  if (!form.test(text)) fail('header_invalid');
  return text;
}

function rows(value: unknown, most: number): readonly unknown[] {
  if (!Array.isArray(value) || value.length > most) fail('header_invalid');
  return value;
}

async function keysOf(value: unknown): Promise<Map<string, AgentKey>> {
  const keys = new Map<string, AgentKey>();
  for (const item of rows(value, KEYS_MOST)) {
    const row = F.requireKeys(item, KEY_KEYS);
    const agentId = F.uuid(row.agent_id);
    const line = F.text(row.key);
    const raw = parseEd25519Line(line);
    const print = await fingerprint(ed25519KeyBlob(raw));
    // the fingerprint is the key's own, and an agent holds one key
    F.literal(row.fingerprint, print);
    if (keys.has(agentId)) fail('header_invalid');
    keys.set(agentId, { agentId, line, fingerprint: print, raw, createdAt: F.time(row.created_at) });
  }
  return keys;
}

const deviceOf = (item: unknown): MadeDevice => {
  const row = F.requireKeys(item, DEVICE_KEYS);
  return {
    agentId: F.uuid(row.agent_id),
    targetId: F.uuid(row.target_id),
    org: F.uuid(row.org_id),
    wg: F.uuid(row.wg_id),
    createdAt: F.time(row.created_at),
    version: F.requireInt(row.version, 1),
  };
};

const approvalOf = (item: unknown): Omit<MadeApproval, 'standing'> => {
  const row = F.requireKeys(item, APPROVAL_KEYS);
  const state = RELEASE_STATES.find((known) => known === row.state);
  if (state === undefined) fail('header_invalid');
  return {
    agentId: F.uuid(row.agent_id),
    org: F.uuid(row.org_id),
    wg: F.uuid(row.wg_id),
    number: F.requireInt(row.number, 1),
    requestId: matching(row.request_id, REQUEST_RE),
    fingerprint: matching(row.fingerprint, FINGERPRINT_RE),
    at: F.time(row.at),
    state,
  };
};

const signatureOf = (item: unknown): Omit<MadeSignature, 'standing'> => {
  const row = F.requireKeys(item, SIGNATURE_KEYS);
  return {
    agentId: F.uuid(row.agent_id),
    targetId: F.uuid(row.target_id),
    org: F.uuid(row.org_id),
    wg: F.uuid(row.wg_id),
    requestId: matching(row.request_id, REQUEST_RE),
    fingerprint: matching(row.fingerprint, FINGERPRINT_RE),
    at: F.time(row.at),
    seq: F.requireInt(row.seq, 1),
  };
};

/** The first row of each `place`: a key and a request name one signature, and one approval. */
function once<T>(items: readonly T[], place: (item: T) => string): T[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    const at = place(item);
    if (seen.has(at)) return false;
    seen.add(at);
    return true;
  });
}

/** The checked answer of the hub: the keys of the agents and the rows of each kind, nothing counted yet. */
async function madeOf(json: unknown) {
  const body = F.requireKeys(json, BODY_KEYS);
  const acts = F.requireKeys(body.agent_acts, ACT_KEYS);
  const approvals = rows(acts.approvals, ACTS_MOST).map(approvalOf);
  const signatures = rows(acts.signatures, ACTS_MOST).map(signatureOf);
  return {
    keys: await keysOf(body.agent_keys),
    devices: rows(acts.devices, ACTS_MOST).map(deviceOf),
    approvals: once(approvals, (row) => [row.agentId, row.org, row.wg, row.number, row.requestId].join()),
    signatures: once(signatures, (row) => [row.agentId, row.targetId, row.requestId].join()),
    more: {
      devices: flag(acts.devices_more),
      approvals: flag(acts.approvals_more),
      signatures: flag(acts.signatures_more),
    },
  };
}

const VERDICT = {
  proven: 'counts',
  unproven: 'agent_unproven',
  none: 'agent_unproven',
  unread: 'log_unavailable',
} as const;

/** What the reader's verified logs say of the keys of agents, asked once per key and organization. */
function standings(context: Context, keys: ReadonlyMap<string, AgentKey>, check: typeof agentsOf) {
  const asked = new Map<string, Promise<Standing>>();
  const ask = async (key: AgentKey, org: string): Promise<Standing> => {
    const entry = orgEntry(context.store.getState().orgs, org);
    // the log of the row's organization is verified once when the client has not read it yet
    if (entry.log === null && entry.blocked === null) await context.refreshLog(org).catch(() => false);
    return VERDICT[await check(context, org)(key.raw)];
  };
  return (row: { readonly agentId: string; readonly org: string; readonly fingerprint: string }): Promise<Standing> => {
    const key = keys.get(row.agentId);
    if (key === undefined || key.fingerprint !== row.fingerprint) return Promise.resolve('key_unknown');
    const place = `${row.agentId}/${row.org}`;
    const known = asked.get(place) ?? ask(key, row.org);
    asked.set(place, known);
    return known;
  };
}

/** What the agents of the signed-in person made, each approval and signature with whether it counts (module
 *  comment); `check` is the reader of the verified logs. */
export async function loadMade(context: Context, check: typeof agentsOf = agentsOf): Promise<Made> {
  const answer = await context.client.request('GET', MADE);
  let read: Awaited<ReturnType<typeof madeOf>>;
  try {
    read = await madeOf(answer);
  } catch {
    throw new HubError('unavailable', 200);
  }
  const standing = standings(context, read.keys, check);
  const approvals: MadeApproval[] = [];
  for (const row of read.approvals) approvals.push({ ...row, standing: await standing(row) });
  const signatures: MadeSignature[] = [];
  for (const row of read.signatures) signatures.push({ ...row, standing: await standing(row) });
  const acting = [...read.devices, ...approvals, ...signatures].map((row) => row.agentId);
  const ids = once([...read.keys.keys(), ...acting], (id) => id);
  const of = <T extends { readonly agentId: string }>(items: readonly T[], id: string) =>
    items.filter((row) => row.agentId === id);
  return {
    agents: ids.map((agentId) => ({
      agentId,
      key: read.keys.get(agentId) ?? null,
      devices: of(read.devices, agentId),
      approvals: of(approvals, agentId),
      signatures: of(signatures, agentId),
    })),
    more: read.more,
  };
}

/** Takes the device of an agent over at the version the list read (module comment); the target's version after it. */
export async function takeOver(context: Pick<TasksContext, 'client'>, device: MadeDevice): Promise<number> {
  const answer = await context.client.request('PUT', `/v1/deploy-targets/${encodeURIComponent(device.targetId)}/ask`, {
    body: { ask: [], expected_version: device.version, take_over: true },
  });
  const version = isPlainObject(answer) ? answer.version : null;
  if (!Number.isSafeInteger(version) || (version as number) < device.version) throw new HubError('unavailable', 200);
  return version as number;
}
