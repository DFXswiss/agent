// The settings section "Confirmations" (ADR-1750 gap G1): the open requests of the user's agents on a step of the
// person, each with the step in words, the agent, its target and its expiry; the person confirms one with the passkey
// or declines it. It reads and writes only the Agent API, through the signed client of the app.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CeremonyCancelled } from '../../src/core/account/ceremony';
import { stepWords } from '../../src/core/account/stepConfirmations';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { createStore } from '../../src/core/store';
import { type AgentEntry, setAgents } from '../../src/core/store/slices/agents';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { I18nProvider } from '../../src/ui/i18n';
import { ConfirmationsSection, section } from '../../src/ui/settings/sections/confirmations';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { appStandIn } from './app-stand-in';
import { explained } from './explained';
import { askedAct, HEAD, NODE } from '../core/personacts/acts-hub';

const fresh = vi.hoisted(() => ({ assertion: vi.fn(), seal: vi.fn() }));
vi.mock('../../src/core/account/proof', () => ({ freshAssertion: fresh.assertion }));
vi.mock('../../src/core/personacts/acts', async (original) => ({
  ...(await original<typeof import('../../src/core/personacts/acts')>()),
  sealAct: fresh.seal,
}));

const EN = createI18n('en');
const KNOWN = {
  confirmation_id: '0193d5c4-8f00-7000-8000-000000000001',
  agent_id: '0193d5c4-8f00-7000-8000-000000000002',
  method: 'DELETE',
  route: '/v1/passkeys/{credential_id}',
  target: '/v1/passkeys/Y3JlZA',
  created_at: '2026-12-19T17:00:00.000Z',
  expires_at: '2026-12-19T17:05:00.000Z',
};
const UNKNOWN = { ...KNOWN, confirmation_id: '0193d5c4-8f00-7000-8000-000000000004', route: '/v1/me/other' };

type Answer = unknown | Error;

/** The user's agent of `KNOWN` with its opened label. */
const agentEntry = (name: string): AgentEntry => ({
  agentId: KNOWN.agent_id,
  state: 'active',
  label: { name, host: 'laptop' } as AgentEntry['label'],
  createdAt: KNOWN.created_at,
  confirmedAt: KNOWN.created_at,
  claimedAt: null,
  lastUsedAt: null,
  revokedAt: null,
  replaces: null,
  remote: false,
  ownIdentity: true,
  heldIdentity: false,
  gen: 1,
  revokedReason: null,
  sessionId: null,
});

/** The section under a stand-in of the app whose signed client answers `answers` by `METHOD path`. */
function mountSection(
  answers: Record<string, Answer | (() => Answer)>,
  named: string | null = null,
  events: readonly EventEntry[] = [],
) {
  const calls: [string, string, unknown][] = [];
  const request = vi.fn(async (method: string, target: string, options?: { body: unknown }) => {
    calls.push([method, target, options?.body]);
    const found = answers[`${method} ${target}`];
    const answer = typeof found === 'function' ? (found as () => Answer)() : found;
    if (answer instanceof Error) throw answer;
    return answer ?? {};
  });
  const store = createStore();
  if (named !== null) setAgents(store, [agentEntry(named)]);
  for (const event of events) putEvents(store, event.scopeId, [event]);
  const client = { request } as never;
  const parts = { client, store, tasks: { client, store } as never };
  const app = appStandIn(parts);
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={EN}>
        <ConfirmationsSection />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return calls;
}

afterEach(() => {
  cleanup();
  fresh.assertion.mockReset();
  fresh.seal.mockReset();
});

