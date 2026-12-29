// Volume gate (ADR-086 §4): the pages of the settings registry (ADR-642: the category "Account", the pages "Manage
// subscriptions" and "Model access" of the category "AI subscriptions", "Organization skills" (ADR-433) and
// "Credit and usage" of the organization, and the organization's "Task handling" of ADR-1012) and every settings
// section on its page, for a member of a large org (the security activity reads the user's audit), and the list
// pages of the cards of these pages.
import type { Locator, Page } from '@playwright/test';
import { orgPath, test } from './fixtures.ts';
import type { VolumeData } from './data.ts';
import { measureHere, openView } from './views.ts';

/** Every section of `src/ui/settings/sections/` and the control that shows it loaded. */
const SECTIONS: Readonly<Record<string, (page: Page) => Locator>> = {
  account: (page) => page.getByTestId('settings.account.copy'),
  passkeys: (page) => page.getByTestId('passkeys.add.open'),
  recovery: (page) => page.getByTestId('recovery.section'),
  // the person's step confirmations (ADR-1750 gap G1, behind the switch `step_confirmation`)
  confirmations: (page) => page.getByTestId('confirmations.section'),
  activity: (page) => page.getByTestId('agents.activity'),
  billing: (page) => page.getByTestId('settings.billing'),
  agents: (page) => page.locator('[data-testid="settings.agents"]:not(:has([data-testid="agents.loading"]))'),
  credentials: (page) => page.getByTestId('credentials.section'),
  github: (page) => page.getByTestId('github.state'),
  language: (page) => page.getByTestId('settings.language.select'),
  // the theme (WM-04), on every hub whatever its feature `work_management` says
  appearance: (page) => page.getByTestId('settings.appearance.theme'),
  // the notification preferences of work management (WM-17): the volume hub runs with every feature on
  'work-notifications': (page) => page.getByTestId('settings.work-notifications.switches'),
  mailboxes: (page) => page.getByTestId('mailboxes.add'),
  model: (page) => page.getByTestId('model.save'),
  'model-quotas': (page) => page.getByTestId('settings.model-quotas'),
  'subscription-logins': (page) => page.getByTestId('submanage.add'),
  'personal-rules': (page) => page.getByTestId('rules.section'),
  'org-skills': (page) => page.getByTestId('skills.org-source'),
  push: (page) => page.locator('[data-testid="push.section"]:not(:has([data-testid="push.devices.loading"]))'),
  // a member without a bot: the section read the record and offers the notice before the token form (ADR-706)
  telegram: (page) => page.getByTestId('telegram.notice.confirm'),
  // the agent vault (ADR-904 S1e): the overview of the personal collection the fixture filled (`ownVaultItems`)
  vault: (page) => page.getByTestId('vault.overview.show-all'),
};

