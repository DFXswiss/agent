-- 20261231101500_github_delivery_gap_reason: an open gap closes with the refusal the hub gave its delivery later
-- requires: 20261222182000_github_delivery_ledger
--
-- A delivery whose first attempt failed (reason `failed`) may be refused for good when GitHub sends it again, for its
-- owner, its content or its size. The job `deliveryledger.compare` then closes the gap `settled` (ADR-2032, amendment of
-- 2026-12-31), and the table's CHECK constraints allow `settled` only with one of those three reasons: so the job, which
-- until now wrote a gap's reason only when it opened the gap, may write it with the closing as well. No row changes here.

GRANT UPDATE (reason) ON hub.gh_delivery_gap TO {writer};
