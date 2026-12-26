// The topics of the shared tests (07-testing.md section 6.1): `web/live-topics.json` is the ordered catalogue of areas and
// their groups, and every shared test names its group and a short label with `topic(...)`. A run writes them into the
// `test` lines of its log; the dashboard of the live check shows one tile per test with that label, in that order.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { WEB_DIR } from './env.ts';

/** The most groups of an area and the most tests of a group. */
export const TOPIC_LIMIT = 10;
export const LABEL_LIMIT = 60;
const TOPIC = 'topic';

export interface Area {
  readonly area: string;
  readonly groups: readonly string[];
}

export interface Topic {
  readonly area: string;
  readonly group: string;
  readonly label: string;
  /** Position of the area * 1000000 + of the group in it * 1000 + of the test in the group, each counted from 1. */
  readonly order: number;
}

/** A test as Playwright lists it, as far as its topic needs it. */
export interface TopicTest {
  readonly title: string;
  readonly annotations: readonly { readonly type: string; readonly description?: string | undefined }[];
}

/** The API requests of a test that names no other number: up to three pages, each of which reads `/v1/config`. */
const API_REQUESTS = 3;

/**
 * The details of a shared test: `test('...', topic('Start', 'Start page', 'Start page opens'), async ...)`. `apiRequests`
 * is the most requests to the API (`/v1/`) the test sends; a run waits for that much room before it (`environment-pace.ts`).
 */
export const topic = (area: string, group: string, label: string, apiRequests = API_REQUESTS) => ({
  annotation: { type: TOPIC, description: JSON.stringify([area, group, label, apiRequests]) },
});

/** The API requests a test may send. */
export function apiRequestsOf({ annotations }: Pick<TopicTest, 'annotations'>): number {
  const named = annotations.find((annotation) => annotation.type === TOPIC);
  return named === undefined ? API_REQUESTS : (JSON.parse(named.description!) as [string, string, string, number])[3];
}

export const loadCatalogue = (): Area[] =>
  (JSON.parse(readFileSync(join(WEB_DIR, 'live-topics.json'), 'utf8')) as { version: 1; areas: Area[] }).areas;

/** The topic of each test, in the order of the run, and what is wrong with them. */
export function topicsOf<T extends TopicTest>(
  tests: readonly T[],
  catalogue: readonly Area[] = loadCatalogue(),
): { topics: Map<T, Topic>; errors: string[] } {
  const errors: string[] = [];
  const topics = new Map<T, Topic>();
  const labels = new Map<string, Set<string>>();
  for (const test of tests) {
    const named = test.annotations.filter((annotation) => annotation.type === TOPIC);
    if (named.length !== 1) {
      errors.push(`"${test.title}" names ${named.length} topics instead of one`);
      continue;
    }
    const [area, group, label] = JSON.parse(named[0]!.description!) as [string, string, string];
    const areaAt = catalogue.findIndex((entry) => entry.area === area) + 1;
    const groupAt = (catalogue[areaAt - 1]?.groups.indexOf(group) ?? -1) + 1;
    if (groupAt === 0) {
      errors.push(`"${test.title}" names the group "${area} / ${group}", which web/live-topics.json does not have`);
      continue;
    }
    const key = `${area} / ${group}`;
    const used = labels.get(key) ?? new Set();
    if (used.has(label)) errors.push(`"${key}" has the label "${label}" twice`);
    labels.set(key, used.add(label));
    topics.set(test, { area, group, label, order: areaAt * 1_000_000 + groupAt * 1000 + used.size });
    if (label.length > LABEL_LIMIT) errors.push(`the label "${label}" is longer than ${LABEL_LIMIT} characters`);
    // plain words: no route, switch, file or test ID
    if (!/^[A-Z][A-Za-z0-9'-]*( [A-Za-z0-9'-]+)+$/.test(label))
      errors.push(`the label "${label}" is not in plain words`);
  }
  for (const [key, used] of labels)
    if (used.size > TOPIC_LIMIT) errors.push(`"${key}" has ${used.size} tests, more than ${TOPIC_LIMIT}`);
  return { topics, errors };
}

/** What is wrong with the catalogue itself; `used` are the topics of all shared tests. */
export function catalogueErrors(catalogue: readonly Area[], used: Iterable<Topic>): string[] {
  const errors: string[] = [];
  const groups = new Set([...used].map((entry) => `${entry.area} / ${entry.group}`));
  if (new Set(catalogue.map((entry) => entry.area)).size !== catalogue.length) errors.push('an area stands twice');
  for (const entry of catalogue) {
    if (entry.groups.length > TOPIC_LIMIT) errors.push(`"${entry.area}" has more than ${TOPIC_LIMIT} groups`);
    if (new Set(entry.groups).size !== entry.groups.length) errors.push(`"${entry.area}" has a group twice`);
    for (const group of entry.groups)
      if (!groups.has(`${entry.area} / ${group}`)) errors.push(`"${entry.area} / ${group}" has no test`);
  }
  return errors;
}
