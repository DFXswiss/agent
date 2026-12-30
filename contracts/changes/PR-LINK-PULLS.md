# PR-LINK-PULLS – the hub keeps the pull request of a link in the clear and settles a closed task's ended link

Report of 2026-12-22: the Pull Requests page (`/o/<org>/pulls`) counted merged and closed pull requests as open: one
of a core repository, two of other repositories of the same organization (one of them DFXswiss/btc-wallet#293) and two
of other organizations.
A link is an opaque tag, the conflict watch assigns only the links of open tasks (ADR-608), and the hub's reader keeps
only its listed repositories (ADR-1137), so a pull request whose task was closed before it ended stayed open for ever.

Decision D-2 of ADR-1316: the hub's coordination covers every repository the hub's Apps are installed on, and the hub
stores the repository and number of every linked pull request in the clear.
This change builds its smallest part, the end of a linked pull request of any repository.
Nothing else of the coordination (merge, text rule, Ready, reviews) reaches the repositories outside the core list.

Additive contract change (ADR-027 section 3).
The runner names a pull request for every repository of the hub's list already; its one change reads `reached`, so a
repository the installation only reaches counts as outside the core repositories while the hub names
`all_repositories` (API below).

## API

- `GET /v1/device/core-repos` (`api/device-core-repos.response.json`): the list names, besides the coordinated core
  repositories, every repository the core organization's installation reaches as the hub's synchronizer last kept it
  (`hub.installation_reach`; at most 1000 names in all).
  The route answers from the database only (KONZEPT E-93); while that list is older than an hour or missing it names
  the core repositories alone, as before.
  A device of the organization so names the pull request of its involvement rows of those repositories too (`pull` of
  `POST /v1/device/pr-involvement`).
  Those that are no core repository the answer names again in `reached` (absent while there is none): while it adds
  `all_repositories`, the device names their head as for any repository outside the core repositories.
- `POST /v1/device/pr-involvement`: a row's `pull` writes the task link of ADR-1137 section 6 only for a coordinated
  core repository, as before.
  For every repository the hub also keeps the pull request with the row's tag (`hub.pr_link_pull`, source `device`; a
  tag named already keeps its first name), for a session of the core organization; another organization's `pull` with
  a head (`all_repositories`) names nothing for it.
- New `POST /v1/workgroups/{wg}/pr-links/pulls` `{items: [{epoch, tag, repo, number}]}`
  (`api/workgroup-pr-link-pulls-post.*`, right `wg:write`, at most 50 items): a member who opened the links with the
  workgroup key names their pull requests - for the links stored before this change, also of a wiped task no device
  can name any more.
  It answers the counts `{named, unchanged, kept, no_link}`.
  A tag of no link of the workgroup is `no_link`, a device's other name stays (`kept`), a member's earlier name is
  replaced and read afresh.
  The request locks its links in key order, then takes the audit lock and the names lock (`linked.NAMES_LOCK`) before any naming row; nothing is deleted.
- `GET /v1/workgroups/{wg}/pr-links` and the single link read: `untold` (`pr_untold`, description only) is also shown for
  a closed task's link whose named pull request the hub's own read could not read, past the bound, with the reason
  `reader` and the cause as `read` (`auto_merge_read_detail`: source `hub`, the code of the App client's error as the
  reader records it (`unauthorized`, `forbidden`, `not_found`, `unavailable`, `timeout`, `unreachable`,
  `invalid_answer`, `refused`), `not_installed`, `not_configured` without an App, `failed` before GitHub named the
  installation's repositories once, or `rate_limited` for a hold of the budget with `reset_at`, and `at` the time of
  the read);
  the figure `untold` counts these links.
  No new field and no new code of the reason.
- New audit action `pr.named` `{epoch}` (`audit/pr.named.json`, group `pr`), target the link's tag, actor the user, one
  row per name a member's request stores.
  A name the job gives to the other links marked same is not audited.
