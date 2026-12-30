# PR-LINK-SAME – one pull request, one row

Seen on 2026-12-22 on the page `/o/:org/pulls`: of 37 rows older than 24 hours of one person, 11 were repeats of another row; some pull requests stood there three times, and one opened five days before also showed as "opened 54 min ago".
The cause: a link is the opaque tag of a pull request under one key epoch of the workgroup (04-crypto.md section 4.11a), and a rotation of the workgroup key never re-tags a link (ADR-1905).
So a session that registers the pull request after a rotation stores a second link under the new epoch (`agent_hub.contexts.store.new_link`, from `POST /v1/device/pr-links` and the `LINKING` roles of `POST /v1/device/pr-involvement`).
The open list of a workgroup and its figures counted links, not pull requests.

Additive contract change (ADR-027 section 3); the hub is released before the runners.

## API

- `POST /v1/device/pr-links` and `POST /v1/device/pr-involvement` (`api/device-pr-links-post.request.json`, `api/device-pr-involvement-post.request.json`) take the optional field `aliases`.
  - `aliases` (`objects.json#/$defs/pr_link_aliases`, at most 64): `[{epoch, tag}]`, the tags of the same pull request under the workgroup's other epochs the device holds, computed as `pr who` (ADR-930) and the repository overview (ADR-1035) compute them.
  - At most one tag per epoch, none under the epoch of `tag`; else `400 request_invalid` at `/aliases`.
  - A tag the workgroup has no link of changes nothing; the answer is the same as without the field.
- New `POST /v1/workgroups/{wg}/pr-links/same` `{places: [{epoch, tag}]}` (`api/workgroup-pr-links-same-post.*`, right `wg:write`): 2 to 200 tags of one pull request under the workgroup's epochs, at most one per epoch (else `400 request_invalid` at `/places`).
  - It answers `{changed}`, the number of links it marked.
  - A client that holds the keys computes the tags (`agent-platform pr same`); it is the way for the links stored before the runners sent `aliases`.
- New audit action `pr.same` `{epoch, same_epoch, same_tag}` (`audit/pr.same.json`, group `pr`), one row per link marked, target the link's tag, actor the device or the member.
- No answer changes its form.

## The rule

- The tags of one request name one pull request: the hub marks every link of the workgroup among them, and every link marked with one of them before, with the oldest of them (`agent_hub.contexts.same.record`): its `created_at`, then its epoch, then its tag decide.
  The marks only group the links of one pull request, whatever their state.
- Whether a pull request with several links is open, ended or unknown, what ends it and what opens it again, and which pull request it is where its links contradict each other, is defined in PULLS-LINK-STATES.md alone.
  A pull request that is open or unknown there is one row and counts once; an ended one is not counted.
- One of its links stands for it: one that has not ended for itself before one that has, of these the link the conflict watch watches now, else the newest.
  Its facts (watch, untold, auto-merge) and its person are those of this link; an open obligation belongs to its own link and counts there.
  Its age counts from GitHub's opening where the hub holds it (PULLS-AGE-FILTER.md), else from its oldest link that has not ended.
- So a link reported closed never hides one of the same pull request that goes on, in either direction.
- The open list of a workgroup (`GET /v1/workgroups/{wg}/pr-links?state=open` without `task`) holds one row per open pull request, on every page: the link that stands for it (`counted` of `hub.pr_link_state`, `agent_hub.contexts.linkstates`), with that age as its `created_at`, by which the rows are ordered, paged and counted stale.
- `counts` (`open`, `stale`, `conflict`, `untold`, `waiting`), `stale_people` and `open_people` count the same rows with the same facts, ages and persons, also with `person`, so the row and every figure agree.
- Nothing is deleted or moved: every link keeps its task, session, body, facts and involvement; a task's list (`?task=`), the list of every link, the single read and the task row's counts (`pr_links`, `pr_open`) show each link as before.
- The hub never learns a repository or a number: only that tags of one workgroup name one pull request.

## Data

- Migration `20261222135500_pr_link_same`: `hub.pr_link.same_epoch integer NULL` and `same_tag text NULL` (both set or both null), and the partial index `pr_link_same (wg_id, same_epoch, same_tag) WHERE same_tag IS NOT NULL`.
- Migration `20261224232700_pr_link_root`: the index `pr_link_root (wg_id, coalesce(same_epoch, epoch), coalesce(same_tag, tag))`, one key for all links of a pull request.
- The condition and the age are probes of `pr_link_root` per open link (ADR-1191).

## Clients

- The runner sends `aliases` with every link and involvement row it registers (`agent_runner.contexts.prlinks`, `agent_runner.contexts.involvement`): the tags of the pull request under every other epoch of the workgroup it holds a key of (`agent_runner.contexts.prlinks.aliases`).
  - An older hub refuses the unknown field (`request_invalid` whose pointers name the body itself, `""`, as the hub points at the object of an unknown field); the registration is then sent once more without it.
- `agent-platform pr same --wg <wg>` (`agent_platform.prsame`) reads the workgroup's open links and those whose state the hub does not know (`state=open` and `state=unknown`, PULLS-LINK-STATES.md), opens each body with the user's key of its epoch, and names the tags of every pull request with more than one of these links (`POST .../pr-links/same`); `--dry-run` only prints them.

## Rollout

- An older runner sends no `aliases`: its new links are counted as before until a member runs `pr same` or an updated runner registers the pull request again.
- Links stored twice before this change are counted once after `agent-platform pr same --wg <wg>` for each workgroup.
