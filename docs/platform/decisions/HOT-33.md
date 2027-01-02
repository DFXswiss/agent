# HOT-33 – decisions (GitHub writes through the fork of an identity that may only read)

Observed: a task asked for `github.create_branch` in private repositories of an organisation where its GitHub identity
has the roles pull and triage.
Reading worked (`github.list_pull_requests`, `github.get_pull_request`).
The pre-check
(`reach.check_write`, KOR-65) turned `permissions.push: false` into `repo_not_accessible` with the step
`check_access`, the pipeline held the operation 15 minutes for `github_access`, and at the end the message was rebuilt
from the held step without its "write" mark, so it read "has no access to <repo> (or it does not exist)".
The identity
had a fork of each repository, and earlier pull requests came from those forks.

1. **What the 15-minute hold is for.**
   KOR-25 (`github_connection`) and KOR-65 (`github_access`): the person who gave
   the instruction connects GitHub, installs the App, approves the OAuth App or authorises SSO at GitHub, and the
   runner then sees the new state by itself (a new credential, or the access check repeated every 30 s), so the held
   operation goes on without a new request of the session.
   A missing right to push is no such state: the usual way
   is the fork, and a role change by an owner of the repository is not something the session should wait for.
   The
   hold stays exactly for those two reasons; a read-only repository is never held.
2. **Fork by itself, for the whole class.**
   `github.create_branch`, `github.commit` and `github.push` route through
   `github.fork.route` after `GET /repos/{repo}`; `github.create_pull_request` through `fork.pull_route`.
   The session
   keeps naming the original repository (dedupe, allow-list, workspace directory `repos/<owner>/<name>` and the
   checkout stay as they are); the pre-check data carries the fork, the results carry `fork`.
