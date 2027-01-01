# ADR-3726: What a person may do on GitHub works on the platform

Status: Accepted (2026-12-28), on the owner's order of that day that the platform is never stricter than GitHub for merges and comparable actions (rule [E-102](../KONZEPT.md#e-102)).
It amends [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) sections 1, 2 and 4 to 7 and [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) sections 1, 4, 5, 7, 8 and 12, whose new section 16 describes the release.
It also amends what [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), [ADR-1298](1298-no-ready-before-review-1-and-review-2.md) and the decisions that build on them say about a person; each names this ADR.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28, not built yet): an act needs that the person reaches the repository through the platform.
For everybody else its page and its order answer as for an unknown repository.
Reading is enough, an admin of the organization always reaches it, and no grant or write access is added; GitHub goes on judging the right at the write.
Amended by [ADR-4405](4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md) (2026-12-29) for "Ready, checks and comparable actions": a task of an admin records a review of any task's pull request, and a head the hub has not seen yet refuses no review record as outdated.
Amended by [ADR-4463](4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md) (2026-12-30) for the same section: an admin starts the platform's checks in every workgroup and past a missing Review 1, and a pull request outside the core repositories gets them too.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): point 9 is superseded where only the person gives an act on GitHub with their own account; their agent with full access gives it with its own signature, and the audit names both.
Since 2027-01-01 (pull request #4990) the central executor also takes an act that agent signed, when its own verified logs name the agent's full access; a session, a subagent and an automatic path still give none.
Extended by [ADR-4767](4767-rules-documents-change-alone-and-with-an-admins-release.md) (2026-12-31): `rules_mixed` and `rules_release` are two more conditions a person passes over by naming them.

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
| `src/agent_hub/cistart/store.py:345`, `:348` | a start of the light checks before Review 1; open to an admin since ADR-4463 |
| `src/agent_hub/operations/dispatch.py:67`, `src/agent_hub/operations/labels.py:48` | a session's start of light checks, the label `ci` |
| `src/agent_runner/github/actions.py:331` | a session's re-run of a run that is not its own |
| no place in the code | approving, closing and reopening a pull request: the platform has no such action for a person |

## Decision

1. **One act through the person's own account.**
   A person merges, marks ready, approves, closes or reopens a pull request, re-runs a run (`rerun`) or starts a workflow (`dispatch`) with a device request `github.person_act`, sealed to the central executor.
   Only the central executor carries it out, with the person's own connected GitHub account, never with the App and never on a runner device.
   GitHub judges that account's rights at the write, so nobody gains a right.
   An account an operator installed for a person is not theirs: the page shows neither its right nor an act, says that no own account is connected and offers the connection.
   No release needs this act: the passkey approval is enough, and the App writes ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 7, amendment of 2026-12-28).
2. **A lock becomes a warning for the person GitHub would let through.**
   The page shows each condition of the platform that does not hold, and beside it the act.
   It is offered by the right GitHub gives the person's account in that repository.
   What GitHub itself requires (`blocked`, `behind`) is such a condition too, because its bypass lists name others than administrators and the hub does not see them: GitHub refuses the write of an account that may not pass it.
   Without the needed right (`write` for a merge) the lock stays a lock.
   So do a merge conflict, a pull request in the wrong state and a head that moved.
   The act asks for no merge grant.
3. **The bypass is explicit and complete.**
   The request names every condition the person passes over, as the page showed it.
   The hub computes the conditions again and refuses a list that leaves one out.
   The checks of the head count as one condition, because they move by themselves: who passes over an open check passes over the checks in every state.
   Only `checks_unread` has to be named itself, because it stands for a whole assessment that was not read, its reviews and migrations included.
   Once the act is ordered, a check that moves holds it no more; GitHub itself judges what its rules require.
