# ADR-3819: A person acts on GitHub in every repository and from the command line

Status: Accepted (2026-12-28), on the owner's order of that day under rule [E-102](../KONZEPT.md#e-102): what the owner can do on github.com is possible through agent.dfx.swiss, in every repository and also with an agent.
It extends [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md), whose decisions stay valid, and amends [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) gap G1 by one step of the person.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): the section "The command line" is superseded where an act asked by an agent with full access waits for the person's confirmation and their browser's signature.
Since 2027-01-01 (pull request #4990) that agent signs the act itself, and the central executor checks it against its own verified logs and the person's renewal, never against the hub's word.
The confirmation described here stays for an agent whose full access the logs do not name yet or whose renewal is over.
The same pull request adds `pr approve`, `pr close`, `pr reopen` and `workflow-run start --own-account`, and lets the command line act on a release base as the page does.
It also narrows `release_base`: in a repository the hub does not keep, the base is no release base when it is GitHub's default branch and neither `develop` nor `staging` exists there.

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-93](../KONZEPT.md#e-93), [E-101](../KONZEPT.md#e-101), [E-58](../KONZEPT.md#e-58), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: a person merges, marks ready, approves, closes, reopens and re-runs through their own GitHub account in every repository the organization's GitHub connection reaches, on the page or with a confirmed request of their agent, and the hub shows nothing of such a repository before GitHub named the person's account.

(Numbered after its pull request, `adr/README.md`.)

## Context

On the day of ADR-3726 the owner, an administrator on GitHub, could neither take a draft out of draft nor merge it in a repository the hub does not keep.
The command line answered `not_kept`, and the owner merged on github.com.
ADR-3726 stopped at three limits: the kept repositories, the whole run of a re-run, and the browser.
Rule E-102 names no list of repositories and no kind of client, so the three go.

## Decision

### Every repository

1. The person names the pull request (`POST /v1/orgs/{org}/person-pulls`), on its page or with a command.
   The request stores the name in `hub.person_pull` and reads nothing at GitHub.
2. The job `personacts.pulls` reads it with the App's read access within seconds.
   It takes the state, draft, base, head, node ID, conflict, GitHub's own word on the merge, the merge methods allowed there and the role of the person's account in that repository.
   It reads only a repository the organization's GitHub connection reaches.
3. The API serves what the job stored, with the time and the outcome of the read (`outside`): `read`, `unread` when GitHub did not answer, or `unknown`.
   `unknown` stands for a pull request that does not exist, a repository the connection does not reach and a private one the account may not read, so nobody learns that a private repository exists.
   The job also stores the acts with what holds them, and what time alone changes: a right older than 15 minutes, a freeze, a read nobody made.
   The page computes none of it (rule E-101), nor whether a read is still awaited.
4. The row belongs to the person who named it: nobody else sees it, and no act of another person is judged from it.
5. The act pins base and head from that read, and GitHub judges the write.
   No condition of the platform exists there but the organization's merge freeze.
   What GitHub's own rules hold is a warning, as in a kept repository: GitHub alone knows who passes them.
   When GitHub said no word on its rules, as for every draft, that is a warning too (`github_unread`).
6. Nothing is written on a pull request into `main`, `master` or `staging` of such a repository (`release_base`).
   The hub cannot tell what a release of that repository needs; the text names the way that works, github.com.
7. A repository the hub keeps is never judged from such a read.

### Whose account it is

The number of anybody's GitHub account is public, and a person writes their own sealed record themselves.
So neither a named number (`PUT /v1/me/github-account`) nor the number in the record proves whose account it is.

1. Only GitHub's own answer counts.
   The person's client sends the device request `credential.check` with the kind `github` to the central executor.
   It opens the person's record, asks GitHub with that token whose it is (`GET /user`), and hands the number and the signature of that record to the hub (`POST /v1/device/requests/{id}/github-account`).
2. The proof holds for exactly that record.
   The hub keeps the account GitHub named, the record's ID and its signature together (`hub.github_account.proof_account`, `proof_record`, `proof_sig`), and all three must fit the person's account and primary `github` record each time it asks for the proof.
   The database clears the proof with every write of that record: a disconnect, another record in its place, a new version, and a record made primary or not primary any more, whichever hub writes it ("When the proof ends").
   A new version also comes from the platform itself, when the person's keys rotate or a renewed token is stored; the account is then proven anew.
3. An answer about an earlier record is refused (`409 conflict` `credential_changed`) and changes nothing.
   The hub locks the present record before it stores the proof, so a disconnect at the same moment comes after it and ends it, or before it and has it refused.
4. For a repository the hub does not keep, nothing is read and nothing that was read is shown without the proof (`account_unconfirmed`).
   Until then every pull request answers alike, whether it exists or not.
5. Another account named later ends the proof, and what was read for the old account is no longer shown.
   What the person named within 15 minutes before the new proof is read again; the job marks it, so the proof writes only the account and its audit row, in one commit.
6. Before a write the central executor names the record it opened with its account, in every repository (`POST /v1/device/requests/{id}/person-act`).
   Without a proof of exactly this record the hub gives no permission; the executor then asks GitHub whose token it is, hands that over and asks the hub again.
   When GitHub names another account than the record does, the act ends before any permission to write (`act_not_connected`).
   The hub keeps the record and the account locked from the proof to the permission, and judges the right of exactly the proven account; an order and the approval of a release hold them the same way.
   Every writer takes these locks in one order: the person, their device requests, the act, the record, the account, the audit.
7. The page and the command line start the check by themselves, once, when the hub asks for it.
   A person whose account was proven before the proof named a record is checked once more.
8. The rollout of a release merged on GitHub without a merge grant asks for the same proof.
   ADR-3726 took the number of the person's own record there, which that person could have written.

### When the proof ends

Two triggers of the database keep this, so no code of a hub has to (migration `20261228231500_person_proof_record`):

- `credential_ends_proof_*` on `hub.credential`: every write of a person's primary `github` record clears the proof of that person's account in the same commit.
  It asks for the person alone and for no value of the proof, so it waits for whoever writes the account at that moment and clears what they wrote.
- `github_account_proof` on `hub.github_account`: another account than the proven one ends the proof, and `proven_account`, the proof without a record a hub from before writes, is null after every write.

A record that was primary before and is primary again keeps its old signature.
Its old proof is gone all the same, because the change away from it cleared the proof; GitHub names the account once more.

The table names each pair of writers.
"Record" is the row of the person's primary `github` record, "account" the person's row in `hub.github_account`, and "waits" is until the other transaction has ended.
Every line locks the record before the account.

| Event | Beside it | Who locks what | Outcome |
| --- | --- | --- | --- |
| Proof (`rights.prove`) | nothing | record for itself, account | the proof of exactly this record counts |
| Removal, new version or rotation, promotion of another record | nothing | the writer the record, its trigger the account | no proof |
| A record stored as the primary one, or made primary while none was | nothing | the trigger the account | no proof |
| The same change | a proof that began first | the change waits for the record | the proof is stored, then cleared: no proof |
| The same change, begun first | a proof | the proof waits for the record, and then it is not the present one | `credential_changed`: no proof |
| The same change | a proof while the person has no account row | as in the two lines before, because the record is what both wait for | no proof |
| Record A primary, B, and A again | nothing | each change its record, its trigger the account | no proof, although A has its old signature |
| A, B and A again | a proof of A that began first | the change waits for the record | no proof |
| A, B and A again, begun first | a proof of A | the proof waits, and then finds A present | the proof counts: GitHub was asked with exactly this record |
| Proof | another proof, with or without an account row | the later one waits for the record | the later one stands |
| Decision about a write (`rights.hold`, `rights.proven`) | a change of the record | both the record | the decision is stored before the change, or finds no proof after it |
| Decision about a write | a proof, with or without an account row | the decision shares the record, the proof takes it for itself | one waits for the other |
| Decision about a write | another decision | both share the record and the account | none waits |
| Another account named, also by a hub or an executor from before | nothing | account | no proof |
| Another account named | a proof or a decision | account | the later one waits; the proof ends when another account comes after it |
| An account named (`PUT /v1/me/github-account`) | an order or an approval, with or without an account row | both the person's row first | the later one waits |
| A proof of a hub from before (`proven_account`) | a change of the record, in either order, with or without an account row | account | the value is null whoever commits last: that hub counts no proof |
| A proof of a hub from before | the migration | the migration takes all its tables at once and waits holding none | what was stored before is cleared once, what comes later is null |
| A restore of a backup | nothing: it holds every table alone | all tables | the proof of the file with the record of the file; `proven_account` null |

A generation number of the record was considered and not taken.
The lock of the record already puts a proof and a change in one order, and the change clears what it finds, so a number would only repeat what the empty columns say.

### The base and the head at the write

GitHub's merge names the head and not the base.
Therefore the hub gives its one permission only from a read that is at most 30 seconds old (`outside.FRESH`).
An older one is asked for anew, the executor hears `read_awaited` and asks again every 2 seconds for up to 30 seconds, and then ends the act as `act_stale`.
The hub judges the base, the head, the state and the methods of that new read.
A pull request whose newest read names `main`, `master` or `staging` is never written.

What remains is the time between that read and the write: at most those 30 seconds and the time of the write.
Somebody with write access who moves the base within it can bring the merge into another base than the person saw.
GitHub offers no merge that names its base, so no check of the platform can close it; the head stays pinned, and that base's own rules still hold at GitHub.

### The merge method

The hub reads the merge methods with the pull request, and tells two things apart.

- A method the repository's settings switch off: GitHub refuses it to everybody.
  So does the platform, before anything is sent (`409 conflict` `method_not_allowed`), and the answer names the allowed ones (`allowed_methods`).
- A method a rule of the base excludes, or every one where a merge queue merges: GitHub lets whoever may pass the rule use it.
  The merge then has the condition `method_ruled`, which the person passes over like every other one, and GitHub judges it (rule E-102).

It proposes one in the order of its own merges, first among those no rule excludes: a merge commit, then squash, then what is allowed.
Where GitHub hides the settings and a rule of the base names methods or requires the merge queue, every method counts as allowed, and those the rule excludes have the condition.
While neither is known, GitHub judges the method.

### The one draft

The person signs the node ID of the draft with a merge and with Ready, and the executor marks no other one ready (ADR-3726).
In a repository the hub does not keep it comes from the stored read, never from a request to GitHub at the write.
An agent names it with its request; the hub refuses another one than its own (`node_mismatch`), and the confirmation shows it.

### Re-runs

`rerun` takes `failed_only`: only the failed jobs run again, as GitHub offers it.
The field is in the sealed body only when it is true, so an older executor refuses that one act (`act_invalid`) and reads every other one as before.
A run without a failed job is refused (`nothing_failed`).

In a repository the hub does not keep, the person names the run, and the hub knows neither the run nor the right.
The act passes over the one condition `run_unread`, and GitHub judges it at the write.
The answer is the same whether the repository or the run exists.
The page of such a pull request takes the run's number and offers all its jobs or the failed ones alone.
`dispatch` stays with the kept repositories.

### The command line

1. The person's own local agent and the hosted orchestrator ask for an act with the same route and `request` null.
   The route is an entry of `agents.scope.ORCHESTRATOR_EXCEPTIONS` (ADR-1750 gap G1), so both need the person's step confirmation of exactly that request.
2. The confirmation stores and shows the whole act: the GitHub account that writes, repository, pull request, base, head, node ID, method and every condition passed over.
   The agent names the account with its request, and another account by the time of the order writes nothing (`account_changed`).
   It takes the account from the person's own record, and refuses the act before anybody is asked when no own account is connected (`account_unknown`).
3. The person confirms it in the browser with a fresh passkey assertion, and the browser seals and signs `github.person_act` for exactly the act it shows.
   The hub keeps that request with the confirmation, takes it when the agent repeats its request, and never answers it to the agent.
4. So the central executor's check does not change: it takes only a request the person's own identity signed.
   An agent never signs an act, and no second kind of signature exists that the executor would have to trust.
5. An agent without a confirmation is refused (`human_only`), for example while the account has no passkey.
   An agent paired to a session is refused always (`mode_needs_instruction`).
6. `pr ready`, `pr merge`, `merge target` and `merge request` use the act in a repository the hub does not keep.
   In every other one `pr merge` and `pr ready` name it after a refusal, and `--own-account` asks for it.
   `workflow-run rerun --own-account` re-runs a run with it in every repository.
   The command line never uses it for a release base; there the page and the release approval stay the way.

A session keeps its refusals (`not_coordinated`, `merge_unsupported`), whose texts name the page and the command.
There is no feature switch.

## Threats and the check that stops each

| Threat | Check |
| --- | --- |
| Somebody names another person's account to see its repositories | GitHub names the account of the token; before that nothing is read or shown |
| A person writes a foreign number into their own record | the number in the record plays no part, only GitHub's answer does |
| A proof that outlives its record | every write of the record clears it, and it holds only for the ID and signature of the present record |
| A record whose token belongs to another account than its number | the executor names the record before a write, and the hub permits only the account GitHub named for it |
| A forged confirmation | needs the person's passkey and the signature of the person's identity |
| A replayed request | one request ID, one use of a confirmation, one permission to write |
| Another repository, head or base | the executor compares the sealed act with the one the hub names |
| Another draft than the one shown | the sealed node ID, and GitHub's answer before the merge |
| A head that moved | the merge names the head, and GitHub refuses another one |
| A base that moved | judged again from a read at most 30 seconds old |
| A hub that lies | it can hold an act back, never change one: only the sealed act is written |
| A session posing as a local agent | the pairing at the hub refuses it, and it cannot sign for the person |
| An agent that asks for the wrong act | the person sees the whole act and the agent before confirming |

Three limits stay beside those of ADR-3726:

- The base can move within the time named under "The base and the head at the write".
- An agent paired before [ADR-082](082-agent-own-identity.md) may still hold a copy of the person's identity key, and with it could sign as the person, as it could before this decision.
- In a kept repository a person who names an account that is not theirs sees that account's role, as since ADR-3726.
  It gives no right: an updated executor names the real account before every write (for one from before see the consequences).

The names of the repository, base and head of such a pull request are stored in clear, as `hub.pull_record_pull` stores them, because the hub has to judge them.

## Consequences

- Refusing Ready, an approval, a close and a reopening on a pull request into `main`, `master` or `staging` of a repository the hub does not keep is stricter than GitHub.
  The order reserves these bases; github.com stays the way for them.
- The one read of the central executor for the proof is a check of a credential, as `credential.check` makes for every other kind, and no read of a repository (rule E-93).
- The migration comes before the hub, the hub before the central executor.
  From the migration on the database keeps `proven_account`, the proof a hub from before this change counts, null: such a hub, beside this one during a rollout or after a rollback, has no proof at all.
  What each pairing writes then is in the table below; "outside" is a repository the hub does not keep.
- With both from before, a re-run outside still goes through without a proof: the person names their account and passes over `run_unread`, and GitHub judges the token.
  The re-run is no worse than before this change, which orders the same one the same way; the acts of this pairing on a pull request outside are refused, where they were possible before.
- While either of the two is from before, no pull request outside is written.
  An older hub reads and shows none either (`account_unconfirmed`), and it refuses the rollout of a release merged on GitHub without a merge grant.
  An older executor answers the proof `failed`, so with it no pull request outside is read or shown anew.
  Only one from before `failed_only` refuses a re-run of the failed jobs alone (`act_invalid`, nothing written).
- In a kept repository an executor from before names no record and writes as ADR-3726 decided, by the number the record holds.
  The token it writes with may then belong to another account than the record names: the hub judges the named account, and GitHub judges the token's.
  With this hub and this executor that is over.

| Hub | Executor | Acts on a pull request | Re-run |
| --- | --- | --- | --- |
| before | before | kept: as ADR-3726 decided; outside: none | kept: as ADR-3726 decided; outside: with the named account, without a proof |
| before | this one | none, the hub refuses the unknown field (`act_invalid`) | none, for the same reason |
| this one | before | kept: as ADR-3726 decided; outside: none | kept: as ADR-3726 decided; outside: none (`account_unconfirmed`) |
| this one | this one | only with a proof of exactly the present record | only with a proof of exactly the present record |

## Alternatives

- A request the agent signs, which the executor checks against the agent's place in the key log and the confirmation: rejected, because the executor would have to trust the hub's word that the person confirmed.
- The number in the person's record as the proof: rejected, because that person writes the record.
- A read of GitHub inside the request: rejected by [E-93](../KONZEPT.md#e-93) and [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md).
- Keeping every repository of the organization: rejected, because the reader would read them all the time for one act.
- Squash as the fixed method: rejected, because it fails where a repository does not allow it.
