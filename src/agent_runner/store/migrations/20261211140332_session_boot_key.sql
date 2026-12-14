-- 20261211140332_session_boot_key: The public boot key the guest of a session reported at its newest start or resume (ADR-538 section 3, step P3)
-- requires: 0001_runner
--
-- `runner.session.boot_key`: the public X25519 key the guest named in its answer to the session's newest start or
-- resume (`POST /v1/sessions` -> `boot_key`, 43 base64url characters; `agent_runner.sessions.bootkey`). The guest
-- draws the key pair in the memory of its control process at each of its starts; the runner holds only this public
-- key and opens nothing with it. NULL: the guest reported none (a golden before the guest change
-- `ADR-538-P3-boot-key`, whose session keeps the former path, ADR-538 section 4), or the answer is not there yet.
ALTER TABLE runner.session
    ADD COLUMN boot_key text NULL CHECK (boot_key ~ '^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$');
