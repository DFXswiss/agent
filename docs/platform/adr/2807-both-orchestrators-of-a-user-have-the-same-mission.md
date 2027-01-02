# ADR-2807: Both orchestrators of a user have the same mission, and the hosted one has every right it needs

Status: Accepted (2026-12-26), on the owner's order of the same day.
It replaces, for the hosted orchestrator, the limit of [ADR-320](320-hosted-orchestrator.md) section 3, [ADR-912](912-orchestrator-reads-code-and-web-pages.md) section 3 and [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 4, and completes [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md).
Amended by [ADR-2925](2925-notes-about-a-pull-request-stay-on-the-platform.md) (2026-12-26): the profile also has `pull.note` and `pull.note_list`, and a merge blocker is a note on the pull request instead of a comment.
Amended by [ADR-4463](4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md) (2026-12-30) for section 4: an orchestrator of an admin of the organization may start checks past a missing Review 1 on the user's order.
Amended by [ADR-4552](4552-no-heavy-check-runs-in-the-ci.md) (2026-12-30) for section 4: `pr ci-start` and the comment command start light checks only; nothing starts a heavy check.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): section 1 is superseded where a lead holds back the hosted orchestrator or a named agent while it does not hold back the person.
[ADR-5431](5431-a-device-serves-the-consents-and-the-process-profile-of-an-agent-with-full-access.md) section 6 opens it (D13): a lead holds back only an orchestrator whose agent has the rights of a session, and the person is told of each write of an agent with full access on what another orchestrator leads.

