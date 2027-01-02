# Agent parity inventory: hub, work, merges and pull requests

This inventory lists where the hub's packages for merges, pull requests, tasks and workgroups treat an agent of a user differently from that user.
It covers part B of the hub, below `src/agent_hub`.
Paths are relative to `src/agent_hub`, and line numbers are those of commit `1d6cc9537c88efc8e22259d0ece5739630b45909`.
It rests on searches over every package named below and on reading the code of the hits; no request was sent to a running hub.

## How the hub tells the callers apart

- `principal.kind` is `session` for a browser, and `agent`, `device` or `anon` for the others.
- `principal.principal_id` is the user for the browser and for every agent of that user, so a comparison with it is equal for both.
- `modes/choice.py:54` `session_agent` is true only for an agent that acts as a platform session, and false for a connected agent and for the hosted orchestrator.
- An agent with an identity of its own signs events with its own ID, so a stored event has `author_kind` `agent` and an `author_id` that is not the user's.
  A comparison of a stored author with the user is therefore the pattern to look for.
- `agents/scope.py` `EXCEPTIONS` refuses a route to every agent.
- `agents/scope.py` `ORCHESTRATOR_EXCEPTIONS` names the steps of the person: a connected agent and the hosted orchestrator take one with the person's confirmation where the step confirmation applies, and any other agent of a session is refused.

## Verdicts

- `unintended`: an agent with full access is refused, limited, delayed or ignored where the person may act.
- `kept for the person today, to be opened`: an older decision, superseded by [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md), keeps the step for the person; the entry names the group that opens it.
- `not full access`: the limit concerns a session, a subagent, a device or an agent without full access.
- `attribution`: only who is named differs.
- `equal`: the code looks different, the outcome is the same.

## Rows by package

### mergepolicy

- `mergepolicy/constraints.py:330` `publish`
  - Agent before: with an identity of its own, its settings event had another author than the user, so the publication was refused `409 conflict` `not_settings_author`.
  - Person: the publication is kept.
  - Effect before: the saved settings of the workgroup showed new merge constraints that the hub never applied, and finished pull requests waited with `constraints_unjudged`.
  - Verdict: `unintended`; **repaired** by #4743: the publication is kept for the person's connected agent as well.
- `mergepolicy/routes.py:52`, `mergepolicy/constraints.py:389` `publish_user`
  - Agent: only an agent that acts as a session is refused `mode_needs_instruction`.
  - Verdict: `not full access`.

### automerge

- `automerge/routes.py:104` `_set_link`, `automerge/store.py:2381` (`PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`)
  - Agent: a session may only set `off`, and neither takes an `off` back nor restarts the automatic merge.
  - Verdict: `not full access`.
- `automerge/routes.py:149` and `:165`, `automerge/orders.py:113` (`POST /v1/workgroups/{wg}/merge-orders` and its `end`)
  - Agent: a session never sets or ends a merge order.
  - Verdict: `not full access`.
- `automerge/routes.py:208` and `:249` (`PUT /v1/orgs/{org}/merge-rules`, `PUT /v1/orgs/{org}/merge-owners`)
  - Agent: a session reads the rules and owners and changes none.
  - Verdict: `not full access`.
- `automerge/routes.py:340` and `:383`, `automerge/mergereleases.py` (`PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release`, `PUT /v1/tasks/{task}/merge-release`)
  - Agent: a session releases no pull request and no task to merge after Review 1, its own included.
  - Verdict: `not full access`.
- `automerge/owners.py`
  - The owner of a task is the user, also for a task the user's agent created.
  - Verdict: `equal`.
- `automerge/rules/draft_hold.py`
  - The hold reads the draft events on GitHub by account, and the assessment of a merge refuses a held head whoever asks.
  - Verdict: `equal`.

### merging

- `merging/routes.py:127`, `:140`, `:196`, `:209`, `:261`, `:301`, `:314`, with `merging/grants.py`, `requests.py`, `freeze.py` and `managers.py`
  - Routes: the writes of merge grants, merge requests, the merge freeze and merge managers.
  - Agent: only an agent that acts as a session is refused `mode_needs_instruction`; it asks with the operation `github.merge` for its own task's pull request.
  - Verdict: `not full access`.
