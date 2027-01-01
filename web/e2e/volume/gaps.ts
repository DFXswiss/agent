// Known gaps of the volume gate: views that exceed the budget today (measured: board/reports, decisions/KOR-35.md).
// A listed test is marked `test.fail(...)` with `KOR-35 gap: <reason>`, so the gate stays green while the gap stays
// visible in every run; a gap that is closed makes its test pass and therefore fail as "expected to fail" until its
// entry is removed here. The budgets themselves are never relaxed. Stage (b) of KOR-35 removes these entries.
import { test, type TestInfo } from '@playwright/test';

type Project = 'volume' | 'volume-mobile';

/** Both projects (for entries of `GAPS`). */
export const BOTH: readonly Project[] = ['volume', 'volume-mobile'];

interface Gap {
  readonly projects: readonly Project[];
  readonly reason: string;
}

/** By test title (the first id a test measures). */
export const GAPS: Readonly<Record<string, Gap>> = {};

/**
 * Covered ids the data set cannot contain today, with the reason: the seed reports them (`seed.json`, `unseedable`),
 * the global teardown accepts them as not measured only while they are listed here – and fails when the seed could
 * produce them after all (the entry must go) or reports one that is not listed. Counted as gaps in the report.
 */
export const UNSEEDABLE: Readonly<Record<string, string>> = {
  'chat:session.input':
    'the hub takes no session.input since the local session was removed (ADR-484); the volume data set has none',
  'list:home.deploys':
    "the volume data set holds no deploy target (a target needs a device's keys), so no deploy request waits",
  'list:settings.confirmations':
    'an open confirmation needs a request of an agent of the member and ends after minutes (ADR-1750), so none waits',
  'list:settings.github':
    'a GitHub account of the member is sealed by a device after a sign-in at GitHub (ADR-078), so the member has none',
  'list:github.company':
    'a company account is a GitHub App an admin registers with the agent tool (ADR-681), so the volume org has none',
  'list:subscriptions.paused':
    'the volume data set has no readings of a quota below a threshold, so no task is held by its urgency (ADR-1148)',
  'list:home.github-quota':
    'the volume data set holds no quota of a GitHub identity (executors report it), so the list of the identities is empty',
  'list:subscriptions.org-waiting':
    'the volume data set holds no subscription owned by an organization (ADR-1892), so the list of the waiting ones of an organization is empty',
  'list:settings.mailboxes':
    "a mailbox is a record the member's client seals after a sign-in at the mail provider, so the member has none",
  'list:settings.mailboxes.workgroups': 'the workgroups of a mailbox need a mailbox, and the member has none',
  'list:task.ci.waiting':
    'a check waits for a device only while the hub itself runs the checks of a pull request, and the volume hub runs none',
  'list:billing.prices':
    'a price list in force switches the billing of the whole volume hub on, so the data set holds none',
  'list:platform.ops-sources':
    'an operations source is an address outside the hub that it probes (ADR-4755), so the volume hub registers none',
};

/** The known gap of `key` in the running test's project, if listed. */
export function gapOf(info: TestInfo, key: string): Gap | null {
  const gap = GAPS[key];
  return gap && gap.projects.includes(info.project.name as Project) ? gap : null;
}

/** Marks the running test as a known gap of its project, if listed. */
export function knownGap(info: TestInfo, key: string): void {
  const gap = gapOf(info, key);
  if (gap) test.fail(true, `KOR-35 gap: ${gap.reason}`);
}
