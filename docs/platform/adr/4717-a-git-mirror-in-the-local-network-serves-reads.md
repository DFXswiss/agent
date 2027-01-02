# ADR-4717: A Git mirror in the local network serves the reads of whole commits, GitHub stays the source

Status: Accepted (2026-12-31)
Amended by [ADR-5951](5951-the-git-data-of-a-session-lies-in-the-git-mirror.md) (2027-01-02): the mirror also takes the git data of sessions, in repositories of their own, so it is no longer read-only and no longer only a cache; see [Amendment of 2027-01-02](#amendment-of-2027-01-02).

- [KONZEPT](../KONZEPT.md): [E-67](../KONZEPT.md#e-67), [E-96](../KONZEPT.md#e-96), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: `github.checkout`, `github.bundle` and `github.merge_base` read whole commits by their SHA from a read-only Git mirror beside the runner devices.
  The hub gives the ticket in the answer of the registration, the runner verifies every object, and every failure of the mirror leads to the read from GitHub.

(Numbered after its pull request, `adr/README.md`.)

This Git mirror has nothing to do with `agent_hub.ghmirror`, the state of pull requests the hub keeps ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).

## Context

Each of the three operations fetches whole commits from GitHub over Git's smart HTTP protocol, without the git binary ([ADR-370](370-github-quota.md)).
Nothing of a fetch may stay on a runner device (E-96), so the same commit is fetched again and again.

Measured on 2026-12-31 over 24 hours on the runner devices of the platform:

- 5,877 succeeded checkouts of 237 tasks, and about 2,000 bundles.
- A checkout took 6.6 s in the median and 27.9 s at the 90th percentile, 19.9 hours in total.

| Repository, one commit (depth 1) | From GitHub | From a bare repository in the local network |
| --- | --- | --- |
| 162 MB | 17.3 s | 1.9 s |
| 113 MB | 11.0 s | 1.0 s |
| 4 MB | 1.3 s | 0.1 s |

Git traffic does not count against GitHub's REST quota.
This decision is about speed and about work that goes on while GitHub is slow or away, not about quota.

## Decision

1. A Git mirror runs as a service of its own (`agent_gitmirror`) in a VM of its own beside the runner devices.
   It holds bare repositories of the covered repositories and answers one kind of request: a fetch of commits by their SHA.
2. Refs are resolved at GitHub as before.
   A mirror that lags can lack a commit, and never gives a wrong one.
3. The runner takes what the mirror sends only under the IDs the contents have.
4. The hub decides who may read: its answer to the registration of an operation carries the mirror's address and a ticket.
5. A webhook delivery makes the hub tell the mirror that a repository changed.
6. Every failure of the mirror leads to the read from GitHub.
   It makes no operation fail and changes no error code.

### Ticket

A ticket is `<payload>.<signature>`, both base64url without padding.
The payload is compact JSON: version, use (`git.fetch` or `git.sync`), repository in lower case, expiry, and for a read the device and the operation.
The signature is Ed25519 with the hub's signing key over the label `agent-git-mirror-ticket-v1`, a zero byte and the bytes of the JSON.
This is the form of the relay's tickets ([ADR-4674](4674-data-between-two-devices-passes-a-process-of-its-own.md)) with a label of its own, which keeps a ticket of one service from verifying at the other.
The mirror knows the public key alone.
The service has its own verifier and imports nothing of the hub; one test holds the two ends together.

- A read ticket lives 300 s, a signal ticket 60 s.
- The runner names the repository in plaintext in the registration, because the hub never sees the parameters.
- The hub answers a ticket only for the three types, an accepted operation, a platform device, a configured mirror and a covered repository.
- Covered are the coordinated repositories the hub knows, their aliases, and the setting `AGENT_HUB_GIT_MIRROR_REPOS`.
- The ticket needs no database statement and no request of its own.
  The hub signs it after the commit of the registration, so no lock and no connection waits for it, and a repeated registration gets a fresh one.
  In a run of its own on 2026-12-31 (test VM with 2 cores) one signature took 0.014 ms in the median, 0.018 ms at the 99th percentile and 1.743 ms at most over 5,000.
  The run under [Measured cost](#measured-cost), of the same day, gave the same median and 0.035 ms at the 99th percentile.

`limits.git_mirror` of the device state is true for a platform device while a mirror is configured.
A runner names a repository only then, so nothing is named in plaintext where nothing follows from it.

### Signal

The relay job of the webhook deliveries (`agent_hub.webhooks.relay`) calls `gitmirror.signal.note` once per delivery it trusts, after its commit.
Trusted is a delivery of an owner's hook, whose signature proves that it speaks for the owner of the repository.
A delivery of an App's hook gives no signal, as it reaches no other reader of the hub: which installation an organization has is its own unchecked choice.
A repository with an App's hook alone is kept in step by the mirror's regular comparison and by the fetch of a missing commit.

A push, a created or deleted ref, and a pull request that was opened, reopened or got new commits put the repository into a set in memory.
One thread sends the set as `POST /v1/sync` with a ticket per repository.
A signal takes 5 s in all at most, 2 s of them to connect, also when the mirror drips its answer.

- A repository is signalled again 2 s after its last signal at the earliest; all changes until then become one more signal at the end of that time.
- The mirror does the same with its fetches: per repository one runs and at most one waits, however many signals arrive.
- Nothing is retried: the mirror compares itself with GitHub regularly and catches a lost signal.
- The thread starts with the first signal in whichever process runs the job, and it never raises into the job.
- Sent and failed signals are counted in memory and written to the hub's existing metrics text file; there is no new route.

### Reads of the runner

| Operation | From the mirror | Always from GitHub |
| --- | --- | --- |
| `github.checkout` | the commit | the access check, the ref |
| `github.bundle` | the head and the base with their history | the access check, the refs |
| `github.merge_base` | the whole commits of the merge | the pull request, the refs, commit histories, single contents |

- The client sends the ticket and never the GitHub token, follows no redirect and uses no proxy.
- The address comes only from the hub's answer; `http` is taken only by a device whose hub is reached without TLS.
- Its bounds are 2 s to connect, 15 s to the first byte, 20 s without a byte and 60 s in all, and the size limit of the read from GitHub.
- After one failure an operation asks the mirror no more.

A checkout and a merge verify the mirror's answer exactly as GitHub's: framing, checksum, each object under its own ID, the wanted commit and every file of its trees.

A bundle from GitHub is not parsed by the runner, because `git clone` in the work VM checks it.
A bundle from the mirror is checked first (`agent_runner.github.gitwhole`): every object is read, and everything an object names must be in the pack.
The commit of a submodule is not looked for.
Trees with file modes git no longer writes are accepted, because old histories hold them and `git clone` takes them.

This check is the price of a mirror that is not trusted, and it is what limits the gain for bundles:

- A pack of 150 MB with 427,035 objects unpacks to 8.6 GB and takes 39 s on one core; `git index-pack` takes 17 s.
- The bound is 16 GiB unpacked, so the full history of a repository of 160 MB passes, and 180 s.
- It runs in a process of its own, because pure Python for that long would hold the interpreter lock the daemon's event loop needs (HOT-40).
- At most two checks run at once per runner process, because each takes a core for up to 180 s and about 650 MiB.
  A further bundle does not wait: it is read from GitHub and counted as `busy`.
- For the full history of the largest repositories a bundle is therefore not faster than from GitHub; for checkouts and merges the check costs what it costs today.

### What stays visible

- Each attempt is counted under `POST git-upload-pack mirror` with its outcome and written as one log line.
- The result of the operation names `source` (`mirror` or `github`) and, when the mirror failed, `mirror_fallback` with the reason.

## Why this does not break E-67 and E-96

**E-67, the hub stores no copy of code.**
The mirror is outside the hub's processes, its database and its backups.
The hub signs tickets and gives the signal; it never touches a repository.
The mirror holds only what GitHub holds and serves it only for reads.
It is a cache that is rebuilt from nothing and needs no backup.

The mirror may keep:

- bare Git objects and refs of the covered repositories,
- objects no ref reaches any more, for 14 days,
- counters in memory.

It keeps nothing else: no working tree, no log with content, and no long-lived secret of access on disk.
The App's private key and the tokens made with it stay in memory.

The TLS key of the mirror is the one deliberate exception to "no secret on disk":

- It authenticates only the mirror's own name in the local network and grants no access to GitHub or to the hub.
- The rule against secrets on disk concerns long-lived secrets of access, which this key is not.
- This change enforces, in the service itself: `AGENT_GITMIRROR_TLS_DIR` names the directory, and the service ends at its start with exit code 2 when `key.pem` there is a symlink or no plain file, belongs to neither the service's own user nor root, or can be read or written by its group or others.
  A renewed key that fails this check is not taken over; the old pair stays in use and the log names the reason.
- The companion change of the infrastructure repository builds the rest: the directory that only root can write, and the creation of the key and its certificate in the VM.
- A rebuild of the VM makes a new key and gets a new certificate for it.
  It does not revoke the old certificate, which stays valid until it ends.

What a stolen key is worth:

- Whoever holds it and can pose as the mirror in the local network receives the tickets the runners send as bearer credentials, until the certificate ends.
- Each ticket is good at the real mirror for the one repository it names and for at most 330 s while the clocks of the hub and the mirror agree (its life of 300 s and the 30 s the mirror allows for a difference of the clocks; a mirror whose clock runs behind the hub's takes it longer by that lag), so its holder can read that repository there, also a private one.
- Contents stay safe against forgery: the runner takes only objects that have the IDs it asked for.

**E-96, nothing is kept on a runner device.**
The runner writes the mirror's answer to the scratch directory of the operation, which goes with the operation.
There is no cache and no other state on the device.

## How this stands to E-76, E-78 and E-93

**E-76, a device decides nothing.**
The hub decides whether an operation reads from the mirror: it gives a ticket or none, and a runner without a ticket never asks the mirror.
The order of the operation is to read a commit of GitHub; the mirror is a nearer copy the hub offers for it, and the read from GitHub after a failed read from the mirror is that same order carried out, not a rule the device chose.
The check of every object is the device's protection against a source it does not trust, which E-76 leaves on the device.
The bounds of the mirror read (`agent_runner.github.gitmirror`), the bound of the bundle check (`gitwhole.SECONDS`) and the two checks at once (`gitwhole.CHECKS`) are fixed values in the runner's code, the same for every device; the time bounds are listed as values of the transport in `tests/platform/runner_decisions/not-decisions.json`.
No device sets or tunes them.
`gitwhole.CHECKS` is a bound that protects the device, not a value of the transport, and is not in that list.
None of these values is sent by the hub today: they stand in the runner's code and not in the hub's answer.

**E-78, a runner device is only a host of VMs.**
The mirror runs in a VM of its own beside the runner devices, never on one of them.
A runner device gets no new software, service or state with this change; the read happens in the runner's process and leaves with the operation (E-96).

**E-93, only the central synchronisation reads GitHub.**
The mirror reads GitHub beside the central synchronisation, and point 1 of E-93 covers these reads by its wording.
They are its fetches of the Git objects and refs of the covered repositories - at its start, after a signal of the hub, in its regular comparison and for a missing commit - and, when an App is configured, its requests for an installation token per covered repository.
Until 2027-01-02 this record named them a gap of the built state against E-93, because only the owner decides an exception (point 9).
The owner decided on 2027-01-02 that exactly these reads are no violation: point 12 of E-93 allows the mirror's fetches of the Git objects and refs of the covered repositories and its requests for the access token for them, and nothing else.
The refs of pull request heads it fetches (`refs/pull/*/head`) are Git refs that name commits, not data about a pull request.
A further decision of 2027-01-02 switches the mirror on in production; its VM, volume, port and settings are rolled out from the infrastructure repository.
The reads of whole commits the runners make at GitHub today remain a gap; they stand in the row "E-93" of the open deviations of [KONZEPT](../KONZEPT.md#d-offen).
Those stay: as the fallback, and as the only path for a repository that is not covered, for a device of an organization and for a hub without an origin of the mirror.
The mirror reads while its service runs, also after the hub no longer names its origin; only a stopped service reads nothing.
[ADR-2032](2032-webhook-deliveries-replace-github-reads.md) leaves the transfer of content where it is; it does not place it outside E-93.
The mirror holds no data of pull requests, reviews or checks and answers no question about them, so it is no second source of what the agent database holds.

## Rights

- GitHub's check that the identity may read the repository runs before every operation, as before.
- A ticket names one repository and is given to platform devices only, also for public repositories.
  A device of an organization reads from GitHub.
- The mirror reads GitHub with installation tokens, one per covered repository, that may read the contents of this repository only.
  They live one hour and stay in memory.
  When GitHub refuses the token of one repository, the mirror logs the reason and only this repository is not served.
- With an App configured there is no anonymous read to fall back to: a covered repository of another owner than the installation's gets no token, as long as the installation has no repository of the same name, and is not fetched, so its reads come from GitHub.

## Safety of the service

A public, outdated forge was broken into once.
These measures are there to rule out a repeat.

Built in this change, in the service itself:

- No forge software: no web interface, no accounts, no registration.
- No content of a repository is executed: bare repositories, no hooks, hardened git calls.

Built in the companion pull request of the infrastructure repository, a draft on 2026-12-31, and not part of this change:

- **Pinned versions**: the base images by their digests and git by its package version, with a documented quick update.
- **Outbound limit**: the VM reaches GitHub's Git and API names over TLS and no internal service.
- **Resource limits**: its own limits of processor, memory and disk.
- **Packet filter**: reachable only inside the local network of the runner devices.
- **Name**: a DNS-only record that resolves to a private address, so that a certificate verifies; never behind a tunnel or a public edge.

Until that pull request is merged and rolled out, no mirror runs and no origin is configured, so every read comes from GitHub.

The path in the local network is the pattern the infrastructure repository uses for its other local channel, not a second way:
a DNS-only record on the host's private address, a forwarded port of the VM, a packet filter that admits the runner network, and TLS with a certificate obtained over DNS-01.

## Measured cost

Measured on 2026-12-31 with the code of this change ([script](../measurements/git-mirror/measure.py)), in a test VM with 2 cores and 4 GiB (Python 3.12.3, git 2.43.0).
The real service filled itself with two public repositories from GitHub.
The runner's own code (`archives.plain`) then read one whole commit of each: the fetch, the check of every object and the plain tar.
Per case one round to warm up and five that count, the cases in turn; median and maximum in seconds.

| Read of one commit | 157 MB pack, 37,224 files, 324 MB | 69 MB pack, 5,704 files, 117 MB |
| --- | --- | --- |
| From the mirror | 12.9 (max 13.3) | 2.9 (max 3.3) |
| From GitHub, as before | 17.8 (max 19.7) | 4.7 (max 5.1) |
| Mirror refuses the connection, then GitHub | 17.9 (max 20.6) | 4.9 (max 5.5) |
| Mirror takes the connection and stalls, then GitHub | 33.4 (max 45.8) | 19.8 (max 21.2) |
| Mirror lacks the commit and fetches it once | 13.2 (max 15.4) | not measured, no such commit |

- A read from the mirror takes 27 % less time for the larger repository and 39 % less for the smaller one.
  This is far less than the table in the context suggests: that one times a transfer alone, without the service, the ticket and the runner's check.
- A mirror that is down costs nothing that stands out from the variation of GitHub.
  One that stalls costs the 15 s to the first byte, once per operation.
- In this run one ticket signature took 14 µs in the median and 35 µs at the 99th percentile of 5,000.
  The separate run of the same day under [Ticket](#ticket) gave the same median and 18 µs at the 99th percentile.
- The service with its git processes used at most 1,384 MiB of memory while it filled itself and 435 MiB while it served, sampled every 0.2 s.
  At most 346 MiB and 243 MiB were memory of its own; the rest is mapped files, which the system can drop.
- The two repositories take 1,102 MB and 267 MB on disk.
  They were filled 106 s and 26 s after the start.

Limits of the measurement: service and reader shared the two cores and the loopback interface, without TLS.
The share of the local network is therefore missing, and the two compete for the processor as they will not in operation.

## Operation

- The mirror's metrics show the age of each repository against GitHub, hits, misses and disk use.
- The runner's log line, the client meter and the results of the operations show hits and fallbacks from the other side ([runbook](../runbooks/hub-operation.md#git-mirror)).
- Maintenance and rebuild belong to the service; an empty mirror fills itself from GitHub.

## Compatibility and rollback

- Hub, runner and mirror can be released in any order: without a ticket the runner reads from GitHub.
- An older runner names no repository, and an older hub gets none named (`limits.api` 24, `contracts/changes/ADR-4717.md`).
- Rollback is removing `AGENT_HUB_GIT_MIRROR_ORIGIN`.
  There is no feature switch.

## Alternatives

- A forge product: accounts, a web interface and execution of hooks are the attack surface to avoid, for one kind of read.
- A cache on the runner devices: E-96 forbids it, and it would be cold on each device.
- The hub serves the code: E-67 forbids it, and it would load the hub's main process.
- Trust the mirror's refs: a mirror that lags would give an old commit as the branch.
- A shared secret in place of a signature: every device would hold a credential for every repository.
- A request of its own for the ticket: one more request of the hub per operation, for what the registration can answer.
- Believe the mirror's bundle unread: a broken mirror could make an operation succeed with a bundle that does not clone.
- Check a bundle in the shared worker processes of the checkpoints: a checkpoint would wait for a check of up to minutes.
- The system's trust store for this one client: the runner has one TLS context for all its connections (HOT-63).

## Amendment of 2027-01-02

[ADR-5951](5951-the-git-data-of-a-session-lies-in-the-git-mirror.md) extends the mirror for rule [E-112](../KONZEPT.md#e-112) point 5.
What this record says about the mirrored repositories stays as it is.
These statements no longer hold for the whole service:

- "It holds only what GitHub holds and serves it only for reads": beside the mirrored repositories it keeps the commits of sessions that are not pushed yet, and takes them with a ticket of their own.
- "It is a cache that is rebuilt from nothing and needs no backup": that holds for the mirrored repositories.
  The git data of sessions cannot be fetched again, so the data volume has to outlive a rebuild of the VM.
- "It keeps nothing else": it also keeps the session repositories, and deletes nothing of them.
- What a stolen TLS key is worth grows by the packs the runners send while its holder can pose as the mirror.
- A read for which a ticket for the session's own data is there asks for a missing commit in that data before it asks GitHub.

Unchanged: the mirror reads nothing from GitHub but the Git objects and refs of the covered repositories and the access token for them, and it holds no data about pull requests, reviews or checks.
