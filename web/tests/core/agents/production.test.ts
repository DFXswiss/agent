// What the agents with full access of a person made for production (`core/agents/production.ts`, ADR-5312 section
// 12) against a scripted hub: every row is attributed to its agent; an approval or a signature counts only after the
// reader's check of the verified log and only for the key of its own agent; a row named twice is listed once; an
// answer of another form is no list; a hub that does not answer keeps its own code; and a device is taken over at
// the version the list read.
import { describe, expect, it, vi } from 'vitest';
import { loadMade, takeOver } from '../../../src/core/agents/production';
import { HubError } from '../../../src/core/net/signedFetch';
import { requestErrorCode } from '../../../src/core/requests/client';
import type { Store } from '../../../src/core/store/store';
import { agentKey, approvalRow, AT, deviceRow, madeAnswer, ORG, REQUEST, signatureRow, TARGET, WG } from './made';
import { AGENT, agentWorld, OTHER } from './world';

const ELSEWHERE = '01930001-0000-7000-8000-0000000000e1';
const UNREAD = '01930001-0000-7000-8000-0000000000e2';
const READ = '/v1/me/approval-passkeys?limit=1&agent_keys=true&agent_acts=true';

type Check = NonNullable<Parameters<typeof loadMade>[1]>;
type Verdict = Awaited<ReturnType<ReturnType<Check>>>;

/** A reader of the verified logs that answers per organization, and the keys it was asked about. */
function reader(verdicts: Readonly<Record<string, Verdict>>) {
  const asked: string[] = [];
  const check: Check = (_context, org) => async () => {
    asked.push(org);
    return verdicts[org]!;
  };
  return { check, asked };
}

/** A client that answers the one read with `answer`, and a store whose organizations are as `orgs` says. */
function worldOf(answer: unknown, orgs: Readonly<Record<string, object>> = {}) {
  const request = vi.fn(async (_method: string, _target: string) => {
    if (answer instanceof Error) throw answer;
    return answer;
  });
  const refreshLog = vi.fn(async (_org: string) => false);
  const store = { getState: () => ({ orgs: { byId: orgs, platform: null } }) } as unknown as Store;
  return { context: { store, client: { request }, refreshLog }, request, refreshLog };
}

const codeOf = (run: () => Promise<unknown>): Promise<string> => run().then(() => 'none', requestErrorCode);

