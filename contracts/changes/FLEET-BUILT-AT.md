# FLEET-BUILT-AT – the platform overview names when it was built

Additive change (ADR-027 section 3).
03-api.md section 4.11, ADR-1191 section 7.

- `api/platform-fleet.response.json`: the optional `built_at` of the answer, the hub time the answer was built for, and
  the optional `outdated`, true when that build began more than 5 seconds ago.
- The hub builds the answer outside the request in a beat of at most one build per second, never two at once, on a
  connection of its own (`agent_hub.platform.routes`), and every reader gets the newest answer built at once: no request
  waits for a build, so every request stays within 100 ms (ADR-1191).
  A change committed to the database is in the answer after at most two beats.
- What a platform operator changes through the hub - the pause of a device, its class and its retirement - is read
  with each request, with the right, and laid over the answer: whoever made the change sees it in the very next answer.
- An answer older than 5 seconds says so (`outdated`) and the hub logs it; a build that fails is logged with its cause
  and the answer built before stays, its age visible.
- An older hub sends neither field; the web client and the agent tool do not show them yet, so nothing else changes.
- Operational data only: one time and one flag.
