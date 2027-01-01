-- 20270101124500_creation_post_repeated: also an older operation that failed at a later attempt (follow-up of #5050)
-- requires: 20270101094500_creation_post
--
-- `20270101094500_creation_post` keeps a row for an operation from before the table that may have sent a `POST` without
-- its answer. One that failed at its second attempt or later is such an operation whatever its last failure was: an
-- earlier attempt went on only after a failure worth a retry, which may have been the lost answer. It gets the same row,
-- `unknown`, as the others: its own session claims nothing by it, and a find of another session stays undecided beside
-- it. An operation that has a row already, also one of after the table, stays as it is.
INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at, ended_at, outcome)
SELECT gen_random_uuid(), o.id, o.session_id, lower(o.params->>'repo'),
    CASE WHEN strpos(h.head, ':') > 0
        THEN lower(split_part(h.head, ':', 1)) || ':' || substr(h.head, strpos(h.head, ':') + 1)
        ELSE lower(split_part(o.params->>'repo', '/', 1)) || ':' || h.head END,
    o.params->>'base', o.created_at, o.updated_at, 'unknown'
FROM runner.operation o
CROSS JOIN LATERAL (SELECT COALESCE(o.checked->'data'->'fork'->>'head', o.params->>'head') AS head) h
WHERE o.type = 'github.create_pull_request' AND o.state = 'failed' AND o.attempt > 1
    AND jsonb_typeof(o.params->'repo') = 'string' AND h.head IS NOT NULL
    AND jsonb_typeof(o.params->'base') = 'string'
    AND NOT EXISTS (SELECT 1 FROM runner.creation_post p WHERE p.operation_id = o.id);
