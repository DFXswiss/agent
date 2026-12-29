# Repository access owned by the platform

The platform gets its own rights management for repositories.
Today a sealed list per workgroup says which repositories its tasks may use, only the device checks it, an empty list allows everything, and every member of the organization sees the pull requests of every repository the hub keeps.
After the rebuild an organization admin assigns repositories to workgroups, the hub enforces it before every access, and nobody sees a repository that is not released to them.

These documents are the binding specification of a decided rule, with the list of the packages that build it.
They change no behaviour, and until a package is deployed the documents it changes describe the built state.

## The owner's decisions

They are recorded in E-103 of `docs/platform/KONZEPT.md` and in `docs/platform/adr/3765-the-platform-decides-who-reaches-a-repository.md`.

1. The platform alone decides who reaches a repository through it, independent of GitHub's rights.
2. Only what is released explicitly is reachable; new repositories belong to the admins first; users can ask.
3. The GitHub App belongs to the organization, not to a workgroup.
4. A repository is assigned to every workgroup whose people need it, always by an admin, and a task may use every repository of its workgroup.
5. The rollout restores today's state; the new rule applies to what appears afterwards.

Everything else in these documents was decided for the platform, not by the owner.
What still waits for the owner's confirmation is in section 9 of the decision record: public repositories, deploy targets, existing contents, the default workgroup, further organizations and a person's own act outside their reach.

## The model in short

- **Record:** one row per repository and organization, by GitHub's repository ID.
- **Assignment:** a workgroup and a record, made by an organization admin.
- **Reach of a task:** the repositories assigned to its workgroup, whoever owns the task and whichever GitHub account it uses.
- **Reach of a person:** the repositories of all their workgroups; an admin reaches every one.
- **Decision:** the hub answers it from its own database, before GitHub is asked; a removed assignment or membership ends the access from the commit of the removal.
- **Not released:** a task waits and goes on by itself after the assignment; a view answers as if the repository did not exist.
- **Rules of a repository** (protected branches, merge criteria, auto-merge and others) exist once per repository, no longer once per workgroup.
- **What stays with the workgroup:** whether the hub leads its pull requests, its release of the GitHub record, its agent default and its pull request links.

## Documents

| File | Content |
|---|---|
| `docs/platform/repository-access/inventory.md` | what exists today: every place that stores, checks or shows a repository |
| `docs/platform/repository-access/specification.md` | data model, decision, enforcement, views, routes, rollout and work packages |
| `docs/platform/repository-access/threat-model.md` | every detour, the package that closes it, and what cannot be closed |

## Work packages in the order of their deployment

The number is a name, not the place in the order: RA-08 is deployed before RA-05, because a held task needs a request an admin can decide.

| Order | Package | Depends on | Changes for users |
|---|---|---|---|
| 1 | RA-01 Repository records of the organization and their discovery | – | admins see new repositories |
| 2 | RA-02 Assignments, prepared reach and the admin views | RA-01 | admins see who reaches what and what an admission gives |
| 3 | RA-03 Cutover proposal | RA-01, RA-02 | admins check and confirm the proposal |
| 4 | RA-04 Repository rules at repository level | RA-03 | nothing |
| 5 | RA-08 Access requests | RA-02 | members can ask for a repository |
| 6 | RA-05 The cutover and the hub's access decision | RA-03, RA-04, RA-08, runner release of RA-02 on every active device (1) | new repositories are closed until they are assigned (2) |
| 7 | RA-06 The hub's own readers and executors | RA-05 | merge grants count per repository; own acts need the reach (3) |
| 8 | RA-07 The read routes and every other way out | RA-05, RA-06 | members see only their repositories |
| 9 | RA-09 Deploy targets at repository level | RA-05 | admins make new targets |
| 10 | RA-10 Clean-up | RA-05 to RA-09, and a cutover verified in production | nothing |
| 11 | RA-11 Narrow the wide tokens | RA-01; may run earlier | nothing |
| 12 | RA-12 The decision at the source of tokens | RA-05, ADR-538 P4 to P6 | nothing |

1. An active device is one that served a session in the last 7 days.
2. `web.request` no longer sends a vault item to GitHub, and `repos allow` and `repos disallow` end.
3. A person's own act on GitHub needs that person's reach, and a merge request in person needs their own write access to the repository; an admin of the organization passes by the role.

No package before RA-05 refuses anything.
RA-05 assigns what every workgroup reaches today, as an admin confirmed it, and is released only when every confirmation is there.
A change after the confirmation takes nothing confirmed away, except what an admin excluded or the workgroup's own list no longer names, so no step locks a workgroup out.
Once RA-05 to RA-09 are deployed, the hub decides the operations of tasks, its own work, every read route and way out, and the rollout of every target that names its repository.
Still open then are deploy targets without a named repository (until RA-10), wide tokens (until RA-11), the minting of tokens on devices (until RA-12), and what the threat model calls not closable.
No revert takes back the check of a deployed package.
There is no feature switch: each package is active where it is deployed.
