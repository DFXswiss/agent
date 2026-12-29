# Runbook: the one-step release on the pull request `staging` -> `main`

Scope: what a person does to release DFXswiss/agent to production with one approval on the page of the release pull request ([ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md)), and what has to be true before that approval is offered.
The set-up of the keys an approval counts for is in [release-gate-trust.md](release-gate-trust.md); the path without this approval is in [platform-release.md §0](platform-release.md#0-the-hubs-release-step-by-step).

## 1. What nobody has to do

The release automation opens the pull request after a push to `staging`, and the platform does the rest by itself.

- No task, no link and no session: the page of the pull request, `https://agent.dfx.swiss/github/DFXswiss/agent/pull/<number>`, shows the release approval for every workgroup where the person holds a live release grant.
- No "Ready for review": the automation opens the pull request ready, not as a draft.
- No approval of a held workflow run: GitHub holds the first `pull_request` run of the gate, but the automation starts the gate itself on `staging`.
  Approving the held run later is not needed: it judges by the same rules, or ends as superseded when it is the older run.
- No GitHub account: the approval is the passkey alone.
  The platform's GitHub App gives the review GitHub asks for and merges, both in the name of the person who approved.
- No reading by hand: the hub reads the head's checks by itself.
  "The hub has not read the checks of this commit yet" is a state of seconds after a new commit.

## 2. Before the approval, the regular way

Each point holds for exactly the newest commit of `staging`; a further merge into `staging` starts them again.

1. The light checks of the commit end green: `static` and `check`.
   The push to `staging` started them.
2. The rows of the heavy tests and of the response times on that commit are renewed within 72 hours and passed, or are ignored until a time ahead ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md)).
   The job summary of the run `release gate` names every row that holds.
3. A person with a release grant starts the release review and the security review with the two buttons of "Reviews of this release" on the page, and both end as passed.
   A finding that holds is fixed through `develop` and `staging`, which makes a new commit.
4. A listed recorder posts the result of each review as a comment on the pull request at GitHub, because the gate of this repository reads only these comments.
   The recorders are the accounts in the repository variable `A38_RELEASE_RECORDERS`; the comment is written by the person, never by an app, and is never edited.
   One comment per review, with the full commit:

   ```text
   <!-- A38-RELEASE-RECORD:v1 {"kind":"release-review","head":"<40 characters>","result":"pass"} -->
   ```

   ```text
   <!-- A38-RELEASE-RECORD:v1 {"kind":"cloudflare-security-review","head":"<40 characters>","result":"pass"} -->
   ```

5. A person re-runs the newest run of the gate, once points 1 to 4 hold: GitHub, "Actions", "release gate", the newest run, "Re-run all jobs".
   No comment and no other run starts it again ([ADR-1065](../adr/1065-a38-test-and-review-protocol.md) section 13).
   The 72 hours are judged at that moment, so a release long after it needs one more re-run.
6. The status `release gate` of the commit is green, and the page offers "Check the release request and approve" within a minute.

## 3. Before the approval, the administrator's exception

