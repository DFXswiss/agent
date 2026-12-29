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
    // the list pages of its cards "Passkeys", "Confirmations", "Connected agents" and "Security activity"
    also: ['/settings/passkeys', '/settings/confirmations', '/settings/agents', '/settings/activity'],
    // the design's name of the tab: the account's profile, passkeys and agents
    labelKey: 'shell.page.profile',
    category: 'account',
    hidden: signedOut,
  },
  {
    id: 'settings-preferences',
    order: 91,
    to: '/settings/preferences',
    // the list page of its card "Push notifications"
    also: ['/settings/preferences/push'],
    labelKey: 'shell.page.preferences',
    category: 'account',
    hidden: signedOut,
  },
  {
    id: 'settings-connections',
    order: 92,
    to: '/settings/connections',
    // the list pages of its sections "GitHub" and "Mailboxes"
    also: [
      '/settings/connections/github',
      '/settings/connections/mailboxes',
      '/settings/connections/mailboxes/workgroups',
    ],
    labelKey: 'shell.page.connections',
    category: 'account',
    hidden: signedOut,
  },
  {
    // the agent vault, a tab of its own as the DFX Work design has it (its page and its full list share the address)
    id: 'settings-vault',
    order: 93,
    to: '/settings/connections/vault',
    // the list page of the workgroups one item may be used in
    also: ['/settings/connections/vault/workgroups'],
    labelKey: 'shell.page.vault',
    category: 'account',
    hidden: signedOut,
  },
];
