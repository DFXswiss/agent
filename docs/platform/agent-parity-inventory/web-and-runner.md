# Agent parity inventory: web client and runner

This page lists every place found in the web client, the runner and the guest that treats an agent differently from its person.
It is read from the code at commit `1d6cc9537c88efc8e22259d0ece5739630b45909`; no test and no program was run for it.

The rule it is measured against:

- An agent that a person gave full access is never refused, limited, delayed or silently ignored where the person may act with the same rights.
- That the requester is an agent is never by itself a reason for a refusal or a different result.
- A person is never sent to a page, a click or another manual step for something their agent was asked to do.
- An agent never has more rights than its person, a session without full access keeps its limits, and attribution stays.

Every place has exactly one verdict:

| Verdict | Meaning |
| --- | --- |
| `unintended` | A difference no written decision ever named; a repair is stated |
| `kept for the person today, to be opened` | An older decision, superseded by ADR-4749, keeps the step for the person; the entry names the group that opens it |
| `impossible for a program` | A third party asks for a human |
| `not full access` | A limit of a platform session of a task or of a revoked agent, not of the person's connected agent |
| `attribution` | Only shows who acted |
| `equal` | Looks like a difference and is none |

Paths are relative to the repository root.
The numbers U1 to U3 and E1 to E17 name the rows of the two lists at the end.

## Web client

### Places that depend on who signed or acted

Unintended:

- U1: `web/src/core/org/orgname.ts:70` (`selectOwnNames`) took only names the person signed; **repaired** by #4749.
- U2: `web/src/core/tasks/send.ts:384` (`wrapCredentialKey`) took only key wraps the person signed; **repaired** by #4749.
- U3: `web/src/core/wg-settings/settings.ts:462` (`publishConstraints`) hid the refusal of the merge constraints; **repaired** by #4743.

Named by an older decision (the entries at the end give each its verdict):

- E1: automation rules, `web/src/core/work/automation.ts:217` and `web/src/ui/screens/automation/words.ts:160`.
- E2: records a revoked or replaced agent signed, `web/src/core/github/connection.ts:129` and `web/src/core/github/wrapper-keys.ts:23`.
- E3: credential-key epochs of a former agent, `web/src/core/credentials/records.ts:771` and `web/src/core/credentials/rotation.ts:304`.
- E4: an organization joined through an agent that is revoked since, `web/src/core/credentials/orgkas.ts:125` and `web/src/core/credentials/rotation.ts:49`.
- E5: a stored mail provider login of an organization signed by a revoked agent, `web/src/core/credentials/orgkeys.ts:114`.
- E6: the order of agent generations in the membership log, `web/src/core/log/verify.ts:157`.
- E7: the confirmation of a step with the person's passkey, `web/src/core/account/stepConfirmations.ts`.
- E8: the approval of a production release, `web/src/ui/release/CanaryStep.tsx:70` and the text `sign.no_grant` in `release.en.json:126`.
- E9: the merge of a release into `main`, texts in `pulls.en.json:417`, `pulls.en.json:530` and `errors.en.json:480`.
- E10: the check for humans of a provider's sign-in, text `verify.about` in `login-check.en.json:4`.

Limits of a session, verdict `not full access`:

- `web/src/core/i18n/lazy/records.en.json:161`: sessions drop no to-do; the route of the person has no check for an agent of the person.
- `web/src/core/i18n/lazy/acts.en.json:99`: the reason `mode_needs_instruction` is given to an agent that acts as a session.
  Its text says that no agent does this, which is wider than the refusal.
- `web/src/core/i18n/errors.en.json:494` to `:505`: a session switches a working mode on only with an instruction it can cite.
- `web/src/core/i18n/lazy/wg-settings.en.json:113`: a Mac booking that a session's own operation created ends with that operation.
  A booking made by a member, or by the member's agent through the same route, is cancelled like any other (`src/agent_hub/macbooking/store.py:436`).

Equal:

