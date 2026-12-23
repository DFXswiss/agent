# ADR-628: A task acts on GitHub only with an identity of the task or of its owner

Status: Accepted (2026-12-04); amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05,
[E-72](../KONZEPT.md#e-72)): decision 2 no longer holds - a turn without an acting user (typed text, prompts of several
people) acts with the task owner's identities like every turn of the task (`NO_ACTOR` and `not_actor` are gone, the
reasons are `no_owner` and `not_owner`) -, and the owner's own records act only where the owner released them to the
workgroup and while the owner still writes in it (checked at every operation, not only when the session starts, so the
last sentence of the Consequences no longer holds); the rounds of decision 4 need the owner alone
(`credentials.acting.writing_owner`, skip `owner_gone`)
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper of decision 4 and its reads (`github.keeper`) are gone; the conflict watch and the outcome reads keep the rule, and so did the moved-target check, with the identity the keeper used, until ADR-1316 P9b moved it to the hub.

- [KONZEPT](../KONZEPT.md): [E-64](../KONZEPT.md#e-64), [A15](../KONZEPT.md#a-15), [Idee 37](../KONZEPT.md#k-idee-37)
- Deviates from DESIGN.md: no
- Summary: The human whose GitHub identities a `github.*` step may use (H of ADR-078 section 2) is the task owner, no longer the person who gave the instruction of the turn.
  A personal GitHub record opens only for its owner's tasks; a task's or session's choice of another person's own account is refused before anything reaches GitHub, counted and alerted; the hub refuses such a choice and such a registration as well.
  Amends ADR-070 and ADR-078 section 2 for GitHub; the instructing person is still required (`NO_ACTOR`) and still named as `triggered_by`.

The owner, 2026-12-04 ([E-64](../KONZEPT.md#e-64)): "Eine Sitzung benutzt nur die GitHub-Identität ihrer Aufgabe oder ihres Eigentümers, nie die
einer anderen Person.
Fehlt die richtige, bricht der Schritt mit klarer Meldung ab."
(Numbered after its pull request,
`adr/README.md`.)

## Context

ADR-070 (HOT-14) made the person whose instruction started a turn the **acting user**, and ADR-078 used that person as
the human H whose identities a GitHub step may use.
Several people write in one task, and agents of a person may give
instructions to tasks of other people.
A task's commits, pull requests and comments then depended on who wrote the
last instruction, not on whose task it is.

## Decision

1. **The identity person is the task owner** (`credentials.acting.identity_user`): the session's `credential_owner`,
   read with every operation row (`operations.records.Operation.owner_id`).
   Every opening of a personal GitHub record
   (`acting.opened`, `acting.opened_identity`, `acting.cached_version`, `acting.primary_record_id`) uses it; a personal
   record of anybody else never opens (`not_actor`).
2. **An instruction is still needed.**
   Without an acting user nothing opens (`NO_ACTOR`, unchanged).
   A session whose
   owner is not known on the device acts with no identity (`identity_forbidden`, `identity.OWNER_UNKNOWN`).
3. **Resolution** (`github.identity.resolve`): the order of ADR-078 section 3 stays; H is the owner.
   An explicit choice
   (parameter, session, task), the commit's `author`/`committer` and a `subagent.request`'s `github_identity` that name
   another person's personal record are refused with `identity_forbidden` and the existing message
   `identity.FORBIDDEN`, as `identity.usable` refused such a record before; nothing falls through to another identity.
4. **Alarm**: each such refusal of a session's step counts `agent_runner_github_identity_foreign_total` and writes
   `runner.alert github_identity_foreign operation_id= task_id= session_id= source=`; the Grafana rule
   `agent-runner-github-identity-foreign` (critical, no `for`) fires on any increase within 15 minutes.
   The rounds of
   the branch keeper and the outcome reads act for a task and count as well; only a person's own read on their own
   device (pull request status for that person, `pull_status.Reader.own_read`) is refused without the alarm.
   Superseded in part by ADR-1316 (2026-12-15, work packages P1 and P2): `pull_status`, the repository overview and
   their stand-in `Reader` are removed, and the state of a pull request is the hub's row (ADR-1137); the path of a
   person's own read (`own_read`, refused without the alarm) was removed with its last producer, so every refusal
   raises the alarm.
   These
   rounds are never registered at the hub, so H2 does not back them (the conflict check of the moved-target rule,
   `moved_target._github`, read with the keeper's identity until ADR-1316 P9b; the hub runs that check now from its
   own pull request state, `agent_hub.movedtarget`): besides the person of the turn
   (`actor_gone`, ADR-089), the task owner must still write in the session's workgroup
   (`credentials.acting.still_acting`); otherwise the round uses nobody's connection (`owner_gone`).
5. **Hub** (backstop): H2a of the operation registration checks `github_identity` against the task owner, not
   `triggered_by`; `PUT /v1/tasks/{task}/github-identity` requires that the task owner may use the chosen identity, in
   addition to the caller.
6. **Wording**: the speaker line says that GitHub steps act only with an identity of the task or of its owner;
   `NOT_CONNECTED`, `KEY_MISSING`, `NOT_READER` and `FORBIDDEN` name the task owner.
   Co-author lines keep naming the
   instructing person (attribution only, ADR-113 section 3; the record is read only for login and account ID, its token is
   never used or handed out).

## Consequences

- A member who works in another person's task acts with that owner's identity or a company account the owner may use;
  without one the step stops with the message and the owner is asked to connect (KOR-25 waits for the owner,
  `for_user`).
- Operations held before the update carry pre-check data resolved for the instructing person; their executor opens
  only the owner's records, so such data no longer opens and the step fails instead of acting.
- A task choice stored before the update that names the own account of a person who is not the task owner stays
  stored: every GitHub step of that task is refused with `FORBIDDEN` and raises the alarm until a writer of the task
  chooses another identity or Automatic on the task page (`test_owner_identity.py`, the task choice case; any writer
  may clear the choice, `tests/platform/hub/github/test_tasks.py`).
- A child session's choice of that kind is not repaired on the task page: the session's choice comes before the
  task's (`identity.resolve`), no endpoint changes it, and children inherit it
  (`agent_hub.operations.children`).
  Such a child and every descendant that inherited the choice stay refused and
  alarmed until they end; until then a step of theirs acts only with an explicit `github_identity` of the operation
  that the task owner may use.
  A descendant whose `subagent.request` names its own `github_identity` does not inherit
  the stale choice.
- The pre-checks of a registered operation read GitHub with the owner's identity before the registration (the
  repository, the account, a pull request, a tree; `operations.pipeline` step 1), so H2 does not back them either.
  They only read; every write happens in an executor after H2.
  Unlike the rounds of decision 4 they do not check
  that the owner still writes in the workgroup: the device checks the owner only when a main session starts, and only
  for explicit access to the workgroup (`sessions.service._owner_member`); a child session takes its parent's owner.
- A pull request that another person's account opened before the update is kept and read with the owner's identity
  from now on (`github.keeper`, `contexts.outcomes`).
  While the owner has no connection or no access to that
  repository, its outcome read stays unread (`identity_github_not_connected`, `github_not_found`) and is tried again;
  the repair is that the owner connects GitHub or gets access to the repository.
- **Open, a decision of the owner:** the device takes the session's owner from the hub's device state
  (`sessions.desired`, `runner.session.credential_owner`) and checks that this person has explicit access to the
  workgroup, not that this person is the signed author of the task.
  A hub that names another such member as the owner
  makes a writer's instruction act with that member's GitHub identity; before this decision a personal record opened
  only for the verified author of the turn's signed prompt.
  The same owner already decides the model credentials of
  the session.
  The repair would be to verify the owner on the device against the signed `task.meta` author, as the
  agent tool derives it (`agent_platform.waiting`); `spec/04-crypto.md` names this in the row "Active hub".
- Tests: `tests/platform/runner/github/test_owner_identity.py`, `tests/platform/hub/operations/test_github_identity.py`,
  `tests/platform/hub/github/test_tasks.py`; the alert rule's promtool test in
  `deploy/monitoring/alerting/agent-platform.test.yaml`.