- `merging/requests.py:1091` `_request` and the cancel at `:1299`
  - The grant, the admin role, the freeze and the requester of a cancel are read for the user, who is the same for the agent.
  - Verdict: `equal`.
- `merging/grants.py:117`, `merging/managers.py:47` and `:123` (`kind = 'user'`)
  - The filter is on the member a grant or a role is given to, not on the caller.
  - Verdict: `equal`.
- The states `refused` and `failed` of a merge request inside a `2xx` answer
  - They come from the pull request, the grant and the assessment, none of which reads the kind of the requester.
  - Verdict: `equal`.

### personacts

- `personacts/routes.py:111` `_sealed` (`POST /v1/orgs/{org}/person-acts`)
  - Agent: it needs the person's confirmation of exactly this act, else `403 forbidden` `human_only`; an agent that acts as a session is refused `mode_needs_instruction`.
  - Person: the browser sends the request the person's identity signed.
  - Verdict: `kept for the person today, to be opened`, see below; **repaired** by #4990: an agent with full access sends the request it signed itself.
- `personacts/routes.py:160` and `:174` (`POST /v1/orgs/{org}/person-pulls`, `PUT /v1/me/github-account`)
  - Agent: only an agent that acts as a session is refused.
  - Verdict: `not full access`.
- `personacts/store.py:588` (`release_approval_required`)
  - A release of the platform's own repository needs the release approval for the person and the agent alike, but only the person can give that approval today.
  - Verdict: `kept for the person today, to be opened`, group B (B1), together with the release approval below.

### release

- `release/routes.py:162` `post_release_approval`, `release/approvals.py:659`, `agents/scope.py:69` (`POST /v1/workgroups/{wg}/release-approvals`)
  - Agent: every agent is refused `403 forbidden` at the gate.
  - Person: approves with their passkey in the browser.
  - Verdict: `kept for the person today, to be opened`, see below.
- `release/review_page.py:340` `start`
  - The grant is read for the user, and the refusal of agents was the caller's check in `tasks/service.py:600`, repaired by #4749.
  - Verdict: see `tasks`.
- `release/canary.py:231`, `release/text.py:112` (`release_approval_required`)
  - The stored approval decides, whoever asks.
  - Verdict: `equal`.

### deploy

- `deploy/routes.py:142` (`POST /v1/workgroups/{wg}/deploy-targets`)
  - Agent: it needs the person's step confirmation.
  - Verdict: `kept for the person today, to be opened`, see below.
- `deploy/routes.py:323` (`POST /v1/deploy-targets/{id}/signatures`)
  - Agent: it needs the person's step confirmation.
  - Verdict: `kept for the person today, to be opened`, see below.
- `deploy/routes.py:200` and `:223` (`ask`, `retire`) and the reads
  - They check the user's rights only.
  - Verdict: `equal`.

### tasks

- `tasks/service.py:600` `_check_review` (`POST /v1/tasks` with `release_review`)
  - Agent: every agent, also a connected one with full access, is refused `403 mode_needs_instruction`.
  - Person: starts the release review or the security review of a release pull request when they hold a live grant for `main`.
  - Effect: an agent asked to start a review of a release cannot do it, and the person has to click in the web page.
  - Verdict: `kept for the person today, to be opened`, group B (B6); **repaired** at the hub by #4749 in `tasks/service.py` `_check_review`, which refuses only an agent that acts as a session.
  - The tool's commands, **repaired** by #5506: `release reviews` shows the state and `release review-start` starts a review.
- `tasks/service.py:595` `_canary_of` (`POST /v1/tasks` with `release_request`)
  - Agent: only an agent that acts as a session is refused; a connected agent creates the canary once the approval of the person exists.
  - Verdict: `not full access`.
- `tasks/service.py` creating, prompting and closing a task, `tasks/links.py`, `tasks/people.py`, `tasks/kept.py`, `tasks/read.py`
  - They act as the user and check the user's rights.
  - Verdict: `equal`.
- `tasks/queue.py:259` `withdraw`
  - The author of the prompt is resolved to its person first, so either of both withdraws a prompt of the other.
  - Verdict: `equal`.
