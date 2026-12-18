// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the full list of the agent vault (ADR-904 S1e) with the
// personal collection the fixture filled (`ownVaultItems`, more items than the landing page shows) - every item as a
// card with its actions in the windowed list `settings.vault`, searched by name, purpose or tag.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/settings/connections/vault', 'list:settings.vault'];

test('route:/settings/connections/vault', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/connections/vault',
    // the full list of the own collection (`?all`); without it the address is the vault's page
    path: '/settings/connections/vault?all',
    ready: (page) => page.locator('[data-testid="vault.all.rows"] [data-testid^="vault.item."]').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:settings.vault'],
  });
});
