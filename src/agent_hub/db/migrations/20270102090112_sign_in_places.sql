-- 20270102090112_sign_in_places: the sign-ins of a device that hold or wait for a place (05-runner.md section 11.3)
--
-- An automatic sign-in of a subscription runs a browser of its own. How many run at once on a device, and in which
-- order the others follow, the hub decides (rule E-76): the device reports its sign-ins and its free memory with
-- `POST /v1/device/sign-in-places`, and the hub answers which of them may run (`agent_hub.requests.places`).
--
-- One row per sign-in the device named in its last report: a login a person asked for (`request`, `id` is the device
-- request) or the device's own renewal of a login (`renewal`, `id` is the device's name of it). `admitted_at` is null
-- while it waits; `place` is then its place in the queue, kept here so that no client counts anything. `seen_at` is the
-- last report that named it.
--
-- Unlogged: after a crash of the database the next report of the device, at most 15 seconds later, writes the rows
-- again, and a request keeps its place because its order is the time it was made.
CREATE UNLOGGED TABLE hub.sign_in_place (
  device_id    uuid        NOT NULL,
  id           uuid        NOT NULL,
  kind         text        NOT NULL CHECK (kind IN ('request', 'renewal')),
  since        timestamptz NOT NULL,
  admitted_at  timestamptz,
  place        integer     CHECK (place >= 1),
  seen_at      timestamptz NOT NULL,
  PRIMARY KEY (device_id, id),
  CHECK ((admitted_at IS NULL) = (place IS NOT NULL))
);

GRANT SELECT, INSERT, UPDATE, DELETE ON hub.sign_in_place TO {writer};