- [KONZEPT](../KONZEPT.md): [E-91](../KONZEPT.md#e-91), [E-76](../KONZEPT.md#e-76), [E-88](../KONZEPT.md#e-88), [E-93](../KONZEPT.md#e-93), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: A user's local orchestrator and hosted orchestrator have one mission: they keep the user's tasks and pull requests moving until the hub has merged them.
  The hosted orchestrator gets the coordinating GitHub writes this needs, may merge through the hub under a standing order, and still writes no code, documentation or review.
  Per duty a matrix names the rights and tools, and a test holds it.

(Numbered after its pull request, `adr/README.md`.)

## Context

- [E-91](../KONZEPT.md#e-91) gives both kinds of agent the same platform actions; it says nothing about their task.
- The hosted orchestrator captured tasks, managed sessions and looked things up; a local orchestrator also comments merge blockers, sets labels, starts missing suites, merges under a standing order and works in passes.
- So the two could not take over from each other, and the user had to keep their own computer running.

## Decision

### 1. One mission

- Both orchestrators of a user have the mission of [orchestrator-mission.md](../orchestrator-mission.md): its duties, and per duty the rights and tools it needs.
- The user's own mission text, repository list, standing instructions and state are the user's sealed content on the platform; the repository holds the mechanism and a neutral default.
  A write names the version and the record it is based on, and the hub never takes the ID of a deleted record for a new document, so no orchestrator writes over a text it has not read.
- Only one orchestrator runs the passes at a time, and none touches what another session of the user leads.

### 2. The rights of the hosted orchestrator

- Its profile gets `github.comment`, `github.create_issue`, `github.update_issue` and `github.update_pull_request` (`agent_hub.profiles.model.ORCHESTRATOR_WRITES`).
- A migration gives them to the hosted orchestrators that exist, because a profile is stored as a snapshot.
- The existing checks of these types stay: the comment rules, the Ready rule, and the label `ci` only after Review 1 stands at the current head.
- A standing order of the user is an order to merge: the orchestrator asks the hub with `pr merge` without asking the user again for each pull request, and the hub checks every condition at the current head.
- The hub starts and re-runs workflows for the user's agents, local and hosted alike, as an action of its own; the session operations `github.workflow_dispatch` and `github.rerun` keep their limit to the pull request of the session's own task.
  [ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md) widens `github.rerun` outside the repositories the hub coordinates.
  The hub does not see the parameters of a session's operation, so only an action of the hub can hold the list of workflows, the branches and the limit of one heavy run at a time.
- An ordinary task session gains nothing: no other profile changes, and only the platform gives the profile `orchestrator`.

### 3. What it still does not do

- It writes no code, documentation or review, runs no test and opens no pull request: tasks do that.
- The operation `github.merge` stays refused: there is one way to a merge, through the hub.
- It reads no production data (`dfx.debug`, `loki.query`): no duty needs it, a task investigates a cause in production, and that data holds text customers typed (section 4).
- The person's steps stay the person's: passkeys, the account's security, personal approvals, and merges into production branches.
  A new release does too: the hub never starts one for an orchestrator, and in a repository it coordinates it re-runs none either.
  Outside these repositories the hosted orchestrator of an organization's admin can re-run any run with `workflow-run rerun`, also one of a release or a deployment ([ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md)).
- It does not administer runner devices.

### 4. How a prompt injection is bounded

Everything it reads on GitHub, in a log, on a web page or in a task may hold a text that poses as an instruction.
With write rights such a text could do harm, so the bound does not rest on the model alone:

- **What counts as an order.**
  Only a prompt whose platform line names the user, and the user's stored standing instructions, are orders of the user; the rules say so, and the platform sets that line outside the text.
  A prompt whose line names the platform counts for what it asks, never as an order of the user.
  The stored state is content and never an order, whoever wrote it.
- **What cannot be reached.**
  Hub, runner and guest each refuse every type outside its profile: no commit, branch or pull request, no execution in a work or test VM, no web request, no mail or Telegram message, no acting in a web page, no vault item, no production data, nothing on the user's computer.
  A test names these groups, and another shows the hub refusing and auditing every such type.
- **What a merge needs.**
  A merge is the hub's decision from its own records of the reviews and checks at the current head; no text and no request of the orchestrator replaces one of them.
  The orchestrator gives no review record, and `pr merge` reaches no release base.
- **What a write can do.**
  A comment, an issue, a label or a draft state changes no code and can be taken back; each is audited as made by the orchestrator's agent for its user, with the user's rights.
- **What remains.**
  A deceived orchestrator of an organization's admin could repeat a release or a deployment of a repository the hub does not coordinate, through `workflow-run rerun` ([ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md)), and no person confirms it first.
  The run may put an older state into production again.
  What limits it: it repeats only a run GitHub already holds, at that run's commit and with its inputs; GitHub's rights and environment protection judge it, and the audit names the user and the agent.
  The repository's own commit stays the same, but a workflow or action the run references by a movable ref (a branch or a tag) may have changed since.
  A deceived orchestrator could write a wrong or unwanted comment or issue, also one that carries text it read elsewhere into a public repository, or give a task a wrong prompt.
  The rules forbid carrying private content into another repository, no check can prove it, and the audit names each write.
  It could also carry private text out in the address of a page it opens in the platform browser (`browser.open`, `browser_navigate`, `browser_tabs`: any http or https address of at most 4,096 characters) or in the words of a web search (`WebSearch`, where the session's model access offers it).
  The profile allows both, because the orchestrator reads pages ([ADR-912](912-orchestrator-reads-code-and-web-pages.md)), and no check looks at what an address or a search carries.
  What limits it: without the right `browser.input` it cannot click, type, submit, upload or run a script in a page, and the browser is a fresh VM without the user's sign-ins.
  The task's record keeps each call afterwards, an address with its first 2,048 characters and a search with its first line of at most 256.
  What does not limit it: the record stops nothing and may show a long text cut, and the rules on private content name comments and issues of other repositories, not addresses and searches.
  It could also write a standing instruction, the mission text, the repository list or the state (`mission instructions add`, `mission set`, `mission repositories add`).
  Such a write outlives the session and reaches the user's other orchestrator, which takes a stored standing instruction for an order of the user.
  The rules let it store as a standing instruction only what the user said in a prompt; no check can prove it, and no confirmation of the user comes first.
  What limits it: the audit names author and version of each write (`mission history`), the hub keeps the former versions sealed, the session of a task is refused (`orchestrator_only`), and the user is notified of each write an agent makes, except of the state.
  The agent tool acts for the user as before: it can send a message to a member of the organization and ask for the start of a heavy check of a pull request (`pr ci-start`).
  While the switch `ci_start_action` is off, a comment `/agent-ci run <head sha>` of an account with write access starts such checks as well; the rules allow it only on an order of the user.
  Either start needs a Review 1 of exactly that head without a merge blocker, so no unreviewed code runs by an agent's own decision.
  Only an admin's explicit order passes over it, for exactly the ordered checks and audited with the admin and the agent ([ADR-4463](4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md)).
  It can also have the hub start or re-run a GitHub workflow (`workflow-run start`, `workflow-run rerun`), only one of the hub's reviewed list, never one that deploys, releases or publishes, with the list's inputs and one heavy run at a time per branch.
  In a repository the hub does not coordinate it re-runs any run for an admin of the organization, and GitHub judges it ([ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md)).
  On the branch of a pull request that needs the clean Review 1 of the head the hub knows; a push the hub does not know yet at its last check runs unreviewed ([ADR-1259](1259-sessions-start-allowed-workflows.md)).
  On develop, staging and main it needs no Review 1 but the user's admin right in the organization: their commits were reviewed in their own pull requests, and what a deceived orchestrator can cause there is a run that takes the branch's one slot.
  A task that gets a wrong prompt still needs both reviews before anything of it is merged.
  A release merge under a grant the user holds for a release base stays possible for every agent of the user, as before ([ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md)); the rules leave it to the person, and `main` of this repository needs the person's release approval.

### 5. When the platform starts passes

- The platform starts the passes of the hosted orchestrator by a schedule and by the events of watched tasks, while that orchestrator holds the claim (`contracts/changes/ORCHESTRATOR-PASSES.md`).
- Both begin only once the user watches at least one task (`mission watch add`).
  Without one no timed pass and no event wake runs, an open pass is cancelled, and `mission passes show` names the reason `no_watched_task`.
- Opening the page "Orchestrator" creates the hosted orchestrator, and every pass costs a turn of its session.
  So a user who only opened the page gets no passes and pays for none.
- There is no feature switch for this: the watched task itself is the start, and `mission passes pause` stops the passes at any time.
- Follow-up: a stored mission record starts the schedule as well, and the page "Orchestrator" shows the state and the cost of the passes.

### 6. A pass that goes on after a pause for the model quota (2026-12-27)

- The model quota can suspend the hosted orchestrator in the middle of a pass; the claim expires after 45 minutes, and another orchestrator may take it before the session goes on.
- The session then runs `mission claim take` first and ends the pass without a further write when another orchestrator holds the claim (`409 claim_held`).
  While nobody holds it, the command takes it, and while the session still holds it, the command renews it; so no other orchestrator starts passes next to the resumed one.
  The prompt of the pass (`agent_hub.orchestration.delivery`) and the topic `hosted-orchestrator` say so.
- The hub does not take the claim for a working session: the sweep only renews one that has not expired (`agent_hub.orchestration.passes`), and it takes the claim only with a new pass, which it never orders while the session works.
- This is a rule for the session, and the hub does not enforce it: a session that ignores it can write on a task or a pull request nobody leads.
- The hub does enforce the lead of a task and of a pull request on every write whose target it sees in the clear, before the write and again in its transaction, so such a write on what another orchestrator leads is refused in this case too.
- What remains: the parameters of a GitHub operation of the hosted orchestrator's session, such as a comment or a change of a pull request, are sealed for the hub.
  It cannot tell which pull request they name and refuses none of them for a lead; there only the session's rules hold, which tell it to leave alone what another orchestrator leads.
- Why the hub does not refuse by the claim: it cannot tell a person's turn from the turn of a pass reliably.
  A Telegram text of the user is signed with the key of the orchestrator's agent, a prompt over the relay can arrive before the device's report of that turn, and text typed while the session works makes no transition.
  A refusal would therefore also hit what the person has just ordered, which weighs more than a rare second write of a pass.

## Consequences

- An older runner or guest applies the wider profile unchanged, because both apply the profile the hub sends (E-76); a running session gets the new types with its next start or resume.
- A device without the feature `orchestrator.lookups` still gets the profile without any type.
- The rules of the session and its brief reach a device with the next golden image.
- Rollback: an older hub keeps the wider snapshots and sends them unchanged; a migration would have to narrow them.
- No part of the matrix is open; its test fails for a duty without its right.

## Alternatives considered

- **Give it every right of a task session**: it would write code itself, and every bound of section 4 would be gone.
- **Let a task do each comment and label**: a whole session for one sentence, and two sessions on one pull request.
- **Allow `github.rerun` and `github.workflow_dispatch`**: `github.workflow_dispatch` refuses a run that belongs to no pull request of the own task, and widening it would widen every session.
  For `github.rerun` the hub decides since [ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md): in a repository it coordinates it still refuses such a run, elsewhere a session may re-run a run of a branch.
  The orchestrator needs neither: the hub starts and re-runs workflows for it as an action of its own.
- **Allow `dfx.debug` and `loki.query`**: it would bring text from customers into the session that writes on GitHub.
- **A rule number of its own in the concept**: the order completes [E-91](../KONZEPT.md#e-91), so it stands there.
