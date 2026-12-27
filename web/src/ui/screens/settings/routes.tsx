// The category "Account" (06-web.md section 2.4, ADR-642; right `user`): `/settings` (the profile),
// `/settings/preferences`, `/settings/connections` and the agent vault, each a page of the settings registry
// (`ui/settings/`), with the list pages of the connected agents and of the account's audit. The vault's page (the tab
// "Vault" of the DFX Work design) and the full list of a collection share the address `/settings/connections/vault`
// (ADR-796, ADR-904 S1e): with `?collection=` or `?all` it is the full list, without them the page.
import { type RouteObject, useSearchParams } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const AccountPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'AccountPage');
const AgentsScreen = lazyScreen(() => import('../../settings/sections/agents/AgentsScreen'), 'AgentsScreen');
const SecurityActivityScreen = lazyScreen(
  () => import('../../settings/sections/agents/SecurityActivityScreen'),
  'SecurityActivityScreen',
);
const PreferencesPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'PreferencesPage');
const ConnectionsPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'ConnectionsPage');
const VaultPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'VaultPage');
const VaultAllPage = lazyScreen(() => import('../../settings/sections/vault/VaultView'), 'VaultAllPage');

/** The vault's page, or the full list of a collection when the address names one (`collection`) or asks for it (`all`). */
function VaultRoute() {
  const [params] = useSearchParams();
  return params.has('collection') || params.has('all') ? <VaultAllPage /> : <VaultPage />;
}

export const routes: RouteObject[] = [
  { path: '/settings', element: <AccountPage /> },
  { path: '/settings/agents', element: <AgentsScreen /> },
  { path: '/settings/activity', element: <SecurityActivityScreen /> },
  { path: '/settings/preferences', element: <PreferencesPage /> },
  { path: '/settings/connections', element: <ConnectionsPage /> },
  { path: '/settings/connections/vault', element: <VaultRoute /> },
];
