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
5. The take-over weakens no condition.
   A merge blocker and a person's wait hold on, a review counts only for the head it names, and only a device's record proves that a task of an admin created the pull request.
   The links and the wait are written before the reviews.
6. The commit that writes a pull request for the first time, or changes the list, wakes the job.
   Its timed pass is the safety net and logs what it alone finds as a defect of the event path.
7. There is no feature switch: the job runs under the existing switches of the records.

## Consequences

- An open pull request whose reviews are clean at its head, whose checks are green and that has no conflict leaves draft and is merged without a new review.
- One of an organization member who is no admin, one with a file below `.github/` and one from a fork wait for a person, as in every core repository.
- A review that exists only as a comment does not count; such a pull request needs its reviews as records.
- The to-dos of a copied review stay on their task and name the earlier row; they are not counted a second time.
- The guard workflow that two of the repositories still run returns a pull request without a review comment to draft, so it has to be removed there before the hub's Ready holds.
- The App's further installation has to be named by an admin of the organization ([ADR-2842](2842-the-hub-acts-through-further-installations-of-its-app.md)) after this change is deployed.
- Rollback: take the entries and the names of the policy out again; the copied rows stay and decide nothing outside a core repository.

## Alternatives

- Leave the repositories outside the core and lift the wait for the guard's status there: rejected, because it would weaken a condition for every repository outside the core, and the limits of that way would stay.
- Ask for new reviews of every open pull request: rejected, because the reviews exist and name the same heads.
- Let the decisions read both kinds of rows: rejected, because every reader of the reviews, the tasks and the waits would need a second path for a state that passes once.
- Count a repository without a light workflow as green: rejected, because nothing would have checked its heads.
