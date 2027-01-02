// The hub's answer of `GET /v1/me/approval-passkeys?agent_keys=true&agent_acts=true` for the tests of what the
// agents of a person made for production (`core/agents/production.ts`): real Ed25519 keys with their key lines and
// fingerprints, and the rows of each kind.
import { b64, ed25519KeyBlob, fingerprint } from '../../../src/core/deploy/sshsig';
import { device } from '../deploy/world';

export const ORG = '01930001-0000-7000-8000-000000000001';
export const WG = '01930002-0000-7000-8000-000000000002';
export const TARGET = '0193d5c4-8f00-7000-8000-0000000000d1';
export const REQUEST = 'a'.repeat(64);
export const AT = '2027-01-01T12:00:00.000Z';

type Extra = Readonly<Record<string, unknown>>;

/** The approval key of the agent `agent_id`: the key of the signer `name`, and its row as the hub lists it. */
export async function agentKey(name: string, agent_id: string) {
  const { sig } = await device(name);
  const blob = ed25519KeyBlob(sig.publicKey);
  const print = await fingerprint(blob);
  const row = { agent_id, credential_id: 'id', key: `ssh-ed25519 ${b64(blob)}`, fingerprint: print, created_at: AT };
  return { raw: sig.publicKey, fingerprint: print, row };
}

export const deviceRow = (agent_id: string, extra: Extra = {}) => ({
  agent_id,
  target_id: TARGET,
  org_id: ORG,
  wg_id: WG,
  created_at: AT,
  version: 1,
  ...extra,
});

export const approvalRow = (agent_id: string, print: string, extra: Extra = {}) => ({
  agent_id,
  org_id: ORG,
  wg_id: WG,
  number: 42,
  request_id: REQUEST,
  fingerprint: print,
  at: AT,
  state: 'ordered',
  ...extra,
});

export const signatureRow = (agent_id: string, print: string, extra: Extra = {}) => ({
  agent_id,
  target_id: TARGET,
  org_id: ORG,
  wg_id: WG,
  request_id: REQUEST,
  fingerprint: print,
  at: AT,
  seq: 3,
  ...extra,
});

/** The whole answer with the keys `keys` and the parts `acts` of `agent_acts` (every other part empty). */
export const madeAnswer = (keys: readonly unknown[], acts: Extra = {}) => ({
  rp_id: 'hub.example',
  approval_passkeys: [],
  sign_in_passkeys: [],
  sign_in_unusable: 0,
  next_after: null,
  agent_keys: keys,
  agent_acts: {
    devices: [],
    devices_more: false,
    approvals: [],
    approvals_more: false,
    signatures: [],
    signatures_more: false,
    ...acts,
  },
});