/** The pages: their route, their address, the control that shows each loaded, and their sections. */
const PAGES: readonly {
  readonly route: string;
  readonly path: (data: VolumeData) => string;
  readonly primary: (page: Page) => Locator;
  /** What shows that the page's data is shown (a page whose list is read after its controls). */
  readonly ready?: (page: Page) => Locator;
  readonly sections: readonly string[];
}[] = [
  {
    route: '/settings',
    path: () => '/settings',
    primary: (page) => page.getByTestId('settings.sign-out'),
    sections: ['account', 'passkeys', 'confirmations', 'recovery', 'agents', 'activity'],
  },
  {
    route: '/settings/preferences',
    path: () => '/settings/preferences',
    primary: (page) => page.getByTestId('settings.language.select'),
    sections: ['personal-rules', 'push', 'language', 'appearance', 'work-notifications'],
  },
  {
    route: '/settings/connections',
    path: () => '/settings/connections',
    primary: (page) => page.getByTestId('github.state'),
    sections: ['github', 'mailboxes', 'telegram'],
  },
  {
    // the vault's page (the tab "Vault"); the full list of a collection shares the route (`vault.spec.ts`)
    route: '/settings/connections/vault',
    path: () => '/settings/connections/vault',
    primary: (page) => page.getByTestId('vault.overview.show-all'),
    sections: ['vault'],
  },
  {
    route: '/subscriptions/manage',
    path: () => '/subscriptions/manage',
    primary: (page) => page.getByTestId('submanage.add'),
    // the calm page is measured with its overview shown: the figures and the first ten subscriptions (ADR-796)
    ready: (page) => page.getByTestId('submanage.list'),
    sections: ['subscription-logins'],
  },
  {
    route: '/subscriptions/access',
    path: () => '/subscriptions/access',
    primary: (page) => page.getByTestId('model.save'),
    sections: ['model', 'credentials', 'model-quotas'],
  },
  {
    route: '/o/:org/skills',
    path: (data) => orgPath(data, '/skills'),
    primary: (page) => page.getByTestId('skills.org-source'),
    sections: ['org-skills'],
  },
  {
    route: '/o/:org/billing',
    path: (data) => orgPath(data, '/billing'),
    primary: (page) => page.getByTestId('settings.billing'),
    sections: ['billing'],
  },
  {
    // the organization's role models (ADR-1012 section 4): a calm page of four fields, shown once the setting is read
    route: '/o/:org/settings/task-handling',
    path: (data) => orgPath(data, '/settings/task-handling'),
    primary: (page) => page.getByTestId('task-handling.form'),
    ready: (page) => page.getByTestId('task-handling.stored'),
    sections: [],
  },
];

// literal ids: the completeness check reads them from this file (`coversOf`)
export const COVERS = [
  'route:/settings',
  'route:/settings/passkeys',
  'route:/settings/confirmations',
  'route:/settings/agents',
  'route:/settings/activity',
  'route:/settings/preferences',
  'route:/settings/preferences/push',
  'route:/settings/connections',
  'route:/settings/connections/github',
  'route:/settings/connections/mailboxes',
  'route:/settings/connections/mailboxes/workgroups',
  'route:/subscriptions/manage',
  'route:/subscriptions/access',
  'route:/o/:org/skills',
  'route:/o/:org/billing',
  'route:/o/:org/billing/credits',
  'route:/o/:org/billing/days',
  'route:/o/:org/billing/workgroups',
  'route:/o/:org/billing/people',
  'route:/o/:org/billing/prices',
  'route:/o/:org/billing/market-prices',
  'route:/o/:org/settings/task-handling',
  'settings:account',
  'settings:activity',
  'settings:confirmations',
  'settings:recovery',
  'settings:agents',
  'settings:appearance',
  'settings:billing',
  'settings:credentials',
  'settings:github',
  'settings:language',
  'settings:mailboxes',
  'settings:model',
  'settings:model-quotas',
  'settings:org-skills',
  'settings:passkeys',
  'settings:personal-rules',
  'settings:push',
  'settings:subscription-logins',
  'settings:telegram',
  'settings:vault',
  'settings:work-notifications',
  'list:billing.credits',
  'list:billing.days',
  'list:billing.workgroups',
  'list:billing.people',
  'list:billing.prices',
  'list:billing.market',
  'list:settings.agents',
  'list:settings.passkeys',
  'list:settings.confirmations',
  'list:settings.github',
  'list:settings.agents.activity',
  'list:settings.mailboxes',
  'list:settings.mailboxes.workgroups',
  'list:settings.push',
];

for (const view of PAGES) {
  test(`route:${view.route}`, async ({ volume }, info) => {
    await openView(volume, info, {
      id: `route:${view.route}`,
      path: view.path(volume.data),
      primary: view.primary,
      ...(view.ready && { ready: view.ready }),
    });
    // the sections are measured on the desktop only (`PHONE_EXEMPT`, ADR-086 §4)
    if (info.project.name.endsWith('-mobile')) return;
    const page = volume.page;
    for (const id of view.sections) {
      const section = page.getByTestId(`settings.${id}`);
      const since = Date.now();
      await section.scrollIntoViewIfNeeded({ timeout: 30_000 }).catch(() => undefined);
      await measureHere(volume, info, since, {
        id: `settings:${id}`,
        ready: () => section,
        primary: () => SECTIONS[id]!(page),
      });
    }
  });
}

