// U-WEB-ui-model-access (KOR-50, ADR-081): the two fallback settings in the section "Model access", the section "Model
// access and quotas" of the active organization (the link to the subscriptions – their one place, ADR-642 –, whether
// shared ones are released, DFX access) and the model switch line of the task view.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { formatClock, localTimeZone } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { setProfile } from '../../src/core/store/slices/me';
import { KIND } from '../../src/core/credentials/subscriptions';
import { setActiveOrg, setPhase } from '../../src/core/store/slices/session';
import { putSession } from '../../src/core/store/slices/tasks';
import { loadTask } from '../../src/core/tasks/send';
import { ModelSection } from '../../src/ui/settings/sections/model';
import { ModelQuotasSection, section } from '../../src/ui/settings/sections/model-quotas';
import { ModelSwitchLine } from '../../src/ui/screens/task/ModelSwitchLine';
import { credWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { servedSwitch } from '../core/credentials/switch-rows';
import { answer as summaryAnswer, assertServedPair, SUMMARY, variant } from '../core/subscriptions/answer';
import { sessionRow, taskRow, taskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';

const AT = '2026-11-24T13:05:00.000Z';
const LATER = '2026-11-24T14:05:00.000Z';

afterEach(() => vi.useRealTimers());
const clock = (value: string) =>
  formatClock(Date.parse(value), { locale: 'en', timeZone: localTimeZone(), now: Date.now() });

const QUOTAS = {
  own: {
    windows: [
      {
        window: 'five_hour',
        used_percent: 100,
        resets_at: LATER,
        severity: 'critical',
        fetched_at: AT,
        device_id: '0190f000-0000-7000-8000-000000000001',
      },
      {
        window: 'weekly:opus',
        used_percent: 30,
        resets_at: null,
        severity: null,
        fetched_at: AT,
        device_id: '0190f000-0000-7000-8000-000000000001',
      },
    ],
    unreadable: null,
    limited: { at: AT, until: LATER, readable: true },
  },
  operator: { granted: true },
  platform: { available: true },
};

describe('fallback settings', () => {
  it('shows both settings of a current hub, saves them with the preference, none for an older hub', async () => {
    const t = await taskWorld();
    t.client.on('PUT /v1/me/settings', (body) => body);
    setProfile(t.store, {
      settings: {
        model_access: 'auto',
        model_id: null,
        locale: 'en',
        fallback: { own_to_dfx: false, operator_to_platform: true },
      },
    });
    mount(t, [{ path: '/settings', element: <ModelSection /> }], '/settings');
    const own = screen.getByTestId('model.fallback.own');
    const platform = screen.getByTestId('model.fallback.platform');
    expect(screen.getByTestId('model.fallback')).toHaveTextContent(
      'Use DFX access when my own subscription is used up',
    );
    // what each costs stays on the page; what happens without it stands behind the (i)
    expect(screen.getByTestId('model.fallback')).toHaveTextContent("Charged by use to the organization's credit.");
    expect(screen.getByTestId('model.fallback')).not.toHaveTextContent('the task waits');
    expect(explained('model.fallback.info')).toContain('the task waits for the next free one.');
    expect(own).not.toBeChecked();
    expect(platform).toBeChecked();
    fireEvent.click(own);
    fireEvent.click(platform);
    fireEvent.click(screen.getByTestId('model.access.subscription'));
    expect(screen.getByTestId('model.fallback.own')).toBeChecked();
    fireEvent.click(screen.getByTestId('model.save'));
    expect(await screen.findByTestId('model.saved')).toBeVisible();
    expect(t.client.of('PUT /v1/me/settings')[0]!.body).toEqual({
      model_access: 'subscription',
      model_id: null,
      locale: 'en',
      fallback: { own_to_dfx: true, operator_to_platform: false },
    });
  });

  it('shows no fallback settings for a hub of an older release', async () => {
    const t = await taskWorld();
    setProfile(t.store, { settings: { model_access: 'auto', model_id: null, locale: 'en' } });
    mount(t, [{ path: '/settings', element: <ModelSection /> }], '/settings');
    expect(screen.getByTestId('model.form')).toBeVisible();
    expect(screen.queryByTestId('model.fallback')).toBeNull();
  });
});

describe('the model of the subagents (ADR-1032)', () => {
  const CONFIG = {
    models: {
      platform: ['deepseek/deepseek-v4.1-flash-1017'],
      api_key: ['claude-sonnet-4-5', 'claude-opus-4-1'],
      subscription: ['claude-opus-4-1'],
    },
    defaults: { platform: 'deepseek/deepseek-v4.1-flash-1017' },
  } as unknown as PlatformConfig;
  const options = (select: HTMLElement) =>
    within(select)
      .getAllByRole('option')
      .map((option) => option.textContent);

  it('shows "Subagents" directly under "Main agent" with the same list and "Like the main agent" first', async () => {
    const t = await taskWorld();
    setConfig(t.store, CONFIG);
    t.client.on('PUT /v1/me/settings', (body) => body);
    setProfile(t.store, { settings: { model_access: 'api_key', model_id: 'claude-opus-4-1', locale: 'en' } });
    mount(t, [{ path: '/settings', element: <ModelSection /> }], '/settings');
    const models = screen.getByTestId('model.models');
    // one group "Model" with the two rows in this order, each a labelled select; the explanation is behind the (i)
    expect(within(models).getByText('Model')).toBeVisible();
    expect(Array.from(models.querySelectorAll('label, select, p')).map((item) => item.tagName)).toEqual([
      'LABEL',
      'SELECT',
      'LABEL',
      'SELECT',
    ]);
    const main = screen.getByLabelText('Main agent');
    const subagents = screen.getByLabelText('Subagents');
    expect(main).toBe(screen.getByTestId('model.model'));
    expect(subagents).toBe(screen.getByTestId('model.subagents'));
    // the default is "Like the main agent"; the choices are those of the main agent's model
    expect(subagents).toHaveValue('');
    expect(options(subagents)).toEqual(['Like the main agent', ...options(main).slice(1)]);
    expect(options(subagents)).toEqual(['Like the main agent', 'claude-sonnet-4-5', 'claude-opus-4-1']);
    expect(explained('model.subagents.info')).toBe(
      'Applies to every subagent for which the main agent names no model of its own at the start.',
    );
    // untouched: the request of before
    fireEvent.click(screen.getByTestId('model.save'));
    expect(await screen.findByTestId('model.saved')).toBeVisible();
    expect(t.client.of('PUT /v1/me/settings').at(-1)!.body).toEqual({
      model_access: 'api_key',
      model_id: 'claude-opus-4-1',
      locale: 'en',
    });
    // chosen: saved with the same button and the same message; the main agent's model stays
    fireEvent.change(subagents, { target: { value: 'claude-sonnet-4-5' } });
    fireEvent.click(screen.getByTestId('model.save'));
    await waitFor(() =>
      expect(t.client.of('PUT /v1/me/settings').at(-1)!.body).toEqual({
        model_access: 'api_key',
        model_id: 'claude-opus-4-1',
        locale: 'en',
        subagent_model_id: 'claude-sonnet-4-5',
      }),
    );
    expect(await screen.findByTestId('model.saved')).toHaveTextContent('Saved. New sessions use this setting.');
    expect(screen.getByTestId('model.subagents')).toHaveValue('claude-sonnet-4-5');
    expect(screen.getByTestId('model.model')).toHaveValue('claude-opus-4-1');
    // back to "Like the main agent": null clears it
    fireEvent.change(screen.getByTestId('model.subagents'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('model.save'));
    await waitFor(() =>
      expect(t.client.of('PUT /v1/me/settings').at(-1)!.body).toHaveProperty('subagent_model_id', null),
    );
  });

  it('starts from the stored model and drops one the new preference does not allow', async () => {
    const t = await taskWorld();
    setConfig(t.store, CONFIG);
    t.client.on('PUT /v1/me/settings', (body) => body);
    setProfile(t.store, {
      settings: { model_access: 'api_key', model_id: null, locale: 'de', subagent_model_id: 'claude-opus-4-1' },
    });
    mount(t, [{ path: '/settings', element: <ModelSection /> }], '/settings', 'de');
    expect(screen.getByLabelText('Hauptagent')).toBe(screen.getByTestId('model.model'));
    const subagents = screen.getByLabelText('Subagenten');
    expect(subagents).toHaveValue('claude-opus-4-1');
    expect(options(subagents)[0]).toBe('Wie Hauptagent');
    expect(explained('model.subagents.info')).toBe(
      'Gilt für jeden Subagenten, für den der Hauptagent beim Start kein eigenes Modell nennt.',
    );
    // the subscription allows it too: kept; the platform does not: like the main agent
    fireEvent.click(screen.getByTestId('model.access.subscription'));
    expect(subagents).toHaveValue('claude-opus-4-1');
    fireEvent.click(screen.getByTestId('model.access.platform'));
    expect(subagents).toHaveValue('');
    expect(options(subagents)).toEqual(['Wie Hauptagent', 'deepseek/deepseek-v4.1-flash-1017']);
    fireEvent.click(screen.getByTestId('model.save'));
    expect(await screen.findByTestId('model.saved')).toBeVisible();
    expect(t.client.of('PUT /v1/me/settings').at(-1)!.body).toEqual({
      model_access: 'platform',
      model_id: null,
      locale: 'de',
      subagent_model_id: null,
    });
  });
});

describe('a stored model of the subagents outside the list (ADR-1032)', () => {
  it('is shown as the hub holds it and cleared with "Like the main agent"', async () => {
    const t = await taskWorld();
    // "Automatic" offers no model here, but the hub holds one (set with the agent tool)
    setConfig(t.store, {
      models: { platform: ['deepseek/deepseek-v4.1-flash-1017'], api_key: ['claude-opus-4-1'], subscription: [] },
      defaults: { platform: 'deepseek/deepseek-v4.1-flash-1017' },
    } as unknown as PlatformConfig);
    t.client.on('PUT /v1/me/settings', (body) => body);
    setProfile(t.store, {
      settings: { model_access: 'auto', model_id: null, locale: 'en', subagent_model_id: 'claude-opus-4-1' },
    });
    mount(t, [{ path: '/settings', element: <ModelSection /> }], '/settings');
    const subagents = screen.getByTestId('model.subagents');
    expect(subagents).toHaveValue('claude-opus-4-1');
    expect(
      within(subagents)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Like the main agent', 'claude-opus-4-1']);
    fireEvent.change(subagents, { target: { value: '' } });
    fireEvent.click(screen.getByTestId('model.save'));
    expect(await screen.findByTestId('model.saved')).toBeVisible();
    expect(t.client.of('PUT /v1/me/settings').at(-1)!.body).toEqual({
      model_access: 'auto',
      model_id: null,
      locale: 'en',
      subagent_model_id: null,
    });
    // cleared: only the list of the preference is left
    expect(within(screen.getByTestId('model.subagents')).getAllByRole('option')).toHaveLength(1);
  });
});

describe('model access and quotas', () => {
  it('registers the section on the page "Model access" (ADR-642)', () => {
    expect(section).toMatchObject({ id: 'model-quotas', page: 'access', order: 65, titleKey: 'model.org.title' });
  });

  it('links the subscriptions and says whether shared ones are released, DFX access', async () => {
    vi.useFakeTimers({ now: Date.parse(AT), toFake: ['Date'] });
    const t = await taskWorld();
    let answer: () => unknown = () => QUOTAS;
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => answer());
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
    // the card's figures are the hub's summary (ADR-091 section 3b)
    t.client.on(SUMMARY, () => summaryAnswer(Date.parse(AT), variant(Date.parse(AT), [])));
    await assertServedPair(t.client);
    // without an active organization nothing is read
    mount(t, [{ path: '/settings', element: <ModelQuotasSection /> }], '/settings');
    expect(screen.queryByTestId('model-quotas.loading')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/quotas`)).toHaveLength(0);
    act(() => setActiveOrg(t.store, t.org));
    // the permission alone: the grant says nothing of a released subscription, which is a row of the list
    expect(await screen.findByTestId('model-quotas.operator.granted')).toHaveTextContent(
      /^This organization may use the operator's pool\. The list of the subscriptions shows whether any are released\.$/,
    );
    expect(screen.queryByTestId('model-quotas.operator.not-granted')).toBeNull();
    // the subscriptions with what is left, the own one included, are on their list only (rule E-61, ADR-796 section
    // 13): a link, never the card "My subscriptions", the own subscription's windows or a count of this answer (an older hub still
    // sends one)
    expect(screen.getByTestId('model-quotas.subscriptions')).toHaveAttribute('href', '/subscriptions/all');
    expect(screen.getByTestId('model-quotas.subscriptions')).toHaveTextContent('Go to your AI subscriptions');
    expect(screen.queryByTestId('subscriptions.card')).toBeNull();
    expect(screen.queryByTestId('model-quotas.own.bars')).toBeNull();
    // the last observed limit of the own subscription stays here, its one place
    expect(screen.getByTestId('model-quotas.own')).toHaveTextContent('Your subscription');
    expect(screen.getByTestId('model-quotas.own.limited')).toHaveTextContent(
      `Last observed limit: ${clock(AT)} – free from ${clock(LATER)}`,
    );
    expect(screen.queryByTestId('model-quotas.summary')).toBeNull();
    expect(screen.queryByText(/available · \d+ used up/)).toBeNull();
    expect(t.client.of('GET /v1/me/subscriptions')).toHaveLength(0);
    expect(screen.getByTestId('model-quotas.platform')).toHaveTextContent('DFX access over OpenRouter: available');
    // no own limit, no operator's pool (others may still share theirs), DFX access down
    answer = () => ({
      own: { windows: [], unreadable: { since: AT }, limited: null },
      operator: { granted: false },
      platform: { available: false },
    });
    fireEvent.click(screen.getByTestId('model-quotas.reload'));
    expect(await screen.findByTestId('model-quotas.operator.not-granted')).toHaveTextContent(
      /^This organization may not use the operator's pool\. Subscriptions shared with the organization itself are in/,
    );
    expect(screen.queryByTestId('model-quotas.operator.granted')).toBeNull();
    expect(screen.queryByTestId('model-quotas.own')).toBeNull();
    expect(screen.getByTestId('model-quotas.platform')).toHaveAttribute('data-available', 'no');
    answer = () => {
      throw new HubError('not_found', 404);
    };
    fireEvent.click(screen.getByTestId('model-quotas.reload'));
    expect(await screen.findByTestId('model-quotas.load-failed')).toHaveAttribute('data-code', 'not_found');
    // a failed read shows its failure, never the quotas of an earlier read (owner rule 2026-12-10)
    expect(screen.queryByTestId('model-quotas.operator')).toBeNull();
  });

  it.each([
    [
      true,
      'granted',
      'Diese Organisation darf den Pool des Betreibers nutzen. Ob Abos freigegeben sind, zeigt die Liste der Abos.',
    ],
    [
      false,
      'not-granted',
      'Diese Organisation darf den Pool des Betreibers nicht nutzen. Abos, die mit der Organisation selbst geteilt sind, stehen in der Liste der Abos.',
    ],
  ])('says it in German too, and shows no token file an older hub still lists: granted %s', async (...found) => {
    const [granted, name, text] = found;
    const t = await taskWorld();
    const file = { label: 'team-a', state: 'usable', readable: true, used_percent: 40, resets_at: LATER };
    const summary = { usable: 1, exhausted: 0, next_release: null };
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => ({
      ...QUOTAS,
      operator: { granted, subscriptions: [file] },
      summary,
    }));
    mount(t, [{ path: '/settings', element: <ModelQuotasSection /> }], '/settings', 'de');
    act(() => setActiveOrg(t.store, t.org));
    expect((await screen.findByTestId(`model-quotas.operator.${name}`)).textContent).toBe(text);
    const shown = screen.getByTestId('model-quotas.operator');
    expect(shown.textContent).toBe(`Pool des Betreibers${text}`);
    expect(screen.getByTestId('model-quotas.section')).not.toHaveTextContent('team-a');
  });

  it('names the last observed limit alone while its end is not known', async () => {
    const t = await taskWorld();
    const own = { ...QUOTAS.own, limited: { at: AT, until: null, readable: true } };
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => ({ ...QUOTAS, own }));
    mount(t, [{ path: '/settings', element: <ModelQuotasSection /> }], '/settings');
    act(() => setActiveOrg(t.store, t.org));
    const limit = await screen.findByTestId('model-quotas.own.limited');
    // the whole text: no "free from"
    expect(limit.textContent).toBe(`Last observed limit: ${clock(AT)}`);
  });

  it('names the last observed limit of every own subscription of both providers (ADR-1892 section 6i)', async () => {
    const t = await credWorld();
    setPhase(t.store, 'unlocked');
    const id = (last: number) => `0190f000-0000-7000-8000-00000000060${last}`;
    // the first one is on "My subscriptions" and opens here; the second one is not (any more): named by its ID
    const record = await storedRecord(t, KIND, { ...SUBSCRIPTION, name: 'Team' }, { id: id(1) });
    const stored = { id: id(1), owner_id: t.me.id, primary: false, version: 1, epoch: 1, reading: null };
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [{ ...stored, created_at: AT, updated_at: AT }],
    }));
    t.client.on(`GET /v1/subscriptions/${id(1)}`, () => ({ owner_id: t.me.id, primary: false, record }));
    const row = { windows: [], unreadable: null, limited: null };
    const subscriptions = [
      { ...row, subscription_id: id(1), provider: 'claude', limited: { at: AT, until: LATER, readable: true } },
      { ...row, subscription_id: id(2), provider: 'openai', limited: { at: LATER, until: null, readable: true } },
      { ...row, subscription_id: id(3), provider: 'openai' },
    ];
    // the fields of before name a limit of their own: beside the list it is not shown a second time
    let own: Record<string, unknown> = { ...QUOTAS.own, subscriptions };
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => ({ ...QUOTAS, own }));
    mount(t, [{ path: '/settings', element: <ModelQuotasSection /> }], '/settings');
    act(() => setActiveOrg(t.store, t.org));
    const named = 'claude@example.com (Team) · Claude';
    await waitFor(() => expect(screen.getAllByTestId('model-quotas.own.entry')[0]).toHaveTextContent(named));
    const entries = screen.getAllByTestId('model-quotas.own.entry');
    expect(entries.map((entry) => entry.dataset.id)).toEqual([id(1), id(2)]);
    expect(entries[0]).toHaveTextContent(`Last observed limit: ${clock(AT)} – free from ${clock(LATER)}`);
    expect(entries[1]).toHaveTextContent(`${id(2)} · ChatGPT`);
    expect(entries[1]).toHaveTextContent(`Last observed limit: ${clock(LATER)}`);
    expect(entries[1]).not.toHaveTextContent('free from');
    expect(screen.getByTestId('model-quotas.own')).toHaveTextContent('Your subscriptions');
    // without a subscription there is none, whatever the fields of before hold
    own = { ...QUOTAS.own, subscriptions: [] };
    fireEvent.click(screen.getByTestId('model-quotas.reload'));
    await waitFor(() => expect(screen.queryByTestId('model-quotas.own')).toBeNull());
    expect(screen.getByTestId('model-quotas.operator')).toBeVisible();
  });

  it('says it is loading until the first answer', async () => {
    const t = await taskWorld();
    setActiveOrg(t.store, t.org);
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => new Promise(() => undefined));
    mount(t, [{ path: '/settings', element: <ModelQuotasSection /> }], '/settings');
    expect(screen.getByTestId('model-quotas.loading')).toBeVisible();
  });
});

describe('model switch line', () => {
  it('shows the newest switch the hub names with the task and reads the task again on a state change', async () => {
    const t = await taskWorld();
    const session = sessionRow(t, { state: 'working' });
    const row = taskRow(t, { main_session_id: session.session_id });
    const route = `GET /v1/tasks/${row.task_id}`;
    let found: unknown = null;
    t.client.on(route, () => ({ task: row, sessions: [], transitions: [], model_switch: found }));
    // the page read the task when it opened (`loadTask` keeps its `model_switch`)
    await loadTask(t.context, row.task_id);
    mount(t, [{ path: '/t', element: <ModelSwitchLine row={row} /> }], '/t');
    expect(screen.queryByTestId('task.model-switch')).toBeNull();
    expect(t.client.of(route)).toHaveLength(1);
    let state = 'working';
    const change = () => {
      state = state === 'working' ? 'suspended' : 'working';
      act(() => putSession(t.store, { ...session, state } as never, [], 0));
    };
    found = servedSwitch();
    change();
    expect(await screen.findByTestId('task.model-switch')).toHaveTextContent(
      `Model switched: own subscription → DFX access over OpenRouter (deepseek/flash) · used up until ${clock(LATER)}`,
    );
    const cases: [Record<string, unknown>, string | RegExp][] = [
      [{ cause: 'exhausted', until: null, from_model: 'claude-opus' }, 'own subscription (claude-opus) → '],
      [{ cause: 'unusable', to_access: 'api_key', to_model: null }, '→ API key · former access could not be used'],
      [
        { cause: 'exhausted', until: null, from_access: 'operator', to_model: null },
        "organization's subscription → DFX access",
      ],
      [
        { cause: 'released', from_access: 'platform', to_access: 'subscription', to_model: null },
        'subscription free again',
      ],
      [
        { cause: 'renewed', from_access: 'operator', to_access: 'operator', to_model: null, until: null },
        /^Access renewed – continuing \(organization's subscription\)$/,
      ],
      [
        { cause: 'model_unavailable', from_access: 'operator', to_access: 'operator', to_model: 'claude-fable' },
        /^Waiting: no subscription with access to claude-fable free$/,
      ],
      [
        { cause: 'model_unavailable', from_access: 'operator', to_access: 'operator', to_model: null },
        /^Waiting: no subscription with access to organization's subscription free$/,
      ],
      [
        { cause: 'released', from_access: 'platform', to_access: 'subscription', to_model: null },
        'subscription free again',
      ],
    ];
    for (const [detail, text] of cases) {
      found = servedSwitch(detail);
      change();
      await waitFor(() => expect(screen.getByTestId('task.model-switch')).toHaveTextContent(text));
    }
    expect(screen.getByTestId('task.model-switch')).toHaveAttribute('data-cause', 'released');
    // a failed read keeps what is shown
    t.client.on(route, () => {
      throw new HubError('unavailable', 503);
    });
    change();
    await waitFor(() => expect(t.client.of(route)).toHaveLength(11));
    expect(screen.getByTestId('task.model-switch')).toHaveAttribute('data-to', 'subscription');
    // a switch outside the contract's lists is none, and so is the answer of an older hub
    t.client.on(route, () => ({ task: row, sessions: [], model_switch: servedSwitch({ cause: 'later' }) }));
    change();
    await waitFor(() => expect(screen.queryByTestId('task.model-switch')).toBeNull());
    found = servedSwitch();
    t.client.on(route, () => ({ task: row, sessions: [] }));
    change();
    await waitFor(() => expect(t.client.of(route)).toHaveLength(13));
    expect(screen.queryByTestId('task.model-switch')).toBeNull();
  });

  it('reads nothing while neither the task nor a session changes', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { main_session_id: null });
    const route = `GET /v1/tasks/${row.task_id}`;
    t.client.on(route, () => ({ task: row, sessions: [], transitions: [], model_switch: null }));
    mount(t, [{ path: '/t', element: <ModelSwitchLine row={row} /> }], '/t');
    expect(t.client.of(route)).toHaveLength(0);
    expect(screen.queryByTestId('task.model-switch')).toBeNull();
  });
});