An administrator of the organization on the platform may release although checks did not pass, in place of points 1 to 5 ([ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 12).

- The button "Release anyway (1 check open)", with the number of open checks, stands in place of the approval; above it the page of the approval names every check that failed, is missing or still runs, `release gate` among them.
  The administrator reads the names and presses the button, and the gesture follows; the names and the decision are logged.
  With more than ten open checks the button leads to the page that lists all of them, where they are confirmed first.
- It needs no further step: neither the reviews nor their comments nor a re-run of the gate.
  The exception then covers that the reviews are missing, so it is a decision, not a shortcut for every release.
- It covers checks only.
  A draft, a conflict with `main`, a requested change, a failing migration check or a rule of the workgroup still holds.
- It is not possible for a check GitHub itself requires on `main`, nor for one the hub cannot name; the page says so.
- A person who is no administrator gets no such button: "only an admin of this organization on the platform may release anyway".
- Where this exception does not reach, section 3a may.

## 3a. The release through the person's own GitHub account

A person whose GitHub account may merge into `main` releases with any open condition, without a release grant ([ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 16).

- No release needs this: the page offers it only to a person who connected a GitHub account of their own, and only where sections 3 and 4 are closed to them.
- It needs the right to write in the workgroup of the target, a GitHub account connected in the settings, a role on `DFXswiss/agent` that may write, and a passkey on the device's allowlist.
  What GitHub's own rules hold is an open condition too; GitHub refuses the merge of an account that may not pass them.
- The page names every open condition, for example a failed check, a missing review or the merge freeze.
  The person reads them, confirms them and approves with the passkey as in section 4.
- The central executor merges with the person's account, and the rollout follows by itself.
  When GitHub refuses the merge, the page says so, and the same release text may be approved again while it is valid.
- Not possible while the pull request has a conflict with `main`, is closed or has no fresh facts, or while no central executor is online.

**A release that was merged on GitHub** is rolled out from the same page, without SSH.

1. Open the page of the merged release pull request and approve its release request with the passkey; the one condition to confirm is that it was merged on GitHub.
2. The hub takes it when the pull request was merged at exactly the head the release text names, and orders the rollout of that merge.

Its limits:

- The device must have proposed the release text before, and the text is valid for 24 hours.
  After that its gate outside this repository would have to propose the merged release again, which it does not do today; the release then goes the way of [platform-release.md §0](platform-release.md#0-the-hubs-release-step-by-step).
- Without a merge grant of `main` the person's GitHub account must be confirmed by an earlier act on the platform, for example an approval of a pull request; the page says so otherwise.
- One merge after the other: the device deploys only the merge whose parents and tree the text names.
  Roll out one release before the next one is merged.

## 4. The one approval

1. Open the page of the pull request and read the section "Release to production": the commit, its pull requests, its checks, its migrations and its switches.
2. Press "Check the release request and approve", read every line of the release request on the page it opens, press "Approve with your passkey" there and confirm with the passkey you sign in with; the operator must have allowlisted that key once ([release-gate-trust.md](release-gate-trust.md)).
3. The platform's App gives the review at GitHub in your name, the hub merges, and the target deploys exactly that merge.
   The page follows the merge by itself, and the section "Release to production" of the pull request's page shows the rollout until production runs the commit; nothing is left to press.

## 5. When the page does not offer the approval

The page names one reason at a time; each entry begins with the words of the page and says who removes the reason.
For a person whose GitHub account may merge into `main`, each of these reasons but a conflict, a missing deploy target, a missing proposal and missing facts is a condition to confirm (section 3a).

- No section "Release to production": the person has no live release grant of `dfxswiss/agent` into `main`, or no write access, in any workgroup.
  A merge manager gives the grant in the workgroup's settings.
- "This workgroup has no deploy target": the grant is in another workgroup than the target `agent-core/agent-hub`.
  A merge manager gives the grant in the workgroup of the target.
- "The target has not proposed a release of this pull request yet": the device proposes by itself within minutes; when it does not, an operator looks at the device.
- "The hub has not read the checks of this commit yet" for longer than two minutes: the hub's reader is behind; its log names the pull request (`pulls.facts` late), and an operator looks at the reader.
- "Checks of this commit did not pass; only an admin of this organization on the platform may release anyway": what a person who is no administrator reads for every check that is not green, also for one that still runs or has not run.
  The list of checks above it names each; for `release gate` see the table below.
- "Checks of this commit did not pass; look at each open one and confirm them to release anyway": an administrator reads it when a check failed.
  Either its cause is removed, or section 3 applies.
- "Checks of this commit are still running": an administrator reads it while a check runs, or while `release gate` waits.
- "A check this commit needs has not run": an administrator reads it when a check is missing.
- "Checks did not pass that the hub cannot name one by one": no exception is possible; a person looks at the checks of the commit at GitHub and repairs them, or re-runs the gate once they ended.
- "The hub has no fresh reading of which checks GitHub requires on main": no exception is possible until the hub read the rules again, which it does by itself; when it lasts, an operator looks at the hub's reader.
- "The pull request is still a draft": a person made it one; press "Ready for review" at GitHub.
- "The pull request has a conflict with main": the branches diverged; the run of `auto-release-pr` names the commit (`CONTRIBUTING.md` of this repository).

After the approval the page names why the merge did not come; the same request is then approved again while it is valid:

- "The platform's central executor cannot use the organization's GitHub App": an operator releases the organization's credentials to the central executor once ([central-executor.md](central-executor.md) section 13).
  If they are released already, the App's record names no installation for the account DFXswiss, or the App is no longer installed on the repository: install it there and store the App's record anew.
- "GitHub does not let the platform's GitHub App write an approval": the installation of `dfx-agent` on the repository lacks `pull_requests: write` or `contents: write`; an administrator of the organization grants it at GitHub.
- "A rule of GitHub blocks the merge" after the page said "GitHub approval: given": GitHub does not count the App's review.
  Then only a bypass entry for the App helps: ruleset of `main` (21100936), rule "Require a pull request before merging", bypass actor of the type "Integration" with the App `dfx-agent`; the owner decides it, nobody else ([ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 7).

The state of `release gate` says what is left:

| `release gate` | Meaning | What to do |
| --- | --- | --- |
| missing, light checks run | Nothing but running light checks is open, so the gate posts nothing yet ([ADR-3794](../adr/3794-a-run-that-is-running-shows-as-running.md)). | Wait; it posts its status after them. |
| missing, no light check runs | The start of the gate failed, or the pull request is older than this path. | Start it by hand, as below. |
| running (`pending`) | Something of section 2, points 1 to 4, is open. | Read the summary of its newest run, do it, re-run that run. |
| failed | A light check, a result row or a review did not pass, or a row is older than 72 hours. | Repair what the summary names, then re-run that run. |

To start the gate by hand: "Actions", "release gate", "Run workflow" on `staging` with the number of the open release pull request.
With a wrong number the gate judges nothing, sets its status to `pending` and ends red.
Then start it again with the right number; a re-run would repeat the wrong one.