- `web/src/core/log/events.ts:257`, `:275`, `:338`, `:449`: an agent is judged by the rule and the rights of its person.
- `web/src/core/tasks/views.ts:341` and `web/src/core/query/filters.ts:74`: the owner of a saved view or filter is the person behind the author.
- `web/src/core/tasks/directory.ts:138`: a display name the person's agent signed is the person's name.
- `web/src/core/records/sealed.ts:432`: the author of a to-do's text must be the one the hub recorded, a person or an agent.
- `web/src/core/deploy/targets.ts:245` and `web/src/core/vault/items.ts:404`: every writer counts, agents included.
- `web/src/core/direct/messages.ts:233`: a direct message is accepted from the person or an agent acting for them.
- `web/src/core/jobs/catch-up.ts:72`: the credential key is read from a wrap of the person or of an active agent.
- `web/src/core/wg-settings/settings.ts:326`: the newest verified settings count whoever signed them.
- `web/src/ui/task-tabs/chat/PromptQueue.tsx:47`, `:99`, `:136`: the author is the person also for a prompt their agent sent, so they can withdraw it.
- `web/src/ui/chat-items/waiting/WaitingCard.tsx:70`: the addressee is a person.
- `web/src/ui/merges/MergeRequestSection.tsx:620`: the hub stores the person also for a merge their agent requested (`src/agent_hub/merging/routes.py:207`).
- `web/src/ui/screens/community/Messages.tsx:58`: the comparison only styles the message.
  The hub lets a person and their agent delete each other's messages (`src/agent_hub/community/store.py:371`).
- `web/src/core/work/worklogs.ts:364`: compares persons.
- `web/src/core/i18n/lazy/wg-settings.en.json:31`: the hub carries out merges for persons and agents alike.

Attribution, in one line: the chat and queue marks for a prompt sent through an agent, the task and merge histories, the audit view, the monitoring lists and the agent label in the community.

### Refusals and errors that disappear

A write whose failure the person never saw.
Each is repaired: the first by #4743, the others by #4749.
A failed step now stands with its reason and "Try again" where the action was taken, or above the page (`core/store/slices/followups.ts`, `ui/followups/FailedStep.tsx`, `ui/shell/FollowUps.tsx`).

| Place | Write | What the person saw |
| --- | --- | --- |
| `web/src/core/wg-settings/settings.ts:474` | Merge constraints of a workgroup | "Saved" |
| `web/src/core/tasks/send.ts:411`, `:416` | Credential key for a new device | Nothing; both callers ignored `false` |
| `web/src/core/pulls/involvement.ts:549` | Record that a task was asked to work on a pull request | Nothing; `pulls/fix.ts:24` ignored `false` |
| `web/src/ui/screens/members/InviteSection.tsx:85` | Name of an invitation | The invitation without its name |
| `web/src/ui/screens/members/AdmitSection.tsx:112` | Closing settled invitations | Nothing; they stayed open |
| `web/src/ui/personacts/PersonActs.tsx:176` | Naming the person's GitHub account to the hub | Nothing |
| `web/src/ui/shell/layout.tsx:137` | The same naming at the start of the app | Nothing |

Found by the guard `web/tests/core/swallowed.test.ts` beyond the first reading:

- `web/src/core/work/worklogs.ts:201` `logWork`: a refused note of a work log is answered as `noted: false` and not thrown.
  The form tells the person and keeps the typed note, so it can be saved again.
  - Verdict: `equal`.

A write that a later run repeats, so that a failure is hidden only for a time:

