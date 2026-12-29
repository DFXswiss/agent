// The person's confirmations of steps of the person (ADR-1750 gap G1): the list the hub answers is read row by row and
// a malformed row is left out; confirming sends a fresh passkey assertion and declining sends nothing more, each to the
// one confirmation's route of the Agent API and nowhere else.
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Credentials } from '../../../src/core/account/ceremony';
import { CeremonyCancelled } from '../../../src/core/account/ceremony';
import type { FreshAssertion } from '../../../src/core/account/proof';
import {
  STEP_WORDS,
  confirmStep,
  declineStep,
  loadConfirmations,
  parseConfirmations,
} from '../../../src/core/account/stepConfirmations';
import { askedAct, HEAD, NODE } from '../personacts/acts-hub';

const fresh = vi.hoisted(() => ({ assertion: vi.fn() }));
vi.mock('../../../src/core/account/proof', () => ({ freshAssertion: fresh.assertion }));

const ROW = {
  confirmation_id: '0193d5c4-8f00-7000-8000-000000000001',
  agent_id: '0193d5c4-8f00-7000-8000-000000000002',
  method: 'DELETE',
  route: '/v1/me/agents/{agent_id}',
  target: '/v1/me/agents/0193d5c4-8f00-7000-8000-000000000003',
  created_at: '2026-12-19T17:00:00.000Z',
  expires_at: '2026-12-19T17:05:00.000Z',
};
const ASSERTION: FreshAssertion = {
  ceremony_id: '0193d5c4-8f00-7000-8000-000000000009',
  credential_id: 'Y3JlZA',
  authenticator_data: 'YXV0aA',
  client_data_json: 'Y2xpZW50',
  signature: 'c2ln',
};
const CREDENTIALS = {} as Credentials;

afterEach(() => {
  fresh.assertion.mockReset();
});

describe('the open confirmations', () => {
  it('reads every well-formed row with its times', () => {
    expect(parseConfirmations({ confirmations: [ROW], cut: false })).toEqual([
      {
        id: ROW.confirmation_id,
        agentId: ROW.agent_id,
        method: 'DELETE',
        route: ROW.route,
        target: ROW.target,
        fields: [],
        act: null,
        createdAt: Date.parse(ROW.created_at),
        expiresAt: Date.parse(ROW.expires_at),
      },
    ]);
  });

  it('reads the decisive fields of the body by name and leaves out every value of another kind', () => {
    const fields = { minutes: 60, allow: false, task_id: ROW.agent_id, confirm: null, nested: { a: 1 }, list: [1] };
    const [row] = parseConfirmations({ confirmations: [{ ...ROW, fields }] });
    expect(row?.fields).toEqual([
      ['allow', false],
      ['confirm', null],
      ['minutes', 60],
      ['task_id', ROW.agent_id],
    ]);
    expect(parseConfirmations({ confirmations: [{ ...ROW, fields: 'none' }] })[0]?.fields).toEqual([]);
  });

  it('leaves out every malformed row and reads nothing from an answer without a list', () => {
    const broken = [
      null,
      'row',
      { ...ROW, confirmation_id: 1 },
      { ...ROW, agent_id: null },
      { ...ROW, method: 2 },
      { ...ROW, route: undefined },
      { ...ROW, target: [] },
      { ...ROW, created_at: 'never' },
      { ...ROW, expires_at: 5 },
    ];
    expect(parseConfirmations({ confirmations: [...broken, ROW] })).toHaveLength(1);
    expect(parseConfirmations({ confirmations: broken })).toEqual([]);
    expect(parseConfirmations({ confirmations: 'none' })).toEqual([]);
    expect(parseConfirmations(null)).toEqual([]);
  });

  it('reads the act on GitHub whole, and leaves out a row that shows none', () => {
    const acts = { ...ROW, method: 'POST', route: '/v1/orgs/{org}/person-acts' };
    const [row] = parseConfirmations({ confirmations: [{ ...acts, act: askedAct() }] });
    expect(row?.act).toMatchObject({ order: { act: 'merge', head_sha: HEAD }, over: ['draft'], node: NODE });
    const broken = [acts, { ...acts, act: null }, { ...acts, act: askedAct({ head_sha: 'x' }) }];
    expect(parseConfirmations({ confirmations: broken })).toEqual([]);
  });

  it('names a known step in words', () => {
    expect(STEP_WORDS[`${ROW.method} ${ROW.route}`]).toBe('agent-revoke');
    expect(STEP_WORDS['POST /v1/orgs/{org}/log']).toBe('org-trust');
  });

  it('is read from the Agent API only', async () => {
    const request = vi.fn().mockResolvedValue({ confirmations: [ROW], cut: true, next_before: 'b', total: 7 });
    const page = await loadConfirmations({ request }, null, 10);
    expect(page.rows).toHaveLength(1);
    expect(page).toMatchObject({ nextBefore: 'b', total: 7 });
    await loadConfirmations({ request }, 'b', 10);
    expect(request.mock.calls.map(([method, target]) => [method, target])).toEqual([
      ['GET', '/v1/me/step-confirmations?limit=10'],
      ['GET', '/v1/me/step-confirmations?before=b&limit=10'],
    ]);
  });
});

describe('the decision of the person', () => {
  it('confirms one confirmation with a fresh passkey assertion', async () => {
    fresh.assertion.mockResolvedValue(ASSERTION);
    const request = vi.fn().mockResolvedValue({});
    await confirmStep(request, CREDENTIALS, 'a/b');
    expect(fresh.assertion).toHaveBeenCalledWith(request, CREDENTIALS);
    expect(request.mock.calls).toEqual([
      ['POST', '/v1/me/step-confirmations/a%2Fb/confirm', { body: { assertion: ASSERTION } }],
    ]);
  });

  it('carries the request the person signed for the act it shows', async () => {
    fresh.assertion.mockResolvedValue(ASSERTION);
    const request = vi.fn().mockResolvedValue({});
    const sealed = { header: {}, ct: 'YQ' } as never;
    await confirmStep(request, CREDENTIALS, 'a', sealed);
    expect(request.mock.calls[0]![2]).toEqual({ body: { assertion: ASSERTION, request: sealed } });
  });

  it('confirms nothing when the passkey gesture is cancelled', async () => {
    fresh.assertion.mockRejectedValue(new CeremonyCancelled());
    const request = vi.fn().mockResolvedValue({});
    await expect(confirmStep(request, CREDENTIALS, ROW.confirmation_id)).rejects.toBeInstanceOf(CeremonyCancelled);
    expect(request).not.toHaveBeenCalled();
  });

  it('declines one confirmation without a passkey', async () => {
    const request = vi.fn().mockResolvedValue({});
    await declineStep(request, ROW.confirmation_id);
    expect(fresh.assertion).not.toHaveBeenCalled();
    expect(request.mock.calls).toEqual([
      ['POST', `/v1/me/step-confirmations/${ROW.confirmation_id}/decline`, { body: {} }],
    ]);
  });
});
