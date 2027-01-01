# ADR-763: Exactly one hosted orchestrator per user, always the same one at /orchestrator

Status: Accepted (2026-12-07, decision of the owner).
Supersedes [ADR-432](432-any-number-of-orchestrators.md) §7
("Several hosted orchestrators") and restores "exactly one per user" of [ADR-320](320-hosted-orchestrator.md) §1 for
the orchestrator the platform hosts.
ADR-432 §1-§6 and §8-§9 (any number of orchestrators of a person, added
`alongside`, revoked only explicitly) stay as they are.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): the hosted orchestrator is no longer approved by the person's browser alone; an active agent with full access starts it as well.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, A3).

- [KONZEPT](../KONZEPT.md): [Idee 34](../KONZEPT.md#k-idee-34), [E-63](../KONZEPT.md#e-63)
- Deviates from DESIGN.md: no
- Summary: The page `/orchestrator` always leads to the user's one hosted orchestrator and creates it in the background on first use; the hub refuses a second one for the same user (`409 orchestrator_unavailable`, reason `exists`, serialised by the user's lock), the page and the agent tool get it or create it;
  closing it ends its session while the task stays the user's hosted orchestrator, and the next opening reopens it; since migration `0097_hosted_orchestrator_one_per_user` a unique index on `hub.hosted_orchestrator_task (user_id)` holds the rule in the database as well, and that migration stops the deploy instead of choosing rows when a user has several;
  a second one can only be a row of a rollout that the table of 0053 alone names, and nothing of it is closed or deleted automatically

## Context

The owner, verbatim (2026-12-07), about the page `https://agent.dfx.swiss/orchestrator`, which said "Deine
Orchestratoren auf der Plattform.
Jeder ist eine eigene Aufgabe in deiner privaten Organisation; du kannst mehrere
gleichzeitig haben." above the button "Neuer Orchestrator" and a list:

> das ist falsch. das system darf mehrere gleichzeitig haben ja das stimmt, aber auf
> https://agent.dfx.swiss/orchestrator soll es immer derselbe sein. es gibt pro nutzer nur einen einzigen hostet
> https://agent.dfx.swiss/orchestrator orchestrator.

What allowed several hosted orchestrators until now: ADR-432 §7 (built after the owner's E-63 "Es soll beliebig viele
Orchestratoen geben", which named every orchestrator of a person) - migration `0088_hosted_orchestrator_tasks` (one row
per task instead of one per user), `agent_hub.agents.hosted.check_new` without the refusal of a second one,
`GET /v1/me/orchestrator` with the list `orchestrators` and the numbers, and the page with "New orchestrator", "Open"
and "Close" (`web/src/ui/screens/orchestrator/OrchestratorScreen.tsx`, `web/src/core/agents/hosted.ts`).

## Decision

### 1. The system keeps any number of orchestrators; the hosted one is exactly one
E-63 and ADR-432 §1-§6 stay: a person has any number of orchestrators at once (local agents paired from computers, a
main orchestrator made by hand from a session, ADR-082 §6), each added next to the others.
Of these, the orchestrator
the platform hosts behind the menu entry "Orchestrator" is exactly one per user, and it is always the same one.

### 2. The hub refuses a second one
`POST /v1/tasks` with `orchestrator: true` creates the user's hosted orchestrator only while the user has none
(`hosted.check_new`): with one row of the user in `hub.hosted_orchestrator_task` or in the table of 0053 - whatever the
state of its task, also a closed one - the answer is `409 orchestrator_unavailable` with `detail.reason` `exists`.
The
check runs under the user's advisory lock (`store.lock_user`, held to the commit), so of concurrent creations exactly
one commits and every other one sees its row and is refused.
A repetition of the creating request (same `task_id`, same
events) still answers it with `replayed: true`.
Every caller goes through this route - the web page, the agent tool
(`agent-platform api POST /v1/tasks`) and any other client - so the rule holds for all of them.