- `tasks/fields.py:513`, `boards/task_fields.py:86`
  - The actor is the user for an agent too, and none only for a rule of the hub.
  - Verdict: `equal`.

### orchestration

- `orchestration/gate.py:252` `check`, called by `http/pipeline.py:407`
  - Agent: the hosted orchestrator, or a connected agent whose session declares a name, is refused `409 conflict` `led_by_other` while another orchestrator of the same user leads the task or pull request.
  - Person: is never held back, nor is an agent that declares no name.
  - Verdict: `kept for the person today, to be opened`, group D (D13), although the agent passes without the person by taking the lead over.
- `orchestration/routes.py:131`
  - Agent: an agent that acts as a session holds no claim and no lead.
  - Verdict: `not full access`.
- `orchestration/routes.py:152` `lead_name_missing`
  - A claim or a lead needs a declared name, and a browser has none either.
  - Verdict: `equal`.

### automation

- `automation/engine.py:179` `_person`, used at `:570`, `:572`, `:574`, `:592` and `:611`
  - Agent: a change that an agent made has no person as its actor.
  - Person: is the actor of their change.
  - Effect: a rule with the condition that a person made the change does not run, one for nobody does, and an action that assigns, watches or notifies the actor does nothing.
  - The answer to the agent's request says none of this, and the request itself is carried out.
  - Verdict: `kept for the person today, to be opened`, group D (D14); **repaired** by #4749 in `automation/engine.py` `_person` with `agents/store.py` `person_of`: the actor is the agent's person, unless the agent acts as a session.
- `automation/store.py:576` `answer_offer`
  - The person of the offer is compared with the user.
  - Verdict: `equal`.

### sessions

- `agents/scope.py:111` and `:115` (`POST /v1/sessions/{session}/orchestrator`, `POST /v1/agent-pairings/{pairing_id}/orchestrator-handover`)
  - Agent: it needs the person's step confirmation.
  - Verdict: `kept for the person today, to be opened`, see below.
- `sessions/routes.py:66`, `sessions/prompts.py:658`
  - Control and prompts act as the user.
  - Verdict: `equal`.
- `sessions/transitions.py:517`
  - The refusal is for a device that does not run the session.
  - Verdict: `not full access`.

### Further session limits

- Each of these refuses only an agent that acts as a session, and a connected agent or the hosted orchestrator passes.
- `cistart/routes.py:134`, `cistart/store.py:661`: `POST /v1/workgroups/{wg}/ci-starts`, verdict `not full access`.
- `coordinator/routes.py:45`, `coordinator/hubleads.py:108`: `PUT /v1/workgroups/{wg}/hub-leads`, verdict `not full access`.
- `workflowruns/routes.py:68` and `:137`, `workflowruns/store.py:307`: the start and re-run of workflow runs and the release branches, verdict `not full access`.
- `autofix/routes.py:90`, `autofix/setting.py:64`: `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix`, answered `403 forbidden`, verdict `not full access`.
- `modes/choice.py:72`, `modes/routes.py:94` and `:149`: switching the working modes of a task, `mode_stays_on` for the coordinator, verdict `not full access`.

### operations and records

- `operations/register.py:1159`, `operations/readying.py`, `operations/releases.py:39`, `operations/dispatch.py:67`, `operations/labels.py:48`, `records/operations.py:100`
  - They judge operations that a platform session requests.
  - A person and a connected agent have no such operation; they use the routes of the hub.
  - Verdict: `not full access`, but for the next three entries, which also keep an agent with full access from an act its person can do.
- `operations/readying.py:754` `outside_decision` (`github.update_pull_request` with `draft` false)
  - Agent: in a repository the hub keeps no facts of, the hub refuses Ready with `rights_denied` and the reason `not_coordinated`.
    The session reads it as `ready_rule=not_coordinated` (`src/agent_runner/github/ready_target.py:117`).
    The merge is then refused too: `github.merge` takes no draft and answers `merge_unsupported` (`src/agent_runner/github/merge.py:386`).
  - Person: marks the pull request ready and merges it on GitHub, with the same GitHub account.
  - Effect: a finished pull request stays a draft until the person takes both steps.
  - Verdict: `unintended`, group C (C3), **repaired** by #4990 through the person's own act, see [Unintended restrictions](#unintended-restrictions).
