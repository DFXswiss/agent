# FLEET-BUILT-AT – the platform overview names when it was built

Additive change (ADR-027 section 3).
03-api.md section 4.11, ADR-1191 sections 4 and 7.

- `api/platform-fleet.response.json`: the optional `built_at` of the answer, the hub time the answer was built for, and
  the optional `outdated`, true when that time is more than 5 seconds before the request.
- The hub builds the answer outside the request and stores it in the database (`hub.fleet_answer`, migration
  `20261226085904_fleet_answer`); a request reads the stored answer with the right in one statement and never waits for
  a build, so every request stays within 100 ms (ADR-1191) and shows what the database holds
  (`agent_hub.platform.fleet_store`).
- A platform admin's read asks for the next build; without a reader the hub builds nothing.
  The builds of every hub process begin at most once a second and never two at once (a session advisory lock of the
  database).
  A change committed to the database is in the answer once a build that began after it is stored: after at most two
  builds.
- While no answer was ever stored (the first read of a new database), the read answers `503 unavailable` with
  `Retry-After: 1` and has asked for the first build.
- What a platform operator changes through the hub - the pause of a device, its class and its retirement - is read
  with each request, with the right, and laid over the answer: whoever made the change sees it in the very next answer.
- An answer older than 5 seconds says so (`outdated`) and the hub logs it once; a build that fails is logged with its
  cause and the answer stored before stays, its age visible.
- An older hub sends neither field; the web client and the agent tool do not show them yet, so nothing else changes.
- Operational data only: one time and one flag.