The database holds the rule as well (§2a): `hub.hosted_orchestrator_task` has a unique index on `user_id` (migration
`0097_hosted_orchestrator_one_per_user`), and `hosted.mark` writes the row with `ON CONFLICT (user_id) DO NOTHING`
and answers a row of the user that is there already - whichever path wrote it - with the same `409
orchestrator_unavailable` (`exists`), writing nothing in either table.
The lock stays: it also covers a row only the
table of 0053 names, and it keeps the refusal ahead of the task's insert.

### 2a. The unique index (added 2026-12-08)
The pull request of this decision left the index as a later step for when every user has at most one row (§4).
Measured read-only on the production hub database `agent_hub` on 2026-12-08 (around 05:00 UTC; migration 0088 is
applied there): 4 rows of 4 users, no user with more than one, so no clean-up was needed.
A hub whose schema is still
before 0088 gets 0088 and 0097 in one run, and 0088 copies one row per user, so the check cannot fail there; only an
environment that ran the hub of ADR-432 §7 before this decision can hold a user with several rows.

Migration `0097_hosted_orchestrator_one_per_user` first counts the users with more than one row and raises its own
`unique_violation` with that number when there is one (the message reaches only the PostgreSQL server log: `agent-hub
migrate` prints no database text).
The run then ends with `failed migrate` and exit code 1, its transaction applies
nothing and the deploy stops, instead of skipping the index or choosing rows itself ([KONZEPT E-66](../KONZEPT.md#e-66); §4 leaves such rows
to the owner).
Only without such a user it creates `hosted_orchestrator_task_one_per_user`.
The index of 0088 on
`(user_id, created_at DESC)` stays.

### 3. `/orchestrator` gets or creates it and opens it
- **`GET /v1/me/orchestrator`**: `orchestrator` names the user's hosted orchestrator, also when its task is closed
  (`status.phase` `closed`), or null while the user has none.
  `orchestrators` keeps its form for the web client of
  ADR-432 §7 during a rollout: the same entry while its task is not closed, else empty; `truncated` is no longer sent;
  `number` is 1 for one created since this decision; an older one keeps its number.
  The route keeps its read audit `read.me.orchestrator`.
- **The page** has no list and no "New orchestrator" any more.
  Opening it runs the start of ADR-320 §1 for the one:
  read it; without one create it (the sealed title "Orchestrator"); a `409 orchestrator_unavailable` (`exists`) of a
  creation that raced with another tab or a retry reads it again and goes on with that one; then follow its status,
  continue it when it is resumable, approve its session in the background (ADR-320 §2) and open its task on "Claude
  Code".
  The texts in German and English say "your orchestrator" in the singular.

### 3a. The page belongs to no organization (owner's order of 2026-12-16)
The owner's words: "wenn ich zum orchestrator wechsle, auf agent.dfx.swiss dann soll dadurch nicht automatisch mein workspace wechseln. mein orchestrator soll workspace übergreifend sein, das bedeutet auch dass ich ihn benutzen kann ohne dass oben rechts auf private orga gewechselt wird".
- `/orchestrator` shows the running orchestrator's task itself, on "Claude Code" unless the address names a tab; it never navigates to `/o/<private org>/t/<task>`.
- Opening and using the page never changes the selected organization: the org switcher, the remembered org and the sections of the active org stay where the user had them.
- While the task is shown, the live channel of the private organization runs without making it active (`AppSession.show`), and the frames of that channel belong to the private organization (`session.liveOrg`); leaving the page runs the active org's channel again.
- A click on a link of the page to the orchestrator's own task stays at `/orchestrator`, and "← Tasks" leads to the start page of the selected organization.
- The parts of the task page (the authors of the chat, its attachments, the links of a browser session, the key links of its texts) work in the task's org (`ui/task-org.ts`), not in the selected one and not in an org of the address.
- An old link `/o/<private org>/t/<task>` to the orchestrator's task, known by its built-in profile `orchestrator`, is redirected to `/orchestrator` with its search and fragment and never makes the private org active.
- While the row of a task of the private org is still loading, the shell runs that org's channel without making it active, so leaving the page for such a task never starts the selected org's stream in between.
- The redirect of an old link names that org in its navigation state (`HostedState`): the shell keeps showing it while `/orchestrator` names it, and the page shows it too once its code is loaded, so the way to the page starts no stream of the selected org either.
- A link of the page to another task, or to another page of an organization (a session, the full list of pull requests), is an explicit click into that organization: it opens at its normal address and makes that organization the selected one, since a page of an organization works with that organization's rights, keys and live channel.

### 4. Users who already have several (the owner decides; none on production, §2a)
Nothing is closed or deleted automatically.
Until the owner decides, the hub names one of them - the newest whose task
is not closed, else the newest (`hosted.THE_ONE_ORDER`) - on the page and in `GET /v1/me/orchestrator`; the others
stay ordinary tasks of the user with the fixed profile `orchestrator`, their sessions and agents unchanged and their
task pages reachable from the task list, and the user can close them there.
Proposal (pull request #763): keep the one
named above, close the task of every other open one with the normal close (its session ends, its agent is revoked,
`session_ended`) and keep all rows.
The unique index this proposal named as a later step is built (§2a, migration
`0097_hosted_orchestrator_one_per_user`): the number of affected users, `SELECT count(*) FROM (SELECT user_id FROM
hub.hosted_orchestrator_task GROUP BY user_id HAVING count(*) > 1) s`, was 0 when measured on production on 2026-12-08 (§2a), and
the index keeps it 0; where it is not 0, the migration stops the deploy until the owner decided.
A user can still have two through a row only the table of 0053 names
(`hosted_rows`, written by hub code before 0088 during a rollout); for them the order above still decides.

### 5. What "close" means for the one
Closing its task (`POST /v1/tasks/{task}/close`, on the task page or by another orchestrator of the person) ends its
current session and revokes its agent (`session_ended`, ADR-432 §4), as before.
The orchestrator itself stays the same
one: the task keeps its row and its fixed profile, `status` `closed` is `resumable`, and the next opening of
`/orchestrator` sends the first prompt again, which reopens the task with a new main session (03-api.md §4.6.3: a
prompt on a closed task reopens it) - the same task, its chat and its title.
The page itself offers no "Close": ending
its session is the task page's "Stop" or "Close".

This replaces ADR-432 §7 "Closing one is closing its task ...
The closed task keeps its row and leaves the list" and
the rule of `agent_hub.agents.hosted.status` before this decision ("`closed`: its task is closed; the page sets up a
new one"); ADR-320 §1a now counts a closed one as `resumable`.

## Consequences
- Hub: `agents/hosted.py` (`check_new`, `mark` with number 1 and `exists` on a conflict of the unique index, `view` of
  the one, `status` of a closed one resumable); migration `0097_hosted_orchestrator_one_per_user` (§2a); the table of
  0053 keeps naming the one for the previous hub code.
- Contracts (`contracts/changes/ADR-763.md`): reason `exists` of `orchestrator_unavailable`; the descriptions of
  `orchestrator` in `POST /v1/tasks` and of `GET /v1/me/orchestrator`; fixture `valid/closed.json`.
- Web: `core/agents/hosted.ts` (get or create, `exists` reads again, a closed one is continued), the page without list,
  texts.
- Agent tool: no command of its own creates a hosted orchestrator; `agent-platform api POST /v1/tasks` with
  `orchestrator: true` gets the hub's refusal (`hub_error` `orchestrator_unavailable`) for a second one, and
  `api GET /v1/me/orchestrator` names the one (`tests/platform/tool/realhub/test_hosted_realhub.py`).
- Rollout: hub first.
  The web client of ADR-432 §7 still shows its list of at most one entry; its "New orchestrator"
  gets the refusal while the user has one.
  A hub before this decision does not name a closed one, so the new web
  client would create one more there; that is why the hub goes first.