describe('the confirmations section', () => {
  it('is a section of the account page behind the switch step_confirmation', () => {
    expect(section).toMatchObject({
      id: 'confirmations',
      page: 'account',
      feature: 'step_confirmation',
      ownHead: true,
    });
    expect(section.Component).toBe(ConfirmationsSection);
  });

  it('says so when no agent waits', async () => {
    const calls = mountSection({ 'GET /v1/me/step-confirmations': { confirmations: [], cut: false } });
    expect(await screen.findByTestId('confirmations.none')).toHaveTextContent(EN.t('confirmations.none'));
    expect(screen.queryByTestId('confirmations.item')).toBeNull();
    // the section draws its own head: the title with the explanation behind its (i)
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent(EN.t('confirmations.title'));
    expect(explained('confirmations.info')).toBe(EN.t('confirmations.explain'));
    expect(calls.every(([, target]) => target.startsWith('/v1/'))).toBe(true);
  });

  it('names each open request with its step in words, or as is when the step is unknown', async () => {
    mountSection({ 'GET /v1/me/step-confirmations': { confirmations: [KNOWN, UNKNOWN], cut: false } });
    const items = await screen.findAllByTestId('confirmations.item');
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent(EN.t('confirmations.step.passkey-remove'));
    expect(items[0]).toHaveTextContent(KNOWN.target);
    const unknown = EN.t('confirmations.agent-unknown');
    expect(items[0]).toHaveTextContent(EN.t('confirmations.agent', { agent: unknown }));
    expect(items[0]).not.toHaveTextContent(KNOWN.agent_id);
    expect(items[1]).toHaveTextContent('DELETE /v1/me/other');
    expect(screen.queryByTestId('confirmations.fields')).toBeNull();
  });

  it('names the asking agent by its name, its ID only behind the copy control', async () => {
    mountSection({ 'GET /v1/me/step-confirmations': { confirmations: [KNOWN], cut: false } }, 'Build laptop');
    const item = await screen.findByTestId('confirmations.item');
    expect(item).toHaveTextContent(EN.t('confirmations.agent', { agent: 'Build laptop' }));
    expect(item).not.toHaveTextContent(KNOWN.agent_id);
    expect(within(item).getByTestId('calm.copy-id')).toBeInTheDocument();
  });

  it('shows the decisive fields of the body, so allowing and refusing a held message read differently', async () => {
    const vault = {
      ...KNOWN,
      method: 'PUT',
      route: '/v1/vault/items/{id}/confirmations/{operation}',
      target: '/v1/vault/items/a/confirmations/b',
    };
    const answer = (fields: Record<string, unknown>) => ({ confirmations: [{ ...vault, fields }], cut: false });
    mountSection({ 'GET /v1/me/step-confirmations': answer({ allow: true }) });
    const allowed = await screen.findByTestId('confirmations.fields');
    expect(allowed).toHaveTextContent(`${EN.t('confirmations.field.allow')}${EN.t('confirmations.value.yes')}`);
    cleanup();
    mountSection({ 'GET /v1/me/step-confirmations': answer({ allow: false }) });
    const refused = await screen.findByTestId('confirmations.fields');
    expect(refused).toHaveTextContent(`${EN.t('confirmations.field.allow')}${EN.t('confirmations.value.no')}`);
    cleanup();
    mountSection({ 'GET /v1/me/step-confirmations': answer({ task_id: null, minutes: 30, other: true }) });
    const release = await screen.findByTestId('confirmations.fields');
    expect(release).toHaveTextContent(`${EN.t('confirmations.field.minutes')}30`);
    expect(release).toHaveTextContent(`${EN.t('confirmations.field.task_id')}${EN.t('confirmations.value.empty')}`);
    expect(release).toHaveTextContent(`other${EN.t('confirmations.value.yes')}`);
  });

  it('says that a request makes an admin and of which account, on the log route and for an invitation', async () => {
    const org = '0193d5c4-8f00-7000-8000-000000000009';
    const account = '0193d5c4-8f00-7000-8000-000000000008';
    const asked = (part: string, id: string, fields: Record<string, unknown>) => ({
      ...KNOWN,
      confirmation_id: id,
      method: 'POST',
      route: `/v1/orgs/{org}/${part}`,
      target: `/v1/orgs/${org}/${part}`,
      fields,
    });
    const rows = [
      asked('log', KNOWN.confirmation_id, { expected_seq: 4, makes_admin: true, account }),
      asked('invites', UNKNOWN.confirmation_id, { makes_admin: true }),
      asked('log', '0193d5c4-8f00-7000-8000-000000000007', { expected_seq: 4 }),
    ];
    mountSection({ 'GET /v1/me/step-confirmations': { confirmations: rows, cut: false } });
    const [role, invite, trust] = await screen.findAllByTestId('confirmations.item');
    for (const item of [role, invite]) {
      expect(item).toHaveTextContent(EN.t('confirmations.step.org-admin'));
      expect(item).toHaveTextContent(`${EN.t('confirmations.field.makes_admin')}${EN.t('confirmations.value.yes')}`);
    }
    expect(role).toHaveTextContent(`${EN.t('confirmations.field.account')}${account}`);
    expect(invite).not.toHaveTextContent(EN.t('confirmations.field.account'));
    expect(trust).toHaveTextContent(EN.t('confirmations.step.org-trust'));
  });

  it('names the account by its name in that organization and always its ID, and by its ID alone elsewhere', async () => {
    const org = '0193d5c4-8f00-7000-8000-000000000009';
    const account = '0193d5c4-8f00-7000-8000-000000000008';
    const header = { id: 'p1', kind: 'member.profile', ref: account, author: account, ts: KNOWN.created_at };
    const profile = {
      org,
      scopeId: org,
      scopeSeq: 1,
      receivedAt: null,
      event: { header },
      status: 'verified',
      code: null,
      header,
      body: { display_name: 'Ada' },
    } as EventEntry;
    const step = { ...KNOWN, method: 'POST', route: '/v1/orgs/{org}/log', fields: { makes_admin: true, account } };
    const rows = [
      { ...step, target: `/v1/orgs/${org}/log` },
      // a target that names no organization: no name is taken from anywhere else
      { ...step, confirmation_id: UNKNOWN.confirmation_id, target: '/v1/orgs' },
    ];
    mountSection({ 'GET /v1/me/step-confirmations': { confirmations: rows, cut: false } }, null, [profile]);
    const [known, unnamed] = await screen.findAllByTestId('confirmations.item');
    const label = EN.t('confirmations.field.account');
    expect(known).toHaveTextContent(`${label}Ada · ${account}`);
    expect(unnamed).toHaveTextContent(`${label}${account}`);
    expect(unnamed).not.toHaveTextContent('Ada');
  });

  it('names every other step by its method and route, whatever fields its body carries', async () => {
    const fields = { makes_admin: true, account: '0193d5c4-8f00-7000-8000-000000000008', other: true };
    const rows = [
      { ...KNOWN, route: '/v1/me/agents/{agent_id}', target: `/v1/me/agents/${KNOWN.agent_id}`, fields },
      { ...UNKNOWN, fields },
    ];
    mountSection({ 'GET /v1/me/step-confirmations': { confirmations: rows, cut: false } });
    const items = await screen.findAllByTestId('confirmations.item');
    expect(items[0]).toHaveTextContent(EN.t('confirmations.step.agent-revoke'));
    expect(items[1]).toHaveTextContent('DELETE /v1/me/other');
    for (const item of items) {
      expect(item).not.toHaveTextContent(EN.t('confirmations.step.org-admin'));
      expect(item).not.toHaveTextContent(EN.t('confirmations.field.makes_admin'));
      expect(item).not.toHaveTextContent(EN.t('confirmations.field.account'));
      expect(item).toHaveTextContent(`other${EN.t('confirmations.value.yes')}`);
    }
    const bare = { method: 'DELETE', route: '/v1/me/agents', fields: [['makes_admin', true] as const] };
    expect(stepWords(bare)).toBe('agents-revoke');
  });

  it('confirms one request with a fresh passkey assertion and reads the list again', async () => {
    fresh.assertion.mockResolvedValue({ ceremony_id: 'c' });
    let open = [KNOWN];
    const calls = mountSection({
      'GET /v1/me/step-confirmations': () => ({ confirmations: open, cut: false }),
      [`POST /v1/me/step-confirmations/${KNOWN.confirmation_id}/confirm`]: () => {
        open = [];
        return {};
      },
    });
    const item = await screen.findByTestId('confirmations.item');
    await act(async () => {
      fireEvent.click(within(item).getByTestId('confirmations.confirm'));
    });
    expect(await screen.findByTestId('confirmations.notice')).toHaveTextContent(EN.t('confirmations.confirmed'));
    await waitFor(() => expect(screen.queryByTestId('confirmations.item')).toBeNull());
    expect(calls).toContainEqual([
      'POST',
      `/v1/me/step-confirmations/${KNOWN.confirmation_id}/confirm`,
      { assertion: { ceremony_id: 'c' } },
    ]);
  });

  describe('of an act on GitHub', () => {
    const ORG = '0193d5c4-8f00-7000-8000-000000000009';
    const row = (change: Record<string, unknown> = {}) => ({
      ...KNOWN,
      method: 'POST',
      route: '/v1/orgs/{org}/person-acts',
      target: `/v1/orgs/${ORG}/person-acts`,
      act: askedAct(change),
    });
    const NO_PULL = { number: null, base: null, head_sha: null, method: null, node_id: null, passed_over: [] };

    it('shows the act whole, and seals exactly it with the confirmation', async () => {
      fresh.assertion.mockResolvedValue({ ceremony_id: 'c' });
      fresh.seal.mockResolvedValue({ ct: 'sealed' });
      const calls = mountSection({ 'GET /v1/me/step-confirmations': { confirmations: [row()], cut: false } });
      const shown = await screen.findByTestId('confirmations.act');
      for (const words of ['Merge', 'dfxswiss/example', '41', 'develop', HEAD, NODE, 'Squash and merge'])
        expect(shown).toHaveTextContent(words);
      expect(within(shown).getAllByTestId('confirmations.act.conditions.item')).toHaveLength(1);
      await act(async () => {
        fireEvent.click(screen.getByTestId('confirmations.confirm'));
      });
      const order = {
        act: 'merge',
        repo: 'dfxswiss/example',
        number: 41,
        base: 'develop',
        head_sha: HEAD,
        method: 'squash',
      };
      const beside = expect.objectContaining({ node: NODE });
      expect(fresh.seal).toHaveBeenCalledWith(expect.anything(), { org: ORG }, order, beside);
      expect(calls).toContainEqual([
        'POST',
        `/v1/me/step-confirmations/${KNOWN.confirmation_id}/confirm`,
        { assertion: { ceremony_id: 'c' }, request: { ct: 'sealed' } },
      ]);
    });

    it('confirms nothing while no executor takes it', async () => {
      fresh.seal.mockResolvedValue(null);
      mountSection({ 'GET /v1/me/step-confirmations': { confirmations: [row()], cut: false } });
      fireEvent.click(await screen.findByTestId('confirmations.confirm'));
      expect(await screen.findByTestId('confirmations.notice')).toHaveTextContent('central executor is not reachable');
      expect(fresh.assertion).not.toHaveBeenCalled();
      expect(screen.getByTestId('confirmations.confirm')).toBeEnabled();
    });

    it('names a run and a workflow', async () => {
      const again = row({ ...NO_PULL, act: 'rerun', run_id: 77, failed_only: true });
      const start = row({ ...NO_PULL, act: 'dispatch', workflow: 'ci.yml', branch: 'feature' });
      const rows = [again, { ...start, confirmation_id: UNKNOWN.confirmation_id }];
      mountSection({ 'GET /v1/me/step-confirmations': { confirmations: rows, cut: false } });
      const [first, second] = await screen.findAllByTestId('confirmations.act');
      expect(first).toHaveTextContent('Run failed jobs again');
      expect(first).toHaveTextContent('77');
      expect(second).toHaveTextContent('ci.yml');
      expect(second).toHaveTextContent('feature');
      expect(screen.queryByTestId('confirmations.act.conditions')).toBeNull();
    });
  });

  it('declines one request without a passkey', async () => {
    const calls = mountSection({ 'GET /v1/me/step-confirmations': { confirmations: [KNOWN], cut: false } });
    fireEvent.click(await screen.findByTestId('confirmations.decline'));
    expect(await screen.findByTestId('confirmations.notice')).toHaveTextContent(EN.t('confirmations.declined'));
    expect(fresh.assertion).not.toHaveBeenCalled();
    expect(calls).toContainEqual(['POST', `/v1/me/step-confirmations/${KNOWN.confirmation_id}/decline`, {}]);
  });

  it('confirms nothing when the passkey gesture is cancelled', async () => {
    fresh.assertion.mockRejectedValue(new CeremonyCancelled());
    const calls = mountSection({ 'GET /v1/me/step-confirmations': { confirmations: [KNOWN], cut: false } });
    fireEvent.click(await screen.findByTestId('confirmations.confirm'));
    expect(await screen.findByTestId('confirmations.notice')).toHaveTextContent(EN.t('confirmations.cancelled'));
    expect(calls.some(([method]) => method === 'POST')).toBe(false);
  });

  it("names the hub's refusal of a decision and of the list", async () => {
    mountSection({
      'GET /v1/me/step-confirmations': { confirmations: [KNOWN], cut: false },
      [`POST /v1/me/step-confirmations/${KNOWN.confirmation_id}/decline`]: new HubError('conflict', 409),
    });
    fireEvent.click(await screen.findByTestId('confirmations.decline'));
    expect(await screen.findByTestId('confirmations.notice')).toHaveTextContent(EN.error('conflict').title);
    cleanup();
    mountSection({ 'GET /v1/me/step-confirmations': new HubError('unavailable', 503) });
    expect(await screen.findByTestId('confirmations.notice')).toHaveTextContent(EN.error('unavailable').title);
  });
});
