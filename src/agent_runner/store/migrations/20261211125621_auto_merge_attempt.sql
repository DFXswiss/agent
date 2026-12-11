-- 20261211125621_auto_merge_attempt: The auto-merge attempts the watching device carried out, with their outcome
-- ADR-695 section 10 point 5 (`github.automerge`): the hub orders a merge as an attempt with its own ID; the device writes
-- the attempt's row before it reads the facts again and calls the merge, so an ID is carried out at most once, also
-- after a restart. `outcome` (merged, refused, outdated) and `code` (the refusal's operation error code) stay null
-- while the merge call runs; `reported_at` is set once the hub's answer took the report that carried the outcome. The
-- row belongs to the link's task (`task_id`), so the wipe of the task removes it.
CREATE TABLE runner.auto_merge_attempt (
    id uuid PRIMARY KEY,
    task_id uuid NOT NULL,
    wg_id uuid NOT NULL,
    epoch integer NOT NULL CHECK (epoch >= 1),
    tag text NOT NULL,
    outcome text CHECK (outcome IN ('merged', 'refused', 'outdated')),
    code text CHECK (code IN ('rights_denied', 'merge_outdated', 'github_not_connected', 'upstream_error', 'timeout')),
    created_at timestamptz NOT NULL DEFAULT now(),
    done_at timestamptz,
    reported_at timestamptz,
    CHECK ((outcome IS NULL) = (done_at IS NULL)),
    CHECK (code IS NULL OR outcome = 'refused'),
    CHECK (reported_at IS NULL OR outcome IS NOT NULL)
);
CREATE INDEX auto_merge_attempt_unreported ON runner.auto_merge_attempt (wg_id, epoch, tag, created_at)
    WHERE reported_at IS NULL;
