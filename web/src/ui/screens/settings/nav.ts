// Navigation entries of the category "Account" (ADR-642): its pages are the sub-navigation of `/settings`; the
// category itself is reached through the account entry of the header (on every width, ADR-765), not the main
// navigation.
import { signedOut } from '../../../core/store/slices/me';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'settings',
    order: 90,
    to: '/settings',
    // the design's name of the tab: the account's profile, passkeys and agents
    labelKey: 'shell.page.profile',
    category: 'account',
    hidden: signedOut,
  },
  {
    id: 'settings-preferences',
    order: 91,
    to: '/settings/preferences',
    labelKey: 'shell.page.preferences',
    category: 'account',
    hidden: signedOut,
  },
  {
    id: 'settings-connections',
    order: 92,
    to: '/settings/connections',
    // also on the full list of the agent vault (`/settings/connections/vault`, ADR-904 S1e)
    nested: true,
    labelKey: 'shell.page.connections',
    category: 'account',
    hidden: signedOut,
  },
];