3. **Finding the fork.**
   First `GET /repos/{login}/{name}` (one request in the common case) when it is a fork whose
   `parent` is the repository; else the repository's fork list for one owned by the identity, so a fork with another
   name is found.
   Forks in organisations of the identity are not searched (the identity's own account is GitHub's
   default target of a fork).
   HOT-56: the first request is only a shortcut; every answer of it other than that fork
   (also the redirect of a renamed fork's old name) leads to the fork list.
4. **Creating the fork at execution.**
   A fork is a write; it is created by the executor (after the hub registered the
   operation), never in the pre-check.
   GitHub creates forks asynchronously: the executor waits for the fork's default
   branch (1, 2, 4, 8 s) and otherwise fails retryable; a repeated `POST …/forks` answers the existing fork.
   `default_branch_only: false`, so a base branch other than the default exists in the fork as well.
5. **Bringing the fork up to date.**
   Before the branch is created, `merge-upstream` for the branch `from` names; the
   new branch itself starts at the commit resolved in the original repository (forks share their objects), so a fork
   branch that is missing or diverged (`404`, `409`, `422`) does not stop the operation and is left as it is.
6. **A commit before any fork.**
   A `github.commit` of a new branch with no fork yet takes its parent from the original
   repository (or the checkout) in the pre-check; the executor creates the fork and writes the commit there.
7. **Pull requests.**
   From the fork only when the identity may not push and the fork holds the head branch; a head
   that only the original repository has (made by someone with the right) stays a pull request within it.
8. **Exact refusal, own code.**
   `repo_read_only` (operation error code, additive, `contracts/changes/HOT-33.md`) when
   no fork can be used: the repository does not allow forks and the identity has none, GitHub refuses the fork, or the
   connection may not write the fork.
   The message names the account, its rights on the repository (`pull, triage`)
   and the next step (an owner gives write access or allows forks).
   It is never held.
   `repo_not_accessible` remains
   only for a repository the connection does not reach (`404`, organisation restrictions, SSO).
   The unused
   "check_write" sentence of `reach` is gone with it.
9. **Guide.**
   The session rules (`images/harness/RULES.md`) and the description of `request_operation` name the fork
   way and `repo_read_only`.
10. **Older guests.**
    The guest validates answers against its bundled contracts (HOT-23), so the guest version is
    0.8.0 and a guest before it (`guest_features.FORKS`) gets the answer of an operation, `get_operation`,
    `list_operations` and `list_workgroup_operations` without `fork` and with `repo_read_only` named
    `repo_not_accessible`; the message keeps the exact sentence.
    The hub and the events carry the real code.

## Addendum of 2026-12-31: the repository before a fork

Observed: tasks whose owner's own account may only read a repository the platform coordinates had their branches in that account's fork, and their pull requests came from there.
The hub starts no light checks for a branch in a fork, the heavy runs need green light checks, and the hub does not merge such a pull request (ADR-902, ADR-3478).
So these pull requests stood still without a word, although an organization's GitHub App enabled for the same workgroup could have written the repository.

The cause is the order of two decisions, not the person who instructed the task.
An own primary identity that signs acts without a look at its right to write (ADR-078, addendum of 2026-12-02), and point 2 above then goes to the fork because `permissions.push` is false.
The App was used only where a session named it as `github_identity`.

11. **The fork is the last way.**
    Before `fork.route` and `fork.pull_route`, a device whose acting identity may only read the repository asks the hub which account writes it (point 16).
    With an account named, `github.create_branch`, `github.commit`, `github.push` and `github.create_pull_request` act with exactly that one, by the rules of ADR-078 (addendum of 2026-12-31).
    Without one, because the workgroup has no App that writes the repository or the branch belongs to a fork, points 2 to 8 hold as before.
    Everything else is no decision of the hub, and then nothing is written and nothing goes to a fork (E-76, ADR-820): a hub that does not know the branch's place or which App reaches the repository, one that does not know the session and one of before the route are `upstream_error` with what is missing.
    Naming an account as `github_identity` in the operation is the way out where the hub lacks data: an App writes the repository, and an account that may only read it places the branch in its fork.
    An account chosen for the session, the task or by a default says nothing about the place, so its pull request with a head nobody knows is refused as well.
    A chosen account opens the pull request of a branch the hub knows in the repository from there, and the device looks for no fork.
    So does an account without any App beside it; where nobody knows the head of its pull request, the operation is refused as well.
    Where the hub says that the head lives in the fork, the pull request comes from there or is refused: without a fork, or with one that lacks the branch, it is `not_found`, never the repository in its place (#5535).
    A failure of the moment is no answer, and the operation is not sent to a fork for it: a hub that gives none is `upstream_error`, and an account check GitHub did not answer is held and repeated (HOT-52).
    An operation is held as well while the credential key of the named record is still on its way to the device.
    A named record this device may not use, or never opens, makes the operation `repo_read_only` with what is missing.
    A chosen identity is never replaced: the operation is `repo_read_only` and names the writing identity, except for the pull request of a branch of the repository, which GitHub lets the chosen account open.
12. **A branch that is in the fork already stays there.**
    A pushed commit goes where the task made it, and a branch the task's own operations moved in the fork last gets its next commits and its pull request there.
    The device tells the hub where they wrote it last, on whichever device that was: where the session moved, also back to an earlier device, the later of its own rows and the signed results of the other device counts.
    When the hub does not name those operations, or a later result cannot be read, the device says so (`missing`), and the hub decides.
    Where an account writes the repository, the hub names no place (`history`), not even the fork of an open pull request the missing write may have superseded, and the operation is refused as `upstream_error`; where none does, a commit or a push still goes to the fork, the only way, while the pull request is refused (#5535).
    After such a move the device knows only the pushes, because the result of a new branch does not name its repository.
    In a listed core repository the hub therefore compares its own record: a write of the task in the repository that began after the fork's ended takes the branch there.
    The head of an open pull request from a fork stays there too when the acting account opened it and no task wrote a branch of that name in the repository.
    When that pull request is the task's own, only a later write of the task itself counts: a branch the task made again in the repository goes on there, also while its old pull request from the fork is open.
    Outside the core repositories the mirror of ADR-2032 names the repository of the head of an open pull request, so the branch goes on exactly there; while the mirror does not know it, the operation is refused.
    A branch of a listed core repository is there after its last delivered push and gone after its deletion (`hub.core_branch_place`).
    A write of a task counts only until such a deletion, so a name that is used again in a fork alone is not taken for the repository's.
    When somebody makes the branch again after it, the branch is there, but it is not the task's: work the task has in its fork stays there until the task itself writes the branch in the repository again (#5535).
    The device names the event of the task's last write of the branch (`wrote`), so the hub compares its time with the deletion too.
    Both are compared with GitHub's time of the deletion, so one delivered late takes no later write away.
    A write in the hub's record counts from the time its operation began.
    When the hub hears of a write only after a deletion it may have come before, the place is unknown.
    GitHub names that time in whole seconds.
    The hub keeps the last push and the last deletion apart, each with the newest time GitHub named for it and the latest time it can have happened (#5535).
    For a delivery without GitHub's time the latter is when the hub received it, never when it was relayed.
    The branch is there once a push is later than every deletion can have been, and gone the other way round; while neither is proven, as for both in one second, the place is unknown.
    The order the deliveries come in changes none of it, and a write from after the last possible deletion counts whatever pushes follow.
    After a push that GitHub lists and the hub never stored the place is unknown, because that push may have made or deleted the branch.
    A write from before that push proves nothing any more, only one since then does.
    Deletions delivered before migration `20270101060000_core_branch_place` are not known.
    Another account's pull request comes from another fork and decides nothing, also one the task took over.
    A fork copies the branches of its repository, so a branch of the same name alone says nothing.
    A new branch always goes to the repository.
    So does the commit or the push of a branch nobody is known to have written: the write makes the branch in the repository, with every commit below it, also when a person pushed a branch of that name into the fork alone and no pull request the hub keeps is open for it.
    A pull request outside the core repositories that neither the platform opened nor the hub has read yet is not kept.
    Only a new pull request needs a head that exists.
    When neither the hub nor the task knows where it is, the operation is refused; no device asks GitHub for it (E-93).
    The result of a push to a fork names the repository the fork is of (`fork_of`), so a push for another owner's repository of the same name decides nothing.
    A fork push of a runner of before that field leaves the place unknown.
13. **No silent dead end.**
    The results of `github.create_branch` and `github.create_pull_request` carry `fork_notice` beside `fork`: what will not run for the branch, and what helps.
    The hub marks the open pull request on its row (`fork: true`, `contracts/changes/PR-LINK-FORK.md`), which the page of the task shows, an open one at once.
14. **Rights stay as they are.**
    The identity taken is one the session could have named itself: a company record an admin enabled for the workgroup.
    The device still checks the record as it checks a named one.
    Whether the hub merges, and who may change protected paths, follows from the task, its owner and the changed files, never from the account that wrote the branch.
    The commit names the task owner as before (ADR-681).
15. **The pull request goes on with the identity that opened it.**
    GitHub lets only the author of a pull request, or an account that may write the repository, change its title, text and draft state or close it.
    So `github.update_pull_request` and the state change of `github.update_issue` act with the GitHub App of the workgroup that opened the pull request, by the rules of point 11 (`github.branch_home.changes_here`).
    The App is the author the hub keeps of the pull request, whatever other account may write the repository as well.
    Until the hub keeps the author, the record counts with which the task's own operation on the device opened it.
    In a repository the hub cannot read, a task that moved to another device therefore names the App as `github_identity` itself.
    A pull request anybody else opened, every issue and the labels stay with the identity resolved before.
16. **The hub decides, the device carries it out.**
    `GET /v1/device/core-writer/{owner}/{name}` (`agent_hub.pulls.device_writer`, `contracts/changes/CORE-WRITER.md`) names the account from the hub's database alone, by the rules of points 11, 12 and 15.
    The account that writes a branch is a GitHub App of the task's organization, enabled for the session's workgroup, in every repository, coordinated or not.
    It is the platform's own App, where its installation reaches the repository as the hub keeps it.
    An installation that may not write contents and pull requests there counts as none: a branch whose pull request the App may not open would be the next dead end.
    The right counts only when GitHub's last answer said it; where it did not, the operation is refused until the hub knows it (#5535).
    When GitHub tells of a change of an installation, the hub asks again at once, so an organization that accepts the permissions waits for no timer (KONZEPT E-105).
    The ask every 300 seconds stays as the safety net, and a change it finds without such a delivery is logged as a defect of the event path.
    The hub keeps no installation of another App or of another organization (E-93), so it does not name such a record by itself: the operation is refused and the session names that account as `github_identity`.
    The answer says in one field, `home`, where the branch lives: `repository`, `fork` or null where the hub decides nothing or no branch is written (#5535).
    One function of the hub decides it (`device_writer._home`), and the device concludes it from nothing else, neither from the reason nor from what a fork holds.
    A hub of before the field says nothing about the place, so an operation that writes a branch or opens a pull request is refused with that text.
    The device takes an account only with `installed` true: a hub of before could name an App whose installation it had not verified, and such an answer is refused like `unread`.
    The App's identity is read and checked once, when the hub starts.
    The device decides nothing here (E-76) and reads nothing at GitHub for it: neither an installation nor a branch.
    Two earlier forms of the same day had the device look at GitHub for an account, an installation or the branch, and go to the fork for a hub of before the route; they broke both rules and are replaced by this one.
    A second own account of the task owner is no longer looked for: it can be named as `github_identity`.