- `web/src/core/org/orgname.ts:216`, `web/src/core/account/own-name.ts:83`, `web/src/core/org/device-names.ts:154`, `web/src/ui/shell/layout.tsx:130`: automatic names, tried again at the next opening.
- `web/src/core/credentials/rotation.ts:383`: further GitHub accounts after a key rotation, left to a job.
- `web/src/core/credentials/rotation.ts:390`: personal vault items after a key rotation, left to a job.
- `web/src/core/github/identities.ts:524`, `:544`, `:559`: a record that cannot be sealed again is skipped (see E2).
- `web/src/core/vault/items.ts:796`: vault items that cannot be sealed again are counted as left.
- `web/src/core/community/engine.ts:551`, `:558`, `:571`, `:572`, `:578`: serving the community key and following changes.
- `web/src/core/push/device.ts:184` to `:316`, `web/src/core/push/open.ts:104`, `:115`, `web/src/ui/push/start.ts:59`: the push subscription of this browser.
- `web/src/ui/screens/notifications/useOpen.ts:18`, `web/src/ui/screens/community/CommunityScreen.tsx:84`, `web/src/ui/screens/messages/ConversationScreen.tsx:302`: read marks.

Other writes whose failure is dropped on purpose or only answered to the caller:

- `web/src/ui/settings/sections/telegram/TelegramLink.tsx:110`: the cancelling of a link request, which expires by itself.
- `web/src/core/account/session.ts:760` and `web/src/ui/settings/sections/passkeys/AddPasskey.tsx:76`: the end of the previous session.
- `web/src/core/account/register.ts:83`: the withdrawal of a registration, answered as `false` to its caller.
- `web/src/ui/prf-missing/device.ts:59`: the upload of a passkey slot.

Caught, but the person sees the state:

- `web/src/ui/release/useReleaseFlow.ts:405` and `web/src/ui/screens/deploy/DeployApprovalScreen.tsx:253`: the approval is kept for sending again.
- `web/src/ui/screens/members/AdmitSection.tsx:108`: a name that failed is reported.
- `web/src/core/github/release.ts:145`: a release that could not be moved has its own error.

The other `catch` places that were read turn a failed read, a parse or a local browser store into `null` or nothing.

### Actions made of several requests

| Action | Requests | Place |
| --- | --- | --- |
| Save workgroup settings | Event, merge constraints | `core/wg-settings/settings.ts:427`, `:470` |
| Start a task with a first device | Log, key wrap, task | `core/tasks/send.ts:504`, `:409`, `:573` |
| Assign a device | Log batch, credential key wrap | `core/org/devices.ts:663` |
| Invite with a name | Invitation, name | `ui/screens/members/InviteSection.tsx:78`, `:85` |
| Admit a member | Log, name, settled invitations | `ui/screens/members/AdmitSection.tsx:106` |
| Make a GitHub account the primary one | Release off, primary, release on | `core/github/release.ts:145` |
| Revoke an agent | Revocation, log clean-up, key rotation | `core/agents/revoke.ts:18`, `core/jobs/agents.ts` |
| Rotate the credential key | Rotation, further accounts, vault items | `core/credentials/rotation.ts:376` |
| Send a prompt with mentions | Prompt, mentions | `core/work/watchers.ts:187` |
| Take an automation offer | Agent start, answer | `ui/screens/task/work/AutomationField.tsx:467` |
| Order a conflict repair | Prompt, involvement record | `core/pulls/fix.ts:22` |
| Create a ticket | Task, then fields and links | `core/tasks/tickets.ts:280`, `core/tasks/links.ts:166` |
| Log work with a note | Work log, note | `core/work/worklogs.ts:201`, `:207` |
| Store an organization's mail provider login | Key rotation, record | `core/credentials/orgkeys.ts:294`, `orgkas.ts:341` |
| Pair an agent | Pairing, log, handover | `core/agents/pairing.ts:259`, `orchestrator.ts:232` |
| Approve a release | Signature, approval, canary task | `core/release/releaseApproval.ts:459` |
| Join an organization | Acceptance, own key wraps, name | `core/jobs/self-wraps.ts:124` |
| Add a passkey, make a recovery code | Begin, finish, key slot | `core/account/passkeys.ts:117` |

The paths of this table are relative to `web/src`.
Renaming an organization is one request with two events (`core/org/orgname.ts:145`).

## Runner

The guest and `src/agent_core` are included.

Unintended: none found.

