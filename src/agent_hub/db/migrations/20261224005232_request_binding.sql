-- 20261224005232_request_binding: the binding of a login request to its record, outside the request's row (follow-up of #2325)
-- requires: 20261223233051_transfer_login_open_any
--
-- ADR-1882 as amended on 2026-12-23, the follow-up of #2325. The binding of a `program.login` to the record its first
-- stored write named (`agent_hub.requests.store.bind_record`) was an update of the request's own row
-- (`hub.device_request.credential_id`), made inside the credential write after its audit lock; a device's response,
-- the expiry, a new request and the job `requests.expire` lock request rows and then take the audit lock, so the two
-- waited for each other (a deadlock). The binding now lives in a table of its own, and the credential write takes no
-- lock on the request's row at all.
--
-- `hub.request_binding`: one row per `program.login` whose write was stored, keyed by the request (`request_id`), with
-- the record it named (`credential_id`). No foreign key to `hub.device_request`: the check of such a key takes a share
-- lock on the request's row (`FOR KEY SHARE`), the very lock this change removes from the write. The row is written by
-- the write's transaction under the owner's lock (`records.lock_owner`), which every write of the same request takes
-- first, so two writes of one request never insert at once; the primary key refuses a second row anyway
-- (`ON CONFLICT DO NOTHING`, then the stored row is compared). The writer may select and insert, never update or
-- delete: a row is kept like its request, which is never deleted either, one small row per login that wrote.
--
-- The roll-out and a rollback: `hub.device_request.credential_id` stays. The bindings the hub of #2325 wrote there are
-- copied here once; the previous hub code keeps writing that column during the roll-out and after a rollback, and the
-- hub of this change honours a binding in either place (a write is refused when its record differs from any of them).
-- The previous hub code does not read this table, which leaves the binding as its own second guard only: the trigger
-- `subscription_transfer_item_login_open` holds every move of a login while its former owner has any active
-- `program.login`, for every writer (migration `20261223233051_transfer_login_open_any`).

CREATE TABLE hub.request_binding (
  request_id    uuid PRIMARY KEY,
  credential_id uuid NOT NULL
);

INSERT INTO hub.request_binding (request_id, credential_id)
  SELECT id, credential_id FROM hub.device_request WHERE kind = 'program.login' AND credential_id IS NOT NULL;

REVOKE ALL ON hub.request_binding FROM PUBLIC;
GRANT SELECT, INSERT ON hub.request_binding TO {writer};
