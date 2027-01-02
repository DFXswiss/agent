# ADR-5951: The git data of a session lies in the Git mirror before it is pushed

Status: Accepted (2027-01-02)
It builds step 7 of [ADR-5898](5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) and amends [ADR-4717](4717-a-git-mirror-in-the-local-network-serves-reads.md): the Git mirror no longer only reads.

- [KONZEPT](../KONZEPT.md): [E-112](../KONZEPT.md#e-112), [E-93](../KONZEPT.md#e-93), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-96](../KONZEPT.md#e-96)
- Deviates from DESIGN.md: no
- Summary: The runner sends each commit of `github.commit` to the Git mirror at once, with a ticket of the hub for that one session.
  The mirror keeps it in a repository of the workgroup beside the mirrored one, stores nothing twice, and gives it only to the session it belongs to.
  A failure of the mirror fails no operation, and the results say how many commits the mirror lacks.

(Numbered after its pull request, `adr/README.md`.)

## Context

Rule [E-112](../KONZEPT.md#e-112) point 5 keeps git data as git data in the central Git mirror.
Two points were decided on 2027-01-02: the mirror is switched on in production, and it is extended to take the git data of sessions.
Its VM, its volume, its port and its settings are rolled out from the infrastructure repository and are not part of this change.

`github.commit` makes a commit at GitHub through its API, and no ref reaches it until `github.push`.
Until this change such a commit was nowhere in the local network, and the mirror could only fetch it from GitHub by its SHA.

## Decision

1. **The unit is a commit.**
   Each commit of `github.commit` goes to the mirror as one Git pack: the blobs and trees it brought, and the commit itself.
   Files that are in no commit are no git data yet; step 8 of ADR-5898 synchronizes them.
2. **Session data lies apart.**
   One bare repository per workgroup and covered repository lies at `.sessions/<organization>/<workgroup>/<owner>/<name>.git` in the mirror's data directory.
   Each commit of a session has one ref there, `refs/sessions/<task>/<session>/<sha>`.
3. **The mirrored repository knows nothing of it.**
   The session repository borrows objects from the mirrored one (`objects/info/alternates`), never the other way round.
   So the route of the mirrored repository cannot return an object of a session, not even by its SHA.
4. **The hub gives the ticket or none.**
   The runner acts only with it and has no retry rule of its own.
5. **The mirror deletes no session data.**
   No age, no size and no end of a task removes any of it ([E-66](../KONZEPT.md#e-66)); a person may remove it.
6. **GitHub stays the source of what is on GitHub.**
   A read asks the mirrored repository first, then the session's own data, and then GitHub.

### Tickets

The form, the key and the label are those of ADR-4717.
Two uses are added, and a ticket of one use never verifies for another:

| Use | Given to | Opens |
| --- | --- | --- |
| `session.read` | `github.checkout`, `github.bundle`, `github.merge_base` | `session/git-upload-pack` |
| `session.write` | `github.commit`, `github.push` | `session/missing`, `session/keep` |

- The payload names the organization, the workgroup, the task, the session, the repository, the operation, the device and the expiry.
  The mirror takes the namespace from the ticket alone; a request names none.
- The hub takes those IDs from its own row of the session, never from the runner.
- A ticket lives 300 s, like a read ticket.
- It is given under the conditions of ADR-4717: an accepted operation, a platform device, a configured mirror and a covered repository.
- It costs no request and no database statement: it comes with the answer of the registration and is signed after its commit.
- The runner names the repository only to a hub of `limits.api` 26 whose `limits.git_mirror` is true.

### Writing

- `missing` answers which of the named objects the mirrored repository lacks, so the runner sends only those.
  An object that only another session stored counts as absent there.
  The answer therefore tells nothing about other sessions, and naming an object is no way to get it.
- `keep` takes one pack with exactly one commit.
  Everything the commit and its trees name must be in the pack, in the mirrored repository, or reachable from a commit this session kept before.
- The mirror reads the whole pack itself before git sees it, and then `git receive-pack` checks every object strictly and the connectivity.
  A pack that fails leaves nothing behind.
- Nothing is stored twice: git leaves out an object the session repository or the mirrored one holds, also when another session of the workgroup stored it.
  Two workgroups share nothing, because the workgroup is the sealing scope.
- The same write again is confirmed and changes nothing.

| Bound | Value |
| --- | --- |
| Content of one commit | 96 MiB unpacked, 100,000 objects |
| Writes at once | 4, a further one is answered `busy` |
| Free space a write leaves | 2 GiB, below it `no_space` |
| One flush of the runner | 30 s in all |
| What waits on a device per session and repository | 1 GiB |

### Maintenance

The mirrored repository drops objects no ref reaches any more.
A session's commit may still need one of them, for example when its base branch was deleted at GitHub.

- Before the mirrored repository drops anything, each such object is copied into the session repositories that need it.
- When that copy fails, the mirrored repository drops nothing in that round, and the log says so.
- A write does the same for its own commit before it is confirmed.
- A session repository is packed and never pruned.

### The runner

- `github.commit` keeps the commit in a file sealed with the task's key and sends what waits; `github.push` sends what still waits.
- The file is removed when the mirror confirmed the commit, or with the task.
- A failure changes neither the operation nor its result code.
  Each waiting commit is tried once per ticket, so the session's next commit or push is the next attempt ([E-76](../KONZEPT.md#e-76)).
- The results of both operations name `session_mirror: {behind, reason}`: how many commits of the session in this repository the mirror did not confirm, and why the first one was not.
- Every attempt is counted in the client's meter and is one log line.
  Both hold IDs, counts and sizes only.
- A commit whose content is larger than one push takes is not kept and stays counted as `behind` with the reason `large`.

### Readings

- The mirror's metrics name the bytes per organization and workgroup, the size and the free space of its volume, the bytes taken and every answer.
- The alert `agent-git-mirror-volume-low` fires while less than 20 % of the volume is free.
  The hub does not read these metrics, so its page of the alerts shows the rule as not measured there.

## Why this breaks no other rule

- **[E-67](../KONZEPT.md#e-67):** The hub stores no code.
  It signs a ticket and keeps the numbers of the result; packs pass only between the runner and the mirror.
- **[E-93](../KONZEPT.md#e-93):** The mirror reads nothing more from GitHub than before.
  Session data is no GitHub state, and the mirror still holds no data about pull requests, reviews or checks.
- **[E-96](../KONZEPT.md#e-96) and [E-78](../KONZEPT.md#e-78):** A waiting commit is work that is not yet delivered, not a copy of what GitHub serves.
  It is sealed, bounded, and goes with its delivery or with the task.

## Security

- **The ticket.**
  Whoever steals a write ticket can add commits to the namespace of one session in one repository for at most 330 s, within the bounds above.
  They can neither read, change nor remove anything with it.
  Whoever steals a read ticket of a session can read that session's commits in that repository for the same time, if they know a SHA.
- **The mirror's TLS key.**
  Whoever holds it and can pose as the mirror now also receives the packs the runners send, which is code that is not on GitHub yet.
  Until now such a person received tickets alone.
  The answer to a theft is the same: remove the origin at the hub until the mirror has a new name or the old certificate has ended.
- **The mirror itself.**
  It was a cache of GitHub and now also holds data that exists nowhere else in git form.
  Whoever reads its disk reads the unpushed commits of every workgroup: the mirror does not seal them, because git has to read them.
- **Within a workgroup** a fetch request may name commits it claims to have.
  The size of the answer can then reveal that the workgroup holds such an object, never its content.
- **A forged read** stays impossible: the runner takes only objects that have the IDs it asked for.

## Limits

- A commit made by a central executor ([ADR-538](538-a-runner-is-only-hardware.md)) gets no ticket for the session there, so it does not reach the mirror early and is not counted as `behind`.
- `github.rebase` and the commits GitHub makes itself are at GitHub with a ref at once, and the mirror fetches them from there.
- Repositories with SHA-256 objects are left out, because the mirror keeps SHA-1 repositories alone.
- What waits on a device when a session moves to another device stays there until its task is wiped.
  The commit itself is at GitHub.
- An empty volume fills itself again from GitHub with the mirrored repositories alone.
  The data of sessions does not come back, so the volume has to outlive a rebuild of the VM.

## Compatibility and rollback

- Hub, runner and mirror can be released in any order ([`contracts/changes/ADR-5951.md`](../../../contracts/changes/ADR-5951.md)).
  A mirror from before this change answers `404`, and the commits wait.
- There is no feature switch.
- Removing `AGENT_HUB_GIT_MIRROR_ORIGIN` ends the tickets; what the mirror holds stays.

## Alternatives

- **Refs in the mirrored repository:** its route serves any object it holds by SHA, so one session could read the work of another.
- **One repository per session:** every session of a workgroup would store the same objects again.
- **One repository per organization:** it would cross the sealing scope.
- **Tell the client what other sessions stored:** it saves bytes on the wire and would let anyone who knows a SHA take the object into their own namespace.
- **Keep the needed objects in the mirrored repository with refs of their own:** the same route would then serve them.
- **Send at the push only:** the commit would not be readable before it is pushed, which is what the step has to reach.
- **A retry timer on the device:** the device would decide when work is repeated ([E-76](../KONZEPT.md#e-76)).
- **Fail the commit when the mirror fails:** the commit exists at GitHub, and a cache in the local network would stop the work.
