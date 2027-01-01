-- 20270101094500_creation_post: every POST that may have opened a pull request (follow-up of #5010)
-- requires: 20270101080000_operation_creation
--
-- `agent_runner.operations.creations` answers which session opened a pull request found again. It reads what was sent, a
-- row per POST, and never derives it from the final result of an operation: one operation may send several. A row is
-- written before its POST leaves the device (`sent`) and keeps how it ended: `refused` (it opened nothing), `opened` (the
-- pull request `pull_id`), or still `sent` when its answer was lost. `unknown` is an operation from before this table of
-- which nobody knows whether it sent one: its session claims nothing by it, and a find of another session stays
-- undecided beside it. `head` is GitHub's label of the head, `<owner>:<branch>`, with the owner in lower case.
-- References only - IDs, repository, branches, times - never content.
CREATE TABLE runner.creation_post (
    id uuid PRIMARY KEY,
    operation_id uuid NOT NULL,
    session_id uuid NOT NULL,
    repo text NOT NULL,
    head text NOT NULL,
    base text NOT NULL,
    sent_at timestamptz NOT NULL,
    ended_at timestamptz,
    outcome text NOT NULL DEFAULT 'sent' CHECK (outcome IN ('sent', 'refused', 'opened', 'unknown')),
    pull_id bigint CHECK (pull_id > 0),
    CHECK ((outcome = 'opened') = (pull_id IS NOT NULL))
);
CREATE INDEX creation_post_branch ON runner.creation_post (repo, head, base, sent_at);
CREATE INDEX creation_post_operation ON runner.creation_post (operation_id);

INSERT INTO runner.creation_post
    (id, operation_id, session_id, repo, head, base, sent_at, ended_at, outcome, pull_id)
SELECT gen_random_uuid(), o.id, o.session_id, lower(o.params->>'repo'),
    CASE WHEN strpos(h.head, ':') > 0
        THEN lower(split_part(h.head, ':', 1)) || ':' || substr(h.head, strpos(h.head, ':') + 1)
        ELSE lower(split_part(o.params->>'repo', '/', 1)) || ':' || h.head END,
    o.params->>'base', o.created_at, CASE WHEN o.state = 'executing' THEN now() ELSE o.updated_at END,
    k.outcome, CASE WHEN k.outcome = 'opened' THEN (o.result->>'id')::bigint END
FROM runner.operation o
CROSS JOIN LATERAL (SELECT COALESCE(o.checked->'data'->'fork'->>'head', o.params->>'head') AS head) h
CROSS JOIN LATERAL (
    SELECT 'opened' AS outcome WHERE o.state = 'succeeded' AND jsonb_typeof(o.result->'id') = 'number'
        AND (o.result->'existing') IS DISTINCT FROM 'true'::jsonb
    UNION ALL
    SELECT 'unknown' WHERE o.state = 'executing' OR (o.state = 'succeeded' AND o.attempt > 1)
        OR (o.state = 'failed' AND o.error_code IN ('timeout', 'upstream_error'))
) k
WHERE o.type = 'github.create_pull_request' AND jsonb_typeof(o.params->'repo') = 'string'
    AND h.head IS NOT NULL AND jsonb_typeof(o.params->'base') = 'string';

-- A find without an answer now names the rows that may have opened it (`undecided_by`); one of before stays an adoption.
UPDATE runner.operation SET result = result - 'undecided_at'
    WHERE type = 'github.create_pull_request' AND result ? 'undecided_at';
-- The two indexes of `20270101080000_operation_creation` served the older question.
DROP INDEX runner.operation_creation;
DROP INDEX runner.operation_undecided;
CREATE INDEX operation_undecided ON runner.operation (id)
    WHERE type = 'github.create_pull_request' AND state = 'succeeded' AND result ? 'undecided_by';
