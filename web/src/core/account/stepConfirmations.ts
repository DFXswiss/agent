// The person's confirmations of steps of the person (ADR-1750 gap G1, feature `step_confirmation`): while the switch is
// on, an agent of the user - a local agent or the hosted orchestrator - takes a step of the person (removing a passkey,
// revoking an agent, rotating the credential key, the owner's approvals, the trust of an organization) only after the
// person confirmed exactly that request here with a fresh passkey assertion. Only the Agent API is read and written:
// `GET /v1/me/step-confirmations`, `POST .../{id}/confirm {assertion}` (the proof of `freshAssertion`, as before a
// further passkey) and `POST .../{id}/decline {}`. The agent tool's twin is `agent_platform/security.py`.
//
// An act of the person on GitHub (`PERSON_ACTS`, ADR-3819) shows whole (`act`), and its confirmation carries the
// request the person's own identity signed for exactly that act (`request`): an agent only asks, and never signs it. A
// row of that step without an act in form is left out, so nobody confirms what they do not see.
import type { Envelope } from '../crypto/request';
import { type HubView, readViewed, readViewPage } from '../lists/view';
import type { SignedClient } from '../net/signedFetch';
import { type ListPage, pageTotal } from '../org/pages';
import { type AskedAct, askedOf } from '../personacts/acts';
import { isRecord } from '../registry';
import type { Credentials } from './ceremony';
import { freshAssertion } from './proof';
import type { SignedRequest } from './recover';

export const STEP_CONFIRMATION = 'step_confirmation';
const PATH = '/v1/me/step-confirmations';

/** A decisive field of the request's body (the hub keeps only booleans, integers, null and UUIDs). */
export type StepField = boolean | number | string | null;

/** One open confirmation: the agent whose request it is, the step (method and route template), its target and the
 *  decisive fields of its body - what the person decides, for example `allow` or `confirm`. */
export interface StepConfirmation {
  readonly id: string;
  readonly agentId: string;
  readonly method: string;
  readonly route: string;
  readonly target: string;
  readonly fields: readonly (readonly [string, StepField])[];
  /** The act of the person on GitHub the request asks for, null for every other step. */
  readonly act: AskedAct | null;
  readonly createdAt: number;
  readonly expiresAt: number;
}

/** Every decisive field a step of the person can show, each with a name in words (`confirmations.field.<name>`);
 *  `tests/platform/hub/stepconfirm` holds it equal to the fields of the steps' request contracts, those the hub adds for
 *  a request that makes an admin (`makes_admin`, `account`) and to the catalog. */
export const FIELD_WORDS: ReadonlySet<string> = new Set([
  'account',
  'allow',
  'business',
  'ceremony_id',
  'confirm',
  'epoch',
  'expected_seq',
  'gen',
  'makes_admin',
  'minutes',
  'pairing_id',
  'session_vm_cpus',
  'task_id',
]);

const fieldsOf = (value: unknown): (readonly [string, StepField])[] => {
  if (!isRecord(value)) return [];
  return Object.entries(value)
    .filter(
      (entry): entry is [string, StepField] =>
        entry[1] === null || ['boolean', 'number', 'string'].includes(typeof entry[1]),
    )
    .sort(([a], [b]) => a.localeCompare(b));
};

/** The step of an act of the person on GitHub. */
const PERSON_ACTS = 'POST /v1/orgs/{org}/person-acts';

/** The catalog key (`confirmations.step.<key>`) of each step in words, by `METHOD route`; another step shows as is. */
export const STEP_WORDS: Readonly<Record<string, string>> = {
  'POST /v1/me/agents': 'agent-confirm',
  'DELETE /v1/me/agents': 'agents-revoke',
  'DELETE /v1/me/agents/{agent_id}': 'agent-revoke',
  'DELETE /v1/passkeys/{credential_id}': 'passkey-remove',
  'POST /v1/me/approval-passkeys/register/begin': 'approval-key-add',
  'POST /v1/me/approval-passkeys/register/finish': 'approval-key-add',
  'DELETE /v1/me/approval-passkeys/{credential_id}': 'approval-key-remove',
  'PUT /v1/me/bundles/{slot}': 'bundle-replace',
  'POST /v1/me/credentials/rotate': 'credentials-rotate',
  'PUT /v1/vault/items/{id}/confirmations/{operation}': 'vault-confirm',
  'PUT /v1/vault/items/{id}/vm/sessions/{session}': 'vault-session-confirm',
  'PUT /v1/vault/items/{id}/vm': 'vault-vm',
  'PUT /v1/vault/items/{id}/send': 'vault-send',
  'PUT /v1/mailboxes/{id}/write': 'mailbox-write',
  'POST /v1/sessions/{session}/orchestrator': 'session-orchestrator',
  'POST /v1/agent-pairings/{pairing_id}/orchestrator-handover': 'orchestrator-handover',
  'POST /v1/orgs/{org}/log': 'org-trust',
  'POST /v1/orgs/{org}/invites': 'org-admin',
  [PERSON_ACTS]: 'person-act',
};