4. **Every act is audited** as `pr.person_act`: who, which act, the pull request and head, what was passed over, the right and the time it was read, and later the outcome.
5. **The right is read in the background.**
   A client names the GitHub account of its person, which it knows from the sealed record, once when the app starts and with every page of a pull request.
   A job reads the collaborators of each kept repository with the App every 120 seconds, never inside a request, and keeps the right of the named accounts.
   The name proves nothing: it decides only what the page offers.
   Before every write the central executor names the account it really opened, and the hub confirms the named one or replaces it and judges the right again.
   The page names the account that writes before the person confirms, and the order is bound to it: another account by then writes nothing (`account_changed`), and the person confirms again.
   GitHub judges the real account at the write.
   What the pages show of an act - its conditions, what refuses it, the person's right and what came of it - is worked out outside the request and stored (rule [E-101](../KONZEPT.md#e-101)).
   The job `personacts.offers` does that every five seconds for every kind of person at once, that is for each role GitHub knows, so a page only selects the row of the asking person.
   An order and the write are still judged from the tables themselves, so a page that is some seconds old lets nothing through.
   Before that write the hub also checks again that the person is still a member of the organization, and for a release that they still write in its workgroup and that the approval, its key and the target still hold, exactly as before a merge of its own.
   A rollout writes nothing on GitHub, so nothing there would judge the account: without a merge grant of `main` it asks for an account GitHub itself named for the person's token (ADR-3819).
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
   The person signs the pull request's node ID as well, so the hub can name no other draft to mark ready at the write.
   The page has that ID from the hub: a wrong one shown there could mark another draft ready, but nothing is merged then, because GitHub's answer must name the pull request of the act.
   How the command line asks a person for one is [ADR-3819](3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md).

There is no feature switch.

## Limits

- The hub does not see who may pass GitHub's own rules.
  The page offers the merge past them to every account that may write, and GitHub refuses the one that may not pass them.
- After the order, an assessment that can no longer be read holds the act no more either, so a condition it hid is not named again.
- The acts above cover the repositories whose pull requests the hub keeps; [ADR-3819](3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md) brings them to every other one.
- The hub offers an act only while the right it read is not older than 15 minutes.
- For a merge that is no release, the named conditions come from the stored decision of the pull request, which does not judge the workgroup's own merge criteria ([ADR-094](094-rights-profiles-and-agent-roles.md)).
  Such a criterion neither holds the act nor stands in its list; the approval of a release lists it.

## Consequences

- The conditions of the hub's own merges, of auto-merge and of sessions do not change.
- A write is made once.
  GitHub pins the head of a merge and of an approval only; Ready, a close and a reopening take the pull request as it stands at the write, also after a new push, and the dialog says so.
- The merge of a draft is two writes: Ready, then the merge.
  When GitHub refuses the merge, the draft stays ready, and the dialog says so before the confirmation.
  A draft is a condition of its own also while the assessment of its head is unread, so nobody marks one ready unseen.
- GitHub pins the head of a merge, never the branch it goes into.
  The hub compares the branch when it lets the act be written, and for a draft the executor compares GitHub's answer to Ready once more before the merge.
  A pull request whose base changes in the moment after that is still merged into the new one, as on github.com.
- The same act on the same pull request ends the one before it that nothing was written for, on every executor.
  One that already has its permission stays as it is, because it may have been written.
- The outcome of an act is the central executor's report of GitHub's answer; only the merge of a release is confirmed by the hub's own facts before it counts as merged.
  When the answer is lost, the page says so, and the page of the pull request shows what the hub reads of it next.
- A change of the right at GitHub shows on the page after the next read; the write is judged by GitHub at once.
- The release text is valid for 24 hours.
  After that its gate outside this repository has to propose the merged release again, which is a change of that gate.

## Alternatives

- A place on the bypass list of the ruleset for the App: rejected, because everyone who can order a merge at the hub would then pass GitHub's rules.
- The person's GitHub token at the hub: rejected, because the hub never holds it.
- Weaker conditions for everyone: rejected, because the rule widens what a person with the right can do and changes no condition for others.
- An administrator's role on the platform as the right: rejected, because the right is the one GitHub gives.
