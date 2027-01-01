// The closed set of windowed lists of the web client (ADR-086 sections 1 and 4): every `WindowedList` names one of
// these ids, and the volume gate (`e2e/volume`) must measure each of them. A new list adds its id here.
export const LIST_IDS = [
  'task.chat',
  'session.chat',
  'chat.files',
  'task.operations',
  // what one operation of a task answered with: its issues, pull requests or comments
  'operation.result',
  'task.sessions',
  'task.audit',
  'whiteboard.entries',
  'whiteboard.history',
  'notifications',
  'audit',
  'tasks.list',
  'tasks.overview',
  // the full list of one situation of the start page and of the task overview (ADR-796 C4), paged by the hub
  'attention.list',
  // the full list of the people with open main agents, the view "By person" of the start page (ADR-796 C4)
  'home.people',
  // every open main agent of one person, below it, and the other organizations with tasks of a situation
  'home.people.agents',
  'home.situation.organizations',
  // every open deploy request that waits for the user, below Home (ADR-849 section 7)
  'home.deploys',
  // every GitHub identity of the platform with its free share, below Home (platform admins only)
  'home.github-quota',
  'members',
  'members.access',
  'members.invites',
  'devices',
  'devices.invites',
  // every company GitHub account of an organization
  'github.company',
  // the VMs of the workgroups of the user on one device with their sessions and work VMs, the page of the device
  'devices.vms',
  'workgroups',
  // the outdated VMs of one workgroup with what holds each, and the sessions a switch concerns
  'workgroups.vms',
  'platform-invites',
  'platform.fleet',
  // every device with central work starts (WORK-DISK, the sub-page of the section "Scheduling")
  'platform.fleet.work-starts',
  // every alert rule of the platform with its state (ADR-4754, platform admins only)
  'platform.alerts',
  // every item of the operations page (ADR-4753; the hub answers at most 500)
  'platform-operations',
  // every result of every operations source, a hub environment or the live tests (ADR-4755, at most 20 sources),
  // with the single tests of a run below it
  'platform.ops-sources',
  // every core repository and the pull requests of one repository (ADR-1035 section 7, ADR-1137 section 7)
  'repos.all',
  'repos.pulls',
  // everything behind the red branches of one repository (ADR-4679, at most 200 of each list per cause)
  'repos.branches',
  // every measuring run of an organization, ten a page of the hub (ADR-2852)
  'repos.measuring',
  // every night in which a measured repository got no measuring run, ten a page of the hub (ADR-2852)
  'repos.measuring.nights',
  // every row of develop that needs a person before it is too old, ten a page of the hub (ADR-2852)
  'repos.measuring.given',
  // the test runs, endpoints and ignored entries behind the figures of the page of a GitHub owner, 100 a page of the hub
  'github-owner.entries',
  // every maintained repository of a GitHub owner with how much it ignores (ADR-3234)
  'github-owner.ignored-repos',
  // every repository of the open pull request overview of an organization (ADR-1516, at most 50; calm pages C4)
  'open-pulls.all',
  // every open pull request of the repositories of that overview, and the release pull requests alone, loaded in pages
  // of 50 (ADR-1516 section 10)
  'open-pulls.every',
  'open-pulls.every.release',
  // the VMs of one group of a device on its page (ADR-796)
  'platform.fleet.vms',
  // the organizations one platform device serves, the list page of its page
  'platform.fleet.orgs',
  // the list pages of the billing of an organization (12-billing.md section 9)
  'billing.credits',
  'billing.days',
  'billing.workgroups',
  'billing.people',
  'billing.prices',
  'billing.market',
  'settings.agents.activity',
  // every agent ever connected to the account, the list page of the card "Connected agents"
  'settings.agents',
  'settings.passkeys',
  'settings.confirmations',
  // every GitHub account of the user, the list page of the section "GitHub"
  'settings.github',
  // every mailbox of the user, the workgroups one of them is released to, and every push device of the account, the
  // list pages of the cards "Mailboxes" and "Push notifications"
  'settings.mailboxes',
  'settings.mailboxes.workgroups',
  'settings.push',
  'monitoring.tree',
  // the full list of "Who used how much" of the monitoring page, the runner capacity per person (08-monitoring.md
  // section 6.3)
  'monitoring.runners',
  'task.charges',
  'task.charges.people',
  // the full list of the children of a task by rank (work management, WM-08; ADR-796 C4)
  'task.children',
  // the full lists of the watchers and of the work logs of a task (work management, WM-17; ADR-796 C4)
  'task.watchers',
  'task.worklogs',
  // the full to-do list of a task, paged by the hub (pull-request-records.md, "The to-do list of a task"; ADR-796 C4)
  'task.todos',
  // every topic of an organization by name (work management, WM-18; ADR-796 C4)
  'topics',
  // every epic on the timeline of a topic, or every child of one epic, by rank (work management, WM-22; ADR-796 C4)
  'topic.timeline',
  // every card of one column of the status board of a topic, and every lane of its swimlane, in the order of the hub
  // (work management, WM-20; ADR-796 C4)
  'topic.board.cards',
  'topic.board.lanes',
  // every task of one sprint, and of the backlog proper, of the board of a topic in the order of the hub (work
  // management, WM-21; ADR-796 C4)
  'topic.backlog.sprint',
  'topic.backlog.tasks',
  // every own issue type and every resolution of an organization, the archived ones too (work management, WM-19a;
  // ADR-796 C4)
  'work.types',
  'work.resolutions',
  // every type the list of a topic names, in its order, the hidden ones too (work management, WM-19b; ADR-796 C4)
  'topic.types',
  // every automation rule of the organization or of a topic, the archived ones too, and the runs of one rule on the
  // tasks of one workgroup (work management, WM-15a; ADR-796 C4)
  'work.rules',
  'work.rule-runs',
  // every run of the rules on one task, 200 a page from the hub (work management, WM-15b; ADR-796 C4)
  'task.rule-runs',
  // the breakdown of the consumption of a task per session and work VM (ADR-477)
  'task.consumption',
  'task.consumption.sessions',
  'task.queue',
  'browser.record',
  'community.messages',
  'community.mutes',
  'pulls',
  // every responsible person of the open pull requests older than 24 hours of a workgroup (PR-STALE-BY-PERSON)
  'pulls.people',
  // every approval key of the person, below the pull requests page of a workgroup (ADR-1821 section 2, C3 and C4)
  'release.keys',
  'task.pulls',
  // the full list of the pull requests of the task at a glance (TASK-GLANCE, at most 100, calm pages C4)
  'task.glance.pulls',
  // every link of one pull request opened by its GitHub-shaped address (PR-DEEP-LINK), the sub-page of its overview;
  // with `?list=release` every workgroup of its release action (ADR-1821)
  'pulls.deeplink',
  // every start of checks of one pull request in one workgroup, newest first, 20 a page from the hub (the sub-page of
  // the section "Start checks" of its page; docs/platform/pull-request-records.md, "The comments end")
  'ci.starts',
  // every note of tasks about one pull request in one organization, newest first, 20 a page from the hub (the list page of
  // the notes card of its page; ADR-2925)
  'pulls.notes',
  // every transition of the newest merge of one pull request by the hub in one workgroup, newest first, 50 a page from
  // the hub (ADR-1660; the sub-page of the card "Merge by the hub")
  'merge.history',
  // everything a release brings (the checks, pull requests, migrations and switches), every step of its rollout, and
  // the page it is approved on with the lines of its text (as steps the open checks, the checks GitHub requires and the
  // approvals given), in one workgroup (ADR-1821; the sub-pages of the release section of the pull request)
  'release.brings',
  'release.steps',
  'release.sign',
  // every approval key of the person on the sub-page of a production deploy request (ADR-849 section 7, C3 and C4)
  'deploy.keys',
  // the history of a task (ADR-455 section 1)
  'task.history',
  'task.people',
  // the links of a task (ADR-455 section 4, at most 1000)
  'task.links',
  // the custom fields of a task (ADR-455 section 2, at most 50 of its topic and the values of earlier ones)
  'task.custom-fields',
  // the labels of a task (ADR-455 section 3, at most 20)
  'task.labels',
  // the runs of the own CI of the platform for a task, one per pull request head (ADR-691)
  'task.ci',
  // the checks of one of these runs
  'task.ci.checks',
  // the checks of a task that wait for a device in the queue of the hub (CI-WAITS)
  'task.ci.waiting',
  // the support area (ADR-096): the releases of a support person, the tasks of a released workgroup
  'support.releases',
  'support.tasks',
  // "Who used how much" (ADR-103, calm pages ADR-796): its full list of people across subscriptions (decision of the
  // owner, 2026-12-11), its full list of subscriptions, the people of one subscription and the sessions of one person
  // on it
  'subscriptions.usage.persons',
  'subscriptions.usage',
  'subscriptions.usage.people',
  'subscriptions.usage.sessions',
  // the full list of "Manage subscriptions" (KOR-69, ADR-796)
  'subscriptions.manage',
  // the same page for an organization the user is an active admin of (`?org=`, ADR-1882 as amended on 2026-12-25), with
  // filters of its own (at most 200 of each program)
  'subscriptions.manage.org',
  // the refusals and limits of one own subscription, newest first, 50 a page from the hub (SUB-LIMITS)
  'subscriptions.limits',
  // the organizations that hold a task by its urgency (ADR-1148)
  'subscriptions.paused',
  // the record of the production log queries of a workgroup (ADR-775 section 3)
  'wg-settings.logs',
  'wg-settings.profiles',
  // the merge grants of a workgroup and the merge managers of its organization (ADR-1660), 50 a page from the hub: the
  // sub-pages of the merge section of the settings of a workgroup
  'merge.grants',
  'merge.managers',
  // the deploy targets of a workgroup, 50 a page from the hub, and the people to ask of one of them (ADR-849 section 4)
  'deploy.targets',
  'deploy.people',
  // who started whom (ADR-715): the start tree of the sessions of an organization
  'starts.tree',
  // the list of the subscriptions, `/subscriptions/all`: the own ones and those of other owners the sessions of the
  // user may use, every one, never cut (ADR-788 section 2 l); with `?waiting=1` those waiting for a login or a check
  'subscriptions.all',
  // `/subscriptions/orgs`: the subscriptions of the organizations the user is an active admin of that wait for a login or
  // a check or whose address could not be stored (ADR-1892), one list over the organizations
  'subscriptions.org-waiting',
  // the items of one collection of the agent vault (ADR-904 S1e; no fixed count)
  'settings.vault',
  // every workgroup one item of the agent vault may be used in
  'settings.vault.workgroups',
  // the organizations whose KAS login the user manages (ADR-418 as amended on 2026-12-23; one per organization the
  // user is an active admin of, `/v1/me` names at most 1000)
  'settings.kas',
  // the full list of the page "Monitors" (ADR-940 P4, at most 100)
  'monitors',
  // the cost monitoring (ADR-1010): every person of the period, the tasks of one person, every task of the period
  'costs.people',
  'costs.person.tasks',
  'costs.tasks',
  // the models of the token costs of the period, and of one person (ADR-1010)
  'costs.models',
  'costs.person.models',
  // the AI value overview (ADR-1164): every task, every person and every model of the period, and the counted
  // subscriptions with their tiers
  'value.tasks',
  'value.people',
  'value.models',
  'value.subscriptions',
  // direct messages (ADR-1050): the full list of the conversations of an organization and of the messages of one
  'messages.conversations',
  'messages.thread',
  // every milestone of an organization (paged by the hub), and the pull requests, tasks and checklist items of one
  // milestone (at most 100, 100 and 50, ADR-1049 section 1)
  'milestones',
  'milestone.prs',
  'milestone.tasks',
  'milestone.items',
  // every rule of when the hub merges, per repository and base (ADR-1153, amendment of 2026-12-26; at most 100)
  'merge-rules',
] as const;

export type ListId = (typeof LIST_IDS)[number];

export function isListId(value: unknown): value is ListId {
  return typeof value === 'string' && (LIST_IDS as readonly string[]).includes(value);
}
