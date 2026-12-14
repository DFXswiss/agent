# CFP-01 – decisions

Package: sessions of agent.dfx.swiss deploy web apps to Cloudflare Pages through the platform
([ADR-524](../adr/524-cloudflare-pages-deployments-by-the-platform.md)).

Later change ([ADR-636](../adr/636-the-agent-acts-as-the-agent-of-its-task.md), [KONZEPT E-72](../KONZEPT.md#e-72)
): decision 3 drops its third condition, "in a turn the owner instructed".
The agent acts as the agent of its task,
so every turn of the owner's task in a released workgroup uses the Pages token, as it uses the debug sign-in (DBG-01
decision 2).
The order's own words name a task and a workgroup, not a person; the release and the project list stay
the owner's consent.

1. **The device uploads, the VM compiles.**
   The devices are macOS hosts without Node, and the token must not reach a
   VM.
   The Functions are compiled in the work VM (`wrangler pages functions build --outfile`, no token), the device
   uploads with Cloudflare's Direct Upload in Python.
   The bundle from the VM is byte for byte what `wrangler pages
   deploy` would upload.
2. **BLAKE3 in plain Python.**
   Cloudflare keys assets by BLAKE3; the runner has no such library and gets no new
   dependency for one hash.
   The reference algorithm is about 100 lines, tested against the official vectors; the
   module `blake3` is used when installed.
3. **Only the owner's own instructions** ("Ausliefern darf nur eine Aufgabe in einer freigegebenen Workgroup"): read
   as ADR-110 decision 2 - a task of the owner, in a workgroup the owner released, in a turn the owner instructed.
   Tasks
   of other people would need the hub's release mirror of ADR-099 §3; that is left to a later order.
4. **The project list lives in the sealed record.**
   "Projekte nur aus einer Liste, die der Owner pflegt": the owner
   names the projects with `--project` when storing the token; the device reads the list with the token.
   No hub
   setting, no new route.
5. **Class `merge`.**
   A deployment to production is a release, not development work: only the merge lane and sessions
   without a profile may deploy.
6. **No new runner table for the way back.**
   The previous production deployment is read from Cloudflare before each
   deployment and named in the result and the audit row; `cloudflare.pages_rollback` takes it.
   Cloudflare keeps the
   history itself.
7. **A failed smoke test is no failed operation.**
   The deployment exists either way; the answer says what the real
   address served, and the session decides on the rollback.
8. **No retry once the create request left the device.**
   A retryable failure before `POST .../deployments` is retried
   by the pipeline; once that request is sent, a lost answer may hide a deployment Cloudflare made, and a retry would
   deploy twice and name the first one as the way back - so it fails and says to check the deployments (a connection
   that was never made and a `429` stay retryable).
   The rollback request follows the same rule.
   A successful answer
   without a readable deployment counts as lost, and so does a runner that stopped while the operation ran: the
   pipeline ends it `timeout` without a retry and with the same advice (`pipeline.INTERRUPTED_ACTIONS`).
9. **The smoke test does not trust the site.**
   The deployed site is the session's: the device follows a redirect only
   to `https` on the same host, reads a bounded body and ends each try after a deadline, so a site cannot point the
   device at its own network or keep it busy.
10. **Migration number.**
    The hub's series is gapless (ADR-386, the loader of ADR-504 until the switch); a new
    migration takes the next free number of the series when the branch is brought up to date with develop, so the
    kind's migration is `0090_cloudflare_pages_credential` (develop ends at `0089_invite_creator_ended`) rather than the
    0079 named in the order.
    The runner needs no migration.
11. **One check for released credentials.**
    `dfx.debug` and the Pages operations ask the same question: may the task
    owner's sealed, released credential serve this operation in this workgroup?
    `agent_runner.credentials.released`
    answers it once (`open_released`, with the kind's own refusal texts) and passes a message of the outside service
    on without secrets (`scrubbed`); `dfxdebug.access` and `cfpages.access` keep only their own rules.
12. **`agents.md`.**
    The guide (`src/agent_platform/guide.md`, served as `/agents.md`, ADR-492) and the harness rules
    describe the credential and both operations.
