// The address of the agent vault (`ui/screens/settings/routes.tsx`, ADR-796, ADR-904 S1e): `/settings/connections/vault`
// is the vault's page, and with `?collection=` or `?all` the full list of a collection - one address, so the way there
// and back is a link each.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { routes } from '../../src/ui/screens/settings/routes';
import { LOGIN, vaultWorld } from '../core/vault/vault-hub';
import { mount } from './chat-world';

const ROUTES = routes.map((route) => ({ path: route.path!, element: route.element }));
const item = (n: number) => `0190f000-0000-7000-8000-0000000001${String(n).padStart(2, '0')}`;

describe('the address of the vault', () => {
  it('is the page of the vault, and the full list with a collection or with all', async () => {
    const { t, hub } = await vaultWorld();
    for (let n = 0; n < 12; n += 1) await hub.add(item(n), { body: { ...LOGIN, name: `Item ${n}` } });
    const { router } = mount(t, ROUTES, '/settings/connections/vault');
    expect(await screen.findByTestId('settings.page')).toHaveAttribute('data-page', 'vault');
    expect(screen.queryByTestId('vault.all.rows')).toBeNull();
    // "Show all 12" names the collection in the same address: the full list in place of the page
    fireEvent.click(await screen.findByTestId('vault.overview.show-all'));
    expect(router.state.location.pathname).toBe('/settings/connections/vault');
    expect(router.state.location.search).toContain('collection=');
    expect(await screen.findByTestId('vault.all.rows')).toHaveAttribute('data-total', '12');
    expect(screen.queryByTestId('settings.page')).toBeNull();
    // the way back leads to the page again
    fireEvent.click(screen.getByTestId('vault.all.back'));
    expect(await screen.findByTestId('settings.page')).toHaveAttribute('data-page', 'vault');
    await act(() => router.navigate('/settings/connections/vault?all'));
    expect(await screen.findByTestId('vault.all.rows')).toHaveAttribute('data-total', '12');
    expect(screen.queryByTestId('settings.page')).toBeNull();
  });
});
