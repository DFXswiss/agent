# ADR-5847: The hub coordinates the repositories of DFXServer and takes their open pull requests over

Status: Accepted (2027-01-02), on the owner's decision of 2027-01-02 that the platform also sets Ready and merges into `develop` by itself in DFXServer.
It extends [ADR-2869](2869-a-core-repository-of-a-second-organization-counts-once-the-app-reaches-it.md).

- [KONZEPT](../KONZEPT.md): [E-83](../KONZEPT.md#e-83), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93), [E-105](../KONZEPT.md#e-105)
- Deviates from DESIGN.md: no
- Summary: four repositories of DFXServer are core repositories once the platform's GitHub App reaches them.
  The open pull requests of a repository that becomes a core repository keep their task, their reviews and a person's wait.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A finished pull request into `develop` of DFXServer stays a draft until a person or a session marks it ready and merges it.
- The hub already acts outside the core repositories ([pull-request-records.md](../pull-request-records.md)), but there a repository with a `.github/pr-guard.json` waits for the status of its guard, which judges review comments that are no longer posted.
  That way also builds the facts of at most 30 pull requests an hour and asks for a merge once per head.
- For a repository outside the core the hub keeps the review records, the tasks and a person's wait under other rows than for a core repository.
  Nothing carried them over, so listing a repository would have left each of its open pull requests a draft without a review and without a task, and would have dropped a person's wait.

## Decision

1. `DFXServer/server`, `DFXServer/dfxcore`, `DFXServer/dfxstuff` and `DFXServer/cloudflare` are entries of `core_repos.json` with `"when": "reached"` and the branches `develop` and `main`.
   The approval policy names them as it names those of 21gifts ([ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md), addendum of 2027-01-02).
2. The repositories of DFXServer whose pull requests go straight into `main` are no entries: a person merges into a production branch, so an entry would bring no merge.
   A repository without content is no entry either.
3. Point 5 of ADR-2869 holds unchanged: a repository that requires no light workflow is held, because a missing check never counts as green.
   `DFXServer/dfxstuff` and `DFXServer/cloudflare` are held for that reason until their trusted `.github/pr-guard.json` requires one.
4. The job `records.takeover` hands the open pull requests of a repository over to the core (`agent_hub.records.takeover`).
   It writes the task links, a person's open wait and copies of the review records, and each copied review decides as a new record does.
   It compares what is kept, so it does nothing twice and also serves a repository that was listed for the overview before.
   - Tasks: every link a device named is carried in the role it has, also of a task that only adopted the pull request or pushed to it, so its session can go on with the pull request.
     Only the role `created` can prove whose pull request it is.
     Of the links a member named by hand only a creation is carried, and only beside one a device named: it can speak against an admin's pull request and never for one.
   - Reviews: those of the present head and the newest one of each run are copied, because only they can still decide or be compared with a later head.
     The pull request's row is locked only while there is one to copy.
5. The take-over weakens no condition.
   A merge blocker and a person's wait hold on, a review counts only for the head it names, and only a device's record proves that a task of an admin created the pull request.
   The links and the wait are written before the reviews.
6. A clean Review 2 of a model the approval policy does not count for the base is not copied.
   It would count for nothing and take the one place a run has at a head, so the Review 2 the policy asks for would be refused.
   Such a pull request needs a new Review 2; one with a merge blocker is copied whatever model found it.
7. A name is not the repository, because GitHub gives a name that became free to another repository.
   Nothing is taken over before GitHub's ID of the repository the hub covered is known and equal to that of the core repository.
   Nothing counts that was said before the repository took its name (`hub.covered_repo.name_taken_at`) or before GitHub created the pull request.
   Limit: where the hub never learned the ID of an earlier repository of that name, only the times tell the two apart.
8. An `off` of a link without a name, which may be the pull request, holds on.
   It is no setting of a core pull request, so only the person's wait is taken over while it stands.
   Without the task and the reviews the hub neither marks the pull request ready nor merges it by itself.
   Naming the link (`agent-platform pr name`) or another setting ends that.
9. An event wakes the job: the commit that writes a pull request for the first time, changes a link, its setting or its task, changes the list, or changes what the hub knows of a repository's identity.
   That is GitHub's ID of the core repository, which its first read writes, or of the repository the hub covered.
   Its timed pass is the safety net and logs what it alone finds as a defect of the event path.
   A pull request it leaves aside is logged once with the reason (`identity`, `off` or `review2`).
10. There is no feature switch: the job runs under the existing switches of the records.
11. The hub merges nothing into `staging`.
    `DFXServer/server` documents the way `develop` -> `staging` -> `main` and has no branch `staging` yet.
    Once it has one, its entry gets the branch by a change of the list, and the release steps of `staging` hold there; until that change the hub does not keep the pull requests into it.

## Consequences

- An open pull request whose reviews are clean at its head and count under the policy, whose checks are green and that has no conflict leaves draft and is merged without a new review.
- One of an organization member who is no admin, one with a file below `.github/` and one from a fork wait for a person, as in every core repository.
- A review that exists only as a comment does not count; such a pull request needs its reviews as records.
- The to-dos of a copied review stay on their task and name the earlier row; they are not counted a second time.
- The guard workflow that two of the repositories still run returns a pull request without a review comment to draft, so it has to be removed there before the hub's Ready holds.
- The entries count as soon as both hold: this change is deployed, and the App's installation in DFXServer is named as a further one ([ADR-2842](2842-the-hub-acts-through-further-installations-of-its-app.md)).
  Where the installation is named already, they count at the deployment itself, so the guard workflows have to be removed before it.
  Where it is not, an admin of the organization names it after the deployment and after the guard workflows are gone.
  The runbook says how to see which case holds ([hub-operation.md](../runbooks/hub-operation.md)).
- Rollback: take the entries and the names of the policy out again; the copied rows stay and decide nothing outside a core repository.

## Alternatives

- Leave the repositories outside the core and lift the wait for the guard's status there: rejected, because it would weaken a condition for every repository outside the core, and the limits of that way would stay.
- Ask for new reviews of every open pull request: rejected, because the reviews exist and name the same heads.
- Let the decisions read both kinds of rows: rejected, because every reader of the reviews, the tasks and the waits would need a second path for a state that passes once.
- Count a repository without a light workflow as green: rejected, because nothing would have checked its heads.
