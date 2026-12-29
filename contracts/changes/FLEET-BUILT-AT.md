# FLEET-BUILT-AT – the platform overview names when it was built

Additive change (ADR-027 section 3).
03-api.md section 4.11, ADR-1191 sections 4 and 7.

- `api/platform-fleet.response.json`: the optional `built_at` of the answer, the hub time the answer was built for, and
  the optional `outdated`, true when that time is more than 5 seconds before the request.
- The hub builds the answer outside the request and stores it in the database (`hub.fleet_answer`, migration
  `20261226085904_fleet_answer`); a request reads the stored answer with the right in one statement and never waits for
  a build, so every request stays within 100 ms (ADR-1191) and shows what the database holds
  (`agent_hub.platform.fleet_store`).
- The same build stores the index of the answer's rows with it (`pages`, migration
  `20261227124027_fleet_answer_pages`), so a request for a page of a list reads its rows alone (LISTS-ADMIN.md).
- A hub that runs its jobs builds the answer once when it starts serving, outside every request: the answer is stored
  before the first reader comes, and the answer of an earlier release is replaced.
- A platform admin's read asks for the next build and keeps the answer current for 20 seconds after it: a new build
  begins once the newest build of any hub process is 3 seconds old by the database's clock.
  A reader who polls every 15 seconds therefore gets an answer built at most 3 seconds and one build before the request,
  never `outdated`; after that span without a reader the hub builds nothing.
  The builds of every hub process begin at most once a second and never two at once (a session advisory lock of the
  database).
  A change committed to the database is in the answer once a build that began after it is stored: after at most two
  builds.
- While no answer was ever stored (a new database before its first build), the read answers `503 unavailable` with
  `Retry-After: 1` and has asked for the first build.
- The first read after a pause in reading gets the answer stored last, `outdated` with its old `built_at`, and asks for
  a build at once: a read about a second later gets the current answer.
- What a platform operator changes through the hub - the pause of a device, its class and its retirement - the hub lays
  over the stored answer before it answers the change, with every number it moves (`moved`, migration
  `20261229201500_fleet_answer_moved`): whoever made the change sees it in the very next answer, and no request counts
  it (KONZEPT E-101).
  The pause and the reopening of a release and a certification or decertification in the platform log are laid over it in
  the same way after their commit.
- A change that is not laid over the answer (the hub failed after it was stored, or a device got its class with its
  first hardware name) stays successful, and no read shows the values from before it: a read compares the listed devices
  with the answer in its one statement, and what shows such a device or a number it moves answers `503 unavailable` with
  `Retry-After: 1` until the next build, which the read asked for, has the change.
  Every other part answers on: `part=orgs` and `part=vms` are held back only for a device that was removed.
- An answer older than 5 seconds says so (`outdated`) and the hub logs it once; a build that fails is logged with its
  cause and the answer stored before stays, its age visible.
- An older hub sends neither field, and the clients then show neither.
  The agent tool (`agent-platform platform fleet`) prints both as the hub sends them; while the answer is `outdated`, or
  the hub answers `503 unavailable` with `Retry-After`, it reads again after a second, at most five times, and then
  prints the last answer with its `outdated` (or fails with the hub's refusal).
- Operational data only: one time and one flag.
