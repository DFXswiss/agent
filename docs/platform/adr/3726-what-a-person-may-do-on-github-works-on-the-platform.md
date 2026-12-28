# ADR-3726: What a person may do on GitHub works on the platform

Status: Accepted (2026-12-28), on the owner's order of that day that the platform is never stricter than GitHub for merges and comparable actions (rule [E-102](../KONZEPT.md#e-102)).
It amends [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) sections 1, 2 and 4 to 7 and [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) sections 1, 4, 5, 7, 8 and 12, whose new section 16 describes the release.
It also amends what [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), [ADR-1298](1298-no-ready-before-review-1-and-review-2.md) and the decisions that build on them say about a person; each names this ADR.

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-62](../KONZEPT.md#e-62), [E-88](../KONZEPT.md#e-88), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: beside every refusal of the platform a person sees the same act through their own GitHub account, names what they pass over, and GitHub alone decides whether that account may do it.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-28 three releases of DFXswiss/agent were merged on GitHub by an administrator while the platform showed them as blocked.
The platform offered no way past its own conditions, and no rollout followed, because the hub takes a release approval only before the merge.

The hub merges as its App.
The App is on no bypass list of a ruleset, so GitHub refuses its write past a required check or review, whoever ordered it.
A way past such a rule therefore needs a write in the name of the person who holds that right.

## The places that are stricter than GitHub

Read in the source at `d4304cc5`, before any change.

### Merging

| Place | What it refuses |
| --- | --- |
| `src/agent_hub/merging/requests.py:363` | a pull request no task of the workgroup is linked to (`not_found`) |
| `src/agent_hub/merging/requests.py:388`, `:777` | every merge into `main` of DFXswiss/agent without a release approval |
| `src/agent_hub/merging/requests.py:733`, `:745`, `:746` | a session's merge: a release base, an opt-out, the switch that is off |
| `src/agent_hub/merging/requests.py:791` | a person without a merge grant, also an administrator (`no_grant`) |
| `src/agent_hub/merging/requests.py:794` | every merge while the organization's merges are frozen |
| `src/agent_hub/merging/managers.py:85` | an administrator who is no merge manager sets no grant |
| `src/agent_hub/merging/executor.py:310`, `:314` | the write once the right in the workgroup or the grant is gone |
| `src/agent_hub/merging/executor.py:347`, `:349` | the write without the assessment, or after its version changed |
| `src/agent_hub/merging/executor.py:193`, `:195` | a head the assessment does not pass, or with a recorded merge blocker |
| `src/agent_hub/mergepolicy/assess.py:77` | for good: fork, protected path, another base, release head |
| `src/agent_hub/mergepolicy/assess.py:172`, `:185` | a release without its reviews, checks and gate |
| `src/agent_hub/mergepolicy/contract.py:41`, `:45` | a person's merge waits for checks, text, migrations and change requests |
| `src/agent_hub/mergepolicy/constraints.py:97` to `:103` | the workgroup's own criteria, for everyone |
| `src/agent_hub/operations/releases.py:39` | a session's `github.merge` of a release |
| `web/src/ui/merges/MergeRequestSection.tsx:16` | the page offers no merge on GitHub, whatever the person's role there |

### The release approval

| Place | What it refuses |
| --- | --- |
| `src/agent_hub/release/overview.py:124` to `:133` | not open, frozen, facts missing, conflict, unclear, overview missing |
| `src/agent_hub/release/exception.py:445` | the checks were not read yet |
| `src/agent_hub/release/exception.py:448` | a draft, a requested change, migrations, GitHub's own word on the merge |
| `src/agent_hub/release/exception.py:450` | the workgroup's criteria |
| `src/agent_hub/release/exception.py:451` | checks that failed, are missing, run or are unclear |
| `src/agent_hub/release/exception.py:478` | the exception, for everyone who is no administrator on the platform |
| `src/agent_hub/release/exception.py:480`, `:482` | the exception, while GitHub's rules are unread or for a check GitHub requires |
| `src/agent_hub/release/exception.py:90` | the exception for more than 50 checks |
| `src/agent_hub/release/approvals.py:489` | a person without a release grant |
| `src/agent_hub/release/approvals.py:504` | a release that was merged already (`not_open`), so no rollout can follow |
| `src/agent_hub/release/gate.py:172` | the write without a counting approval, or after a fact moved |

### Ready, checks and comparable actions

| Place | What it refuses |
| --- | --- |
| `src/agent_hub/operations/readying.py:129`, `:310` | a session's Ready; a person has no way to Ready at all |
| `src/agent_runner/github/ready_rule.py:29`, `:36` | Ready without its reviews, a new pull request that is no draft |
| `src/agent_hub/workflowruns/target.py:215` | a run on `develop`, `staging` or `main` for everyone but an administrator |
| `src/agent_hub/workflowruns/target.py:269`, `:271`, `:308` | a run on a fork's branch, on one with several pull requests, without write rights in a linked workgroup |
| `src/agent_hub/workflowruns/target.py:311`, `:331` | a run before Review 1, a workflow the catalogue does not list |
| `src/agent_hub/cistart/store.py:345`, `:348` | a start of the light checks before Review 1 |
| `src/agent_hub/operations/dispatch.py:67`, `src/agent_hub/operations/labels.py:48` | a session's start of light checks, the label `ci` |
| `src/agent_runner/github/actions.py:331` | a session's re-run of a run that is not its own |
| no place in the code | approving, closing and reopening a pull request: the platform has no such action for a person |

## Decision

1. **One act through the person's own account.**
   A person merges, marks ready, approves, closes or reopens a pull request, re-runs a run (`rerun`) or starts a workflow (`dispatch`) with a device request `github.person_act`, sealed to the central executor.
   Only the central executor carries it out, with the person's own connected GitHub account, never with the App and never on a runner device.
   GitHub judges that account's rights at the write, so nobody gains a right.
2. **A lock becomes a warning for the person GitHub would let through.**
   The page shows each condition of the platform that does not hold, and beside it the act.
   It is offered by the right GitHub gives the person's account in that repository.
   What GitHub itself requires (`blocked`, `behind`) is offered only with the right `admin`; without the needed right the lock stays a lock.
   So do a merge conflict, a pull request in the wrong state and a head that moved.
   The act asks for no merge grant.
3. **The bypass is explicit and complete.**
   The request names every condition the person passes over, as the page showed it.
   The hub computes the conditions again and refuses a list that leaves one out.
   The checks of the head count as one condition, because they move by themselves: who passes over an open check passes over the checks in every state.
   Once the act is ordered, a check that moves holds it no more; GitHub itself judges what its rules require.
4. **Every act is audited** as `pr.person_act`: who, which act, the pull request and head, what was passed over, the right and the time it was read, and later the outcome.
5. **The right is read in the background.**
   A client names the GitHub account of its person, which it knows from the sealed record.
   A job reads the collaborators of each kept repository with the App every 120 seconds, never inside a request, and keeps the right of the named accounts.
   The name proves nothing: it decides only what the page offers.
   Before every write the central executor names the account it really opened, and the hub confirms the named one or replaces it and judges the right again.
   GitHub judges the real account at the write.
   A rollout writes nothing on GitHub, so nothing there would judge the account: without a merge grant of `main` it asks for an account the central executor has confirmed.
6. **A release with open conditions keeps its one button.**
   The approval with the passkey takes the act beside it and orders the merge through the person's account in place of the App's.
   A person whom GitHub lets merge into `main` needs no release grant for it.
   The key on the device's allowlist stays necessary, because it decides what production runs, and GitHub has no such step.
7. **A release merged on GitHub is rolled out from the page.**
   The hub takes the approval of the same release text also after the merge, when the pull request was merged at exactly the text's head and the last facts of that head, where the hub keeps them, name the text's base and tree.
   The order then has its merge already, and nothing is written to GitHub.
   The receiving device checks the merge commit, its parents and its tree itself, as before.
8. **A person's hold gives way to the person's own act.**
   A freeze, an opt-out and the switch hold what the hub does by itself and what sessions ask for.
   They are named in the warning like every other condition.
9. **Sessions keep their limits.**
   No session, no subagent and no automatic path gives such an act.
   The central executor takes only a request the person's own identity signed.
   How the command line asks for one is in the [amendment](#amendment-2026-12-28-every-repository-and-the-command-line).

There is no feature switch.

## Limits

- An account on a ruleset's bypass list that is no administrator is not visible to the hub.
  The page does not offer it the merge while GitHub's rule holds the pull request.
- For a repository the hub does not keep, it reads one pull request when a person names it, and knows no run of it ([amendment](#amendment-2026-12-28-every-repository-and-the-command-line)).
- The hub offers an act only while the right it read is not older than 15 minutes.
- For a merge that is no release, the named conditions come from the stored decision of the pull request, which does not judge the workgroup's own merge criteria ([ADR-094](094-rights-profiles-and-agent-roles.md)).
  Such a criterion neither holds the act nor stands in its list; the approval of a release lists it.

## Amendment (2026-12-28): every repository and the command line

On the day of the decision the owner, an administrator on GitHub, could neither take a draft out of draft nor merge it in a repository the hub does not keep.
The command line answered `not_kept`, and the owner merged on github.com.
Rule E-102 names no list of repositories and no kind of client, so three limits go.

### Every repository

1. The person names the pull request (`POST /v1/orgs/{org}/person-pulls`), on its page or with a command.
   The request stores the name in `hub.person_pull` and reads nothing at GitHub.
2. The job `personacts.pulls` reads it with the App's read access within seconds: state, draft, base, head, node ID, conflict, GitHub's own word on the merge, and the role of the person's account in that repository.
   It reads only a repository the organization's GitHub connection reaches.
3. The API serves the stored state with the time and the outcome of the read (`outside`): `read`, `unread` when GitHub did not answer, or `unknown`.
   `unknown` stands for a pull request that does not exist, a repository the connection does not reach and a private one the account may not read, so nobody learns that a private repository exists.
4. The row belongs to the person who named it: nobody else sees it, and no act of another person is judged from it.
   Its right counts for 15 minutes, like every other one.
5. The act pins base and head from that read, and GitHub judges the write.
   No condition of the platform exists there but the organization's merge freeze.
   What GitHub's own rules hold is a warning that needs the role `admin`.
   When GitHub said no word on its rules, as for every draft, that is a warning too (`github_unread`).
6. A merge into `main`, `master` or `staging` of such a repository stays refused (`release_base`).
   The hub cannot tell what a release of that repository needs; the text names the way that works, the merge on github.com.
7. `rerun` and `dispatch` stay with the kept repositories, because the hub keeps no run of another one.
8. A repository the hub keeps is never judged from such a read.

### The failed jobs

`rerun` takes `failed_only`: only the failed jobs run again, as GitHub offers it.
The field is in the sealed body only when it is true, so an executor from before this amendment refuses that one act (`act_invalid`) and reads every other one as before.
A run without a failed job is refused (`nothing_failed`).

### The command line

1. The person's own local agent and the hosted orchestrator ask for an act with the same route and `request` null.
   The route is an entry of `agents.scope.ORCHESTRATOR_EXCEPTIONS` ([ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) gap G1), so both need the person's step confirmation of exactly that request.
2. The confirmation stores and shows the whole act: repository, pull request, base, head, method and every condition passed over.
3. The person confirms it in the browser with a fresh passkey assertion, and the browser seals and signs `github.person_act` for exactly the act it shows.
   The hub keeps that request with the confirmation, takes it when the agent repeats its request, and never answers it to the agent.
4. So the central executor's check does not change: it takes only a request the person's own identity signed.
   An agent never signs an act, and no second kind of signature exists that the executor would have to trust.
5. An agent without a confirmation is refused (`human_only`), for example while the account has no passkey.
   An agent paired to a session is refused always (`mode_needs_instruction`).
6. `pr ready`, `pr merge`, `merge target` and `merge request` use the act in a repository the hub does not keep.
   In every other one `pr merge` and `pr ready` name it after a refusal, and `--own-account` asks for it.
   The command line never uses it for a release base; there the page and the release approval stay the way.
7. The tool names the GitHub account with its number from the person's own sealed record, as the browser does.
   Naming one changes no right.

A session keeps its refusals (`not_coordinated`, `merge_unsupported`), whose texts name the page and the command.

### Threats and the check that stops each

| Threat | Check |
| --- | --- |
| A forged confirmation | needs the person's passkey and the signature of the person's identity |
| A replayed request | one request ID, one use of a confirmation, one permission to write |
| Another repository, head or base | the executor compares the sealed act with the one the hub names |
| A head that moved | the merge names the head, and GitHub refuses another one |
| A hub that lies | it can hold an act back, never change one: only the sealed act is written |
| A session posing as a local agent | the pairing at the hub refuses it, and it cannot sign for the person |
| An agent that asks for the wrong act | the person sees the whole act and the agent before confirming |

Three limits stay:

- GitHub's merge names the head and not the base.
  In a repository the hub does not keep, a base changed between the last read and the write is not seen; the hub asks for a new read when the person confirms an agent's request, to keep that time short.
- An agent paired before [ADR-082](082-agent-own-identity.md) may still hold a copy of the person's identity key, and with it could sign as the person, as it could before this decision.
- A client can name an account that is not the person's.
  It then sees that account's role in a repository; the executor names the real account before every write.

The names of the repository, base and head of such a pull request are stored in clear, as `hub.pull_record_pull` stores them, because the hub has to judge them.

### Rejected

- A request the agent signs, which the executor checks against the agent's place in the key log and the confirmation: rejected, because the executor would have to trust the hub's word that the person confirmed.
- A read of GitHub inside the request: rejected by [E-93](../KONZEPT.md#e-93) and [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md).
- Keeping every repository of the organization: rejected, because the reader would read them all the time for one act.

## Consequences

- The conditions of the hub's own merges, of auto-merge and of sessions do not change.
- A write is made once, with the head pinned, and its result is confirmed by the hub's own facts.
  When the answer is lost, the page says so and the hub's facts show what came of it.
- A change of the right at GitHub shows on the page after the next read; the write is judged by GitHub at once.
- The release text is valid for 24 hours.
  After that its gate outside this repository has to propose the merged release again, which is a change of that gate.

## Alternatives

- A place on the bypass list of the ruleset for the App: rejected, because everyone who can order a merge at the hub would then pass GitHub's rules.
- The person's GitHub token at the hub: rejected, because the hub never holds it.
- Weaker conditions for everyone: rejected, because the rule widens what a person with the right can do and changes no condition for others.
- An administrator's role on the platform as the right: rejected, because the right is the one GitHub gives.