test('route:/settings/passkeys', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/passkeys',
    path: '/settings/passkeys',
    ready: (page) => page.getByTestId('passkeys.item').first(),
    primary: (page) => page.getByTestId('passkeys.all.back'),
    also: ['list:settings.passkeys'],
  });
});

// no agent of the member waits for a confirmation (`gaps.ts`, `settings.confirmations`): the page says so
test('route:/settings/confirmations', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/confirmations',
    path: '/settings/confirmations',
    ready: (page) => page.getByTestId('confirmations.none'),
    primary: (page) => page.getByTestId('confirmations.all.back'),
  });
});

test('route:/settings/agents', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/agents',
    path: '/settings/agents',
    ready: (page) => page.locator('[data-testid="agents.all"]:not(:has([data-testid="agents.loading"]))'),
    primary: (page) => page.getByTestId('agents.all.back'),
    also: ['list:settings.agents'],
  });
});

test('route:/settings/activity', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/activity',
    path: '/settings/activity',
    ready: (page) => page.getByTestId('agents.activity.row').first(),
    primary: (page) => page.getByTestId('agents.activity.all.back'),
    also: ['list:settings.agents.activity'],
  });
});

test('route:/settings/preferences/push', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/preferences/push',
    path: '/settings/preferences/push',
    ready: (page) => page.locator('[data-testid="push.all"]:not(:has([data-testid="push.devices.loading"]))'),
    primary: (page) => page.getByTestId('push.all.back'),
    also: ['list:settings.push'],
  });
});

// the member has no GitHub account (`gaps.ts`, `settings.github`): the page says so
test('route:/settings/connections/github', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/connections/github',
    path: '/settings/connections/github',
    ready: (page) => page.getByTestId('github.accounts.all.empty'),
    primary: (page) => page.getByTestId('github.accounts.all.back'),
  });
});

test('route:/settings/connections/mailboxes', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/connections/mailboxes',
    path: '/settings/connections/mailboxes',
    ready: (page) => page.locator('[data-testid="mailboxes.all"]:not(:has([data-testid="mailboxes.loading"]))'),
    primary: (page) => page.getByTestId('mailboxes.all.back'),
    also: ['list:settings.mailboxes'],
  });
});

// the member has no mailbox: the page of a release says that the mailbox is gone
test('route:/settings/connections/mailboxes/workgroups', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/settings/connections/mailboxes/workgroups',
    path: '/settings/connections/mailboxes/workgroups?mailbox=0190f000-0000-7000-8000-0000000000a1',
    ready: (page) => page.getByTestId('mailboxes.failed'),
    primary: (page) => page.getByTestId('mailboxes.workgroups.back'),
    also: ['list:settings.mailboxes.workgroups'],
  });
});

/** The list pages of the billing, each with the id of its list. */
const BILLING_LISTS = [
  ['credits', 'billing.credits'],
  ['days', 'billing.days'],
  ['workgroups', 'billing.workgroups'],
  ['people', 'billing.people'],
  ['prices', 'billing.prices'],
  ['market-prices', 'billing.market'],
] as const;

for (const [list, id] of BILLING_LISTS)
  test(`route:/o/:org/billing/${list}`, async ({ volume }, info) => {
    await openView(volume, info, {
      id: `route:/o/:org/billing/${list}`,
      path: orgPath(volume.data, `/billing/${list}`),
      // the volume hub has no price list (`gaps.ts`, `billing.prices`): that page says so, every other one has rows
      ready: (page) =>
        list === 'prices'
          ? page.getByTestId('billing.list.prices.empty')
          : page.locator(`[data-testid="billing.list.${list}.rows"]:not([data-shown="0"])`),
      primary: (page) => page.getByTestId(`billing.list.${list}.back`),
      also: [`list:${id}`],
    });
  });
