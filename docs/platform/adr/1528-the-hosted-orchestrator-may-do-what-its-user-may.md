# ADR-1528: The hosted orchestrator may do what its user may

Status: Accepted (2026-12-17); replaces the limit of [ADR-320](320-hosted-orchestrator.md) section 3 (writes only to capture tasks and manage sessions) and the pause-only rule of [ADR-940](940-monitor-mode.md) section 7.
It amends [ADR-098](098-working-modes.md) section 3, [ADR-695](695-auto-merge-per-task-and-pull-request.md) section 1, [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) sections 3, 7 and 8, [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) and [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 4 for the hosted orchestrator.

- [KONZEPT](../KONZEPT.md): [E-49](../KONZEPT.md#e-49), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: The user's hosted orchestrator does everything its user may do on agent.dfx.swiss, for the user, with the user's rights and audited as made by its agent.
  Only the steps that need the person's passkey, guard the account's security or are the person's approvals stay with the person, each named below with its reason.

(Numbered after its pull request, `adr/README.md`.)

Target set by [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) (2026-12-19, [KONZEPT E-91](../KONZEPT.md#e-91)): full parity with the user's locally connected agents.
Every step sections 2 to 4 keep from the hosted orchestrator while a locally connected agent of the same user takes it is an implementation gap of ADR-1750 section 4, not a permanent exception; it is closed by the same requirement on both sides, never by dropping a personal confirmation or a hardware-backed proof.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): section 3, and every other sentence here that keeps a step for the person, is superseded; the hosted orchestrator takes these steps like its person.
[ADR-5003](5003-the-steps-on-agents-sign-in-and-keys-are-open-to-the-full-access-agent.md) opened the first of them: revoking an agent, removing a passkey, rotating the credential key, the owner's confirmations and their settings, confirming an organization and making an admin.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, groups A to D).

## Owner decision of 2026-12-17

The orchestrator told the owner that it could not mark two pull requests and their tasks as urgent.
The owner's words, verbatim: "bitte diese beiden pr und deren task als hoch dringend klassifizieren", then "dann fix das!".
The owner widened the order the same evening, verbatim: "du musst dowas zwingend können, grundsätzlich musst du alles können was ich kann".
The decision text for this ADR, one sentence per line:

- The hosted orchestrator gets parity with its user: every action the user can do on the platform, in the web or with the agent tool, it can do for that user.
- It acts with the user's rights and is audited as made by its agent.
- The allow-list becomes a mirror of the user's rights instead of a fixed short list.
- Only what must stay with a person is kept from it: the steps that need the user's passkey (approvals, releases to production with a key approval, account security), each named with its reason.

## Context

- ADR-320 section 3 (the owner's decision of 2026-12-01) limited the hosted orchestrator to capturing tasks and managing other sessions, in three places: the agent tool's allow-list `relay.SESSION_ALLOWED`, the hub's `agents.scope.ORCHESTRATION_WRITES` and the runner relay's copy of it (`agent_runner.orchestrator.scope`).
- ADR-1517 section 4 then opened `pr show` and `pr list` there, two reads.
- So it could not set a task's urgency (`task edit`), find the task of a pull request (`pr show`, `pr list`), switch a working mode on (`mode_needs_instruction`), ignore a repository, read members or change anything else a person changes in the web.
- Every agent of a user already has every route its user has (ADR-056 section 4); the hosted orchestrator's agent was the one exception.
- The hub already writes every request of an agent with its agent's ID into the audit (`audit.chain.ACTING_AGENT`).
- The runner logic inventory already marked the runner's copy of the rule for removal (MI-21): the hub judges every relayed request anyway, and a device decides nothing (E-76).

## Decision

### 1. The hub

- The gate admits the hosted orchestrator's agent on every route it admits every other agent of the user on, apart from `agents.scope.ORCHESTRATOR_EXCEPTIONS` (section 3).
- The handlers check the user's rights as for every agent: a task the user may not read is `404`, a write the user may not make is `403`, as for the user.
- Every request is audited with the agent (`agent_id` of the audit row) for the user (`actor_id`).
- The routes that keep a step from a session ask `modes.choice.session_agent`, which is false for the hosted orchestrator: it switches a working mode on for its user (recorded `tool`, chosen by the user), sets a pull request's auto-merge, sets and ends a merge order where its user is an admin, and switches auto-fix.
- The agent of a session that is not the hosted orchestrator keeps the rule of ADR-098 section 3 (`mode_needs_instruction`).
- The monitor route takes every field from it, as from its user (ADR-940 section 7 limited it to pause and resume).

### 2. The runner and the agent tool

- The runner relays every request of the orchestrator's session to the hub unchanged and keeps no copy of the rule (`agent_runner.orchestrator.scope` is removed).
- The agent tool's allow-list becomes the deny-list `relay.SESSION_REFUSED`: every command runs in a session but those it names, each with its reason.
- The deny-list holds for every agent tool in session mode: the hosted orchestrator and a main orchestrator made from a session (ADR-082 section 6).
  The hub still judges the latter as a session wherever section 1 names `session_agent` (a working mode, auto-merge, a merge order, auto-fix); only the hosted orchestrator acts there for its user.
- Every command with an option that writes or reads a path stays refused (`PATH_OPTIONS`), because the tool runs as the guest's account that holds the agent's keys.
  Since [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) gap G2 such an option takes a file the MCP call carries or returns instead of a path (`relay.STAGED_INPUTS`, `relay.STAGED_OUTPUTS`); a path stays refused.
- An option before the first command word other than `--help`, `-h` and `--version` is refused, so the deny-list cannot be passed by a shifted command line.

### 3. What stays with the person

The hub refuses the routes of these steps to every agent paired to a platform session - the hosted orchestrator and a main orchestrator made from a session (`ORCHESTRATOR_EXCEPTIONS`, `agents.scope.session_paired`, or a handler's own check where one exists) -, so the tool's generic `api` in a session reaches none of them either, and the tool refuses their commands.
A step that has no hub route of its own (an option of a command) is refused by the tool only, as each item says:

- Adding a passkey or an approval key of the release to production (`passkey add`, the approval passkeys): a WebAuthn ceremony of the person's authenticator.
  So is every approval of a release, since 2026-12-26 also with a passkey the person signs in with (ADR-849 section 5).
- Removing a passkey or an approval key: the account's security and the key approval of a release to production stay with the person.
- Confirming or revoking an agent of the account (`agents confirm`, `agents revoke`): the account's security.
- A new recovery code, a sealed key bundle or a rotation of the credential key (`recovery new`, `credentials rotate`): the account's security.
- The owner's confirmation or decision of a held message or mail (`vault confirm`, `vault decide`), and of a session that uses a vault item: an approval of the person.
- Setting whether the owner confirms each message, mail or session (`vault send`, `vault vm`, `mailbox write`): switching the person's approval off is the person's.
- Making a session a main orchestrator and its handover: the person's passkey approval (ADR-082 section 6.4).
- The person's confirmation of an organization (`org catch-up --trust`, ADR-082 section 9.1): the user's credential key is wrapped to that organization's devices after it, so it is the account's security.
  The hub cannot tell it apart by its route (an ordinary `POST /v1/orgs/{org}/log`), so the log route refuses a batch with a `trust` entry to every agent paired to a session (`agent_hub.orgs.append.trust_entry`), and the tool refuses the option (`relay.LOCAL_OPTIONS`); `org catch-up` without `--trust` runs.
- A new admin of an organization (`org invite --role admin`, `org admit --role admin`, `member role` to `admin`; since 2026-12-26): an admin has every right in the organization and reads its key, so the person decides it.
  The hub reads it from the entry (`agent_hub.orgs.appoint`): an agent paired to a session appends an `invite` or `admit` with the role `admin`, or a `role` change to it, only with the person's step confirmation of exactly that request (ADR-1750 gap G1, `orgs.routes.admin_gate`), on the invitation route and the log route alike.
  The person sees that the request makes an admin and, except for an invitation, of which account; one confirmation decides one admin.
  Where no confirmation is possible - another session's agent, an account without a passkey, the feature `step_confirmation` off - it is `403 forbidden` with reason `human_only`, and the identity routes of an agent take no such entry at all.
  A browser session and a local agent make an admin as before; members, roles below and removals are unchanged.
- The person's steps of a subscription login (`relay.LOCAL_OPTIONS`): the viewer of a check for humans on the person's own computer (`subscriptions add --vnc`, `subscriptions login --vnc`; ADR-106 section 3b), a person's click into that check (`subscriptions check --click`; E-39) and replacing the mailbox passwords at the provider (`subscriptions mailbox --from-kas`);
  the commands run without these options.
- The bridge of the person's own laptop (`host on`, `off`, `release`, `confirm`, `allow`, `revoke`): only the agent tool on that laptop (ADR-904 section 4).
  Its routes are no entry of `ORCHESTRATOR_EXCEPTIONS`: their handler already refuses every agent paired to a session (`hostbridge.service.require_personal`, `403 forbidden` `personal_agent_only`), and that one check stays; `host confirm`, `allow` and `revoke` have no hub route and are refused by the tool only.
- The automatic rotation of the credential key that the agent tool's upkeep starts before a writing command, when one is owed, is refused in a session as well (`POST /v1/me/credentials/rotate`): the rotation waits for the person's own client.

The tool also refuses the commands that act on the computer the tool runs on, which in a session is the guest's account that holds the agent's keys.
They are pairing, registering and recovering an agent, the login program's login and service, a program login, a Telegram sign-in, a mailbox sign-in and terminal windows.
They are also writing the personal rules into this computer's configuration (`rules sync`) and the options of `github connect` that read this computer's GitHub login or a key file (`--from-gh`, `--private-key`).
They are also the MCP server and its installation, the community key server, making this computer a device or removing it, writing a device's profile files here (`device profile`), opening a screen in the viewer of this computer (`vnc`, ADR-106 section 3b) and the guest's own command for a Telegram text.
The release of production itself has no tool yet (CONTRIBUTING.md, one valid approval from an allowlisted key); when it gets one, its approval is a step of the person and joins these exceptions.

### 4. What does not change

- The platform's operations of the orchestrator's session (`profiles.model.ORCHESTRATOR_OPERATIONS`) stay as ADR-320 and ADR-912 set them: it does no work itself (no GitHub writes, work VMs, tests or code), it captures that work as tasks.
  Changed by [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md): it has the coordinating GitHub writes of its mission; work VMs, tests, code and reviews stay with tasks.
- A user's hosted orchestrator stays one per user (ADR-763), its profile stays locked (`hosted.locked`), and its subscriptions stay those of its user's organizations.

## Consequences

- The orchestrator sets the urgency, status, assignee, topic, title, description, labels and fields of a task with `task edit`, finds the task of a pull request with `pr show` and `pr list`, switches `auto_merge` on with `task mode on`, ignores a repository with `repo ignore add` and reads members and workgroups, all on its user's word.
- The guide and the session rules tell it to do these steps itself instead of telling its user to click.
- Every such step is in the audit as made by the orchestrator's agent for its user.
- A runner on an older version still filters the orchestrator's writes until it is updated; the hub needs nothing of the runner for this, so the runner version does not change.
