-- 20261229060700_model_name: the name of each model of the catalog, read with the rows that name a model
--
-- `hub.model_name` holds the name every model has in the hub's model catalog, of every provider alike, the withheld and
-- the retired ones included. The hub writes it before it serves (the job `models.names`, `agent_hub.models.names`), and
-- every answer that names a model reads the name with its row (`model_label`; KONZEPT E-101).
--
-- A model that leaves the catalog keeps its row, so a session that ran on it keeps the name. The table is derived from
-- the configuration, so no export carries it: a restored hub fills it at its start. The previous hub code runs on this
-- schema unchanged and never reads the table.

CREATE TABLE hub.model_name (
  model_id text NOT NULL PRIMARY KEY,
  label    text NOT NULL
);

REVOKE ALL ON hub.model_name FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.model_name TO {writer};
