-- ADR-491: the guest version is derived from one file per guest contract change
-- (`src/agent_guest/contract_changes/<NAME>.json`), and a feature gate after 0.31.0 names its change instead of a
-- version (`agent_runner.subagents.guest_features.Change`). `runner.golden.guest_changes` holds the names of the
-- changes the golden's guest has, written by the build and the adoption of a shared cache from the source tree. A
-- golden of before was built under the former rule (one version line, at most 0.31.0) and has none of them: the
-- empty default is its exact set, and its version keeps answering the gates that name a version.
ALTER TABLE runner.golden ADD COLUMN guest_changes text[] NOT NULL DEFAULT '{}';