/** The routes on which a request can make an admin, and the fields the hub itself adds there (`orgs.appoint.SHOWN`).
 *  These routes refuse a body field they do not know; on any other route a field of such a name comes from the request
 *  and decides nothing, so it is not shown and never names the step. */
const ADMIN_STEPS: ReadonlySet<string> = new Set(['POST /v1/orgs/{org}/log', 'POST /v1/orgs/{org}/invites']);
const ADMIN_FIELDS: ReadonlySet<string> = new Set(['account', 'makes_admin']);

/** The catalog key of a request's step (`STEP_WORDS`), undefined when it has none. The log route takes the confirmation
 *  of an organization and an entry that makes an admin: `makes_admin` tells them apart. */
export function stepWords(row: Pick<StepConfirmation, 'method' | 'route' | 'fields'>): string | undefined {
  const step = `${row.method} ${row.route}`;
  const admin = ADMIN_STEPS.has(step) && row.fields.some(([name, value]) => name === 'makes_admin' && value === true);
  return admin ? 'org-admin' : STEP_WORDS[step];
}

const time = (value: unknown): number | null => {
  if (typeof value !== 'string') return null;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : ms;
};

/** The open confirmations of the answer, newest first as the hub sends them; malformed rows are left out. */
export function parseConfirmations(answer: unknown): StepConfirmation[] {
  const rows = isRecord(answer) && Array.isArray(answer.confirmations) ? answer.confirmations : [];
  const found: StepConfirmation[] = [];
  for (const row of rows) {
    if (!isRecord(row)) continue;
    const createdAt = time(row.created_at);
    const expiresAt = time(row.expires_at);
    const { confirmation_id: id, agent_id: agentId, method, route, target } = row;
    if (
      typeof id !== 'string' ||
      typeof agentId !== 'string' ||
      typeof method !== 'string' ||
      typeof route !== 'string' ||
      typeof target !== 'string' ||
      createdAt === null ||
      expiresAt === null
    )
      continue;
    const act = askedOf(row.act);
    if (act === null && `${method} ${route}` === PERSON_ACTS) continue;
    const admin = ADMIN_STEPS.has(`${method} ${route}`);
    const fields = fieldsOf(row.fields).filter(([name]) => admin || !ADMIN_FIELDS.has(name));
    found.push({ id, agentId, method, route, target, fields, act, createdAt, expiresAt });
  }
  return found;
}

/** One page of `GET /v1/me/step-confirmations`, newest first or in the `view` of the list page (a search:
 *  `POST .../search`), with the hub's number of the open ones. */
export async function loadConfirmations(
  client: Pick<SignedClient, 'request'>,
  before: string | null,
  limit: number,
  view?: HubView,
): Promise<ListPage<StepConfirmation>> {
  return readViewed(client, PATH, view, before, async (asked) => {
    const page = await readViewPage(client, PATH, 'confirmations', asked, before, limit);
    return {
      rows: parseConfirmations(page.body),
      nextBefore: page.nextBefore,
      truncated: page.truncated,
      ...pageTotal(page.body),
    };
  });
}

/** `POST /v1/me/step-confirmations/{id}/confirm` with a fresh passkey assertion (a cancelled gesture rejects with
 *  `CeremonyCancelled`); `sealed` is the person's own request for the act the confirmation shows. */
export async function confirmStep(
  request: SignedRequest,
  credentials: Credentials,
  id: string,
  sealed: Envelope | null = null,
): Promise<void> {
  const assertion = await freshAssertion(request, credentials);
  const body = { assertion, ...(sealed !== null && { request: sealed }) };
  await request('POST', `${PATH}/${encodeURIComponent(id)}/confirm`, { body });
}

/** `POST /v1/me/step-confirmations/{id}/decline`. */
export async function declineStep(request: SignedRequest, id: string): Promise<void> {
  await request('POST', `${PATH}/${encodeURIComponent(id)}/decline`, { body: {} });
}