Named by an older decision (the entries at the end give each its verdict):

- E1 has its decision on the hub; the runner holds no part of it.
- E2: `src/agent_runner/credentials/cache.py:945` and `src/agent_runner/credentials/identities.py:176`.
- E3: `src/agent_runner/reconcile/wraps.py:117` (`former_agent`).
- E4: `src/agent_runner/crypto/log/wraps.py:90` (`anchored`).
- E6: `src/agent_runner/crypto/log/verify.py:134` (`_add_agent`).
- E8: `src/agent_runner/github/release_review.py:275`.
- E10: `src/agent_runner/login/requests.py:372`.
- E11: `src/agent_runner/github/person_act.py:268`.
- E12: `src/agent_runner/login/requests.py:594`.
- E13: `src/agent_runner/profiling/requests.py:73`.
- E14: `src/agent_guest/profiles.py:94` and `src/agent_guest/control_routes/hooks.py:171`.
- E15: `src/agent_runner/catchup/plan.py:107` and `src/agent_runner/requests/service.py:581`.
- E16: `src/agent_runner/telegram/agentinbox.py` (`recipients`) and `src/agent_runner/telegram/outbox.py`.
- E17: `src/agent_core/app.py:779` and `:1169`.

Limits of a session, verdict `not full access`:

- `src/agent_runner/operations/executors.py:225` (`drop_todo`): a session drops no to-do.
- `src/agent_runner/modes/quote.py:35`: a session cites the instruction that switches a mode on.
  The instruction counts alike when the person's agent sent it, because its author is resolved to the person.
- `src/agent_runner/github/ready_target.py:128` and `src/agent_runner/github/automerge.py:699`: a session does not end a draft hold of a person.
- `src/agent_runner/credentials/acting.py`: a session uses the task owner's GitHub account only while the owner released it.
- `src/agent_guest/profiles.py:142`: a session is refused an operation its rights profile does not contain.

Equal:

- `src/agent_runner/crypto/log/events.py:342` and `:302`: an agent is judged by the rule and the rights of its person.
- `src/agent_runner/crypto/log/verify.py:614`: every entry of a person is open to their agent, `trust` included.
- `src/agent_runner/crypto/log/wraps.py:115`: an active agent reads the credential key like its person.
- `src/agent_runner/requests/service.py:574` and `:597`: a request of an active agent is taken for its person, also as an administrator.
- `src/agent_runner/vnc/requests.py:229`: a screen opens for the person and for their agent; only the log line names which one.
- `src/agent_runner/hostbridge/answer.py:161`: an answer of the owner or of an agent of the owner is taken.
- `src/agent_runner/operations/consumers.py:44`: settings are kept whoever signed them, with the right checked before.
- `src/agent_runner/vaultuse/item.py:165` and `:176`: items of the person and of their agent open.
- `src/agent_runner/prompts/consumers.py:69`: the author of a prompt is the person behind the signature.
- `src/agent_runner/orgs/book.py:408` and `:416`: these ask for a person's membership.
- `src/agent_runner/contexts/restore.py:971`: the author is a device.
- `src/agent_runner/github/requests.py` and `src/agent_runner/sync/ws.py`: they only register and announce request kinds.
- `src/agent_runner/sync/codes.py:33`, `:78`: a list of error codes, `confirmation_required` and `mode_needs_instruction` among them.
- `src/agent_runner/queries/tools/list_members.py:63`: agents are left out of the member list, because an agent is no member of its own.
- `src/agent_runner/orchestrator/gate.py` and `src/agent_runner/sessions/lifetime.py`: they keep the hosted orchestrator running and refuse it nothing.
  The gate holds a prompt back only until the orchestrator's tools are there, whoever sent it.

Attribution, in one line: the sender line of a prompt in `src/agent_runner/prompts/speaker.py` and the actor kept for the audit in `src/agent_runner/credentials/acting.py`.

## Unintended restrictions

All three are repaired; the entries describe the code before the repair.

