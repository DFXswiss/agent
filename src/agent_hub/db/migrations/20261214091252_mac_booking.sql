-- 20261214091252_mac_booking: A dedicated Mac booked by a workgroup for at least 24 hours, its holders and its charge (ADR-1106).
--
-- `mac_booking`: one row per booking of a whole Mac mini (ADR-325) by a workgroup (ADR-1106 section 2). The booking
-- belongs to the workgroup, never to one session or task: it is created by the first `mac.request` of a session of the
-- workgroup (`operation_id`) or by a member in the web client (`booked_by`, no operation), lives on the device whose
-- stock holds the box (`device_id`) and is charged to the workgroup's organization. `pending` until the box is
-- assigned (the operation succeeded, or the first runtime of the Mac arrived), then `active` from `started_at`; `void`
-- when the operation failed; `ended` once `ends_at` passed. `minimum_until` is `started_at` (before: `created_at`) plus
-- `minimum_hours`, the leasing minimum of Apple's macOS licence (section 3A(ii)); `ends_at` is never before it, so a
-- member's early end (`ended_by`) moves `ends_at` only to a time at or after `minimum_until`. `minimum_charged` says that
-- the charge of the minimum period was booked (`hub.charge` of the activating outbox item; nothing while no price list is
-- in force or the device is no platform device). One live booking per workgroup (`mac_booking_live`).
--
-- `mac_booking_holder`: who holds the booked Mac, one row per assignment, in order (`seq`): the session and task that
-- took it, by its `mac.request` (`operation_id`) or by a member's assignment (`assigned_by`), when, and when and why it
-- left that session (`moved` to another session of the workgroup, `released` by its `mac.release`
-- `release_operation_id`, `ended` with the booking). At most one open row per booking. The hub never deletes either
-- table (KONZEPT E-66).
CREATE TABLE hub.mac_booking (
    id              uuid        PRIMARY KEY,
    org_id          uuid        NOT NULL,
    wg_id           uuid        NOT NULL,
    device_id       uuid        NOT NULL,
    operation_id    uuid        UNIQUE,
    booked_by       uuid,
    state           text        NOT NULL CHECK (state IN ('pending', 'active', 'ended', 'void')),
    minimum_hours   integer     NOT NULL CHECK (minimum_hours BETWEEN 24 AND 10080),
    created_at      timestamptz NOT NULL,
    started_at      timestamptz,
    minimum_until   timestamptz NOT NULL,
    ends_at         timestamptz NOT NULL,
    ended_at        timestamptz,
    ended_by        uuid,
    minimum_charged boolean     NOT NULL DEFAULT false,
    CHECK ((operation_id IS NULL) <> (booked_by IS NULL)),
    CHECK (ends_at >= minimum_until),
    CHECK (state NOT IN ('active', 'ended') OR started_at IS NOT NULL),
    CHECK (state <> 'pending' OR started_at IS NULL),
    CHECK ((state IN ('ended', 'void')) = (ended_at IS NOT NULL))
);
CREATE UNIQUE INDEX mac_booking_live ON hub.mac_booking (wg_id) WHERE state IN ('pending', 'active');
CREATE INDEX mac_booking_device ON hub.mac_booking (device_id, state);

CREATE TABLE hub.mac_booking_holder (
    id              uuid        PRIMARY KEY,
    booking_id      uuid        NOT NULL REFERENCES hub.mac_booking (id),
    seq             integer     NOT NULL CHECK (seq >= 1),
    session_id      uuid        NOT NULL,
    task_id         uuid        NOT NULL,
    operation_id    uuid        UNIQUE,
    assigned_by     uuid,
    assigned_at     timestamptz NOT NULL,
    unassigned_at   timestamptz,
    reason          text        CHECK (reason IN ('moved', 'released', 'ended')),
    release_operation_id uuid   UNIQUE,
    UNIQUE (booking_id, seq),
    CHECK ((operation_id IS NULL) <> (assigned_by IS NULL)),
    CHECK ((unassigned_at IS NULL) = (reason IS NULL)),
    CHECK ((reason = 'released') = (release_operation_id IS NOT NULL))
);
CREATE UNIQUE INDEX mac_booking_holder_open ON hub.mac_booking_holder (booking_id) WHERE unassigned_at IS NULL;

REVOKE ALL ON hub.mac_booking, hub.mac_booking_holder FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.mac_booking, hub.mac_booking_holder TO {writer};

CREATE TRIGGER mac_booking_history AFTER UPDATE OR DELETE ON hub.mac_booking
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', 'state,minimum_until,ends_at,ended_at,ended_by', '');
