# ADR-4749: An agent with full access is never restricted compared with its person

Status: Accepted (2026-12-31), on the owner's decision of that day (rule [E-107](../KONZEPT.md#e-107)).
There are no exceptions.
It supersedes every earlier decision that keeps a step of the platform for the person against their own agent with full access; section 5 names them.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-49](../KONZEPT.md#e-49), [E-55](../KONZEPT.md#e-55), [E-91](../KONZEPT.md#e-91), [E-102](../KONZEPT.md#e-102)
- Deviates from DESIGN.md: no
- Summary: Whatever a person may do on the platform, their agent with full access does with the same effect, follow-up effects included, and without an exception; the steps still kept for the person are defects, each named with the group that opens it.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The page that connects an agent tells the person that the agent gets full access and can do everything they can.
  Rule [E-49](../KONZEPT.md#e-49) has asked for the same effect since 2026-12-01.
- A connected agent saved the settings of a workgroup for its person, and the command answered that it had succeeded.
  The hub stored the settings event but refused the merge rules that belong to it, because `agent_hub.mergepolicy.constraints` took them only from an event a user had signed.
  From then on every merge of the workgroup stopped, and only the person's browser could repair it.
  Pull request #4743 repaired that one place.
- Nothing had noticed it.
  The [parity matrix](../agent-parity.md) and its test compare whether a command exists, not what it achieves.
- E-49 let a written note in the concept or the specification justify a difference.
  So steps kept for the person grew over many decisions, each with a reason of its own, until the promise of the connecting page no longer held.

## Decision

### 1. The rule

1. An agent to which its person has given full access can do everything on the platform that the person can do.
   The platform never refuses, limits, delays or silently ignores an action of that agent that the person may do.
2. There are no exceptions, and no text creates one.
   A step that only the person can do, while their agent with full access cannot, is a defect and a merge blocker.
3. That an agent asks is never by itself a reason for a refusal or for another result.
4. The same action has the same effect, and that includes what follows from it.
   What the hub accepts, keeps and applies later counts from the agent wherever it counts from the person: an event, a record, a setting.
5. A person is never sent to the web page, to a click or to another manual step for something they asked their agent to do.
6. A command never reports success when a part of its effect was refused.
   It names the refused part and its reason.
7. **The agent's equivalent of a gesture.**
   Where a step is a WebAuthn gesture, an agent cannot make that gesture, so it gets an equivalent of its own.
   The hub, and any device that verifies the approval, accepts the agent's own signature, made with its key under full access.
   A person's passkey or hardware key is never copied or exported, and a gesture is never imitated.
   An agent's act is never recorded as the person's own gesture.

### 2. What stays

None of this restricts an agent against its person.

- **The same rights, never more.**
  The agent has exactly its person's rights, and never those of another person.
  A right the person lacks, the agent lacks.
- **Who has full access.**
  The locally connected agent and, by [E-91](../KONZEPT.md#e-91), the hosted orchestrator of the same person.
  An ordinary task session or a subagent without full access keeps its limits ([E-72](../KONZEPT.md#e-72)).
- **A revoked or replaced agent has no access.**
  The protections of [ADR-082](082-agent-own-identity.md) section 9 against it stay, and so does what [ADR-432](432-any-number-of-orchestrators.md) says of its earlier entries.
- **Attribution.**
  Every act is attributed to the agent and its person in the audit.
- **The person is informed and can end it.**
  They hear of security-relevant acts and can revoke the agent at any time; informing never delays or blocks the act.
- **Being able to is not being told to.**
  The agent acts on its person's order.
  Working rules on when an agent should act, for example who merges into `main`, are not changed by this decision.
- **No way around a built refusal.**
  Until a step of section 4 is opened, its refusal is a defect to repair in the code, not one for an agent to get around.

### 3. What proves it

Parity is measured by the effect.
These guards belong to the same pull request:

- **The hub:** `tests/platform/hub/agents/test_agent_person_parity_routes.py` covers every writing route.
  It runs the same action through the real routes once as the person and once as each of their agents with full access, and requires the same answer and the same rows in every table of the hub, apart from who is named as the author.
  The generic comparison sends one request to every route and looks at the rows after all routes of a method, before the removals too; a case of its own plays the routes whose outcome depends on who signed or wrote something.
  On a route the person is refused in the scene, the comparison shows that the agent is refused alike (`REFUSALS`).
  Only the answers are compared of four routes, because what they keep is about the caller's own key or name: `POST /v1/session/end`, `POST /v1/session/renew`, `DELETE /v1/me/registration` and `POST /v1/me/orchestration/claim`.
  The renewal moves the end of a browser session, and the key of an agent has no end; the claim belongs to one of the person's orchestrators, and a browser holds none.
  Of a case with a step of section 4 only the answers are compared too, until the step is opened.
  A new route fails until it has its entry.
  The guard knows no exception: a step of section 4 is a strict expected failure that names its group, and it turns red when the step is opened, so that the mark goes with the defect.
  Its parts beside it are `route_parity_table.py` (the routes and the kept steps), `route_parity_cases.py`, `route_parity_kept.py` and `route_parity_stage.py`.
- **The list of section 4:** `tests/platform/test_agent_route_parity_table.py` holds the table of the hub's guard to the entries of section 4 without a database, among the light checks.
- **The web client:** `web/tests/core/swallowed.test.ts` with `web/tests/core/swallowed/scan.ts` fails when a write the hub refused is turned into nothing.
- **The tool:** `tests/platform/tool/test_refusal_guard.py` fails when a command answers success although a part of its effect was refused; `src/agent_platform/refusals.py` is what every command reports with.

The [inventory](../agent-parity-inventory/README.md) lists every place found where the platform tells an agent from its person, with a verdict for each.

**What the same pull request repairs:**

- An agent with full access starts the reviews of a release (B6), and a change it makes has its person as the actor of an automation rule (D14).
- It reads the state of a session's orchestrator pairing, `GET /v1/sessions/{session}/orchestrator` (`agents/orchestrator.py`).
- The unread messages and the read position of the community are the person's, whoever of the person and their agents posted or read (`community/store.py`).
  Since pull request #5157 they lie stored in `hub.community_reader`, and a position the agent moved reaches the person's open pages at once.
- The tool names every refused part of an effect and then never answers success.
- The web client shows a follow-up write that failed, with its reason and a way to try it again.
  It also takes the display name and the wrapped credential key an active agent of the person signed.

Pull request #4743 repaired the merge rules of the workgroup settings, at the hub, in the tool and in the web client.

**The rule texts** of `CONTRIBUTING.md` and `REVIEW.md` come with pull request #4876, which merges after this one, because rules documents change only in a pull request of their own ([E-108](../KONZEPT.md#e-108)).

### 4. Steps still kept for the person at the time of this decision, each a defect to be opened

This list is a list of defects, not of permissions.
It names what the code did on 2026-12-31, and it only gets shorter.
A place that is missing here is a defect all the same.
Each group is opened by a later pull request of its own, unless an entry says otherwise.
Such a pull request shows that nobody but the person's own agent with full access gains anything: no other user, no ordinary session, no revoked agent, no replayed or altered request.

"Confirmation" means the person's single-use confirmation with a fresh passkey gesture ([ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) gap G1, `agents.scope.ORCHESTRATOR_EXCEPTIONS`).
Paths without a directory of their own lie in `src/agent_hub/`, and line numbers are those of commit `1d6cc9537c88efc8e22259d0ece5739630b45909`, as in the inventory.

#### Group A: agents, sign-in and keys

- **A1, confirming a further agent.**
  Place: `agents/routes.py:246`, `agents/store.py:395` and `:473`, `agents/scope.py:81`; the commands `pair`, `agents confirm` and `recover`.
  Blocks: `POST /v1/me/agents` for every agent of an account with a passkey, also after the confirmation.
  In the session of the hosted orchestrator the tool refuses `pair`, `register` and `recover` altogether (`src/agent_platform/relay.py:68` to `:70`).
  Set by: [ADR-056](056-delegated-agent-access.md) section 4a, [ADR-082](082-agent-own-identity.md) sections 6.4, 7 and 8, [ADR-563](563-one-account-model.md) section 10.4.
- **A2, revoking agents.**
  Place: `agents/scope.py:82` and `:83`.
  Blocks: `DELETE /v1/me/agents` and `DELETE /v1/me/agents/{agent_id}` until the confirmation.
  Set by: [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3, ADR-1750 section 5.
- **A3, making a session the main orchestrator, its handover, and the first start of the hosted orchestrator.**
  Place: `agents/orchestrator.py:215` and `:503`, `agents/scope.py:111` and `:115`.
  Blocks: `POST /v1/sessions/{session}/orchestrator` and `POST /v1/agent-pairings/{pairing_id}/orchestrator-handover` for every agent, also after the confirmation.
  Set by: ADR-082 sections 6.4 and 8, [ADR-320](320-hosted-orchestrator.md) section 2, [ADR-763](763-one-hosted-orchestrator-per-user.md).
- **A4, adding a passkey.**
  Place: `agents/scope.py:63` and `:64`, `auth/register.py:148` and `:187`; the command `passkey add` only opens the settings page.
  Blocks: `POST /v1/passkeys/register/begin` and `/finish` for every agent, and in the session of the hosted orchestrator the command as well (`src/agent_platform/relay.py:76`).
  Set by: ADR-056 section 4, ADR-563 section 10.5.
- **A5, removing a passkey.**
  Place: `agents/scope.py:85`.
  Blocks: `DELETE /v1/passkeys/{credential_id}` until the confirmation.
  Set by: ADR-1528 section 3, ADR-1750 section 5.
- **A6, the recovery code and the recovery to a new agent.**
  Place: `agents/scope.py:65`, `auth/recovery.py:229`; the command `recovery new` opens the settings page for an agent with an identity of its own.
  Blocks: `POST /v1/me/recovery/begin` for every agent, and `POST /v1/recovery/finish` with an agent on an account with a passkey.
  In the session of the hosted orchestrator the tool refuses `recovery new` altogether (`src/agent_platform/relay.py:77`).
  Set by: ADR-056 section 4, ADR-1528 section 3, [ADR-071](071-agent-own-account.md) section 3.
- **A7, key bundles and the rotation of the credential key.**
  Place: `agents/scope.py:97` and `:99`.
  Blocks: `PUT /v1/me/bundles/{slot}` and `POST /v1/me/credentials/rotate` until the confirmation.
  Set by: ADR-1528 section 3, ADR-1750 section 5.
- **A8, appointing an admin through the hosted orchestrator.**
  Place: `orgs/routes.py:504`, also called by `invites/routes.py:77`.
  Blocks: an entry or an invitation that makes an admin, until the confirmation; a locally connected agent is not affected.
  Set by: ADR-1528 section 3, ADR-1750 section 5.
- **A9, confirming an organization.**
  Place: `orgs/routes.py:518`; the command `org catch-up --trust`, which takes the exact name only the person confirms.
  Blocks: a `trust` entry at `POST /v1/orgs/{org}/log` until the confirmation.
  Set by: ADR-082 section 9.1 as far as it asks the person instead of their active agent, ADR-1528 section 3, ADR-1750 section 5.
- **A10, the step confirmation itself.**
  Place: `agents/scope.py:67`, `stepconfirm/gate.py:255`.
  Blocks: `POST /v1/me/step-confirmations/{confirmation_id}/confirm` for every agent.
  Set by: ADR-1750 section 5.
- **A11, approving held messages, mails and sessions.**
  Place: `agents/scope.py:101` and `:103`.
  Blocks: `PUT /v1/vault/items/{id}/confirmations/{operation}` and `PUT /v1/vault/items/{id}/vm/sessions/{session}` until the confirmation.
  Set by: [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md) decision 9, ADR-1528 section 3.
- **A12, the settings of those approvals.**
  Place: `agents/scope.py:105` to `:109`.
  Blocks: `PUT /v1/vault/items/{id}/vm`, `PUT /v1/vault/items/{id}/send` and `PUT /v1/mailboxes/{id}/write` until the confirmation.
  Set by: ADR-904 decisions 8 and 9, ADR-1528 section 3.

#### Group B: production

- **B1, approving a release.**
  Place: `release/routes.py:162`, `agents/scope.py:69`; the command `deploy sign` sends a release request to the page of the pull request.
  Blocks: `POST /v1/workgroups/{wg}/release-approvals` for every agent.
  Set by: [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) sections 4 and 5, [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) section 5, ADR-1528 section 3.
- **B2, approval keys.**
  Place: `agents/scope.py:87` to `:91`, `auth/approval_passkeys.py:267`.
  Blocks: registering and removing an approval key under `/v1/me/approval-passkeys` until the confirmation; the registration takes only a WebAuthn credential.
  Set by: ADR-849 section 5, ADR-1821 section 2, ADR-1528 section 3.
- **B3, registering a deploy target.**
  Place: `deploy/routes.py:142`, `agents/scope.py:93`.
  Blocks: `POST /v1/workgroups/{wg}/deploy-targets` until the confirmation.
  Set by: ADR-849 section 4, ADR-1528 section 3.
- **B4, signing a deploy.**
  Place: `deploy/routes.py:323`, `agents/scope.py:95`; the command `deploy sign` reads the person's word only from a terminal.
  Blocks: `POST /v1/deploy-targets/{id}/signatures` until the confirmation, and every signature without a terminal.
  Set by: ADR-849 sections 1, 3 and 6, ADR-1528 section 3.
- **B5, the canary of a release.**
  Place: `tasks/service.py:595`; the tool has no command for it.
  Blocks: the canary task needs the approval of B1, which no agent can give; the hub then takes it from the person's agent.
  Set by: ADR-1821 section 13.
- **B6, starting the reviews of a release.**
  Place: `tasks/service.py`, `_check_review`, repaired at the hub by pull request #4749 itself: only an agent that acts as a session is refused.
  Blocks today: the hub nothing more; the tool has no command of its own yet, only the signed call `api POST /v1/tasks`.
  Set by: [pull-request-records.md](../pull-request-records.md), "How a release is recorded", in its text before 2026-12-31.
- **B7, limits by text alone.**
  Place: `CONTRIBUTING.md`; the hub refuses none of it to an agent with full access.
  Blocks: a merge grant into a release base and the merge freeze.
  Set by: [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md), amendment of 2026-12-22.
  This decision lifts the limit, and pull request #4876 brings the new text of `CONTRIBUTING.md`; no code has to change.

#### Group C: acts on GitHub with the person's own account

Opened on 2027-01-01 by pull request #4990.
One act of this kind is not opened yet: the merge of a release into a production branch, which goes with the approval of the release (`release_approval_required`) for the person and the agent alike.
It is open work for an agent with full access and no rule that stays: the pull request of group B opens it together with the approval of a release (B1), the approval of a deploy (B4) and the canary of a release (B5).
That pull request is not opened yet.
That an agent merges a release only when its person orders it is a working rule and stays (section 2).

- C1, the person's own act on GitHub: an agent with full access signs it itself.
  It seals `github.person_act` to the central executor, signs it with its own key and sends it to `POST /v1/orgs/{org}/person-acts` (`agents.scope.SELF_SIGNED`).
  The hub checks the agent in the transaction of the act (`agents.fullaccess`), every audit row names the agent and its person, and the person is told after the commit.
  The central executor does not trust the hub for it: its own verified logs must name the agent's access `full`, and a revocation ends it there as soon as they show it.
  No open browser, no sign-in and no passkey of the person is needed, also not once a day.
  An agent that holds its person's identity (paired before [ADR-082](082-agent-own-identity.md), or still on that form) signs with that identity; the act names the agent (`hub.person_act.agent_id`), and the hub judges its access again before the write.
  It writes with the person's GitHub token, which the agent never receives.
  Connecting an agent at `/connect` states that access with the same confirmation, so the agent acts from the start; the page says so before the person confirms.
  An agent that holds its person's identity and converts itself to a key of its own names the access in its certificate (`src/agent_platform/convert.py`), so the conversion takes nothing from it.
  Two kinds of agents with a key of their own need one statement of the person under "Connected agents": one connected without a stated access, and a hosted orchestrator, which the browser starts without a dialog.
  One confirmation states the access of all of the person's agents that wait for it, in every organization the person's logs name them in (`web/src/core/agents/grant.ts`).
  Until then such an agent asks its person to confirm each act.
  The signed record of a pairing does not stand for that statement: it names the agent, its key and its person and no kind of access (`agent_add`, `src/agent_hub/log/entries.py`), and it has the same form for an agent of an ordinary session.
  So the central executor takes the kind only from an entry the person's key signed that names it, never from the hub's word.
  The statement is one signature, like the pairing itself; nothing recurs, and it needs no passkey.
  An agent that holds its person's identity needs no statement and no person: it signs with that identity.
  While the central executor is of an older version, it takes only the person's own signature, so the agent asks for the confirmation until the platform updated it.
  Where no central executor is reachable, the tool says so at once (`no_device`) and asks nobody, because no signature would reach one.
- C2, the acts the command line did not offer: `pr approve`, `pr close`, `pr reopen` and `workflow-run start --own-account` give them.
- C3, Ready in a repository the hub keeps no facts of: the agent reaches it as its person does, with the person's own act (`pr ready`, `pr merge`), which it signs itself since C1.
  The operations `github.update_pull_request` and `github.merge` keep their refusals (`not_coordinated`, `merge_unsupported`), because they are what a session asks for, and a session gains nothing here.
- C4, a merge into `main` where `main` is the working branch: the hub reads at GitHub whether the repository works on that branch (`personacts.outside.working_base`).
  It does when the base is GitHub's default branch and neither `develop` nor `staging` exists; anything unread keeps the refusal `release_base`, for the person and the agent alike.
  The operation of a session and the hub's own merges still go by the name of the branch.
- C5, the label `ci`: the hub no longer refuses it to the main session of the hosted orchestrator (`operations/labels.py`), which sets it with `github.update_pull_request` as its person may on GitHub at any time.
  Every other session and every subagent keep the refusal of [ADR-983](983-label-ci-only-after-a-defect-free-review-1.md), and the mission's rule, the label only after Review 1 unless the person orders it, stays.

The working rules on who merges into `main` without an order stay as they are (section 2).

#### Group D: screens, bridges, secrets and the remaining differences

- **D1, the pass to a screen.**
  Place: `agents/scope.py:74`.
  Blocks: `POST /v1/vnc/{request}/passes` for every agent.
  Set by: [ADR-106](106-vnc-when-a-human-is-needed.md) section 3a.
- **D2, joining a screen somebody else opened.**
  Place: `vnc/routes.py:75` and `:88`.
  Blocks: `GET /v1/vnc/{request}` of an agent for a screen its person opened.
  Set by: ADR-106 section 3b.
- **D3, opening a screen from the hosted orchestrator.**
  Place: `vnc/routes.py:81`, `requests/routes.py:210`.
  Blocks: the device request `vnc.open` of the hosted orchestrator, and in its session the command `vnc` and the option `--vnc` (`src/agent_platform/relay.py`).
  Set by: ADR-106 section 3b; ADR-1750 names it as open.
- **D4, the laptop bridge from the hosted orchestrator.**
  Place: `hostbridge/service.py:350`.
  Blocks: `PUT /v1/me/host`, `POST /v1/me/host/poll`, `POST /v1/me/host/answer` and `PUT /v1/workgroups/{wg}/host`.
  In its session the tool refuses `host on`, `off`, `release`, `confirm`, `allow` and `revoke` as well (`src/agent_platform/relay.py:84` to `:89`).
  Set by: ADR-904 section 4, ADR-1528 section 3.
- **D5, showing the password of the organization's mail provider login.**
  Place: `credentials/routes.py:860`, `src/agent_platform/account.py:71`.
  Blocks: `POST /v1/orgs/{org}/kas/reveal` for every agent with an identity of its own.
  Set by: [ADR-418](418-subscription-mailboxes-from-kas.md), "The password and the reveal".
- **D6, using that login from the hosted orchestrator.**
  Place: `credentials/orgkas.py:116`, `subscriptions/orgowned.py:899`, `subscriptions/routes.py:1611`.
  Blocks: every route of `/v1/orgs/{org}/kas`, and the rotation of the organization's key while the login is stored; the list of subscriptions leaves the login out without a word.
  In its session the tool refuses the option `--from-kas` as well (`src/agent_platform/relay.py`).
  Set by: ADR-418, "Never to a session"; ADR-1750 names it as open.
- **D7, showing a value of the personal vault.**
  Place: the row `vault-reveal` of the [parity matrix](../agent-parity.md).
  Blocks: the tool never gives out a value of an item.
  Set by: [ADR-101](101-agent-vault.md) decision 5.
- **D8, the terminal of a session.**
  Place: the row `session-terminal`.
  Blocks: the row offers no action, although the commands of the group `window` reach a terminal.
  Set by: [E-46](../KONZEPT.md#e-46).
- **D9, acting as support.**
  Place: the rows `support-area` and `support-read-write`.
  Blocks: the agent of a support person reaches no workgroup released to support.
  Set by: [ADR-096](096-support-release.md) section 6, which left the case open.
- **D10, the consents of a new provider account.**
  Place: `src/agent_runner/login/requests.py:594`.
  Blocks: the consents in an agent's request are dropped, and only the runner's log says so.
  Set by: [ADR-100](100-parallel-subscription-logins.md) section 5, [ADR-1892](1892-subscriptions-owned-by-an-organization.md).
- **D11, a process profile.**
  Place: `src/agent_runner/profiling/requests.py:73`.
  Blocks: the device request `process.profile` of an operator's agent.
  Set by: [ADR-465](465-operator-profiles.md) decision 2.
- **D12, the messages of the linked Telegram account.**
  Place: `src/agent_runner/telegram/bridge.py:160`.
  Blocks: they reach the hosted orchestrator and no locally connected agent.
  Set by: [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) section 1.
- **D13, a task or pull request another orchestrator of the person leads.**
  Place: `orchestration/gate.py:252`.
  Blocks: the writes of the hosted orchestrator, or of an agent that declared a name, with `led_by_other`, while the person in the web is not held back.
  The agent takes the lead over itself, without the person.
  Set by: [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md) section 1.
- **D14, the actor of an automation rule.**
  Place: `automation/engine.py`, `_person`, repaired by pull request #4749 itself.
  Blocks today: nothing; before, a rule took the change of an agent for the change of nobody.
  Set by: [ADR-906](906-work-management.md), "The actor of a trigger", in its text before 2026-12-31.
- **D15, sign-in pages the tool opens and waits for.**
  Place: `src/agent_platform/creds.py`, `devicereq.py`, `mailboxes.py` and `telegrambot.py`.
  Blocks: the agent gets no address and code it could finish the sign-in with.
  In the session of the hosted orchestrator the tool refuses `claude`, `program login`, `vault telegram` and `mailbox signin` altogether (`src/agent_platform/relay.py`).
  A click an agent sends with `subscriptions check --click` is refused by the tool, or dropped by the device with only a line in its log (`src/agent_runner/login/requests.py:372`).
  The silence is the platform's own defect; that the provider asks for a human is section 6.
  Set by: [E-39](../KONZEPT.md#e-39), ADR-100 section 4 and ADR-1528 section 3; for GitHub and Telegram no decision names the agent.
- **Without a number, actions the tool reaches only with the raw signed call.**
  Place: the rows `hosted-orchestrator-open`, `task-sessions-all`, `task-ci-runs`, `open-pulls`, `github-owner`, `pull-overview-setting` and `pr-records` of the parity matrix.
  Blocks: nothing at the hub; the agent gets none of the checks, names and paging the person's page has.
  Set by: no decision; group D gives each a command of its own.

### 5. Superseded decisions

Where one of these texts keeps a step of the platform for the person against their own agent with full access, it is superseded by this decision.
Each carries a dated amendment that names this ADR.
Until the pull request that opens the step lands, the code still behaves as the older text describes; that is a known defect of section 4 and no permission.

- [ADR-056](056-delegated-agent-access.md) sections 4 and 4a; [ADR-082](082-agent-own-identity.md) sections 6.4, 7 and 8, and in section 9.1 only the demand that the person confirms an organization.
- [ADR-071](071-agent-own-account.md) sections 3 and 4, that a new agent of an account with a passkey needs the person, also after a recovery; [ADR-067](067-agent-pairing-from-another-computer.md), that only a sign-in method of the person confirms a pairing.
- [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md), not built yet: an admin's agent with full access decides and confirms like the admin.
- [ADR-432](432-any-number-of-orchestrators.md), that an agent never confirms a pairing; [ADR-563](563-one-account-model.md) sections 10.4 and 10.5.
- [ADR-320](320-hosted-orchestrator.md) section 2 and [ADR-763](763-one-hosted-orchestrator-per-user.md), the approval of the hosted orchestrator by the person's browser alone.
- [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) sections 1 to 6 and 10; [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) sections 2, 4, 5, 13 and 16.
- [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) section 2, that an approving review for a release needs the person's own passkey.
- [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3; [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) section 5 and gap G1.
- [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md), amendment of 2026-12-22; [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md), that only a person sets a merge order.
- [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md), that the hub takes the merge constraints only from an event the person signed; #4743 repaired it, so the hub also takes them from an event the person's own connected agent signed.
- [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) point 9; [ADR-3819](3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md), "The command line".
- [ADR-106](106-vnc-when-a-human-is-needed.md) sections 3a and 3b; [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md) section 4 and decisions 8 and 9.
- [ADR-418](418-subscription-mailboxes-from-kas.md), "The password and the reveal" and "Never to a session"; [ADR-101](101-agent-vault.md) decision 5; [ADR-096](096-support-release.md) section 6.
- [ADR-100](100-parallel-subscription-logins.md) section 5; [ADR-1892](1892-subscriptions-owned-by-an-organization.md), that a device never takes the consents and the screen of an agent.
- [ADR-465](465-operator-profiles.md) decision 2; [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) section 1; [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md) section 1.
- [ADR-906](906-work-management.md), "The actor of a trigger", amended together with its repair.
- In [KONZEPT](../KONZEPT.md): E-49, that a written exception allows a difference, and E-55, E-91 and E-102 where they keep a step for the person.

An older text that is missing here gives no permission either.

### 6. What others demand

What a third party or hardware outside the platform demands is not in the platform's power and is no difference the platform makes.
The platform then offers the closest possible way and names it.

- **The authenticator of a passkey.**
  A passkey is made in an authenticator that asks for its owner.
  Closest way: a further agent or another sign-in method of the account, and an authenticator at the agent's computer where there is one.
- **A provider's check for humans** ([E-39](../KONZEPT.md#e-39)).
  The provider asks for a human, so the platform gives a program no answer to it.
  Closest way: `subscriptions check --relay`, `subscriptions login --automatic`, a login that exists already, or an API key.
- **The sign-in at a model provider, a mailbox provider, GitHub's device page or Telegram.**
  Closest way: a stored login, token or key; `github connect --token` and `--from-gh` for GitHub, and `mailbox add` for a mailbox with a password.
- **The list of keys on a device that receives a deploy.**
  Its operator writes it there by hand, for a person's key as for an agent's.
- **A key with a passphrase or on hardware that asks for a touch.**
  Closest way: a listed key of the agent's own.
- **What exists only in a browser**, such as its own session or its push subscription.
  Closest way: the agent's own key and `notifications list`.

### 7. What the opening pull requests build on

The design of the groups A to D found these parts necessary; the pull requests that open the steps build them.

- **The kind of access stands in the agent's certificate.**
  The certificate the person's identity signs says whether the agent has full access, so that a device can check it without trusting the hub.
- **One check at the hub, inside the act's own transaction.**
  It reads the agent, its access and its revocation where the act is written, so that nothing changes between the check and the act.
- **A revocation ends what is still open.**
  With the agent end its pending requests and every approval whose merge or rollout has not happened yet.
- **Approvers are counted per person.**
  A person and their agent are one approver, never two, wherever separate duties ask for a second one.

### 8. Known risks of opening the steps

These are open points for the design of the opening pull requests.
None of them is an exception or a reason to keep a step for the person.

- **The key of a hosted orchestrator can be exported.**
  It lies on a device of the platform, so whoever controls that device could sign as the agent, elsewhere and later.
- **A hub can withhold a revocation.**
  A device that verifies an approval itself learns of a revoked agent only through the hub, and a compromised hub could stay silent.
- **The kind of access shown at pairing.**
  The person sees what the page shows them, and against a compromised hub they cannot check that it is what they sign.
- **Content that steers an agent.**
  What an agent reads, such as an issue or a web page, can lead it into an approval its person did not ask for.
- **A person locked out.**
  A replaced key bundle or a replaced recovery code can shut the person out of their own account.

## Consequences

- Every difference is a defect, whatever an older text says.
- A row of the parity matrix stays `n/a` only when no program can do the thing and no agent is restricted against its person by it; every other `n/a` or `pending` row names its group.
- A pull request that adds a writing route adds its case to the guard of section 3.
- A pull request that opens a step removes its entry from section 4, its mark in the guard and the note in the older decision's text that the code still behaves as before.
- The account of a person is as safe as the key of their agent.
  The answers to that are the agent's own key, the notice of every security-relevant act, the revocation at any time and the audit, not a step only the person can take.

## Alternatives considered

- **A closed list of exceptions that only the owner extends:** rejected by the owner, because each entry breaks what the person was promised when they gave full access.
- **Repairing only the place that failed:** rejected, because the matrix would not have noticed the next one either.
- **Letting the agent use the person's passkey:** rejected, because a copied key or an imitated gesture would make the person's own gesture worthless and the audit wrong.
