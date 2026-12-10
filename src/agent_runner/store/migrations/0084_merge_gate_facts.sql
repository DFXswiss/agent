-- What the merge gate of a workgroup reads of a task, kept beyond the task's wipe (ADR-776 section 4, ADR-094 section
-- 5; `agent_runner.reviews.gate_facts`).
--
-- `github.merge` with merge criteria reads the succeeded `review.verdict` operations of the workgroup and the commits
-- its sessions made, pushed or rebased (`agent_runner.reviews.store`), across tasks. The wipe of a closed task deletes
-- those rows; in the same transaction it keeps here only what the gate compares: per verdict the repository, the
-- pull request's number, the head, the outcome and the profile, per commit its SHA, and for both the session as a tag
-- (`session_tag` = SHA-256 of a fixed prefix and the session ID, never the ID) - no content, no result, no ID of the
-- task. So a rejection by a reviewing task that has closed still blocks its head, and a session that wrote the pull
-- request is still kept apart from its verdicts.
CREATE TABLE runner.merge_gate_fact (
    seq         bigserial PRIMARY KEY,
    wg_id       uuid NOT NULL,
    kind        text NOT NULL CHECK (kind IN ('verdict', 'commit')),
    session_tag text NOT NULL CHECK (session_tag ~ '^[0-9a-f]{64}$'),
    repo        text NULL,
    number      bigint NULL,
    head_sha    text NULL,
    outcome     text NULL CHECK (outcome IN ('passed', 'rejected')),
    profile     text NULL,
    sha         text NULL,
    created_at  timestamptz NOT NULL,
    CHECK ((kind = 'verdict') = (repo IS NOT NULL AND number IS NOT NULL AND head_sha IS NOT NULL AND outcome IS NOT NULL)),
    CHECK ((kind = 'commit') = (sha IS NOT NULL))
);
CREATE INDEX merge_gate_fact_verdict ON runner.merge_gate_fact (wg_id, repo, number) WHERE kind = 'verdict';
CREATE INDEX merge_gate_fact_commit ON runner.merge_gate_fact (wg_id, sha) WHERE kind = 'commit';
