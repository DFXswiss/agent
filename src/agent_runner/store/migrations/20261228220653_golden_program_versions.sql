-- 20261228220653_golden_program_versions: The versions of the further agent programs in a golden image, for the version a session reports
--
-- A session reports the version of the agent program it runs. `claude_version` holds the one of the first program; the
-- manifest of the image names the ones of the others, and this column keeps them: program -> version
-- (`agent_runner.vm.golden.program_versions`, read by `agent_runner.sessions.records.program_version`).
--
-- Additive: an image built before this change has the empty object, and a session of another program in it reports no
-- version until the next image. The constant default rewrites no row.
ALTER TABLE runner.golden ADD COLUMN program_versions jsonb NOT NULL DEFAULT '{}'::jsonb;
