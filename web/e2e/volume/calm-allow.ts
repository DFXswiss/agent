// The allow-list of the calm-page guard (ADR-796; `calm.ts` checks every `route:` view of the volume gate): the routes
// that are not converted to a calm page yet, each with the work package that converts it. An allow-listed route is
// checked and its findings are recorded, but they do not fail its test; a route that is neither listed nor passing
// fails. The list only shrinks: an allow-listed route without any finding at both sizes in every project of a run fails
// the run in the global teardown (`stalePasses`) until its entry is removed here.
//
// Also here, because Vitest reads them without Playwright (`tests/scripts/calm-allow.test.ts`): the records of a run
// (`test-results/.volume/calm.jsonl`, one JSON object per checked view), the verdict over them and the table the
// global teardown prints, so a pull request can quote the heights before and after.
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { runDir } from './completeness.ts';

/** The work packages of `docs/platform/calm-pages-work-packages.md`. */
export const WORK_PACKAGES = ['WP-1', 'WP-2', 'WP-3', 'WP-4', 'WP-5', 'WP-6', 'WP-7', 'WP-8'] as const;

export interface Allowed {
  readonly wp: (typeof WORK_PACKAGES)[number];
  readonly reason: string;
}

const TASK: Allowed = { wp: 'WP-2', reason: 'the task and session pages are not converted yet' };
const ORG: Allowed = { wp: 'WP-3', reason: 'the administration pages of an organization are not converted yet' };
const WATCH: Allowed = { wp: 'WP-4', reason: 'monitoring and audit are not converted yet' };
const ACCOUNT: Allowed = { wp: 'WP-5', reason: 'the account and platform settings are not converted yet' };
const WORK: Allowed = {
  wp: 'WP-6',
  reason: 'notifications, orchestrator, community, pull requests, whiteboards and support are not converted yet',
};
const PUBLIC: Allowed = { wp: 'WP-7', reason: 'the public and sign-in pages are not converted yet' };

/**
 * By view id (`route:<pattern>`, the exact pattern of `src/ui/screens/<screen>/routes.tsx`). Not listed, because they
 * pass under the volume data set today and must keep passing: `*`, `/app`, `/login`, `/invite`, `/recover`,
 * `/connect` (WP-7), `/offers` (the public offers and prices, calm from the start), `/o/:org/workgroups` and
 * `/o/:org/skills` (WP-3; the organization skills came with ADR-433),
 * `/o/:org/monitoring` (WP-4; it passes since ADR-760 moved the devices to their own page), `/settings/preferences`
 * and `/settings/connections` (WP-5), the converted task pages `/o/:org`, `/o/:org/tasks` and `/o/:org/w/:wg`
 * (WP-1; their sub-pages are full lists), the converted pull-request page of a workgroup `/o/:org/w/:wg/pulls`
 * (WP-6; its sub-pages are full lists), and the organization's overview `/o/:org/pulls` of ADR-1516 (a calm page
 * without exception; its sub-pages are full lists). While the feature `pulls_one_page` is on (the owner's order of
 * 2026-12-21, ADR-1516 section 9, and so in the volume suite, whose hub has every feature on) `/o/:org/pulls` is the one
 * complete page of the pull requests instead: it says so itself (`data-calm-page="full-list"` of `Page` with
 * `fullList`), its long lists stay windowed, and `/o/:org/w/:wg/pulls` with every sub-page leads there - no entry here.
 */
export const CALM_ALLOW: Readonly<Record<string, Allowed>> = {
  'route:/o/:org/t/:task': TASK,
  'route:/o/:org/s/:session': TASK,
  // "Who started whom" (ADR-715): the start tree of the sessions goes with the session pages (WP-2)
  'route:/o/:org/starts': TASK,
  'route:/o/:org/members': ORG,
  'route:/o/:org/devices': ORG,
  'route:/o/:org/github': ORG,
  'route:/o/:org/billing': ORG,
  'route:/o/:org/w/:wg/settings': ORG,
  'route:/o/:org/monitoring/unassigned': WATCH,
  'route:/o/:org/audit': WATCH,
  'route:/settings': ACCOUNT,
  'route:/subscriptions/access': ACCOUNT,
  'route:/platform/invites': ACCOUNT,
  'route:/notifications': WORK,
  'route:/orchestrator': WORK,
  'route:/community': WORK,
  'route:/o/:org/whiteboard': WORK,
  'route:/o/:org/w/:wg/whiteboard': WORK,
  'route:/support': WORK,
  'route:/support/:org/:wg': WORK,
  'route:/support/:org/:wg/:task': WORK,
  'route:/': PUBLIC,
  'route:/security': PUBLIC,
};

/** The two sizes every landing page is checked at (ADR-796). */
export const CALM_SIZES = ['desktop', 'phone'] as const;
export type CalmSize = (typeof CALM_SIZES)[number];