### U1: names an agent set do not name the private organization

- Place: `web/src/core/org/orgname.ts:79`.
- Difference: a display name counts only when the person signed it, while `web/src/core/tasks/directory.ts:138` also accepts the person's agent.
- Effect: after the agent sets the person's name, the private organization and its default workgroup keep the old name or follow an older one.
- **Repaired** by #4749: `selectOwnNames` also takes a name an active, not revoked agent of the person signed (`writesFor` in `web/src/core/github/wrapper-keys.ts`).

### U2: a new device does not get a credential key the agent rotated

- Place: `web/src/core/tasks/send.ts:396`, called at `web/src/core/tasks/send.ts:520` and `web/src/core/org/devices.ts:665`.
- Difference: only a key wrap signed by the person counts, and it is checked only with the person's key.
- Effect: after the agent rotated the credential key, the new device gets an older key or none until the catch-up job runs, and nobody is told.
- **Repaired** by #4749: `wrapCredentialKey` uses `handOwnKey` of `web/src/core/jobs/catch-up.ts`, which accepts the key an active agent wrapped, and a failure is shown with "Try again".

### U3: a refusal of the merge constraints was shown as saved

- Place: `web/src/core/wg-settings/settings.ts:474`, called at `:434`; the screen is `web/src/ui/screens/wg-settings/WgSettingsScreen.tsx:144`.
- Difference: the function returned `false` for every error and the save ignored it.
- Effect: the settings were shown as saved while the hub had no current constraints, so finished pull requests waited.
- **Repaired** by #4743: `saveSettings` answers with the publication and the reason of a refusal, the settings page shows the state the hub keeps, and `publishNewest` publishes again without a new save.

## Steps kept for the person today, and protections that stay

