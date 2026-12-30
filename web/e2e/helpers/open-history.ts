// The history of the open pull requests of a fresh organization as the hub's job `pulls.open_history` would have taken
// it (ADR-1516 section 8): its snapshots, written into the lane's database (the one that holds the organization) on the
// superuser connection of `AGENT_HUB_TEST_POSTGRES`. The hub's answers are signed, so the history comes from the hub
// itself and never from an answer of the browser.
import { onDatabase, psql } from './release-gate.ts';

/** The lane's database: of the test hubs' throwaway databases, the one that holds the organization `org`. */
export function orgDatabase(org: string): string {
  const admin = process.env.AGENT_HUB_TEST_POSTGRES!;
  const names = psql(admin, "SELECT datname FROM pg_database WHERE datname LIKE 't\\_web\\_%'").split('\n');
  for (const name of names) {
    const connection = onDatabase(admin, name);
    try {
      if (psql(connection, `SELECT 1 FROM hub.org WHERE id = '${org}'::uuid`) === '1') return connection;
    } catch {
      // a database without the hub's tables (a role's or one still migrating)
    }
  }
  throw new Error(`no test hub database holds the organization ${org}`);
}

/** Writes `slots` complete snapshots of `org`, one per slot of 30 minutes up to the current one, with a count that
 *  varies between 12 and 34, and leaves out the slots `gaps` (counted from the oldest), which the hub answers as
 *  missing. A fresh organization has no overview setting, so the job never settles these snapshots: the helper also
 *  writes the slots, the points and the windows the route reads (ADR-1516 section 13, `agent_hub.pulls.history.settle`),
 *  all in one transaction. The snapshots hold no figures by age, so the windows of an age show each of them as a gap. */
export function seedOpenHistory(org: string, slots = 96, gaps: readonly number[] = [40, 41, 43, 44]): void {
  if (!/^[0-9a-f-]{36}$/.test(org)) throw new Error(`not an organization ID: ${org}`);
  const left = gaps.length === 0 ? '' : ` WHERE n NOT IN (${gaps.map((gap) => String(Math.trunc(gap))).join(', ')})`;
  const own = `org_id = '${org}'::uuid`;
  const snapshots =
    'INSERT INTO hub.core_pull_open_snapshot (id, org_id, slot, at, repos, total, uncounted, complete, unattributed) ' +
    `SELECT gen_random_uuid(), '${org}'::uuid, s.slot, s.slot, ARRAY['example-org/example-repo'], ` +
    '12 + (n * 7) % 23, 0, true, 12 + (n * 7) % 23 ' +
    `FROM generate_series(0, ${Math.trunc(slots) - 1}) AS n, ` +
    "LATERAL (SELECT date_bin('30 minutes', now(), timestamptz '2000-01-01') " +
    `- (${Math.trunc(slots) - 1} - n) * interval '30 minutes' AS slot) AS s${left}`;
  const settled =
    'INSERT INTO hub.core_pull_open_slot (org_id, slot, state, state_aged) ' +
    `SELECT '${org}'::uuid, g.slot, CASE WHEN s.id IS NULL THEN 'missing' ELSE 'complete' END, ` +
    "CASE WHEN s.id IS NULL THEN 'missing' ELSE 'absent' END " +
    `FROM (SELECT min(slot) AS first, max(slot) AS last FROM hub.core_pull_open_snapshot WHERE ${own}) AS e ` +
    "CROSS JOIN LATERAL generate_series(e.first, e.last, interval '30 minutes') AS g(slot) " +
    `LEFT JOIN hub.core_pull_open_snapshot AS s ON s.${own} AND s.slot = g.slot`;
  const points =
    'INSERT INTO hub.core_pull_open_point (org_id, slot, open) ' +
    `SELECT org_id, slot, total FROM hub.core_pull_open_snapshot WHERE ${own}`;
  const windows =
    'INSERT INTO hub.core_pull_open_window ' +
    '(org_id, days, age, first_at, latest_at, begins, ends, slots, complete, gaps, absent, stale) ' +
    `SELECT '${org}'::uuid, d.days, a.age, e.first, e.last, b.begins, e.last, count(*), ` +
    "count(*) FILTER (WHERE s.state = 'complete' AND a.age = 'all'), " +
    "count(*) FILTER (WHERE s.state <> 'complete' OR a.age <> 'all'), " +
    "count(*) FILTER (WHERE s.state = 'complete' AND a.age <> 'all'), false " +
    `FROM (SELECT min(slot) AS first, max(slot) AS last FROM hub.core_pull_open_slot WHERE ${own}) AS e ` +
    "CROSS JOIN (VALUES (1), (7), (30)) AS d(days) CROSS JOIN (VALUES ('all'), ('24h'), ('3d'), ('7d')) AS a(age) " +
    "CROSS JOIN LATERAL (SELECT greatest(e.first, e.last - make_interval(days => d.days) + interval '30 minutes') " +
    `AS begins) AS b JOIN hub.core_pull_open_slot AS s ON s.${own} AND s.slot >= b.begins ` +
    'GROUP BY d.days, a.age, e.first, e.last, b.begins';
  psql(orgDatabase(org), [snapshots, settled, points, windows].join('; '));
}
