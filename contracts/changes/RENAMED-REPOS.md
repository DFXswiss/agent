# RENAMED-REPOS – the former names of a renamed repository

Contract change (ADR-027 section 3): GitHub keeps the ID of a repository when it is renamed, and the hub follows the name (`agent_hub.pulls.renames`).
A link of a pull request is found by a tag only a client can compute, from the name it was made under, so a client needs the former names.
No feature switch.

## Added

- Contract: `api/me.response.json`
  - Added: the optional field `former_repos` of every entry of `orgs`: `[{repo, present, renamed_at, held_from, taken_at}]`, at most 200, the newest rename first, names in lower case.
  - `held_from` is the time since which the repository had the former name, null where the hub knows none that had it before; until then the name means the repository before it.
  - `taken_at` is the time since which another repository has the former name, null while none has; from then on the name means the other repository.
  - A repository that had a name twice, with another one between, has one entry per time; one that has the name again is named with `repo` equal to `present` for its time before.
  - A repository the hub does not read is named to an admin only.
  - Additive: an older hub leaves the field out, and a client then looks under the given name alone; an older client reads past it.

## Fixtures

- `api/me.response/valid/former-repos.json`, `invalid/former-repos-without-taken.json`.
