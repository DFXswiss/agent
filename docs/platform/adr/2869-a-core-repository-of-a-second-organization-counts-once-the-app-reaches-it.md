# ADR-2869: A core repository of a second GitHub organization counts once the App reaches it

Status: Accepted (2026-12-26), on the owner's order of 2026-12-26 that the pull requests of 21gifts also run through the platform.
It extends [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 1 (the list of the core repositories).

- [KONZEPT](../KONZEPT.md): [E-83](../KONZEPT.md#e-83), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: `21gifts/app` and `21gifts/api` are entries of the list of the core repositories, and an entry can wait for the platform's GitHub App.
  The hub lists such a repository, with every rule of a core repository, only while the App reaches it.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The hub reads and coordinates the repositories of one list, `core_repos.json`, for one organization of the platform.
- The name of an entry is `owner/name`, so an entry may belong to any GitHub account; what the App reaches there is a matter of its installations.
- A listed repository changes the rules of its pull requests at once: records decide the reviews, and Ready and the merge go by the hub.
- While the App does not reach a repository, the hub can neither read it nor write to it, so listing it then would only stop the work that runs there today.
- The App's installation in 21gifts is an act of a person and comes at a time nobody knows in advance.

## Decision

1. An entry of `core_repos.json` may carry `"when": "reached"`; `docs/a38.md` states the same with the line `Listed: once the App reaches it`.
   Only an entry with a name may carry it, not an alias.
2. The hub lists such an entry only while `hub.installation_reach` of the core organization names its repository.
   That row holds GitHub's last answer, which the job `pulls.linked` keeps; no request to GitHub is added.
3. A failed ask keeps the last answer and unlists nothing.
   An answer without the repository unlists it with the next pass; its rows stay ([E-66](../KONZEPT.md#e-66)) and are listed again when the App reaches it again.
4. `21gifts/app` and `21gifts/api` are such entries, with the branches `develop` and `main` and without a heavy suite.
   The organization and the people stay those of the platform's core organization.
   Since 2027-01-02 four repositories of DFXServer are such entries as well, and the open pull requests of every such repository are taken over ([ADR-5847](5847-the-hub-coordinates-the-repositories-of-dfxserver.md)).
5. Their light checks are the ones their own trusted `.github/pr-guard.json` names, as for every other repository.
   A head on which a named check did not run is missing it: that is no pass, and nothing merges on it.
   Such a repository must require a light workflow (amended on 2026-12-26, #2933): while its file is missing or requires none, the hub holds every head there, while the light-check rule alone lets another repository without light checks through.
   A workflow only listed for the approval of held runs (`workflow_approval.workflows`) is not enough, because a head on which it did not run is not missing it.
6. This is no feature switch: it is a fact GitHub answers, and nobody sets it.

## Consequences

- The repositories show up within ten minutes after the hub first learned that the App reaches them, without a deploy.
- Until then the overview setting of the organization may name them like any other repository; the App must reach them for that as well.
- Their checks run before Review 1, as in `DFXswiss/packages`, because the repositories have no gate after Review 1.
- Ready, the approval and the merge into `develop` need the merge policy to name the repositories; that is a change of its own.
- So the App is installed there only after that change, the further installations of ADR-2842 and this rule are deployed: from then on the pull requests open there are coordinated and need the reviews of a core repository.

## Alternatives

- List them without a condition: rejected, because the reviews of the pull requests open there today would stop counting before the hub can read one of them.
- Add them only after the installation: rejected, because the order asks that they show up as soon as the App is installed, and a release would stand between.