describe('what the agents of a person made for production', () => {
  it('attributes every row to its agent and counts only what the logs of the reader prove', async () => {
    const bot = await agentKey('bot', AGENT);
    const plain = await agentKey('plain', OTHER);
    const answer = madeAnswer([bot.row, plain.row], {
      devices: [deviceRow(AGENT)],
      approvals: [
        approvalRow(AGENT, bot.fingerprint),
        // another log of the reader revokes the agent there
        approvalRow(AGENT, bot.fingerprint, { org_id: ELSEWHERE, number: 7 }),
      ],
      signatures: [
        signatureRow(AGENT, bot.fingerprint),
        signatureRow(OTHER, plain.fingerprint),
        signatureRow(AGENT, bot.fingerprint, { org_id: UNREAD, request_id: 'b'.repeat(64) }),
      ],
      signatures_more: true,
    });
    const blocked = { [UNREAD]: { id: UNREAD, log: null, blocked: { code: 'log_fork' } } };
    const made = worldOf(answer, blocked);
    const logs = reader({ [ORG]: 'proven', [ELSEWHERE]: 'unproven', [UNREAD]: 'unread' });
    const read = await loadMade(made.context, logs.check);
    expect(made.request.mock.calls).toEqual([['GET', READ]]);
    expect(read.more).toEqual({ devices: false, approvals: false, signatures: true });
    expect(read.agents.map((agent) => agent.agentId)).toEqual([AGENT, OTHER]);
    const [own, other] = read.agents;
    expect(own!.key).toMatchObject({ agentId: AGENT, fingerprint: bot.fingerprint, line: bot.row.key, createdAt: AT });
    expect(own!.devices).toEqual([{ agentId: AGENT, targetId: TARGET, org: ORG, wg: WG, createdAt: AT, version: 1 }]);
    expect(own!.approvals.map((row) => [row.org, row.number, row.state, row.standing])).toEqual([
      [ORG, 42, 'ordered', 'counts'],
      [ELSEWHERE, 7, 'ordered', 'agent_unproven'],
    ]);
    expect(own!.signatures.map((row) => [row.org, row.requestId, row.seq, row.standing])).toEqual([
      [ORG, REQUEST, 3, 'counts'],
      [UNREAD, 'b'.repeat(64), 3, 'log_unavailable'],
    ]);
    expect(other!.signatures.map((row) => row.standing)).toEqual(['counts']);
    expect(other!.devices).toEqual([]);
    // each key is asked about once per organization, and a log that is missing is asked for once unless it is blocked
    expect(logs.asked).toEqual([ORG, ELSEWHERE, ORG, UNREAD]);
    expect(made.refreshLog.mock.calls).toEqual([[ORG], [ELSEWHERE], [ORG]]);
  });

  it('counts neither the key of a person nor the key of an agent without full access', async () => {
    const bot = await agentKey('bot', AGENT);
    const made = worldOf(madeAnswer([bot.row], { signatures: [signatureRow(AGENT, bot.fingerprint)] }));
    for (const verdict of ['none', 'unproven'] as const) {
      const read = await loadMade(made.context, reader({ [ORG]: verdict }).check);
      expect(read.agents[0]!.signatures.map((row) => row.standing)).toEqual(['agent_unproven']);
    }
  });

  it('counts no row whose fingerprint is not the one of the key of its agent', async () => {
    const bot = await agentKey('bot', AGENT);
    const plain = await agentKey('plain', OTHER);
    const answer = madeAnswer([bot.row], {
      // the key of another agent, and an agent that registered no key
      approvals: [approvalRow(AGENT, plain.fingerprint)],
      signatures: [signatureRow(OTHER, plain.fingerprint)],
    });
    const made = worldOf(answer);
    const logs = reader({ [ORG]: 'proven' });
    const read = await loadMade(made.context, logs.check);
    expect(read.agents.map((agent) => [agent.agentId, agent.key === null])).toEqual([
      [AGENT, false],
      [OTHER, true],
    ]);
    expect(read.agents[0]!.approvals.map((row) => row.standing)).toEqual(['key_unknown']);
    expect(read.agents[1]!.signatures.map((row) => row.standing)).toEqual(['key_unknown']);
    expect(logs.asked).toEqual([]);
    expect(made.refreshLog).not.toHaveBeenCalled();
  });

  it('lists one signature per agent key and request, and one approval', async () => {
    const bot = await agentKey('bot', AGENT);
    const plain = await agentKey('plain', OTHER);
    const answer = madeAnswer([bot.row, plain.row], {
      approvals: [approvalRow(AGENT, bot.fingerprint), approvalRow(AGENT, bot.fingerprint, { at: AT })],
      signatures: [
        signatureRow(AGENT, bot.fingerprint),
        // the same request again with the same key
        signatureRow(AGENT, bot.fingerprint, { seq: 4 }),
        signatureRow(OTHER, plain.fingerprint, { seq: 5 }),
      ],
    });
    const read = await loadMade(worldOf(answer).context, reader({ [ORG]: 'proven' }).check);
    expect(read.agents[0]!.approvals).toHaveLength(1);
    expect(read.agents[0]!.signatures.map((row) => row.seq)).toEqual([3]);
    expect(read.agents[1]!.signatures.map((row) => row.seq)).toEqual([5]);
  });

  it('asks the verified logs of the client by itself, and names a log nobody could read', async () => {
    const bot = await agentKey('bot', AGENT);
    const w = await agentWorld(() => madeAnswer([bot.row], { signatures: [signatureRow(AGENT, bot.fingerprint)] }));
    const refreshLog = vi.fn(async () => Promise.reject(new HubError('unavailable', 503)));
    const read = await loadMade({ ...w.context, refreshLog });
    expect(read.agents[0]!.signatures.map((row) => row.standing)).toEqual(['log_unavailable']);
    expect(refreshLog.mock.calls).toEqual([[ORG]]);
  });

  it('takes an answer of another form for no list at all', async () => {
    const bot = await agentKey('bot', AGENT);
    const plain = await agentKey('plain', OTHER);
    const whole = madeAnswer([bot.row]);
    const { agent_acts: _acts, ...without } = whole;
    const altered: readonly unknown[] = [
      null,
      without,
      { ...whole, extra: 1 },
      madeAnswer({} as never),
      madeAnswer(Array.from({ length: 101 }, () => bot.row)),
      madeAnswer([bot.row, bot.row]),
      madeAnswer([{ ...bot.row, fingerprint: plain.fingerprint }]),
      madeAnswer([{ ...bot.row, key: 'ssh-ed25519 AAAA' }]),
      madeAnswer([{ ...bot.row, created_at: 'yesterday' }]),
      madeAnswer([{ ...bot.row, owner: AGENT }]),
      madeAnswer([bot.row], { devices: 'none' }),
      madeAnswer([bot.row], { devices: Array.from({ length: 51 }, () => deviceRow(AGENT)) }),
      madeAnswer([bot.row], { devices: [deviceRow(AGENT, { version: 0 })] }),
      madeAnswer([bot.row], { devices: [deviceRow('agent')] }),
      madeAnswer([bot.row], { devices_more: 1 }),
      madeAnswer([bot.row], { approvals: [approvalRow(AGENT, bot.fingerprint, { state: 'merged' })] }),
      madeAnswer([bot.row], { approvals: [approvalRow(AGENT, bot.fingerprint, { person_id: AGENT })] }),
      madeAnswer([bot.row], { approvals: [approvalRow(AGENT, 'SHA256:short')] }),
      madeAnswer([bot.row], { signatures: [signatureRow(AGENT, bot.fingerprint, { request_id: 'A'.repeat(64) })] }),
      madeAnswer([bot.row], { signatures: [signatureRow(AGENT, bot.fingerprint, { seq: 0 })] }),
      madeAnswer([bot.row], { signatures: [signatureRow(AGENT, 7 as never)] }),
    ];
    for (const answer of altered) {
      const made = worldOf(answer);
      expect(await codeOf(() => loadMade(made.context, reader({ [ORG]: 'proven' }).check))).toBe('unavailable');
    }
  });

  it('keeps the code of a hub that does not answer: it is never a missing right', async () => {
    const failures = [
      [new HubError('unavailable', 0), 'unavailable'],
      [new HubError('unavailable', 503), 'unavailable'],
      [new HubError('rate_limited', 429), 'rate_limited'],
      [new HubError('forbidden', 403), 'forbidden'],
      [new HubError('request_invalid', 400), 'request_invalid'],
    ] as const;
    for (const [failure, code] of failures) {
      expect(await codeOf(() => loadMade(worldOf(failure).context))).toBe(code);
    }
  });
});

