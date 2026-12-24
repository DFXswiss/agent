-- 20261223200500_pull_record_local_ci: the clear facts of a local CI record (docs/platform/pull-request-records.md, "The local CI record")
-- requires: 20261223134000_pull_records
--
-- The kind `local_ci` of `hub.pull_record` records the local CI report of a head, given by the session that ran the
-- tests, while the switches `pull_records` and `pull_records_local_ci` are on (`agent_hub.operations.local_ci_records`).
-- Its facts are clear columns of the record's row, set exactly on a `local_ci` record and NULL on every other kind,
-- so no new table and no new bound: the row's history (append-only), its bound and the backup keep them with the row.
-- They are what the report's machine block states (`agent_cli.local_ci`), never a command, a job's name or a file:
--
-- - `base_sha`: the base the report names (schema `dfx-local-ci/v2`).
-- - `ran_at`: when the run recorded its report (`recorded_at`, whole seconds).
-- - `runner_version`: the runner version of the registering device as the hub keeps it (`hub.device.runner_version`),
--   NULL while it is unknown.
-- - `ci_private`: whether the report says the repository is private.
-- - `ci_omitted`: why the report omitted the jobs, a closed list (`markdown`, `readme`, `guard_docs`), NULL for none.
-- - `ci_jobs`, `ci_outcomes`, `ci_exits`, `ci_durations_ms`, `ci_timeouts_ms`: one entry per job in the report's
--   order, at most 32: its ID from the repository's job set (kebab-case), its result from a closed list, its exit code,
--   its duration and its time limit in milliseconds.
-- - `ci_digests`: one entry per job in the same order, the digest of the job's definition the run executed: SHA-256 in
--   lower-case hex of its ID, name, command and time limit (`agent_cli.local_ci_gate.job_digest`). The reader compares
--   it with the digest of the trusted policy's job; the hub keeps no name and no command.
--
-- One record per session and run at a head: unique on repository, number, head, `ran_at` and session where the kind
-- is `local_ci` (`pull_record_local_ci`); a session that runs the tests again records a second one beside the first.
-- `ran_at` comes before the session, so the same index also reads the records of a head newest run first and bounded
-- (`agent_hub.records.device_local_ci`).

ALTER TABLE hub.pull_record
  ADD COLUMN base_sha text NULL CONSTRAINT pull_record_base_sha CHECK (base_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  ADD COLUMN ran_at timestamptz NULL,
  ADD COLUMN runner_version integer NULL CONSTRAINT pull_record_runner_version CHECK (runner_version >= 0),
  ADD COLUMN ci_private boolean NULL,
  ADD COLUMN ci_omitted text NULL
    CONSTRAINT pull_record_ci_omitted CHECK (ci_omitted IN ('markdown', 'readme', 'guard_docs')),
  ADD COLUMN ci_jobs text[] NULL CONSTRAINT pull_record_ci_jobs CHECK (
    cardinality(ci_jobs) <= 32 AND COALESCE(array_ndims(ci_jobs), 1) = 1 AND array_position(ci_jobs, NULL) IS NULL
    AND array_to_string(ci_jobs, ' ') ~ '^([a-z0-9][a-z0-9-]{{0,62}}( [a-z0-9][a-z0-9-]{{0,62}})*)?$'
  ),
  ADD COLUMN ci_outcomes text[] NULL CONSTRAINT pull_record_ci_outcomes CHECK (
    ci_outcomes <@ ARRAY['pass', 'fail', 'error', 'timeout', 'not_applicable']::text[]
    AND array_position(ci_outcomes, NULL) IS NULL
  ),
  ADD COLUMN ci_exits integer[] NULL CONSTRAINT pull_record_ci_exits CHECK (array_position(ci_exits, NULL) IS NULL),
  ADD COLUMN ci_durations_ms integer[] NULL CONSTRAINT pull_record_ci_durations_ms CHECK (
    array_position(ci_durations_ms, NULL) IS NULL AND 0 <= ALL (ci_durations_ms)
  ),
  ADD COLUMN ci_timeouts_ms integer[] NULL CONSTRAINT pull_record_ci_timeouts_ms CHECK (
    array_position(ci_timeouts_ms, NULL) IS NULL AND 0 < ALL (ci_timeouts_ms)
  ),
  ADD COLUMN ci_digests text[] NULL CONSTRAINT pull_record_ci_digests CHECK (
    COALESCE(array_ndims(ci_digests), 1) = 1 AND array_position(ci_digests, NULL) IS NULL
    AND array_to_string(ci_digests, ' ') ~ '^([0-9a-f]{{64}}( [0-9a-f]{{64}})*)?$'
  ),
  ADD CONSTRAINT pull_record_local_ci_facts CHECK (
    (kind = 'local_ci') = (base_sha IS NOT NULL) AND (kind = 'local_ci') = (ran_at IS NOT NULL)
    AND (kind = 'local_ci') = (ci_private IS NOT NULL) AND (kind = 'local_ci') = (ci_jobs IS NOT NULL)
    AND (kind = 'local_ci') = (ci_outcomes IS NOT NULL) AND (kind = 'local_ci') = (ci_exits IS NOT NULL)
    AND (kind = 'local_ci') = (ci_durations_ms IS NOT NULL) AND (kind = 'local_ci') = (ci_timeouts_ms IS NOT NULL)
    AND (kind = 'local_ci') = (ci_digests IS NOT NULL)
    AND (kind = 'local_ci' OR (runner_version IS NULL AND ci_omitted IS NULL))
    AND (kind <> 'local_ci' OR (
      cardinality(ci_outcomes) = cardinality(ci_jobs) AND cardinality(ci_exits) = cardinality(ci_jobs)
      AND cardinality(ci_durations_ms) = cardinality(ci_jobs) AND cardinality(ci_timeouts_ms) = cardinality(ci_jobs)
      AND cardinality(ci_digests) = cardinality(ci_jobs)
    ))
  );

CREATE UNIQUE INDEX pull_record_local_ci ON hub.pull_record (repo_id, number, head_sha, ran_at, session_id)
  WHERE kind = 'local_ci';