- `operations/labels.py:69` `refusal` (the label `ci`)
  - Agent: the hosted orchestrator, whose profile has `github.update_pull_request`, is refused the label before a defect-free Review 1 (`label_forbidden`).
  - Person: sets it on GitHub at any time.
  - Effect: the light checks of a draft start only after the review, or when the person sets the label.
  - Verdict: `unintended`, group C (C5), **repaired** by #4990 for its main session; a connected agent has no such operation.
- `operations/releases.py:44` and `:89` `refusal` (`github.merge`)
  - Agent: a merge into `main` is refused `merge_release_base`, also in a repository that has no `develop` and works on `main` directly.
  - Person: merges there on GitHub, with the same GitHub account.
  - Effect: the operation merges no pull request of such a repository, and the person has to do it.
  - Verdict: `unintended`, group C (C4), **repaired** by #4990 in the person's own act, see [Unintended restrictions](#unintended-restrictions).
- The hosted orchestrator's session has a narrower profile of operations than a task session, for example without a commit (ADR-2807 section 3).
  - The routes of the hub stay open to its agent, apart from the steps named here.
  - Verdict: `not full access`, because the limit is on what its session requests.
- `operations/readying.py:328` `draft_hold`
  - A session does not take a pull request out of draft that a person set to draft.
  - Verdict: `not full access` (ADR-1905 section 1); a connected agent uses `pr ready --own-account`, which is the person's act named above.
- `records/routes.py:295`, `:321` and `:335` (to-dos done, dropped, opened again)
  - The route takes the user's agent like the user; only the operation of a session is refused.
  - Verdict: `equal`.

### contexts, watchers, models, milestones and whiteboards

- `watchers/changes.py:193`, `watchers/mentions.py:88`, `contexts/who.py:71`, `contexts/involvement.py:446`
  - The author is resolved to its person before it is compared.
  - Verdict: `equal`.
- `watchers/routes.py:74`
  - The refusal is for a support person who is no member of the workgroup.
  - Verdict: `equal`.
- `contexts/store.py:266` and `:469`, `models/dfx.py:235`, `models/outbox.py:280`
  - The refusal is for a device.
  - Verdict: `not full access`.
- `models/choice.py:134`
  - The owner of the task is compared with the user.
  - Verdict: `equal`.
- `milestones/service.py:1033`, `:1146`, `:1156`, `:1188`, `:1206`
  - The manager and the contributor are read for the user; the event is stored with its signing author.
  - Verdict: `equal`.
- `whiteboards/projection.py`
  - It compares no author.
  - Verdict: `equal`.

### workgroups, repositories, GitHub and boards

- `github/identities.py:402`, `github/routes.py:183`, `:252` and `:280`, `ghmirror/routes.py:127`, `boards/ranks.py:508`, `worklogs/store.py:209` and `:218`
  - Each refusal reads a right or a role of the user.
  - Verdict: `equal`.
- `github_budgets/routes.py:234`, `webhooks/routes.py:282`, `ciplace/store.py:255`, `outbox/`, `launcher/`, `capacity/starts.py:1571`, `github/routes.py:503`
  - Each check is about the kind or the assignment of a device.
  - Verdict: `not full access`.
- `workgroups/`, `repos/`, `workflows/`, `workitems/`, `workplan/`, `placement/`, `vmswitch/`, `handling/`, `mainagents/`, `monitor/`, `monitoring/`, `supervision/`
  - Their routes act as the user and tell no agent apart.
  - Verdict: `equal`.

### Packages without a difference

- Of the ordered packages: `openpulls`, `prflow`, `pulls`, `cicontrol`, `earlystop`, `movedtarget`, `notices`, `failover`, `urgency`.
- Of the packages in no other part: `analysis`, `attention`, `consumption`, `crypto`, `dates`, `db`, `deliveryledger`, `dfx_app`, `downloads`, `evaluation`, `glance`, `guestlink`, `health`, `images`, `jobs`, `methods`, `offers`.
- Also `relay`, `reports`, `runplace`, `scheduler`, `stream`, `telemetry`, `usage`, `workplace` and the modules directly below `src/agent_hub`.
- No refusal or limit that rests on the kind of an agent was found in them.

## Unintended restrictions