describe('taking a device of an agent over', () => {
  const made = { agentId: AGENT, targetId: TARGET, org: ORG, wg: WG, createdAt: AT, version: 3 };

  it('asks for it at the version the list read, as the request of the person', async () => {
    const request = vi.fn(async () => ({ version: 4 }));
    expect(await takeOver({ client: { request } }, made)).toBe(4);
    expect(request.mock.calls).toEqual([
      ['PUT', `/v1/deploy-targets/${TARGET}/ask`, { body: { ask: [], expected_version: 3, take_over: true } }],
    ]);
    // a device that is bound to no agent any more keeps its version
    expect(await takeOver({ client: { request: async () => ({ version: 3 }) } }, made)).toBe(3);
  });

  it('takes an answer without a version of its own for no answer', async () => {
    for (const answer of [null, {}, { version: '4' }, { version: 2 }]) {
      const client = { request: async () => answer };
      expect(await codeOf(() => takeOver({ client }, made))).toBe('unavailable');
    }
  });

  it('gains nothing from a request at a version of before, and keeps the code of every refusal', async () => {
    const refusals = [
      [new HubError('version_conflict', 409), 'version_conflict'],
      [new HubError('not_found', 404), 'not_found'],
      [new HubError('forbidden', 403), 'forbidden'],
      [new HubError('rate_limited', 429), 'rate_limited'],
      [new HubError('unavailable', 502), 'unavailable'],
    ] as const;
    for (const [refusal, code] of refusals) {
      const client = { request: async () => Promise.reject(refusal) };
      expect(await codeOf(() => takeOver({ client }, made))).toBe(code);
    }
  });
});
