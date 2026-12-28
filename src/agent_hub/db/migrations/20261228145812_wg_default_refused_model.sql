-- 20261228145812_wg_default_refused_model: A workgroup default of the second program's subscription names no model that subscription refuses
-- requires: 20261212110500_agent_combinations
--
-- The second program's subscription endpoint refuses the model `gpt-5.2-codex` (`400`: the provider retired it for its
-- own sign-in; ADR-1027, amendment of 2026-12-28). A workgroup default `codex-app-server` / `openai` / `subscription`
-- that names it is inherited by every new task of the workgroup that names no model of its own: every session of such a
-- task failed at its start, and once the hub knows the access kinds of the family's models (pull request #3768) every
-- such task is refused at `/model_id`. The default keeps its combination and loses its model, so a new task runs the
-- family's default, which every access kind of the family runs; the row history keeps the former value (E-66), and an
-- admin may set another model at any time. A default of the API key keeps the model, which that access kind runs.
--
-- hub.wg_agent_default.model_id: text, NULL allowed, no default; a data change of existing rows, no schema change. One
-- UPDATE of the rows it names, over a table of at most one row per workgroup (primary key `wg_id`); the previous hub
-- code reads a default without a model as before.

UPDATE hub.wg_agent_default SET model_id = NULL
 WHERE agent_program = 'codex-app-server' AND provider_family = 'openai' AND access_kind = 'subscription'
   AND model_id = 'gpt-5.2-codex';