- Tool: `agent-platform pr name --wg <wg>` opens every link of the workgroup's open list with the user's key (the sealed
  body verified against its tag) and posts the opened ones in pages of 50.
  Locked, unavailable and unverified links are counted, never sent.
  The open list shows one link per pull request (PR-LINK-SAME.md); the job gives a named link's name to the closed
  task's unnamed links the hub holds marked same with it, in either order of the name and the mark, so one run ends
  such a pull request with all its links (`agent_hub.pulls.linked`, "A group marked same").
  It gives no name against a link of theirs the hub's records tie to another pull request, and settles no link by such a
  name (PULLS-LINK-STATES.md).

## Data

- Migration `20261222193000_pr_link_pull`: `hub.pr_link_pull` (key: workgroup, epoch, tag) with the organization,
  `repo` (`owner/name` in lower case), `number`, `source` (`device`, `member`), `named_by`, `named_at`, and the hub's own
  read: `state` (`open`, `merged`, `closed`), GitHub's `updated_at` of it (`github_at`), `read_at`, `read_error`
  (the codes of `hub.core_repo.read_failure`, `not_installed`, `not_configured`, `failed`), `tried_at`, `read_reset_at` (the time a held
  budget reads again, only with `rate_limited`) and `claim_id` (the mark of the claim that reads the row).
  History trigger with the bump columns `read_at`, `tried_at` and `claim_id`; writer grants SELECT, INSERT, UPDATE.
- The same migration: `hub.installation_reach` (key: organization) with `repos` (the repositories the organization's
  installation reaches as GitHub last answered), `read_at` (that answer) and `failed_at` (the newest failed ask, which
  keeps the last answer); history trigger with the bump columns `read_at` and `failed_at`; writer grants SELECT, INSERT,
  UPDATE.
- The migration names every tag a device's involvement row named for a core repository before (`hub.core_pull_task`
  under the row's ID): those links settle by themselves after the deploy.

## The job `pulls.linked` (every 60 seconds)

- A pass claims what it reads in a short transaction (one process at a time) and holds no connection while GitHub
  answers; the settling locks the links, their naming rows and their watch rows without waiting (`SKIP LOCKED`).
- It keeps each new answer of GitHub on the installation's repositories, and each failed ask, in
  `hub.installation_reach`.
- It reads the state of the named pull requests of closed tasks' links without an outcome that no open task watches
  and that are not known merged, unless the hub's reader holds the pull request current (a `hub.core_pull` row of a
  listed repository whose reader is `ok`; one that ended before the reader kept it is read here); an adopted link
  (an open task watches it) stays the watching device's.
  It reads with the installation of the core organization bound to every repository it reaches
  (`github_access.linked_client_for`), only while its budget is `ok`.
  At most 5 repositories per pass, one GraphQL query of at most 50 pull requests each; a pull request is read again
  after 10 minutes, a closed one after 6 hours.
  A repository the installation does not reach is not read (`not_installed`); a failed read records the App client's
  code (as the reader does, `invalid_answer` also for an answer of another form) and keeps the stored state,
  which no longer settles a link until a read or a delivery answers again; a hold of the budget records `rate_limited`.
- It keeps GitHub's answer on the installation's repositories with the time of that answer and of a failed ask, not
  the time of the pass.
- A `pull_request` delivery writes the state it carries at once (`pulls.handoff`); the newer of GitHub's `updated_at`
  wins.
- A read or a delivery writes the state only on the naming rows of the organization it belongs to (the read's
  installation; for a delivery the organizations whose installation reaches the repository in `hub.installation_reach`):
  another organization's row naming the same repository and number keeps its state.
- It settles at most 200 links per pass.
  A closed task's link without an outcome whose watch does not hold `merged` takes `merged` or `closed` on its watch row
  (`hub.pr_link_watch`) when its pull request ended - by the reader's state for a repository the hub keeps current, by
  the job's read otherwise - and `checking` for a stored `closed` the hub reads open again.
  The stored state of the link follows from that row and from the hub's read (PULLS-LINK-STATES.md); a link the hub cannot read is `unknown`, never open.
  The live frame `pr_watch` follows.

## Rollout

Hub only.
An older hub answers the new route `404`; the runner is unchanged.
