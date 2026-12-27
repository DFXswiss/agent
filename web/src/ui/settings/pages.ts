// The pages the sections of the settings registry are shown on (ADR-642, rule E-61: every view in one place, a page
// holds only what belongs together). The account's own sections are the category "Account" (`/settings` and its
// pages); the sections about AI subscriptions and model access are pages of the category "AI subscriptions"; the
// organization's skill source (ADR-433) and its credit are pages of the category "Organization". Each section names
// its page (`SettingsSection.page`); `SettingsScreen` shows the sections of one page.
//
// The former addresses `/settings#<section>` (links in mails, bookmarks, the app's own links before ADR-642) lead to
// the page of that section (`formerTarget`); the sections that were removed as second renderings lead to the one place
// of what they showed (`REMOVED`).

export const SETTINGS_PAGES = {
  account: '/settings',
  preferences: '/settings/preferences',
  connections: '/settings/connections',
  vault: '/settings/connections/vault',
  manage: '/subscriptions/manage',
  access: '/subscriptions/access',
  skills: '/o/:org/skills',
  billing: '/o/:org/billing',
} as const;

export type SettingsPage = keyof typeof SETTINGS_PAGES;

export const isSettingsPage = (value: unknown): value is SettingsPage =>
  typeof value === 'string' && Object.hasOwn(SETTINGS_PAGES, value);

/** The heading of each page (first-load texts). */
export const PAGE_TITLES: Readonly<Record<SettingsPage, string>> = {
  account: 'shell.page.account-title',
  preferences: 'shell.page.preferences',
  connections: 'shell.page.connections',
  vault: 'shell.page.vault-title',
  manage: 'shell.page.manage',
  access: 'shell.page.access',
  skills: 'settings.skills.title',
  billing: 'billing.title',
};

/** The sections a page shows in a second column on a wide screen (from `lg`), each page with its reason; below `lg` the
 *  page is one column. The second column follows the first in the page's order, so a section named here comes after
 *  every section of the first column on a narrow screen and for assistive technology. "Connections" holds four
 *  sections, and the agent vault beside GitHub, the mailboxes and Telegram keeps the page within the height of a calm
 *  landing page (ADR-796 C2) with every section, notice and card in sight. */
export const SECOND_COLUMN: Readonly<Partial<Record<SettingsPage, readonly string[]>>> = {
  connections: ['vault'],
};

/** The removed sections and the one place of what they showed: "My own subscription" and the link "My subscriptions"
 *  (the own subscription is a row of the list `/subscriptions/all`). */
export const REMOVED: Readonly<Record<string, string>> = {
  quotas: '/subscriptions/all',
  subscriptions: '/subscriptions/all',
};

/** The path of `page`, with `org` for a page of an organization (null without one). */
export function pagePath(page: SettingsPage, org: string | null): string | null {
  const path: string = SETTINGS_PAGES[page];
  if (!path.includes(':org')) return path;
  return org === null ? null : path.replace(':org', encodeURIComponent(org));
}

/** The anchor of a section on its page: the ID of its heading (`settings-<id>`, `SettingsScreen`). */
export const sectionAnchor = (id: string): string => `settings-${id}`;

/** The anchor of the market price list in the section "Credit and usage" (ADR-477 section 7), the one place of the
 *  list with its sources: the info sheets of the cost monitoring link to it (ADR-1010 section 5). */
export const MARKET_ANCHOR = 'billing-market';

/**
 * Where the former address `/settings#<anchor>` leads – the anchor the section's heading carries (`settings-<id>`) or
 * the bare section ID (`<id>`): the page of the section with its anchor, the one place of a removed section, or null
 * when the section is on `/settings` itself, unknown, or its page needs an org and there is none.
 */
export function formerTarget(
  anchor: string,
  sections: readonly { readonly id: string; readonly page: SettingsPage }[],
  org: string | null,
): string | null {
  const id = anchor.startsWith('settings-') ? anchor.slice('settings-'.length) : anchor;
  // an own key only: an anchor such as `#constructor` names no section
  if (Object.hasOwn(REMOVED, id)) return REMOVED[id]!;
  const page = sections.find((section) => section.id === id)?.page;
  if (page === undefined || page === 'account') return null;
  const path = pagePath(page, org);
  return path === null ? null : `${path}#${sectionAnchor(id)}`;
}
