// The memory and CPU timeline of one ended job of a session (JOB-TIMELINE) as the outbox item `job_memory` stores it
// (`hub.job_memory`, 08-monitoring.md section 4.1), written into the lane's database on the superuser connection of
// `AGENT_HUB_TEST_POSTGRES`. The device double has no route for that item, and the hub's answers are signed, so the
// timeline comes from the hub itself and never from an answer of the browser.
import { onDatabase, psql } from './release-gate.ts';

/** The lane's database: of the test hubs' throwaway databases, the one that holds the organization `org`. */
function orgDatabase(org: string): string {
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

/** Stores a timeline of `points` points 5 s apart for the job `job` (`j-…`) of the test run `run` (`tr-…`) of
 *  `session`, ended a minute ago: the job's memory rises, the memory available in the VM falls, the cores vary. */
export function seedJobMemory(org: string, session: string, job: string, run: string, points = 60): void {
  if (!/^[0-9a-f-]{36}$/.test(org) || !/^[0-9a-f-]{36}$/.test(session)) throw new Error('not an ID');
  if (!/^j-[0-9a-f]{12}$/.test(job) || !/^tr-[0-9a-f]{12}$/.test(run)) throw new Error('not a job or run ID');
  const count = Math.trunc(points);
  const samples = Array.from({ length: count }, (_, index) => [
    index * 5000,
    400_000_000 + index * 6_000_000,
    1_600_000_000 - index * 6_000_000,
    index % 7,
    0,
    index * 5_000_000 + (index % 3) * 1_000_000,
  ]);
  psql(
    orgDatabase(org),
    'INSERT INTO hub.job_memory (device_id, job_id, run_id, workvm_id, session_id, started_at, ended_at, interval_ms,' +
      ' step_ms, peak_bytes, oom_kills, samples) ' +
      `SELECT s.device_id, '${job}', '${run}', 'wvm-0123abcd', s.id, now() - interval '1 minute' - ` +
      `${(count - 1) * 5} * interval '1 second', now() - interval '1 minute', 5000, 5000, ` +
      `${400_000_000 + (count - 1) * 6_000_000}, 0, '${JSON.stringify(samples)}'::jsonb ` +
      `FROM hub.session s WHERE s.id = '${session}'::uuid`,
  );
}
