// The settings section "Confirmations" (ADR-1750 gap G1): the open requests of the user's agents on a step of the
// person, each with the step in words, the agent, its target and its expiry; the person confirms one with the passkey
// or declines it. It reads and writes only the Agent API, through the signed client of the app.
import { MemoryRouter } from 'react-router-dom';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CeremonyCancelled } from '../../src/core/account/ceremony';
import { stepWords } from '../../src/core/account/stepConfirmations';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { createStore } from '../../src/core/store';
import { setConfig } from '../../src/core/store/slices/config';
import { type AgentEntry, setAgents } from '../../src/core/store/slices/agents';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { I18nProvider } from '../../src/ui/i18n';
import { ConfirmationsSection, section } from '../../src/ui/settings/sections/confirmations';
import { ConfirmationsScreen } from '../../src/ui/settings/sections/confirmations/ConfirmationsScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { CONFIG } from '../core/account/hub';
import { appStandIn } from './app-stand-in';
import { explained } from './explained';
import { readOn } from './reach';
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

/** `count` open requests of the same agent. */
const many = (count: number) =>
  Array.from({ length: count }, (_, at) => ({
    ...KNOWN,
    confirmation_id: `0193d5c4-8f00-7000-8000-${String(at).padStart(12, '0')}`,
  }));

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

/** The section (or `page`) under a stand-in of the app whose signed client answers `answers` by `METHOD path`, without
 *  the query of a page of the list. */
