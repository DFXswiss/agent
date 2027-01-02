// The hub's list of the other organizations with tasks of a situation for the page tests
// (`GET /v1/me/attention/organizations`), worked out from the same numbers a test lets the summary answer.
import type { TaskWorld } from '../core/tasks/world';
import { TILE_FIELD } from '../../src/core/attention/tiles';

interface Counted {
  readonly org_id: string;
  readonly summary: object;
}

/** Serves the list over `orgs`, null while the hub has not counted; `before` is the place of the next row. */
export function serveOrganizations(
  t: TaskWorld,
  orgs: () => readonly Counted[] | null | Promise<readonly Counted[] | null>,
): void {
  t.client.on('GET /v1/me/attention/organizations', async (_body, target) => {
    const query = new URLSearchParams(target.split('?')[1]);
    const of = query.get('of')!;
    const field = { ...TILE_FIELD, open: 'open_total' }[of as 'open'];
    const counted = await orgs();
    if (counted === null) return { rows: [], total: null, next_before: null };
    const all = counted
      .filter((entry) => entry.org_id !== query.get('without'))
      .map((entry) => ({ org_id: entry.org_id, tasks: (entry.summary as Record<string, number>)[field] ?? 0 }))
      .filter((row) => row.tasks > 0);
    if (query.get('sort') === 'tasks') all.sort((a, b) => b.tasks - a.tasks);
    const start = Number(query.get('before') ?? 0);
    const end = start + Number(query.get('limit'));
    return { rows: all.slice(start, end), total: all.length, next_before: end < all.length ? String(end) : null };
  });
}

/** The same over the organizations the summary of the test names at the time of the request. */
export function serveOrganizationsOfSummary(t: TaskWorld): void {
  serveOrganizations(t, async () => {
    const summary = t.client.routes.get('GET /v1/me/attention/summary')!;
    return ((await summary(undefined, '')) as { orgs: readonly Counted[] }).orgs;
  });
}
