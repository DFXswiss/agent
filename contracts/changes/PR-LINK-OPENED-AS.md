# PR-LINK-OPENED-AS – how a link's session came to its pull request

Spec: `docs/platform/spec/16-ci-runners.md` section 18.6, `docs/platform/spec/03-api.md` section 6.1.

A session gets a link of a pull request it created, adopted or worked on (`github.merge_base`), one per key epoch.
The sealed body says only whether the session adopted it, so the link alone does not tell a creation from later work.

- `GET /v1/device/pr-links/{wg}/{epoch}/{tag}` (`api/device-pr-link.response.json`) answers the optional field
  `opened_as`, read from the involvement rows of the link's session under every link of the pull request
  (`agent_hub.contexts.same`): `created` where one says so, else `adopted`, else `worked`; null without such a row and
  for a person's link.
- A tag names a repository and a number, so the pull request of a repository made anew under its name has the tags of
  the old one.
  A creation therefore counts no more where the session later adopted a pull request of another ID of GitHub, as far as
  the hub keeps both (`hub.core_pull_task.pull_id`); a row without an ID counts as before.
- Since #5816 the answer also carries `opened_as_by_id`, always `true`: this hub regards those IDs.
  A hub from before it answers `opened_as` without that field, whether it regards them already (#5745) or not.
- Nothing new is stored and there is no migration: the answer covers the links stored before.
- The CI area of a runner (`agent_runner.ci.links`) reads it:
  - a session the hub names `created` under any epoch is the creator by each of its links that is newer than its last
    link sealed as adopted;
  - a link whose session is only `adopted` or `worked` names no creator;
  - without the answer (null, or an older hub) a link names its session as the creator unless that session has a link
    sealed as adopted under any epoch;
  - while a hub is updated, its older and its newer processes may answer the reads of one lookup: a link answered
    without the field counts only where no other answer of the lookup names its session, while null of a newer one
    counts as above;
  - `created` of an answer without `opened_as_by_id` counts only where no answer with it says how the session came to the
    pull request: the older process may name the creation of an older pull request of the number.
    Where that alone keeps the session from being the creator, or a process before `opened_as` answers one of its links
    while one with `opened_as_by_id` says that it did not create the pull request, nothing is decided: the lookup ends as one the hub did
    not answer, and the controller asks again on its next tick, whatever the age of the pull request.
    Once a newer process answers both links, the session is the creator or not by its answer.
    The runner keeps for one hour (`ci.links.DENIED_S`) that a newer process did not name the session as the creator, so
    a later lookup that only older ones answer decides nothing either; after that hour their answer counts as before,
    which is the case of a hub that was set back.
- The raise `PR-5816` asks for a runner that reads `opened_as_by_id`.
- The raise `PR-5745` (`runner_raises`) asks for a runner that reads the field: an older one reads past it.

| Hub | Runner | An adoption decided to be the creation after a rotation | Later work after an adoption |
| --- | --- | --- | --- |
| new | new | the creator | no creator |
| old | new | no creator until the hub is updated | no creator |
| old and new at once | new | the creator, once a newer process answers one of its links | no creator |
| new | old | as the runner before | as the runner before |

- **Deploy order: the hub before the runners** (as CI-02).
- The creation's row comes within seconds of its link; until it is there the controller asks again on every poll
  (`ci.bounds.LINK_WAIT_S`).

Tests: `tests/platform/hub/contexts/test_pr_link_creator.py`, `tests/platform/runner/ci/test_links.py`.
