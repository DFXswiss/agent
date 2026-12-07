// The category "Account" (06-web.md section 2.4, ADR-642; right `user`): `/settings` (account and security),
// `/settings/preferences` and `/settings/connections`, each a page of the settings registry (`ui/settings/`).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const AccountPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'AccountPage');
const PreferencesPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'PreferencesPage');
const ConnectionsPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'ConnectionsPage');

export const routes: RouteObject[] = [
  { path: '/settings', element: <AccountPage /> },
  { path: '/settings/preferences', element: <PreferencesPage /> },
  { path: '/settings/connections', element: <ConnectionsPage /> },
];
