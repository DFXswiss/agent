-- 20261212091414_device_retirement: the retirement of a device: who, when and why; final
--
-- ADR-1006: a platform operator retires a device that will never return (`POST /v1/platform/devices/{{device}}/retire`,
-- `agent_hub.platform.retire`). The row stays (KONZEPT E-66): the state becomes `removed`, the value every reader
-- already treats as gone, and the three new columns hold when, by which operator and why. Retirement is final for the
-- device ID: the check ties the three columns together and to `removed`, and the trigger refuses every change of a
-- retired row's mark or state (the projections of the platform log leave a retired device alone as well,
-- `agent_hub.platform.projection`). `ENABLE ALWAYS` keeps the trigger also under `session_replication_role = replica`.
--
-- Additive: the previous hub code starts on this schema (it never writes the new columns and never sets `removed`).
-- No row is backfilled.

ALTER TABLE hub.device
  ADD COLUMN retired_at    timestamptz NULL,
  ADD COLUMN retired_by    uuid        NULL,
  ADD COLUMN retire_reason text        NULL CHECK (retire_reason IS NULL OR char_length(retire_reason) BETWEEN 1 AND 200),
  ADD CONSTRAINT device_retired CHECK (
    (retired_at IS NULL AND retired_by IS NULL AND retire_reason IS NULL)
    OR (retired_at IS NOT NULL AND retired_by IS NOT NULL AND retire_reason IS NOT NULL AND state = 'removed')
  );

CREATE FUNCTION hub.device_retired_final() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.retired_at IS NOT NULL AND (
       NEW.retired_at IS DISTINCT FROM OLD.retired_at
    OR NEW.retired_by IS DISTINCT FROM OLD.retired_by
    OR NEW.retire_reason IS DISTINCT FROM OLD.retire_reason
    OR NEW.state <> 'removed') THEN
    RAISE EXCEPTION 'a retired device stays retired' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION hub.device_retired_final() FROM PUBLIC;
CREATE TRIGGER device_retired_final BEFORE UPDATE ON hub.device
  FOR EACH ROW EXECUTE FUNCTION hub.device_retired_final();
ALTER TABLE hub.device ENABLE ALWAYS TRIGGER device_retired_final;
