# ADR-4749: An agent with full access is never restricted compared with its person

Status: Accepted (2026-12-31), on the owner's order of that day (rule [E-106](../KONZEPT.md#e-106)).
It sharpens [ADR-056](056-delegated-agent-access.md) section 4 and rule [E-49](../KONZEPT.md#e-49), and amends every ADR that lets the platform treat such an agent differently from its person without an entry of section 4.

- [KONZEPT](../KONZEPT.md): [E-106](../KONZEPT.md#e-106), [E-49](../KONZEPT.md#e-49), [E-91](../KONZEPT.md#e-91), [E-102](../KONZEPT.md#e-102)
- Deviates from DESIGN.md: no
- Summary: Whatever a person may do on the platform, their agent with full access does with the same effect, follow-up effects included; the only exceptions are the ones of section 4, and only the owner adds one.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The page that connects an agent tells the person that the agent gets full access and can do everything they can.
  Rule [E-49](../KONZEPT.md#e-49) has asked for the same effect since 2026-12-01.
- A connected agent saved the settings of a workgroup for its person, and the command answered that it had succeeded.
  The hub stored the settings event but refused the merge rules that belong to it, because `agent_hub.mergepolicy.constraints` took them only from an event a user had signed.
  From then on every merge of the workgroup stopped, and only the person's browser could repair it.
  Pull request #4743 repairs that one place.
- Nothing had noticed it.
  The [parity matrix](../agent-parity.md) and its test compare whether a command exists, not what it achieves.
- E-49 also let any written note in the concept or the specification justify a difference, so exceptions could grow without a decision of the owner.

## Decision

### 1. The rule

1. A person who connected an agent with full access gave it everything they may do themselves.
   The platform never refuses, limits, delays or silently ignores an action of that agent that the person may do with the same rights.
2. That an agent asks is never by itself a reason for a refusal or for another result.
3. The same action has the same effect, and that includes what follows from it.
   What the hub accepts, keeps and applies later counts from the agent wherever it counts from the person: an event, a record, a setting.
4. A person is never sent to the web page, to a click or to another manual step for something they asked their agent to do.
5. A command never reports success when a part of its effect was refused.
   It names the refused part and its reason.

### 2. Limits

- An agent never gets more than its person has, and never the rights of another person.
- A session or a subagent that was not given full access keeps its own limits ([E-72](../KONZEPT.md#e-72)).
  The hosted orchestrator is no such session: [E-91](../KONZEPT.md#e-91) makes it equal to a connected agent.
  What its own session runs in its virtual machine is no action of its person on the platform ([ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) section 2).
- An agent the person revoked or replaced has no access any more, and what it signed counts only as [ADR-082](082-agent-own-identity.md) section 9 says.
- Attribution stays: the audit names the agent and the person.
  Showing that an agent acted is no restriction.
- What a program cannot do at all, such as switching on the notifications of one browser, is no restriction either.
- The rule permits nobody to go around a refusal that is still built.

### 3. What proves it

Parity is measured by the effect.
Two guards are part of the same pull request:

- `tests/platform/hub/agents/test_agent_person_parity_routes.py` covers every writing route of the hub.
  It runs the same action through the real routes once as the person and once as their connected agent with full access, and requires the same outcome with its follow-up effects.
  A new route fails until it has its case.
- A second guard fails when a command answers success although a part of its effect was refused.

The [inventory](../agent-parity-inventory/README.md) lists every place where the platform tells an agent from its person, with a verdict for each.
A restriction it calls unintended is a defect until its repair, never a precedent.

### 4. The deliberate exceptions

This is the one complete list.
An exception holds only for the case it names.
**Nobody adds one without the owner's explicit decision that names the case**, and a review treats a restriction that is not listed as a merge blocker.
This decision removes and weakens none of them.

Most of them are the steps of `agents.scope.ORCHESTRATOR_EXCEPTIONS`, marked "step confirmation" below.
While the feature `step_confirmation` is on, an agent of an account with a passkey takes such a step after the person confirmed exactly that request with a fresh passkey gesture ([ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) section 5).
The owner's decision of 2026-12-17 ([ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md)) keeps approvals, releases with a key approval and the account's security with the person.
Point 2 of [E-91](../KONZEPT.md#e-91) (2026-12-19) asks the same confirmation of both kinds of agent.
That this covers a locally connected agent was concluded from E-91 by the session that built it, not decided by the owner step by step.

#### X1: creating a passkey or an approval key

- Blocks: `POST /v1/passkeys/register/begin` and `/finish`, `POST /v1/me/recovery/begin`, `POST /v1/me/approval-passkeys/register/begin` and `/finish`.
- Set by: [ADR-056](056-delegated-agent-access.md) section 4 (2026-11-23), [E-55](../KONZEPT.md#e-55) with [ADR-563](563-one-account-model.md) section 10.5 (2026-12-04); for approval keys [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) section 5 (2026-12-15).
- Protects: the key lies in the person's authenticator, so its use proves the person.
- Without it: an agent could register a software key as the person's and give every confirmation below itself.

#### X2: connecting a further agent or making a session a main orchestrator

- Blocks: `POST /v1/me/agents`, `POST /v1/sessions/{session}/orchestrator`, `POST /v1/agent-pairings/{pairing_id}/orchestrator-handover` and the first start of the hosted orchestrator, for an account with a passkey.
- Set by: idea 34 with [ADR-056](056-delegated-agent-access.md) section 4a (2026-11-23), [ADR-082](082-agent-own-identity.md) section 6.4 (2026-11-24), [ADR-563](563-one-account-model.md) section 10.4 (2026-12-04).
- Protects: the account against a takeover, because each new agent gets full access.
- Without it: a stolen agent key could add agents that outlive its own revocation.

#### X3: the other steps of the account's security (step confirmation)

- Blocks without the confirmation: removing a passkey or an approval key, revoking agents, replacing a sealed key bundle, rotating the credential key, and confirming an organization (`org catch-up --trust`).
  A new recovery code belongs here as well: it seals the person's identity, which an agent with an identity of its own does not hold, so `recovery new` opens the person's page.
- Set by: [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3 (2026-12-17), [E-91](../KONZEPT.md#e-91) point 2 (2026-12-19), [ADR-082](082-agent-own-identity.md) section 9.1 for the organization.
- Protects: the person's access to their own account and the keys of their credentials.
- Without it: a stolen or misled agent could lock the person out or have their credential key sealed to foreign devices.

#### X4: giving the person's confirmation

- Blocks: `POST /v1/me/step-confirmations/{confirmation_id}/confirm`.
- Set by: [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) section 5 (2026-12-19).
- Protects: every exception that rests on a step confirmation.
- Without it: an agent would confirm its own request, and the confirmation would mean nothing.

#### X5: held messages, mails and sessions of the vault (step confirmation)

- Blocks without the confirmation: the decision about a held message, mail or session, and the settings that say whether the person confirms each one (`PUT /v1/vault/items/{id}/confirmations/{operation}`, `/vm/sessions/{session}`, `/vm`, `/send`, `PUT /v1/mailboxes/{id}/write`).
- Set by: [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md) decisions 8 and 9 (2026-12-10), [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3 (2026-12-17).
- Protects: a confirmation the person switched on themselves.
- Without it: the agent whose message is held could release it or switch the holding off.

#### X6: approving a production release

- Blocks: `POST /v1/workgroups/{wg}/release-approvals`.
  The canary task of the release exists only after such an approval; the hub then takes it from the person's agent as well.
- Set by: [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) (2026-12-17), [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 4, confirmed in its section 16 (2026-12-28).
- Protects: what production runs is decided by a person with an allowlisted key.
- Without it: an agent could put a commit into production alone.

#### X7: approving a production deploy and registering its target (step confirmation)

- Blocks without the confirmation: `POST /v1/deploy-targets/{id}/signatures` and `POST /v1/workgroups/{wg}/deploy-targets`; the command `deploy sign` also asks the person on a terminal.
- Set by: [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) sections 3, 4 and 10 (2026-12-12 and 2026-12-15), [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3 (2026-12-17).
- Protects: the approvals of a deploy and the keys that may give them.
- Without it: an agent that reaches the person's key file could approve a deploy unseen.

#### X8: merging into a production branch

- Blocks: an agent's merge of `staging` into `main`, or into the default branch of a repository without `develop`.
  By text alone, without a check of the hub, it also keeps with the person a merge grant into a release branch, the freeze and the end of a person's hold.
- Set by: [E-60](../KONZEPT.md#e-60), supplements of 2026-12-21, 2026-12-22 and 2026-12-27, [E-91](../KONZEPT.md#e-91) point 4 (2026-12-26), [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md).
- Protects: the last step before production, and a stop a person set.
- Without it: an agent with a release grant of its person could merge into `main`.

#### X9: the person's own act on GitHub (step confirmation)

- Blocks without the confirmation: `POST /v1/orgs/{org}/person-acts`; the person's browser signs the act, never the agent.
- Set by: [E-102](../KONZEPT.md#e-102), [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) point 9 and [ADR-3819](3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md) (2026-12-28).
- Protects: a write in the person's name that passes over the platform's conditions.
- Without it: an agent could merge past a failed check or a missing review with the person's GitHub account.

#### X10: answering a check for humans

- Blocks: a click into such a check (`subscriptions check --click`), and the one-time pass of the web page's screen button (`POST /v1/vnc/{request}/passes`).
  Since 2026-12-27 the agent opens the screen for its person itself, and that the person answers is a rule for the agent.
- Set by: [E-39](../KONZEPT.md#e-39) (2026-11-26, changed on 2026-12-27), [ADR-106](106-vnc-when-a-human-is-needed.md) sections 3a and 3b (2026-12-26 and 2026-12-27).
- Protects: the platform never answers a check that asks for a human with a program.
- Without it: accounts at a provider could be closed for automated answers.

#### X11: the organization's KAS login and the hosted orchestrator

- Blocks: every route of `/v1/orgs/{org}/kas` for an agent paired to a session, the hosted orchestrator included, and its rotation of the organization's key while that login is stored.
  A locally connected agent is not affected, apart from U4 below.
- Set by: the owner's order of 2026-12-23, [ADR-418](418-subscription-mailboxes-from-kas.md), "Never to a session".
- Protects: a password that opens every mailbox of the organization at its provider.
- Without it: the password could reach a virtual machine that also works on foreign content.

#### X12: a process profile of the platform's own programs

- Blocks: the device request `process.profile` of an agent.
- Set by: [ADR-465](465-operator-profiles.md) decision 2 (2026-12-02).
- Protects: a look into the processes of other people's sessions, which only an operator in person takes.
- Without it: an operator's agent could take such a profile.

### 5. Restrictions without a decision of the owner

These are built and written down, but no decision of the owner that names the case was found.
They are no exceptions under section 4 and no precedent.
This decision leaves the code as it is; each one is either repaired or becomes an entry of section 4 by the owner's decision.

- **U1, starting the reviews of a release.**
  `POST /v1/tasks` with `release_review` refuses every agent ([pull-request-records.md](../pull-request-records.md), "How a release is recorded").
  The written reason is that no session orders its own review, which does not speak about an agent with full access.
- **U2, acting as support.**
  Only a support person themselves opens a workgroup released to support; [ADR-096](096-support-release.md) section 6 (2026-11-25) leaves the case open for the owner.
- **U3, showing a value of the personal vault.**
  The agent tool never prints one ([ADR-101](101-agent-vault.md) decision 5); the agent uses the item without seeing it.
- **U4, showing the password of the organization's KAS login.**
  The audit route of the reveal refuses every agent, also a connected one of an admin ([ADR-418](418-subscription-mailboxes-from-kas.md), "The password and the reveal").
- **U5, making an admin through the hosted orchestrator.**
  It needs the step confirmation, a connected agent does not ([ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3, 2026-12-26); [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) records it as the decision of a review.
- **U6, a task or pull request another orchestrator leads.**
  An agent that declared a name is refused `led_by_other`, while the person in the web is not ([ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md)).
  It can take the lead over itself, without the person.
- **U7, the actor of an automation rule.**
  A rule takes the change of an agent for the change of nobody, so a condition on a person and an action on the actor do nothing, and nobody is told ([ADR-906](906-work-management.md)).
  The written reason speaks about the agent of a task.
- **U8, the consents of a new provider account.**
  The runner drops the consents in an agent's request and only its log says so ([ADR-100](100-parallel-subscription-logins.md) section 5).
- **U9, the messages of the linked Telegram account.**
  They reach the hosted orchestrator and no locally connected agent ([ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) section 1).

## Consequences

- A difference that is not in section 4 is a defect, whatever an older text says.
  A written note no longer justifies one.
- A row `n/a` of the parity matrix needs an entry of section 4, or the reason why no program can do it.
- A pull request that adds a writing route adds its case to the guard of section 3.
- An ADR written before this one stays as a record of its time; `adr/README.md` names this amendment.

## Alternatives considered

- **Repairing only the place that failed:** rejected, because the matrix would not have noticed the next one either.
- **Keeping written notes as a justification:** rejected, because that is how restrictions grew without a decision.
- **Dropping the exceptions as well:** rejected, because each protects the account, production or another decision of the owner; only the owner lifts one.
