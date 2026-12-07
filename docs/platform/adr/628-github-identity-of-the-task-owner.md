# ADR-628: A task acts on GitHub only with an identity of the task or of its owner

Status: Accepted (2026-12-04)

- [KONZEPT](../KONZEPT.md): [E-62](../KONZEPT.md#e-62), [A15](../KONZEPT.md#a-15), [Idee 37](../KONZEPT.md#k-idee-37)
- Deviates from DESIGN.md: no
- Summary: The human whose GitHub identities a `github.*` step may use (H of ADR-078 section 2) is the task owner, no longer the person who gave the instruction of the turn. A personal GitHub record opens only for its owner's tasks; a task's or session's choice of another person's own account is refused before anything reaches GitHub, counted and alerted; the hub refuses such a choice and such a registration as well. Amends ADR-070 and ADR-078 section 2 for GitHub; the instructing person is still required (`NO_ACTOR`) and still named as `triggered_by`.

The owner, 2026-12-04 ([E-62](../KONZEPT.md#e-62)): "Eine Sitzung benutzt nur die GitHub-Identität ihrer Aufgabe oder ihres Eigentümers, nie die
einer anderen Person. Fehlt die richtige, bricht der Schritt mit klarer Meldung ab." (Numbered after its pull request,
`adr/README.md`.)

## Context

ADR-070 (HOT-14) made the person whose instruction started a turn the **acting user**, and ADR-078 used that person as
the human H whose identities a GitHub step may use. Several people write in one task, and agents of a person may give
instructions to tasks of other people. A task's commits, pull requests and comments then depended on who wrote the
last instruction, not on whose task it is.

## Decision

1. **The identity person is the task owner** (`credentials.acting.identity_user`): the session's `credential_owner`,
   read with every operation row (`operations.records.Operation.owner_id`). Every opening of a personal GitHub record
   (`acting.opened`, `acting.opened_identity`, `acting.cached_version`, `acting.primary_record_id`) uses it; a personal
   record of anybody else never opens (`not_actor`).
2. **An instruction is still needed.** Without an acting user nothing opens (`NO_ACTOR`, unchanged). A session whose
   owner is not known on the device acts with no identity (`identity_forbidden`, `identity.OWNER_UNKNOWN`).
3. **Resolution** (`github.identity.resolve`): the order of ADR-078 section 3 stays; H is the owner. An explicit choice
   (parameter, session, task), the commit's `author`/`committer` and a `subagent.request`'s `github_identity` that name
   another person's personal record are refused with `identity_forbidden` and the existing message
   `identity.FORBIDDEN`, as `identity.usable` refused such a record before; nothing falls through to another identity.
4. **Alarm**: each such refusal of a session's step counts `agent_runner_github_identity_foreign_total` and writes
   `runner.alert github_identity_foreign operation_id= task_id= session_id= source=`; the Grafana rule
   `agent-runner-github-identity-foreign` (critical, no `for`) fires on any increase within 15 minutes. The rounds of
   the branch keeper and the outcome reads act for a task and count as well; only a person's own read on their own
   device (pull request status for that person, `pull_status.Reader.own_read`) is refused without the alarm. These
   rounds and the conflict check of the moved-target rule (`moved_target._github`, which reads with the keeper's
   identity) are never registered at the hub, so H2 does not back them: besides the person of the turn
   (`actor_gone`, ADR-089), the task owner must still write in the session's workgroup
   (`credentials.acting.still_acting`); otherwise the round uses nobody's connection (`owner_gone`).
5. **Hub** (backstop): H2a of the operation registration checks `github_identity` against the task owner, not
   `triggered_by`; `PUT /v1/tasks/{task}/github-identity` requires that the task owner may use the chosen identity, in
   addition to the caller.
6. **Wording**: the speaker line says that GitHub steps act only with an identity of the task or of its owner;
   `NOT_CONNECTED`, `KEY_MISSING`, `NOT_READER` and `FORBIDDEN` name the task owner. Co-author lines keep naming the
   instructing person (attribution only, ADR-113 section 3; the record is read only for login and account ID, its token is
   never used or handed out).

## Consequences

- A member who works in another person's task acts with that owner's identity or a company account the owner may use;
  without one the step stops with the message and the owner is asked to connect (KOR-25 waits for the owner,
  `for_user`).
- Operations held before the update carry pre-check data resolved for the instructing person; their executor opens
  only the owner's records, so such data no longer opens and the step fails instead of acting.
- A task or child-session choice stored before the update that names the own account of a person who is not the task
  owner stays stored: every GitHub step of that task is refused with `FORBIDDEN` and raises the alarm until the owner
  chooses another identity or Automatic on the task page (`test_owner_identity.py`, the task choice case).
- Tests: `tests/platform/runner/github/test_owner_identity.py`, `tests/platform/hub/operations/test_github_identity.py`,
  `tests/platform/hub/github/test_tasks.py`; the alert rule's promtool test in
  `deploy/monitoring/alerting/agent-platform.test.yaml`.