- `mergepolicy/constraints.py:330` `publish`, **repaired** by #4743
  - Route: `PUT /v1/workgroups/{wg}/merge-constraints`, also when the command that saves the settings of a workgroup calls it.
  - Effect before: the constraints an agent with an identity of its own saved never applied, and pull requests waited with `constraints_unjudged`.
  - Repair: a person also sets the constraints of an event their own connected agent wrote (`_own_agent` reads whose agent it is from `hub.agent`), and the module's description says so.

- Ready in a repository the hub keeps no facts of, group C (C3): `operations/readying.py:754`
  - Operation: `github.update_pull_request` with `draft` false, refused with `ready_rule=not_coordinated`; `github.merge` then answers `merge_unsupported`, because the pull request is still a draft.
  - Reach: the hosted orchestrator asks for Ready with this operation (`profiles/model.py:178`).
    Its built-in profile has no `github.merge`; its `pr merge`, like `pr ready` and `pr merge` of a connected agent, is the person's own act there, which C1 keeps.
  - Repair, by #4990: the executor marks the pull request ready and merges it with the person's own account for their agent with full access, which signs that act itself, and GitHub judges the right of that account.
    The operations keep their refusals, because a session asks with them.
- A merge into `main` where `main` is the working branch, group C (C4): `operations/releases.py:44` and `:89`
  - Operation: `github.merge`, refused `merge_release_base`.
    The device only measures the base against the names the hub sends (`src/agent_runner/github/merge_release.py:102`).
  - The same fixed names decide at `merging/requests.py:1062` (`release_pull`), `records/outside_merge.py:130` (`held:release_base`) and `personacts/store.py:388` (`release_base`).
  - The hub knows better already: `mergepolicy/profile.py:115` gives such a repository the stage `main_direct`, but the refusal comes before that assessment.
  - Repair, by #4990: in the person's own act, what a release base is follows from the repository (`personacts/outside.py` `working_base`) and not from the name of the branch alone; the operation of a session goes on by the name.

For C3 and C4 the ability has to exist for an agent with full access.
The written working rules on who merges into `main` without an order stay as they are, and a limit of an ordinary task session stays `not full access`.
Pull request #4749 names both, and #4990 repairs them.

No other place in these packages refuses, limits, delays or ignores an agent with full access without a written decision that names the case.

## Kept for the person today, to be opened

### The person's passkey or own act

- Release approval, group B (B1): `release/routes.py:162`, `agents/scope.py:69`
  - Blocks: every agent at `POST /v1/workgroups/{wg}/release-approvals`.
  - Decision: ADR-1821, ADR-849 section 5 and ADR-1528 section 3.
  - Protects: a production release of the platform's own repository has the passkey signature of a person.
  - Without it: an agent could release to production with no gesture of a person.
- Act on GitHub as the person, group C (C1), **repaired** by #4990: `personacts/routes.py:111`
  - Blocks: `POST /v1/orgs/{org}/person-acts` without the person's confirmation.
  - Decision: ADR-3726, ADR-3819 and ADR-1750 section 5.
  - Protects: a write under the person's own GitHub account, past conditions of the platform, is the act of that person.
  - Without it: an agent could merge or approve in the person's name past open conditions, and no signature of the person would exist.
- Registering a deploy target, group B (B3): `deploy/routes.py:142`
  - Blocks: `POST /v1/workgroups/{wg}/deploy-targets` without the person's confirmation.
  - Decision: ADR-849 section 4, ADR-1528 section 3 and ADR-1750 gap G1.
  - Protects: which device and which keys approve production.
  - Without it: an agent could name the keys that later approve a deploy.
- Approving a deploy, group B (B4): `deploy/routes.py:323`
  - Blocks: `POST /v1/deploy-targets/{id}/signatures` without the person's confirmation.
  - Decision: ADR-849 section 3, ADR-1528 section 3 and ADR-1750 gap G1.
  - Protects: the approval of a production deploy is a person's.
  - Without it: an agent could store an approval that no person gave.