function mountSection(
  answers: Record<string, Answer | (() => Answer)>,
  named: string | null = null,
  events: readonly EventEntry[] = [],
  page: { readonly features: Readonly<Record<string, boolean>> } | null = null,
) {
  const calls: [string, string, unknown][] = [];
  const request = vi.fn(async (method: string, target: string, options?: { body: unknown }) => {
    calls.push([method, target, options?.body]);
    const found = answers[`${method} ${target.split('?')[0]}`];
    const answer = typeof found === 'function' ? (found as () => Answer)() : found;
    if (answer instanceof Error) throw answer;
    return answer ?? {};
  });
  const store = createStore();
  if (page !== null) setConfig(store, { ...CONFIG, features: page.features });
  if (named !== null) setAgents(store, [agentEntry(named)]);
  for (const event of events) putEvents(store, event.scopeId, [event]);
  const client = { request } as never;
  const parts = { client, store, tasks: { client, store } as never };
  const app = appStandIn(parts);
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={EN}>
        <MemoryRouter>{page === null ? <ConfirmationsSection /> : <ConfirmationsScreen />}</MemoryRouter>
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

  it('shows ten of more requests and leads to the list page with the total of the hub', async () => {
    const calls = mountSection({
      'GET /v1/me/step-confirmations': { confirmations: many(10), cut: true, next_before: 'next', total: 34 },
    });
    expect(await screen.findAllByTestId('confirmations.item')).toHaveLength(10);
    const link = screen.getByTestId('confirmations.first.show-all');
    expect(link).toHaveAttribute('href', '/settings/confirmations');
    expect(link).toHaveAttribute('data-total', '34');
    expect(calls).toContainEqual(['GET', '/v1/me/step-confirmations?limit=10', undefined]);
  });

  it('shows no link when the hub has no more than what is shown', async () => {
    mountSection({
      'GET /v1/me/step-confirmations': { confirmations: many(10), cut: false, next_before: null, total: 10 },
    });
    expect(await screen.findAllByTestId('confirmations.item')).toHaveLength(10);
    expect(screen.queryByTestId('confirmations.first.show-all')).toBeNull();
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
      expect(within(shown).getByTestId('acts.account')).toHaveTextContent('The GitHub account 42 writes this.');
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

    it('confirms more than ten open conditions only after the person opened every page of them', async () => {
      const names = (count: number) => Array.from({ length: count }, (_, place) => `failed: platform / job-${place}`);
      const rows = [
        row({ passed_over: names(21) }),
        { ...row({ passed_over: names(10) }), confirmation_id: UNKNOWN.confirmation_id },
      ];
      mountSection({ 'GET /v1/me/step-confirmations': { confirmations: rows, cut: false } });
      const [long, short] = (await screen.findAllByTestId('confirmations.item')).map((item) => within(item));
      const codes = () =>
        long!.getAllByTestId('confirmations.act.conditions.item').map((condition) => condition.dataset.code);
      const next = () => long!.getByTestId('confirmations.act.conditions.next');
      // ten or fewer are all in view: nothing to open first
      expect(short!.getAllByTestId('confirmations.act.conditions.item')).toHaveLength(10);
      expect(short!.getByTestId('confirmations.confirm')).toBeEnabled();
      expect(short!.queryByTestId('confirmations.act.conditions.next')).toBeNull();
      const confirm = long!.getByTestId('confirmations.confirm');
      expect(codes()).toEqual(names(21).slice(0, 10));
      expect(confirm).toBeDisabled();
      expect(long!.getByTestId('confirmations.act.conditions.unseen')).toBeVisible();
      // it can be declined without looking at them
      expect(long!.getByTestId('confirmations.decline')).toBeEnabled();
      fireEvent.click(next());
      expect(confirm).toBeDisabled();
      fireEvent.click(next());
      expect(codes()).toEqual(names(21).slice(20));
      expect(confirm).toBeEnabled();
      expect(long!.queryByTestId('confirmations.act.conditions.unseen')).toBeNull();
    });

    it('leaves out how an act merges and its ID at GitHub where the agent named none', async () => {
      const close = row({ act: 'close', method: null, node_id: null, passed_over: [] });
      mountSection({ 'GET /v1/me/step-confirmations': { confirmations: [close], cut: false } });
      const shown = await screen.findByTestId('confirmations.act');
      const fields = [...shown.querySelectorAll<HTMLElement>('[data-field]')].map((field) => field.dataset.field);
      expect(fields).toEqual(['act', 'repo', 'pull', 'base', 'head']);
      expect(shown).toHaveTextContent('Close');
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
    const calls = mountSection({ 'GET /v1/me/step-confirmations': new HubError('unavailable', 503) });
    expect(await screen.findByTestId('confirmations.failed')).toHaveTextContent(EN.error('unavailable').title);
    const reads = () => calls.filter(([method]) => method === 'GET').length;
    const before = reads();
    fireEvent.click(screen.getByTestId('confirmations.failed.retry'));
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
  });
});

describe('the list page of the confirmations', () => {
  it('reads a whole page and declines a request there', async () => {
    const calls = mountSection(
      { 'GET /v1/me/step-confirmations': { confirmations: many(12), cut: false, next_before: null, total: 12 } },
      null,
      [],
      { features: { step_confirmation: true } },
    );
    const items = await screen.findAllByTestId('confirmations.item');
    expect(items).toHaveLength(12);
    expect(screen.getByTestId('confirmations.all.back')).toHaveAttribute('href', '/settings');
    expect(calls).toContainEqual(['GET', '/v1/me/step-confirmations?limit=100', undefined]);
    fireEvent.click(within(items[0]!).getByTestId('confirmations.decline'));
    expect(await screen.findByTestId('confirmations.notice')).toHaveTextContent(EN.t('confirmations.declined'));
  });

  it('reads on at the end of the list and shows every request of both pages once', async () => {
    // the hub's order: of the same expiry the larger ID first, and a page begins behind the last row of the one before
    const all = many(105).reverse();
    let reads = 0;
    const calls = mountSection(
      {
        'GET /v1/me/step-confirmations': () => {
          reads += 1;
          return reads === 1
            ? { confirmations: all.slice(0, 100), cut: true, next_before: 'next', total: 105 }
            : { confirmations: all.slice(100), cut: false, next_before: null, total: 105 };
        },
      },
      null,
      [],
      { features: { step_confirmation: true } },
    );
    await screen.findAllByTestId('confirmations.item');
    for (const shown of [75, 100]) {
      readOn('confirmations.all.rows');
      expect(screen.getAllByTestId('confirmations.item')).toHaveLength(shown);
    }
    readOn('confirmations.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('confirmations.item')).toHaveLength(105));
    expect(screen.getAllByTestId('confirmations.item').map((item) => item.dataset.confirmation)).toEqual(
      all.map((row) => row.confirmation_id),
    );
    expect(calls.map(([, target]) => target)).toContain('/v1/me/step-confirmations?before=next&limit=100');
  });

  it('orders and searches every request, not only the ones read so far', async () => {
    const [first, second, third] = many(3).reverse() as [typeof KNOWN, typeof KNOWN, typeof KNOWN];
    const other = { ...third, route: '/v1/me/other', target: '/v1/me/other' };
    let reads = 0;
    mountSection(
      {
        'GET /v1/me/step-confirmations': () => {
          reads += 1;
          return reads === 1
            ? { confirmations: [first, second], cut: true, next_before: 'next', total: 3 }
            : { confirmations: [other], cut: false, next_before: null, total: 3 };
        },
      },
      'Orchestrator',
      [],
      { features: { step_confirmation: true } },
    );
    await screen.findAllByTestId('confirmations.item');
    const shown = () => screen.getAllByTestId('confirmations.item').map((item) => item.dataset.confirmation);
    const ids = (...rows: (typeof KNOWN)[]) => rows.map((row) => row.confirmation_id);
    expect(shown()).toEqual(ids(first, second));
    fireEvent.change(screen.getByTestId('confirmations.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(shown()).toEqual(ids(other, second, first)));
    for (const [text, found] of [
      // the target of a step without words, a step in words, the agent
      ['/v1/me/other', [other]],
      [EN.t('confirmations.step.passkey-remove'), [second, first]],
      ['orchestrator', [other, second, first]],
    ] as const) {
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: text } });
      await waitFor(() => expect(shown(), text).toEqual(ids(...found)));
    }
  });

  it('says so when no agent waits', async () => {
    mountSection(
      { 'GET /v1/me/step-confirmations': { confirmations: [], cut: false, next_before: null, total: 0 } },
      null,
      [],
      { features: { step_confirmation: true } },
    );
    expect(await screen.findByTestId('confirmations.none')).toHaveTextContent(EN.t('confirmations.none'));
  });

  it('does not exist and reads nothing while the feature is off', () => {
    const calls = mountSection({}, null, [], { features: {} });
    expect(screen.getByTestId('confirmations.not-available')).toBeInTheDocument();
    expect(calls.some(([, target]) => target.startsWith('/v1/me/step-confirmations'))).toBe(false);
  });
});
