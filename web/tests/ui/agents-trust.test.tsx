// "Organizations to confirm" in Settings → Connected agents (ADR-082 section 9.1 as amended) in jsdom: the org a
// superseded agent joined for the user is listed by its verified name; "Confirm" opens a dialog naming it again;
// cancel sends nothing, a refused attempt shows the reason, and the confirmation appends the user's `trust` entry,
// after which the list is gone; while the name is not known, "Confirm" stays disabled.
import { act, configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { I18nProvider } from '../../src/ui/i18n';
import { AgentsSection } from '../../src/ui/settings/sections/agents';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { trustWorld } from '../core/org/trust-world';
import { appStandIn } from './app-stand-in';

configure({ asyncUtilTimeout: 10_000 });

describe('AgentsSection: organizations to confirm', () => {
  it('names the org, confirms it only in the dialog and shows a refusal', async () => {
    const t = await trustWorld();
    t.client.on('GET /v1/me/agents', () => ({ agents: [] }));
    t.client.on('GET /v1/me/audit', () => ({ rows: [], next_before: null }));
    putEvents(t.store, t.org, [
      {
        org: t.org,
        scopeId: t.org,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { id: 'p1', kind: 'org.profile', author: t.others.ada.id },
        body: { name: 'Acme' },
      },
    ] as never);
    const append = t.client.routes.get(`POST /v1/orgs/${t.org}/log`)!;
    let refuse = true;
    t.client.on(`POST /v1/orgs/${t.org}/log`, (body, target) => {
      if (refuse) {
        refuse = false;
        throw new HubError('unavailable', 503);
      }
      return append(body, target);
    });
    const router = createMemoryRouter([{ path: '/settings', element: <AgentsSection /> }], {
      initialEntries: ['/settings'],
    });
    const app = appStandIn({ store: t.store, tasks: t.context, client: t.client });
    render(
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    const section = await screen.findByTestId('agents.unconfirmed');
    expect(section).toHaveTextContent('Organizations to confirm');
    const item = within(section).getByTestId('agents.unconfirmed.item');
    expect(item).toHaveAttribute('data-org', t.org);
    expect(within(item).getByTestId('agents.unconfirmed.name')).toHaveTextContent('Acme');
    const posts = () => t.client.of(`POST /v1/orgs/${t.org}/log`).length;
    // cancel sends nothing
    fireEvent.click(within(item).getByTestId('agents.unconfirmed.open'));
    expect(screen.getByTestId('agents.unconfirmed.dialog')).toHaveTextContent('Confirm Acme?');
    fireEvent.click(screen.getByTestId('agents.unconfirmed.dialog.cancel'));
    expect(screen.queryByTestId('agents.unconfirmed.dialog')).toBeNull();
    expect(posts()).toBe(0);
    // a refused attempt keeps the dialog open with the reason
    fireEvent.click(within(item).getByTestId('agents.unconfirmed.open'));
    expect(screen.getByTestId('agents.unconfirmed.dialog.body')).toHaveTextContent('member of Acme on purpose');
    await act(async () => {
      fireEvent.click(screen.getByTestId('agents.unconfirmed.dialog.confirm'));
    });
    expect(await screen.findByTestId('agents.unconfirmed.dialog.failed')).toHaveAttribute('data-code', 'unavailable');
    // the confirmation appends the trust entry and the list is gone
    await act(async () => {
      fireEvent.click(screen.getByTestId('agents.unconfirmed.dialog.confirm'));
    });
    await waitFor(() => expect(screen.queryByTestId('agents.unconfirmed')).toBeNull());
    expect(t.world.log!.entries.at(-1)!.body).toMatchObject({ type: 'trust', subject: t.me.id, by: t.me.id });
  });

  it('keeps "Confirm" disabled until the verified name of the org is known', async () => {
    const t = await trustWorld();
    t.client.on('GET /v1/me/agents', () => ({ agents: [] }));
    t.client.on('GET /v1/me/audit', () => ({ rows: [], next_before: null }));
    const router = createMemoryRouter([{ path: '/settings', element: <AgentsSection /> }], {
      initialEntries: ['/settings'],
    });
    const app = appStandIn({ store: t.store, tasks: t.context, client: t.client });
    render(
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    const item = await screen.findByTestId('agents.unconfirmed.item');
    expect(within(item).getByTestId('agents.unconfirmed.name')).toHaveTextContent("Loading the organization's name…");
    expect(within(item).getByTestId('agents.unconfirmed.name')).not.toHaveTextContent(t.org);
    const open = within(item).getByTestId('agents.unconfirmed.open');
    expect(open).toBeDisabled();
    fireEvent.click(open);
    expect(screen.queryByTestId('agents.unconfirmed.dialog')).toBeNull();
    act(() => {
      putEvents(t.store, t.org, [
        {
          org: t.org,
          scopeId: t.org,
          scopeSeq: 1,
          receivedAt: null,
          event: {},
          status: 'verified',
          code: null,
          header: { id: 'p1', kind: 'org.profile', author: t.others.ada.id },
          body: { name: 'Acme' },
        },
      ] as never);
    });
    expect(within(item).getByTestId('agents.unconfirmed.name')).toHaveTextContent('Acme');
    expect(open).toBeEnabled();
    fireEvent.click(open);
    expect(screen.getByTestId('agents.unconfirmed.dialog')).toHaveTextContent('Confirm Acme?');
  });

  it('shows nothing when no org waits', async () => {
    const t = await trustWorld();
    t.client.on('GET /v1/me/agents', () => ({ agents: [] }));
    t.client.on('GET /v1/me/audit', () => ({ rows: [], next_before: null }));
    await t.world.batch(t.me, [{ type: 'trust', subject: t.me.id }]);
    await t.sync();
    const router = createMemoryRouter([{ path: '/settings', element: <AgentsSection /> }], {
      initialEntries: ['/settings'],
    });
    const app = appStandIn({ store: t.store, tasks: t.context, client: t.client });
    render(
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    expect(await screen.findByTestId('agents.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('agents.unconfirmed')).toBeNull();
  });
});