Each entry has its own verdict: a step `kept for the person today, to be opened` is a defect of [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, and the others restrict no active agent with full access against its person.
"Decision" names the older decision, "Protects" and "Without it" the reason it gave.

### E1: a change by an agent has no person as its actor in an automation rule

- Verdict: `kept for the person today, to be opened`, group D (D14); **repaired** by #4749 at the hub (`automation/engine.py`), and the web client's words say so.
- Blocked before: a condition that asks for a person is false for an agent's change, and an action that names the actor does nothing.
- Decision: [ADR-906](../adr/906-work-management.md), section on rules, with [E-72](../KONZEPT.md#e-72) and [ADR-636](../adr/636-the-agent-acts-as-the-agent-of-its-task.md).
- Protects: a rule from taking the work of agents for the act of a person.
- Without it: a rule for changes by persons would also run for changes by their agents.

### E2: a record signed by a revoked or replaced agent is not accepted

- Verdict: `not full access`: only a revoked or replaced agent is concerned.
- Blocks: reading and sealing again a credential, mailbox, account or vault record until an active agent or the person signs it again.
- Decision: [ADR-082](../adr/082-agent-own-identity.md) sections 9.5 and 9.14, for company accounts with [ADR-681](../adr/681-github-app-company-identity.md).
- Protects: the person's records from the holder of a revoked key.
- Without it: a revoked key could still place records that count as the person's.
- An active agent is accepted at every one of these places.

### E3: a former agent introduces no new credential key

- Verdict: `not full access`: only a revoked or replaced agent is concerned.
- Blocks: a key epoch known only from a former agent, and sealing under an epoch while a needed log is missing or blocked.
- Decision: [ADR-082](../adr/082-agent-own-identity.md) section 9.15.
- Protects: new secrets from being sealed under a key a revoked agent chose.
- Without it: a revoked agent could name the key of the next record.

### E4: an organization joined through a revoked agent waits for a confirmation

- Verdict: `not full access`: only a revoked or replaced agent is concerned.
- Blocks: the devices of that organization from reading the person's credential key until the person or an active agent confirms it.
- Decision: [ADR-082](../adr/082-agent-own-identity.md) section 9.1 and [ADR-432](../adr/432-any-number-of-orchestrators.md).
- Protects: the person's credentials from an organization that only a revoked key joined.
- Without it: a stolen agent key could give an organization's devices access that outlives its revocation.

### E5: an organization's mail provider login signed by a revoked agent is not accepted

- Verdict: `not full access`: only a revoked or replaced agent is concerned.
- Blocks: a stored login a revoked agent signed; one of a former administrator opens only under the newest key (`web/src/core/credentials/orgkas.ts:213`).
- Decision: [ADR-418](../adr/418-subscription-mailboxes-from-kas.md) as amended on 2026-12-23.
- Protects: the mailboxes of the organization.
- Without it: the holder of a revoked key could place the login that others use.
- An active agent of an administrator is accepted like the administrator.

### E6: an agent adds itself only above every earlier agent of its person

- Verdict: `not full access`: only a revoked or replaced agent is concerned.
- Blocks: an older agent from adding itself to a log again; the person can add it.
- Decision: [ADR-082](../adr/082-agent-own-identity.md) section 9.1 and [ADR-432](../adr/432-any-number-of-orchestrators.md).
- Protects: the person from the return of an agent they replaced.
- Without it: a replaced agent could put itself back.

### E7: steps that protect the account need the person's passkey

- Verdict: `kept for the person today, to be opened`, group A and B (ADR-4749 names each step).
- Blocks: an agent's step on passkeys, pairing, revocation, key rotation and the like until the person confirms exactly that request.
- Decision: [ADR-1750](../adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) gap G1, [ADR-1528](../adr/1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3 and [E-55](../KONZEPT.md#e-55).
- Protects: the account from being taken over with an agent's key.
- Without it: an agent's key alone could change who may sign in.

### E8: only a person approves a production release

- Verdict: `kept for the person today, to be opened`, group B (B1).
- Blocks: an approval, its signature and its review by an agent, a session or the hosted orchestrator.
- Decision: [ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) and [ADR-849](../adr/849-deploy-approval-by-link-confirmed-with-a-passkey.md).
- Protects: production.
- Without it: a release could reach production without a person's passkey over its exact content.

### E9: only a person merges a release into `main`

- Verdict: `equal`: it is a working rule on who merges, and the hub refuses only an agent that acts as a session; the approval of a release is E8.
- Blocks: the merge of `staging` into `main` by an agent; an agent merges a release into `staging` with a release grant.
- Decision: [ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) and [ADR-1433](../adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md).
- Protects: the branch production runs from.
- Without it: an agent could order a production merge.

### E10: only a person answers a check for humans

- Verdict: `impossible for a program`: the provider asks for a human, ADR-4749 section 6.
- That the runner drops the click without telling the agent is the platform's own defect, to be opened by group D (D15).
- Blocks: a click an agent sends into a provider's check; the runner ignores it and writes `click_refused` to its log.
- Decision: [E-39](../KONZEPT.md#e-39) and [ADR-100](../adr/100-parallel-subscription-logins.md) section 4.
- Protects: the account at the provider, which asks for a human.
- Without it: an agent would answer a check made to keep programs out.

### E11: an act with the person's own GitHub account is signed by the person

- Verdict: `kept for the person today, to be opened`, group C (C1).
- Blocks: a merge, Ready, approval, closing, reopening, re-run or workflow start that an agent signed itself.
- What stays possible: the agent asks for the act, the person confirms it, and the person's browser signs it.
- Decision: [ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md) decision 9, [ADR-3819](../adr/3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md) and [ADR-1750](../adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md), gap G1.
- Protects: the person's GitHub account from acts they did not confirm.
- Without it: an agent's key alone could merge past the platform's conditions in the person's name.

### E12: only a person declares the consents of a new provider account

- Verdict: `equal` for an agent with full access since [ADR-5431](../adr/5431-a-device-serves-the-consents-and-the-process-profile-of-an-agent-with-full-access.md) (group D, D10); `not full access` for every other agent.
- Blocks: the consents in a request of an agent whose full access the device's own verified log does not prove; they are dropped and the runner's log says so (`consents_ignored`).
- Decision: [ADR-100](../adr/100-parallel-subscription-logins.md) section 5 and [ADR-1892](../adr/1892-subscriptions-owned-by-an-organization.md), as amended by ADR-5431.
- Protects: the person from a declaration that neither they nor their agent with full access made.
- Without it: a session could accept a provider's terms for the person.

### E13: only a person takes a profile of a platform process

- Verdict: `equal` for an operator's agent with full access since [ADR-5431](../adr/5431-a-device-serves-the-consents-and-the-process-profile-of-an-agent-with-full-access.md) (group D, D11); `not full access` for every other agent.
- Blocks: the request `process.profile` of an agent whose full access the device's own verified log does not prove; it ends `forbidden`.
- Decision: [ADR-465](../adr/465-operator-profiles.md) decision 2, as amended by ADR-5431.
- Protects: the processes of the platform from a capture started by a session.
- Without it: a session of an operator could sample these processes.

### E14: the hosted orchestrator's own session writes no files

- Verdict: `not full access`: the limit is on what its own session runs in its virtual machine, not on an action of its person on the platform.
- Blocks: file tools that write, questions and most platform tools inside the session of the hosted orchestrator.
- What stays possible: the commands of its person through its own tools, but for those ADR-1528 section 3 keeps with the person.
- Local agent: it works on the person's computer, where the platform sets no such limit.
- Decision: [ADR-320](../adr/320-hosted-orchestrator.md) section 3, [ADR-912](../adr/912-orchestrator-reads-code-and-web-pages.md) and [ADR-2807](../adr/2807-both-orchestrators-of-a-user-have-the-same-mission.md).
- Protects: the division between the orchestrator, which gives out work, and the sessions that do it.
- Without it: the orchestrator would write code in its own session.

### E15: a revoked agent gets no keys and no answers

- Verdict: `not full access`: only a revoked or replaced agent is concerned.
- Blocks: key wraps for a revoked agent, and its device requests, which end `key_unknown`.
- Decision: [ADR-082](../adr/082-agent-own-identity.md) sections 9.1 and 9.12.
- Protects: the person from an agent they disconnected.
- Without it: a revocation would not end the access.

### E16: Telegram messages reach the hosted orchestrator and the local agent with full access

- Verdict: `equal`, group D (D12), opened by [ADR-5556](../adr/5556-an-agent-with-full-access-receives-and-sends-the-messages-of-the-linked-telegram-account.md).
- Blocks: nothing for a local agent with full access that the device's own verified log proves; an agent of a session, a subagent, another person's agent and a revoked agent receive and send nothing.
- What stays possible: `telegram inbox` and `telegram send` of the tool; the hosted orchestrator's hand-over and mirror are as they were.
- Open work: the content of a voice message, a picture or a file is not carried to the local agent yet; its entry names the kind and the caption.
- Decision: [ADR-706](../adr/706-telegram-channel-of-the-hosted-orchestrator.md) section 1, as amended by ADR-4749 and ADR-5556.
- Protects: the messages from everybody but the person's own agents: they are sealed to the agent's key, and the hub carries what it cannot open.

### E17: an agent's own device gives no assignment in the older core

- Verdict: `not full access`: it concerns agents of the older core, not connected agents.
- Blocks: `POST /api/assignments` and the reply to an assignment with the token of a device paired to an agent's login; both end `403`.
- What it concerns: agents of the team file of `src/agent_core`, not the agents connected to the platform.
- Decision: [DESIGN.md](../../../DESIGN.md) sections 2, 17 and 25.5.
- Protects: the rule that a human owner issues an assignment.
- Without it: an agent could assign work in the name of its owner.

## Limits of this inventory

- The places were found by searching the code and reading the hits, not by running the programs.
- What the hub decides behind a request is not judged here, except where a row names a file of the hub.
- The agent tool was not compared with the actions of several requests.
