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
 *  missing. */
export function seedOpenHistory(org: string, slots = 96, gaps: readonly number[] = [40, 41, 43, 44]): void {
  if (!/^[0-9a-f-]{36}$/.test(org)) throw new Error(`not an organization ID: ${org}`);
  const left = gaps.length === 0 ? '' : ` WHERE n NOT IN (${gaps.map((gap) => String(Math.trunc(gap))).join(', ')})`;
  psql(
    orgDatabase(org),
    'INSERT INTO hub.core_pull_open_snapshot (id, org_id, slot, at, repos, total, uncounted, complete, unattributed) ' +
      `SELECT gen_random_uuid(), '${org}'::uuid, s.slot, s.slot, ARRAY['example-org/example-repo'], ` +
      '12 + (n * 7) % 23, 0, true, 12 + (n * 7) % 23 ' +
      `FROM generate_series(0, ${Math.trunc(slots) - 1}) AS n, ` +
      "LATERAL (SELECT date_bin('30 minutes', now(), timestamptz '2000-01-01') " +
      `- (${Math.trunc(slots) - 1} - n) * interval '30 minutes' AS slot) AS s${left}`,
  );
}