/** What one view measured at one size. */
export interface CalmFigures {
  /** `document.documentElement.scrollHeight` right after the view was ready, nothing expanded (C2). */
  readonly height: number;
  /** The rows of the largest list inside `main` and its name (C3; null without a list). */
  readonly rows: number;
  readonly list: string | null;
  /** What scrolls sideways: the document's widest elements and the boxes inside `main` (C12). */
  readonly overflow: readonly string[];
  /** Every problem of C2, C3, C7, C8, C9 and C12 at this size, readable. */
  readonly findings: readonly string[];
}

/**
 * What a checked page is, as the page itself says (`calm.ts`): a landing page, or a full-list sub-page (C4, the page a
 * person opens on purpose with "show all n": the root of the building block `FullListPage` carries
 * `data-calm-page="full-list"`), which may be long and list every item - C2 and C3 are not checked there.
 */
export type CalmKind = 'landing' | 'full-list';

/** One checked view of one volume project (a line of `calm.jsonl`). */
export interface CalmRecord {
  readonly project: string;
  readonly id: string;
  readonly kind: CalmKind;
  readonly desktop: CalmFigures;
  readonly phone: CalmFigures;
  /** The most entries the view asked each endpoint of the hub for, where that is more than ten. */
  readonly asked?: Readonly<Record<string, number>>;
  /** The work package of its allow-list entry, null for a route that must pass. */
  readonly allowed: string | null;
}

/** The records of a run's calm checks (below the volume run directory, which every run starts empty). */
export const calmFile = (webDir: string): string => join(runDir(webDir), 'calm.jsonl');

export function readCalm(webDir: string): CalmRecord[] {
  const file = calmFile(webDir);
  if (!existsSync(file)) return [];
  return readFileSync(file, 'utf8')
    .split('\n')
    .filter((line) => line.trim() !== '')
    .map((line) => JSON.parse(line) as CalmRecord);
}

/** Every finding of a record, each with its size. */
export function findingsOf(record: Pick<CalmRecord, CalmSize>): string[] {
  return CALM_SIZES.flatMap((size) => record[size].findings.map((finding) => `${size}: ${finding}`));
}

/** What fails the test of a checked view: its findings, unless the route is allow-listed. */
export function calmFailures(
  record: Pick<CalmRecord, CalmSize | 'id'>,
  allow: Readonly<Record<string, Allowed>> = CALM_ALLOW,
): string[] {
  return record.id in allow ? [] : findingsOf(record);
}

/**
 * The allow-listed routes of a run that pass now: checked at least once and without any finding at both sizes in every
 * record of the run (each project that measured it). One line per route, sorted; such a run fails until the entry is
 * removed, so the list only shrinks.
 */
export function stalePasses(
  records: readonly CalmRecord[],
  allow: Readonly<Record<string, Allowed>> = CALM_ALLOW,
): string[] {
  return Object.keys(allow)
    .filter((id) => {
      const own = records.filter((record) => record.id === id);
      return own.length > 0 && own.every((record) => findingsOf(record).length === 0);
    })
    .sort()
    .map((id) => `${id}: passes now – remove it from calm-allow.ts`);
}

const cell = (text: string, width: number): string => text.padEnd(width);

/**
 * The table of a run: one line per project and view (a view checked several times: its tallest record), sorted by
 * view and project - its kind (landing page or full-list sub-page), heights at both sizes, the largest list, what scrolls sideways, the number of findings and the
 * work package of an allow-listed route.
 */
export function calmTable(records: readonly CalmRecord[]): string[] {
  const worst = new Map<string, CalmRecord>();
  for (const record of records) {
    const key = `${record.id}\n${record.project}`;
    const known = worst.get(key);
    if (!known || record.desktop.height + record.phone.height > known.desktop.height + known.phone.height)
      worst.set(key, record);
  }
  const rows = [...worst.values()]
    .sort((a, b) => a.id.localeCompare(b.id) || a.project.localeCompare(b.project))
    .map((record) => [
      record.id,
      record.project,
      record.kind,
      String(record.desktop.height),
      String(record.phone.height),
      String(Math.max(record.desktop.rows, record.phone.rows)),
      String(record.desktop.overflow.length + record.phone.overflow.length),
      String(findingsOf(record).length),
      record.allowed ?? (findingsOf(record).length ? 'FAILS' : 'calm'),
    ]);
  const head = ['view', 'project', 'kind', 'desktop px', 'phone px', 'rows', 'sideways', 'findings', 'state'];
  const widths = head.map((title, column) => Math.max(title.length, ...rows.map((row) => row[column]!.length)));
  return [head, ...rows].map((row) =>
    row
      .map((text, column) => cell(text, widths[column]!))
      .join('  ')
      .trimEnd(),
  );
}
