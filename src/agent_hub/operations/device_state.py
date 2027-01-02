"""The sections `limits` and `remote_children` of `GET /v1/device/state` (ADR-088 section 2, ADR-631 section 7;
extension point `<area>/device_state.py:SECTION`).

- `limits`: `{"api": 25, "subagent_max_depth", "subagent_max_running", "subagent_max_total",
  "subagent_max_runtime_seconds", "subagent_max_task_live" (optional), "subagent_max_device_waiting" (optional),
  "release_bases", "release_heads"}` - the release branches the runner measures a `github.merge` and an auto-merge
  candidate against (`agent_hub.operations.releases`) and the subagent limits of this hub (`AGENT_HUB_SUBAGENT_*`, as
  `agent_hub.config.SubagentLimits` defines and publishes them: 0 = no limit, except `subagent_max_task_live` and
  `subagent_max_device_waiting`, which have no 0). The limits are the one source of the runner: its pre-check of
  `subagent.request`, the runtime end of children, `get_context.limits` and the harness context. `pull_page_link`
  (PR-2279) is the hub's switch of that name, which the device's rule of pull request texts takes
  (`agent_runner.github.pull_page.publish`); `finding_classes` (ADR-2294) is the hub's switch of that name, with
  which the guard's code on the device reads the review comments (`agent_runner.github.review_once.take`);
  `pull_records`, `task_todos` and `records_decide` are the hub's switches of those names, which with `finding_classes`
  state the session rules (`agent_runner.rules.switches.take`, `agent_guest.harness.switched`). While `records_decide`
  is true, and before the device read its first state since its start, a place of the device that waits for a review
  also reads the review facts from the hub (`agent_runner.github.review_records.publish`,
  `agent_hub.pulls.device_reviews`). Beside them the flags
  of the kinds of record built behind a switch of their own (`agent_hub.records.kinds`): `local_ci_record` and
  `release_record` (`kinds.stored`: the hub stores records of the kind) and `local_ci_decides` (`kinds.decides`: the
  record alone counts); the runner sends the kind's facts and reads its records only while they are true
  (`agent_runner.operations.record_kinds`), so with a switch off a device sends what it sent before. A runner that gets
  no section (an older hub) does no local pre-check and shows the limits as unknown.
  `pull_records_all_repositories` is the hub's switch of that name, which states the session rules as well.
  `hub_self_merge` is the hub's switch of that name (the hub merges by itself, docs/pull-request-lifecycle.md), which
  states the session rules as well; `review2_after` names, only while it is on and only to a device of the core
  organization, the repositories and bases whose Review 2 follows the merge of every pull request by that
  organization's setting as it is now (`agent_hub.automerge.mergerules.for_all`; empty while it is off), so the device's
  approval gate holds no merge there for a missing Review 2 (`agent_runner.github.review_records.follows`). A rule for
  the pull requests of admins alone is not in it: the gate asks per pull request (`agent_hub.pulls.device_reviews`,
  API 16), and that answer wins over the list.
  `pull_records_outside_hub` is the hub's switch of that name (the hub's own light checks, Ready and merge outside the
  core repositories, `agent_hub.records.outside_read.acting`), which states the session rules as well.
  `git_mirror` says whether the hub answers this device tickets of the Git mirror (ADR-4717,
  `agent_hub.gitmirror.grant.published`: a mirror is configured and the device is a platform device).
- `remote_children`: the children of the device's sessions that the hub placed on another device
  (`agent_hub.operations.remote.listing`): not ended or ended within the last hour (`RECENT`), with their state, the
  `subagent.instruct` operations their device accepted (`accepted`; never the `subagent.request` the child was placed
  with, nor a `subagent.stop`) and those it refused (`refused`, each with its code), both only while their operation is
  `accepted` or `executing`, oldest first, at most `LIST_MAX` each. `wait` names what a child between two turns waits
  for (`agent_hub.sessions.child_wait`, ADR-4686). Empty while no such child exists.
- `refused_children` (SUBAGENT-RETRY), only to a device that announced `subagent.retry`: the children of its sessions
  that have not ended that a device refused for capacity before they worked, each with the hub's next attempt or
  without one (`agent_hub.operations.remote.refused`), so the parent's device learns the hub's decision instead of
  waiting - as long as the parent lives, also when the device reads its state only much later. Listed the same way
  are the children whose start the hub ended `stalled`, and every child its device ended `device_shutdown` (a start
  a restart of the runner cut off; `agent_hub.operations.remote.REFUSED_SQL`).
- `retry_reasons` (SUBAGENT-RETRY), only to a device that announced `subagent.retry_reasons`: the reasons of a
  child's end the hub decides an attempt for (`agent_hub.operations.remote.RETRY_REASONS`), a constant of this hub read
  from no table. The runner holds the parent's ping of a local child that never started and ended with one of them
  until `refused_children` names the hub's decision (`agent_runner.subagents.retries.reasons`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.automerge import mergerules
from agent_hub.db.kept import Read
from agent_hub.device.features import SUBAGENT_RETRY, SUBAGENT_RETRY_REASONS
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import (
    FINDING_CLASSES,
    HUB_SELF_MERGE,
    PULL_PAGE_LINK,
    PULL_RECORDS,
    PULL_RECORDS_ALL_REPOSITORIES,
    PULL_RECORDS_OUTSIDE_HUB,
    RECORDS_DECIDE,
    TASK_TODOS,
)
from agent_hub.gitmirror import grant
from agent_hub.operations import releases, remote
from agent_hub.records import kinds

API = 25
"""1: the limits (ADR-088); 2: the hub also takes `label_ci` in a registration and refuses the types that set labels
without it (ADR-983, `agent_hub.operations.labels`); 3: the hub also takes `review_once` in a registration and refuses
the types that can write a review comment without it, only from a device that announced `review.once` (ADR-1145 as
amended 2026-12-15, `agent_hub.operations.reviews`); 4: the hub also takes
`dispatch_pull` in a registration of `github.workflow_dispatch` and decides whether its branch belongs to a pull
request of the task (ADR-1259, `agent_hub.operations.dispatch`); 5: the hub names the release branches
(`release_bases`, `release_heads`), takes `merge_release` in a registration of `github.merge` and refuses one without
it (`agent_hub.operations.releases`); 6: the hub takes the hand-over of a registration (`handover`, `boot_key`,
`boot_sig`), routes only such a registration to a central executor and refuses one it cannot route with `params_lost`
(ADR-538 section 4b point 1, `agent_hub.central.store.route_operation`); 7: the hub also takes the optional `model` of a
Review 2 and of each posted review in `review_once`, and a Review 2 of another known model is no repetition (ADR-1145
as amended 2026-12-19, `agent_hub.operations.reviews.other_model`); 8: the hub takes `merge_target` in a registration
of `github.merge`, refuses one without it and answers an accepted one with its own merge request (`merge_request`,
ADR-1905, `agent_hub.merging.requests.for_task`): the device merges nothing itself; 9: the hub
takes `ready_target` in a registration of `github.update_pull_request`, decides Ready from its own facts and writes it
with its own writer, and refuses such a registration without it from a device that announced `ready.hub` (WP-29b of
ADR-1932, `agent_hub.operations.readying`); 10: the hub takes `task_todo` in a registration of `task.complete` and
answers `todo` with the refusal while the task has open to-dos and the switch `task_todos` is on (the second condition
of a finished task, pull-request-records.md, `agent_hub.records.operations.held`); 11: the hub takes `pull_page` in a
registration of `github.create_pull_request` and `github.update_pull_request` and answers the address of the pull
request's page without its number while its switch `pull_page_link` is on (PR-2279, `agent_hub.operations.pullpage`);
12: the hub takes `review_record` in a registration of `review.verdict` and, while its switch `pull_records` is on,
stores the review record or refuses it with its reason (docs/platform/pull-request-records.md,
`agent_hub.operations.review_records`); 13: the hub takes `local_ci_record` in a registration of `github.comment` of a
local CI report and, while `limits.local_ci_record` is true, stores the local CI record or names why it stored none
(check H3g, `agent_hub.operations.local_ci_records`); the runner sends the field only while that flag is true and reads
the records of `GET /v1/device/core-local-ci` only while `limits.local_ci_decides` is true (`agent_hub.records.kinds`);
it also takes `notice_record` in a registration of `github.update_issue` and `github.update_pull_request` and, while its
switches `pull_records` and `pull_records_notice` are on, stores the session's notice record or refuses it with its
reason (`agent_hub.operations.notice_records`); it takes `visual_record` in a registration of `review.verdict` and
`visual_comment` in one of `github.comment` that carries a visual review record, stores the visual review record while
`pull_records` and `pull_records_visual_review` are on and, while `records_decide` and `pull_records_visual_review` are
on, answers `decides` and refuses the visual review comment (docs/platform/pull-request-records.md, the kind
`visual_review`); 14: the hub also takes the optional `automerge_class` in `review_record`, the auto-merge class the
review confirms, and stores it with the review record (docs/platform/pull-request-records.md, "Shapes"); 15: the hub
takes `pull.note` and `pull.note_list` with `pull_note` (`agent_hub.records.notes`), and `plain_comment` in a
registration of `github.comment`, which it refuses with `note_instead` on a pull request of a listed coordinated core
repository (ADR-2925); 16: the hub also takes the query `follows` of
`GET /v1/device/core-reviews/{owner}/{name}/{head}` and answers `review2_follows` to it (ADR-1153, amendment of
2026-12-26); 17: the hub takes `mirror_target` in a registration of a GitHub operation its mirror may answer and
answers it for that object alone (ADR-2032 S9, `agent_hub.ghmirror.sessionread`); 18: the hub also takes the query
`base` beside `follows` and answers `review2_follows` false when it keeps the pull request with another base (ADR-1153,
addition of 2026-12-27); 19: the hub also takes `person` in `label_ci` and refuses labels that name a person to wait
for (#3317, `agent_hub.operations.labels`); 20: the hub takes `rerun_target` in a registration of `github.rerun` and
decides which run beside those of the task's own pull requests a session re-runs (ADR-3800,
`agent_hub.operations.rerun`); 21: the hub also takes `read` and `details` in `review_record`, the session's read of the
pull request that showed the reviewed head and that the runner reads the head and the task the answer names, and
answers `other_task` (ADR-4405, `agent_hub.operations.review_records`); 22: the hub also takes `texts` in the
`task_todo` of a `task.todo_list` and answers `review_texts`, the `review.verdict` whose sealed parameters hold the
words of the page's review to-dos (docs/platform/pull-request-records.md, `agent_hub.records.store.review_texts`); 23:
the hub also takes `review_pull` in a registration of `subagent.request`, the pull request a Review 1 is for, whose
implementer decides the agent program of the reviewer (ADR-4487, `agent_hub.agents.implementer`); 24: the hub also takes
`git_mirror` in a registration of `github.checkout`, `github.bundle` and `github.merge_base` and answers a ticket of the
Git mirror for a covered repository; the runner sends the field only while `limits.git_mirror` is true (ADR-4717,
`agent_hub.gitmirror.grant`); 25: the hub also takes `test_vm` in an outbox item `operation_transition` of a `test.run`
the device carries out itself, whether the test waits for its VM or its command runs there (ADR-4759,
`agent_hub.outbox.handlers_operation`)."""


def _rules_org(request: StateRequest) -> str | None:
    """The core organization while `review2_after` names its rules: the switch is on and the device belongs to it."""
    org = request.config.core_repos_org if request.config.features.enabled(HUB_SELF_MERGE) else None
    return None if org is None or request.view.org(org) is None else org


def _ahead(request: StateRequest) -> tuple[Read, ...]:
    """The read of `review2_after`, sent with those of the other areas, only where it is asked."""
    org = _rules_org(request)
    return () if org is None else (mergerules.for_all_read(org),)


def _self_merge(request: StateRequest) -> dict[str, Any]:
    """`hub_self_merge` and `review2_after` of `limits` (module docstring): the pairs only while the switch is on, one
    statement by the key of the organization, which `_ahead` names."""
    org = _rules_org(request)
    pairs = [] if org is None else mergerules.for_all(request.connection, org)
    return {
        "hub_self_merge": request.config.features.enabled(HUB_SELF_MERGE),
        "review2_after": [{"repo": repo, "base": base} for repo, base in pairs],
    }


def provide(request: StateRequest) -> Mapping[str, Any]:
    follows = request.announced(SUBAGENT_RETRY)
    names = follows and request.announced(SUBAGENT_RETRY_REASONS)
    return {
        "limits": {
            "api": API,
            **request.config.subagent_limits.published(),
            "release_bases": list(releases.RELEASE_BASES),
            "release_heads": list(releases.RELEASE_HEADS),
            # PR-2279: the hub's switch of the page line, which the device's text rules take (`pull_page.publish`)
            "pull_page_link": request.config.features.enabled(PULL_PAGE_LINK),
            # ADR-2294: the hub's switch of the finding classes, which the guard's code on the device takes
            # (`review_once.take`)
            "finding_classes": request.config.features.enabled(FINDING_CLASSES),
            # pull-request-records.md: the other switches the session rules are stated by (`rule_switches.take`);
            # `records_decide` also says whether the device reads the reviews from the hub (`review_records.publish`)
            "pull_records": request.config.features.enabled(PULL_RECORDS),
            "task_todos": request.config.features.enabled(TASK_TODOS),
            "records_decide": request.config.features.enabled(RECORDS_DECIDE),
            # pull-request-records.md: the flags of the kinds of record beside them (`agent_hub.records.kinds`)
            "local_ci_record": kinds.stored(request.config.features, "local_ci"),
            "local_ci_decides": kinds.decides(request.config.features, "local_ci"),
            "release_record": kinds.stored(request.config.features, "release"),
            # the records of the pull requests outside the core repositories (`agent_hub.records.outside`)
            "pull_records_all_repositories": request.config.features.enabled(PULL_RECORDS_ALL_REPOSITORIES),
            # the hub merges by itself (`agent_hub.automerge.selfmerge`): the rules' switch and where Review 2 follows
            **_self_merge(request),
            # the hub's own light checks, Ready and merge outside the core repositories (`records.outside_read`)
            "pull_records_outside_hub": request.config.features.enabled(PULL_RECORDS_OUTSIDE_HUB),
            # ADR-4717: whether a registration of this device that names its repository can be answered a ticket
            "git_mirror": grant.published(request.config.git_mirror, request.device_kind),
        },
        "remote_children": remote.listing(request.connection, request.device_id, request.now),
        "refused_children": remote.refused(request.connection, request.device_id) if follows else OMIT,
        # the reasons the hub decides an attempt for, only to a runner that takes them from here: it holds the
        # parent's ping of a local child that ended with one of them until `refused_children` names the decision
        "retry_reasons": list(remote.RETRY_REASONS) if names else OMIT,
    }


def lists(request: StateRequest) -> tuple[Read, ...]:
    """The reads of `remote_children` and `refused_children`, for a device that gets no `refused_children` as well
    (`Section.lists`)."""
    return remote.listing_read(request.device_id, request.now), remote.refused_read(request.device_id)


SECTION = Section(("limits", "remote_children", "refused_children", "retry_reasons"), provide, lists, _ahead)
