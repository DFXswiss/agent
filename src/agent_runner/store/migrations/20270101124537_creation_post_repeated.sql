-- 20270101124537_creation_post_repeated: every older operation that ran, by its checked parameters (follow-up of #5050)
-- requires: 20270101094500_creation_post
--
-- `20270101094500_creation_post` made the rows of the operations from before the table. This migration completes them.
-- 1. Repository, head and base are the ones the operation sent to GitHub: the checked parameters (`checked.params`, a
--    branch without `refs/heads/`), the head of a fork where it was routed there, and the plain parameters only where
--    no check was kept. In such a row alone `sent_at` is the time of the operation.
-- 2. Each operation that may have run and has no row gets one `unknown`: one that failed after its checks, whatever its
--    last failure was (an earlier attempt, or a step after the `POST`, may have been the one that failed), and one that
--    succeeded with a pull request of its own whose result names no ID. Its own session claims nothing by it, and a
--    find of another session stays undecided beside it.
-- An operation from after the table keeps its rows as they are: without one it sent none.
WITH named AS (
    SELECT o.id, o.session_id, o.created_at, o.updated_at,
        o.state = 'failed' AND o.local_error IS NULL AND NOT COALESCE(o.checked ? 'error', false)
            OR o.state = 'succeeded' AND (o.result->'existing') IS DISTINCT FROM 'true'::jsonb AS ran,
        COALESCE(o.checked->'params'->>'repo', o.params->>'repo') AS repo,
        COALESCE(o.checked->'data'->'fork'->>'head', o.checked->'params'->>'head',
            regexp_replace(o.params->>'head', '^refs/heads/', '')) AS head,
        COALESCE(o.checked->'params'->>'base', regexp_replace(o.params->>'base', '^refs/heads/', '')) AS base
    FROM runner.operation o
    WHERE o.type = 'github.create_pull_request'
        AND o.created_at < (SELECT v.applied_at FROM runner.schema_version v WHERE v.version = 20270101094500)
), sent AS (
    SELECT n.id, n.session_id, n.created_at, n.updated_at, n.ran, lower(n.repo) AS repo,
        CASE WHEN strpos(n.head, ':') > 0
            THEN lower(split_part(n.head, ':', 1)) || ':' || substr(n.head, strpos(n.head, ':') + 1)
            ELSE lower(split_part(n.repo, '/', 1)) || ':' || n.head END AS head,
        n.base
    FROM named n
    WHERE n.repo IS NOT NULL AND n.head IS NOT NULL AND n.base IS NOT NULL
), corrected AS (
    UPDATE runner.creation_post p SET repo = s.repo, head = s.head, base = s.base
    FROM sent s
    WHERE p.operation_id = s.id AND p.sent_at = s.created_at
        AND (p.repo, p.head, p.base) IS DISTINCT FROM (s.repo, s.head, s.base)
)
INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at, ended_at, outcome)
SELECT gen_random_uuid(), s.id, s.session_id, s.repo, s.head, s.base, s.created_at, s.updated_at, 'unknown'
FROM sent s
WHERE s.ran AND NOT EXISTS (SELECT 1 FROM runner.creation_post p WHERE p.operation_id = s.id);
