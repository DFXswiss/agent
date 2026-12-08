-- 0091_device_placement_pause: a platform operator closes a device for new sessions (ADR-075 addendum 11,
-- 02-data-model.md section 2.1, 03-api.md sections 4.6.2 and 4.11).
--
-- `placement_paused_at` is set while the device is closed for new placements, with the platform operator who closed
-- it (`placement_paused_by`, a user) and the reason the operator wrote (`placement_pause_reason`, one line of 1-200
-- characters). All three are set together or all three are NULL. The scheduler reads them on every placement, so two
-- hubs and a restarted hub see the same switch.
--
-- Every change is additive: existing devices are not paused (NULL), and the previous hub code starts on this schema
-- and ignores the new columns.

ALTER TABLE hub.device ADD COLUMN placement_paused_at timestamptz NULL;
ALTER TABLE hub.device ADD COLUMN placement_paused_by uuid NULL;
ALTER TABLE hub.device ADD COLUMN placement_pause_reason text NULL;
ALTER TABLE hub.device ADD CONSTRAINT device_placement_pause CHECK (
    (placement_paused_at IS NULL AND placement_paused_by IS NULL AND placement_pause_reason IS NULL)
    OR (
      placement_paused_at IS NOT NULL AND placement_paused_by IS NOT NULL AND placement_pause_reason IS NOT NULL
      AND char_length(placement_pause_reason) BETWEEN 1 AND 200
    )
  );
