// U-WEB-session (ADR-103 section 5, the owner's bug of 2026-12-04): the session detail names below its facts the
// subscriptions of either provider that served the session (`GET /v1/sessions/{id}` `subscriptions`) with their figures and the one in use
// now; a session on no subscription says so with its access; an older hub and a malformed block say "not reported"
// while the rest of the detail stays.
import { cleanup, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { SUBSCRIPTIONS } from '../../src/core/subscriptions/kinds';
import { loadSession } from '../../src/core/store/slices/sessions';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { SessionScreen } from '../../src/ui/screens/session/SessionScreen';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { sealedAddress, strangeAddress } from './addresses-world';
import { MAIN, mount, TASK } from './chat-world';

const SUB = '0190f000-0000-7000-8000-000000000801';
const OWNER = '0190f000-0000-7000-8000-0000000000c9';

const servedBy = (provider: string) => ({
  subscription_id: SUB,
  owner_id: OWNER,
  primary: false,
  provider,
  first_at: '2026-12-04T10:00:00.000Z',
  last_at: '2026-12-04T10:05:00.000Z',
  requests: 2,
  input_tokens: 70,
  output_tokens: 10,
  cache_read_tokens: 15,
  cache_write_tokens: 5,
  tokens: 100,
  token_share: 1,
});

/** The session's `subscriptions` block, its served entries with the address the hub returns with each (`address`):
 *  `SUB` sealed for the organization's members, any other one with an address that does not open here. */
async function page(subscriptions: unknown): Promise<TaskWorld> {
  const t = await taskWorld();
  putTasks(t.store, [taskRow(t) as TaskRow]);
  const sealed = await sealedAddress(t.store, t.org, SUB, 'team-801@example.com');
  const closed = await strangeAddress(t.store, t.org);
  const withAddress = (block: unknown): unknown =>
    block !== null && typeof block === 'object' && Array.isArray((block as { served?: unknown }).served)
      ? {
          ...block,
          served: (block as { served: Record<string, unknown>[] }).served.map((entry) => ({
            ...entry,
            address: entry.subscription_id === SUB ? sealed : closed,
          })),
        }
      : block;
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
  t.client.on(`GET /v1/sessions/${MAIN}`, () => ({
    session: sessionRow(t, { session_id: MAIN, state: 'working' }),
    ...(subscriptions === undefined ? {} : { subscriptions: withAddress(subscriptions) }),
  }));
  mount(t, [{ path: '/o/:org/s/:session', element: <SessionScreen /> }], `/o/${t.org}/s/${MAIN}`);
  return t;
}

describe('the cards of the session page (the DFX Work design)', () => {
  it('shows the overview tiles, the subscriptions beside the work VM, and no maximum width', async () => {
    await page(undefined);
    const overview = await screen.findByTestId('session.overview');
    expect(overview).toHaveAccessibleName('Overview');
    for (const tile of ['state', 'device', 'model', 'tokens', 'cost', 'runtime']) {
      expect(screen.getByTestId(`session.tile.${tile}`)).toBeInTheDocument();
    }
    expect(screen.getByTestId('session.tile.state')).toHaveTextContent('Running');
    const card = screen.getByTestId('session.subscriptions.card');
    expect(card).toHaveAccessibleName('Subscriptions');
    expect(card).toContainElement(screen.getByTestId('session.subscriptions'));
    // the pair stands in one row where both fit
    expect(card.parentElement).toContainElement(screen.getByTestId('workvm.panel'));
    expect(screen.getByTestId('session.screen').className).not.toContain('max-w');
  });
});

describe.each(SUBSCRIPTIONS)('the subscriptions of a session on a $kind', ({ family: provider }) => {
  const served = servedBy(provider);

  it('names the subscription in use now with its figures', async () => {
    await page({
      access: 'subscription',
      current: { subscription_id: SUB, owner_id: OWNER, primary: false, provider },
      served: [served],
      unattributed_tokens: 0,
    });
    const line = await screen.findByTestId('session.subscriptions');
    await waitFor(() => expect(line).toHaveAttribute('data-current', SUB));
    expect(line).toHaveTextContent(
      '(in use now): 100 tokens (100%; input 70, output 10, cache read 15, cache write 5)',
    );
    expect(line).toHaveTextContent('requests: 2');
    // another owner's subscription: by the address its owner sealed for the members, never by its owner
    await waitFor(() => expect(line).toHaveTextContent('team-801@example.com (in use now)'));
    expect(line).not.toHaveTextContent('Subscription of');
  });

  it('marks a subscription that was transferred during the session once as in use now', async () => {
    const FORMER = '0190f000-0000-7000-8000-0000000000c8';
    await page({
      access: 'subscription',
      current: { subscription_id: SUB, owner_id: OWNER, primary: false, provider },
      served: [
        { ...served, tokens: 60, token_share: 0.6 },
        { ...served, owner_id: FORMER, tokens: 40, token_share: 0.4 },
      ],
      unattributed_tokens: 0,
    });
    const line = await screen.findByTestId('session.subscriptions');
    await waitFor(() => expect(line).toHaveTextContent('team-801@example.com (in use now): 60 tokens'));
    expect(line).toHaveTextContent('team-801@example.com: 40 tokens');
    expect(line.textContent.match(/in use now/g)).toHaveLength(1);
  });

  it('names another person’s own subscription by its address, or by its record ID when that does not open', async () => {
    const own = { ...served, primary: true };
    await page({ access: 'subscription', current: null, served: [own], unattributed_tokens: 0 });
    const line = await screen.findByTestId('session.subscriptions');
    // sealed for the organizations its owner is a member of (ADR-1892 section 6e)
    await waitFor(() => expect(line).toHaveTextContent('team-801@example.com'));
    cleanup();
    const PRIVATE = '0190f000-0000-7000-8000-000000000802';
    await page({
      access: 'subscription',
      current: null,
      served: [{ ...own, subscription_id: PRIVATE }],
      unattributed_tokens: 0,
    });
    const closed = await screen.findByTestId('session.subscriptions');
    await waitFor(() => expect(closed).toHaveTextContent(`${PRIVATE}: 100 tokens`));
    expect(closed).not.toHaveTextContent('Subscription of');
    expect(closed).not.toHaveTextContent('Name not known yet');
  });

  it('says that a session on an API key runs on no subscription', async () => {
    await page({ access: 'api_key', current: null, served: [], unattributed_tokens: 40 });
    await waitFor(() =>
      expect(screen.getByTestId('session.subscriptions')).toHaveTextContent(
        'Subscriptions: none reported · now on no subscription (API key) · 40 tokens without a subscription',
      ),
    );
  });

  it.each([
    ['an older hub', undefined],
    ['a malformed block', { served: 'x' }],
  ])('says "not reported" for %s and keeps the rest of the detail', async (_name, subscriptions) => {
    const t = await page(subscriptions);
    await waitFor(() => expect(t.store.getState().sessions.details[MAIN]?.status).toBe('ready'));
    expect(screen.getByTestId('session.subscriptions')).toHaveTextContent('Subscriptions: not reported by the hub');
    expect(screen.getByTestId('session.screen')).toBeInTheDocument();
  });

  it('keeps the subscriptions while the session is read again and after a failed read', async () => {
    const t = await page({ access: 'subscription', current: null, served: [served], unattributed_tokens: 0 });
    await waitFor(() => expect(t.store.getState().sessions.details[MAIN]?.subscriptions?.served).toHaveLength(1));
    t.client.on(`GET /v1/sessions/${MAIN}`, () => {
      throw new Error('offline');
    });
    await loadSession(t.context, MAIN);
    expect(t.store.getState().sessions.details[MAIN]).toMatchObject({ status: 'error' });
    expect(t.store.getState().sessions.details[MAIN]?.subscriptions?.served).toHaveLength(1);
  });
});