- Making a session the main orchestrator, group A (A3), opened since by ADR-5003: `agents/scope.py:111` and `:115`
  - Blocks: `POST /v1/sessions/{session}/orchestrator` and `POST /v1/agent-pairings/{pairing_id}/orchestrator-handover` without the person's confirmation.
  - Decision: ADR-082 section 6.4, ADR-1528 section 3 and ADR-1750 gap G1.
  - Protects: which session receives the user's identity.
  - Without it: an agent could hand the user's identity to a session by itself.

### Written decisions that rest on no passkey

These three need no gesture of the person, and each is a defect as well.
Pull request #4749 repaired the first two at the hub; their entries describe the code before it.

- Starting a review of a release: `tasks/service.py:600` `_check_review`
  - Blocks: `POST /v1/tasks` with `release_review` for every agent.
  - Decision: `docs/platform/pull-request-records.md`, "How a release is recorded", `docs/platform/spec/03-api.md` section 4.6 and the action `release-reviews` of `docs/platform/agent-parity.md`.
  - Protects: no session orders the review of its own release.
  - Without it: a connected agent of a person with a live grant for `main` could start the review, and the check of that grant would stay.
  - Note: the reason covers sessions only, while the check also refuses a connected agent and the hosted orchestrator, whom the person has to replace with a click.
  - **Repaired** by #4749 (B6): `_check_review` admits an agent with full access (`full_access` in `agents/store.py`) as `_canary_of` does, and the three texts say so.
- The actor of a rule: `automation/engine.py:179` `_person`
  - Blocks: a rule takes a change by any agent for a change by no person.
  - Changes concerned: creating a task, changing its fields and closing it, through `POST /v1/tasks`, `PUT /v1/tasks/{task}/fields` and `POST /v1/tasks/{task}/close`.
  - Decision: ADR-906 section 8, "The actor of a trigger", with reference to KONZEPT E-72 and ADR-636.
  - Protects: a rule never takes the act of an agent for an act of the person.
  - Without it: a change by a connected agent would match a condition on its person, and an action on the actor would reach that person.
  - Note: E-72 and ADR-636 are about the agent of a task, while the check also covers a connected agent, and nothing tells the user that the rule did not act.
  - **Repaired** by #4749 (D14): `_person` takes the user as the actor when the agent of the audit row does not act as a session, and ADR-906 section 8 is amended.
- The lead between two orchestrators of a user: `orchestration/gate.py:252` `check`
  - Blocks: the 37 writes of `GUARDED` for the hosted orchestrator or a named agent while another orchestrator of the user leads the target.
  - Decision: ADR-2807 section 1 and `docs/platform/spec/11-agent-access.md`.
  - Protects: two orchestrators of one user do not write on the same task or pull request.
  - Without it: both could prompt, close or merge the same work at once.
  - Note: no person is needed to go on, because the agent ends or takes over the lead with `force` at `POST /v1/me/orchestration/leads`, and an agent without a declared name is not held back.

### Limits that bind an agent by text only

- ADR-1905, amendment of 2026-12-22, kept a merge grant into a release base and the merge freeze with the person; ADR-4749 lifts it (group B, B7).
- The hub does not enforce this for a connected agent or the hosted orchestrator: `merging/routes.py` refuses only sessions, so no request fails.

## Attribution

- These places only record who acted, with agent and person: `tasks/service.py:470` and `:1226`, `tasks/queue.py:184`, `sessions/prompts.py:628`, `sessions/device_state.py:586` and `:629`, `sessions/starts.py:36`, `sessions/taskstate.py:90`.
- Also `modes/choice.py` (the way a mode was chosen), `whiteboards/read.py`, `contexts/store.py`, `records/store.py` (`created_by`), `orchestration/routes.py`, `deploy/targets.py:190`, `workflowruns/store.py:351`, and the `actor_kind` of the audit rows.
- `tasks/service.py:470` writes the origin `browser` for a task an agent created; the audit row names the agent beside it.
- `monitorops/notices.py:104` sends the hosted orchestrator an additional notice when a turn ends, which restricts nothing.

## Texts that no longer match the code

Both were found at the commit named above and are corrected by #4749.

- The action `release-canary` of `docs/platform/agent-parity.md` did not say that the hub admits a connected agent once the person's approval exists.
- `docs/platform/spec/03-api.md` and `docs/platform/pull-request-records.md` said that only a person drops a to-do, while the hub also takes the agent of that person.
