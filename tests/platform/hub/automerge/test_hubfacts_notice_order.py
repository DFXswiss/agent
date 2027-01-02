"""ADR-3826, amendment of 2026-12-28 (to-do of Review 2 of its pull request): a head held by its checks is ORDERED once
they pass - through the real path: a pass of the hub's pull reader takes the build with the bases of the merge rule
(`hubfacts._job_of`, `mergerules.noticing`), the real build of the facts judges the light checks of the platform and the
database change notice (`hubfacts.build` over the read of `test_hubfacts_backend`), the pass keeps the facts, and the
decision hands the merge to the hub's merge executor (`merging.policy.hands_over`): the link is `merging`.

A real PostgreSQL (the scene of `test_hubfacts_lifecycle`). GitHub is the in-memory read of `test_hubfacts_backend`
and the rule modules beside the checks are its stand-ins; the facts the real build gives of the checks
(`CHECK_FACTS`) replace those of a finished head (`test_hubfacts_lifecycle.BUILT`), so every other condition holds."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from agent_hub.automerge import check_details, hubdecide, hubfacts, review_columns
from agent_hub.automerge.rules import checks, database_notice
from agent_hub.coordinator import light as platform_light
from agent_hub.merging import policy
from tests.platform.hub.automerge import test_hubfacts_backend as world
from tests.platform.hub.automerge.test_executor_handover import kept
from tests.platform.hub.automerge.test_hubfacts_build import NOW, NUMBER
from tests.platform.hub.automerge.test_hubfacts_lifecycle import BUILT, Scene, built
from tests.platform.hub.contexts.support import Checkpoints

REAL_BUILD = hubfacts.build
"""The hub's build, taken before the scene puts its stand-in in its place."""
CHECK_FACTS = (
    "checks",
    "red_checks",
    "light_missing",
    "triage",
    check_details.KEY,
    checks.LIFECYCLE_OPEN,
    checks.RUNNING,
    checks.WORKFLOW_RED,
    checks.UNREAD,
    checks.WITHHELD,
    checks.LIGHT_ALONE,
    checks.ROWS,
    hubfacts.EVIDENCE_CHECK,
)
"""The facts of the checks the real build gives, the state of the rows of the heavy runs among them, which every build
names (ADR-3478), and the version of the evidence it judged, which every build that judges the notice keeps."""
REPO = "dfxswiss/agent"
"""The name of the scene's core repository: one of the organization's authorized scope (`test_executor_handover`)."""
ORDERED = ("merging", None, None)
"""The decision that handed the merge to the hub's executor: its answer names no attempt (WP-29a)."""
GREEN = (("agent/format", "success"), ("agent/checks", "success"), ("agent/ci", "success"))


class Ordering:
    """The scene with the executor handing over and the real build of `read` in place of the scene's stand-in."""

    def __init__(
        self, checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, read: Any, lifecycle: dict[str, Any]
    ) -> None:
        self.scene = Scene(checkpoints, monkeypatch)
        self.read = read
        self.noticing: list[tuple[str, ...]] = []
        desk = self.scene.desk
        desk.execute("UPDATE hub.core_repo SET full_name = %s WHERE id = %s", REPO, str(self.scene.repo.id))
        # the merge rule of the repository: the hub judges the notice into `develop` (as the migration seeds it)
        desk.execute(
            "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, database_notice, set_at)"
            " VALUES (%s, %s, 'develop', 'both', 'all', true, now())",
            desk.org,
            REPO,
        )
        policy.set_hand_over(True)
        kept(checkpoints)
        rules = world.JudgedRules(config={"lifecycle": dict(lifecycle)})
        monkeypatch.setattr(hubfacts, "_rules", rules.modules)
        monkeypatch.setattr(platform_light, "controller", lambda: world.LOGIN)
        monkeypatch.setattr(hubdecide, "wake", lambda _job: None)

        async def build(_read: Any, _repo: str, _number: int, **named: Any) -> hubfacts.Built:
            noticing = tuple(named.get("noticing", ()))
            self.noticing.append(noticing)
            found = await REAL_BUILD(
                self.read, world.JUDGED, NUMBER, protected=(), now=NOW, triage=named.get("triage", False),
                noticing=noticing,
            )  # fmt: skip
            facts = {name: value for name, value in BUILT.items() if name not in CHECK_FACTS}
            facts |= {name: found.facts[name] for name in CHECK_FACTS if name in found.facts}
            return replace(built(facts), facts={**facts, **review_columns.mark()})

        monkeypatch.setattr(hubfacts, "build", build)

    def decided(self) -> tuple[Any, ...]:
        found = self.scene.decided()
        return found["state"], found["reason"], found["attempt"]

    def again(self) -> None:
        """A change of the pull request or a check after the build (`hub.core_pull.changed_at`), then the next pass."""
        self.scene.later("UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s")
        self.scene.run()


@pytest.fixture(autouse=True)
def handing_over() -> Iterator[None]:
    yield
    policy.set_hand_over(False)
    policy.configure()


@world.STATES
def test_a_head_held_by_its_light_checks_is_ordered_once_they_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, lifecycle: dict[str, Any]
) -> None:
    """In both states of the trusted file: the workflow of the notice still required, and taken out."""
    red = (("agent/format", "failure"), ("agent/checks", "success"), ("agent/ci", "failure"))
    read = world.with_statuses(world.finished(), red)
    ordering = Ordering(checkpoints, monkeypatch, read, lifecycle)
    ordering.scene.run()
    assert ordering.noticing == [("develop",)]  # the pass took the bases of the merge rule into the build
    assert ordering.decided() == ("waiting", "checks", None)
    world.with_statuses(read, GREEN)
    ordering.again()
    assert len(ordering.noticing) == 2
    assert ordering.decided() == ORDERED
    [(facts,)] = ordering.scene.desk.rows(
        "SELECT facts FROM hub.core_pull_facts WHERE repo_id = %s", str(ordering.scene.repo.id)
    )
    assert facts[hubfacts.EVIDENCE_CHECK] == hubfacts.EVIDENCE_VERSION  # decided on facts of the current judgement


@world.STATES
def test_a_head_held_by_its_database_change_notice_is_ordered_once_the_text_has_the_line(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, lifecycle: dict[str, Any]
) -> None:
    """In both states of the trusted file: the workflow of the notice still required, and taken out."""
    read = world.finished(files=[world.MIGRATION])
    ordering = Ordering(checkpoints, monkeypatch, read, lifecycle)
    ordering.scene.run()
    assert ordering.decided() == ("waiting", "checks", None)
    [(facts,)] = ordering.scene.desk.rows(
        "SELECT facts FROM hub.core_pull_facts WHERE repo_id = %s", str(ordering.scene.repo.id)
    )
    # the page reads why from the kept facts alone (finding 6 of Review 2)
    assert check_details.held(facts[check_details.KEY], database_notice.MISSING)
    read.pulls[0]["body"] = f"Summary\n\n{database_notice.MARKER}"
    ordering.again()
    assert ordering.decided() == ORDERED
