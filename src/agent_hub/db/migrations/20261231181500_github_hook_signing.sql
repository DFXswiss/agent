-- 20261231181500_github_hook_signing: which hook of the hub signed an App's webhook, and when (ADR-2032, amendment of 2026-12-31)
-- requires: 20261222182000_github_delivery_ledger
--
-- The content of a lost delivery is judged by the hook whose signing held when GitHub sent it. The evidence are the
-- accepted deliveries before and after it, which `gh_hook_health.signing` keeps as a list of runs `{hook, first, last}`:
-- the hub's hook that verified them and GitHub's times of the first and the last one, at most 50, of GitHub's three days
-- (`agent_hub.deliveryledger.signing`). The ledger's job writes it with each compared page.
--
-- Additive: the column begins empty, so nothing is proven before the first pass of the new code. The previous hub code
-- neither reads nor writes it and runs on this schema unchanged. No row is deleted (E-66).

ALTER TABLE hub.gh_hook_health
  ADD COLUMN signing jsonb NOT NULL DEFAULT '[]'
    CONSTRAINT gh_hook_health_signing CHECK (jsonb_typeof(signing) = 'array');
