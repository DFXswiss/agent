-- 20261212144627_request_pictures: the unlogged relay of the picture of a check for humans (ADR-100 amendment of 2026-12-12: the hub stores no pictures)
--
-- The owner's decision of 2026-12-12: pictures do not belong in the hub's database. The `verify` responses of a
-- `claude.login` (ADR-100 section 4) carried the login sandbox's picture into `hub.device_response`, which is kept for
-- ever. Since this change a stored response carries no picture: the device posts it apart (`POST
-- /v1/device/requests/<id>/picture`), sealed to the requester like a response, and the hub only relays it.
--
-- `request_picture` holds at most one picture per root request - the newest (`frame`); an older or equal one is
-- dropped. `after_seq` is the newest response `seq` of the request when the picture came: the `verify` response the
-- device sends next keeps it, any later response removes it (`agent_hub.requests.store.add_response`), and so does the
-- end of the request's chain and, at the latest, the pass of `requests.expire` after its expiry
-- (`drop_ended_pictures`). `watched_at` is the last time the requester read the request (`GET
-- /v1/device-requests/<id>`; the arrival of the first picture counts as one): a picture nobody read for
-- `WATCH_SECONDS` is no longer watched, is named no more and goes in the next pass of `requests.expire`. The table is
-- UNLOGGED like `hub.browser_live`: live state only, in no write-ahead log and no backup, emptied by a crash recovery.
-- No foreign key: a row never outlives its request's activity, and the code removes it.

CREATE UNLOGGED TABLE hub.request_picture (
  request_id  uuid        PRIMARY KEY,
  frame       integer     NOT NULL CHECK (frame BETWEEN 1 AND 100),
  after_seq   integer     NOT NULL CHECK (after_seq >= 0),
  envelope    text        NOT NULL,
  received_at timestamptz NOT NULL,
  watched_at  timestamptz NOT NULL
);

GRANT SELECT, INSERT, UPDATE, DELETE ON hub.request_picture TO {writer};
