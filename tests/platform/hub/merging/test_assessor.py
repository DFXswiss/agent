"""U-HUB-merging (ADR-1660 section 5): the executor's assessor is the hub's one merge assessment (ADR-1658) over the
hub's own fresh facts, the reader's refs and the trusted configuration read through the merge App; a person's request
passes on `merge` or `person`, the hub's own paths only on `merge`, and every missing or stale input fails closed."""

from __future__ import annotations

from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge.rules import policy as approval
from agent_hub.mergepolicy.contract import SCHEMA
from agent_hub.merging.assessor import PolicyAssessor, rules_version
from agent_hub.merging.github_writer import WriterError
from agent_hub.merging.policy import Pinned
from tests.platform.hub.automerge.support import LINK_ONLY
from tests.platform.hub.automerge.test_decision import PASSING
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.mergepolicy.corpus import REPOS
from tests.platform.hub.merging.support import HEAD, pull, repo_id

CONFIG = REPOS[0].config()
"""The trusted configuration of DFXswiss/agent as the corpus of ADR-1658 keeps it."""


class Reader:
    """A fake of the merge App's read of the trusted configuration."""

    def __init__(self, found: dict[str, Any] | Exception) -> None:
        self.found = found
        self.asked: list[tuple[str, str]] = []

    def trusted_config(self, repo: str, default_branch: str) -> dict[str, Any]:
        self.asked.append((repo, default_branch))
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


def request(checkpoints: Checkpoints, number: int, **changes: Any) -> Pinned:
    values: dict[str, Any] = {
        "id": "r",
        "org": str(checkpoints.outbox.desk.org),
        "repo": "dfxswiss/agent",
        "number": number,
        "base": "develop",
        "head_sha": HEAD,
        "policy_version": rules_version(),
        "attempts": 0,
        "origin": "api",
        "person": True,
    }
    return Pinned(**{**values, **changes})


def seeded(checkpoints: Checkpoints, number: int, *, default_branch: str | None = "develop", **facts: Any) -> None:
    """Pull request `number` open into develop at `HEAD` with the hub's fresh facts of that head (`PASSING` with
    `facts`), built now after the reader's newest change."""
    desk = checkpoints.outbox.desk
    pull(checkpoints, number)
    repo = repo_id(checkpoints)
    desk.execute("UPDATE hub.core_repo SET default_branch = %s WHERE id = %s", default_branch, repo)
    kept = {name: value for name, value in {**PASSING, **facts}.items() if name not in LINK_ONLY}
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, %s, %s, %s, 'develop', %s, true, %s, GREATEST(p.read_at, p.changed_at)"
        " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s",
        repo,
        number,
        desk.org,
        HEAD,
        Jsonb(kept),
        checkpoints.outbox.hub.clock(),
        repo,
        number,
    )


def assessor_of(checkpoints: Checkpoints, reader: Reader, *, criteria: bool = True) -> PolicyAssessor:
    hub = checkpoints.outbox.hub
    return PolicyAssessor(hub.pool, hub.clock, reader, criteria_on_hub=criteria)


def test_without_the_owners_decision_d7_nothing_passes(checkpoints: Checkpoints) -> None:
    """ADR-1316 D-7: the workgroup's merge criteria live with the device; until the owner switched
    `merge_criteria_hub` on, the hub merges nothing and says why."""
    seeded(checkpoints, 90)
    found = assessor_of(checkpoints, Reader(CONFIG), criteria=False).assess(request(checkpoints, 90))
    assert not found.passes
    assert found.reasons == ("merge_criteria",)


def test_the_version_names_the_rules_without_a_read(checkpoints: Checkpoints) -> None:
    found = assessor_of(checkpoints, Reader({})).version(None, "o", "dfxswiss/agent", "develop")
    assert found == rules_version()
    assert found is not None
    assert found.startswith(f"{SCHEMA}+")
    assert len(found) <= 80


def test_fresh_passing_facts_merge_for_a_person_and_for_the_hub(checkpoints: Checkpoints) -> None:
    seeded(checkpoints, 91)
    reader = Reader(CONFIG)
    assessor = assessor_of(checkpoints, reader)
    person = assessor.assess(request(checkpoints, 91))
    assert person.passes, person
    assert (person.head_sha, person.policy_version, person.method) == (HEAD, rules_version(), "merge")
    assert reader.asked == [("dfxswiss/agent", "develop")]
    hub_path = assessor.assess(request(checkpoints, 91, person=False, origin="auto_merge"))
    assert hub_path.passes, hub_path


def test_a_head_out_of_every_class_merges_only_on_a_persons_word(checkpoints: Checkpoints) -> None:
    seeded(checkpoints, 92, change_class="none")
    assessor = assessor_of(checkpoints, Reader(CONFIG))
    person = assessor.assess(request(checkpoints, 92))
    hub_path = assessor.assess(request(checkpoints, 92, person=False, origin="auto_merge"))
    assert person.passes, person
    assert not hub_path.passes
    assert hub_path.reasons
    assert hub_path.reasons[0] != ""


def test_a_failing_condition_names_its_first_failing_rule(checkpoints: Checkpoints) -> None:
    seeded(checkpoints, 93, review2="missing")
    found = assessor_of(checkpoints, Reader(CONFIG)).assess(request(checkpoints, 93))
    assert not found.passes
    assert found.reasons
    assert found.reasons[0]


def test_a_trusted_configuration_that_does_not_load_fails_closed(checkpoints: Checkpoints) -> None:
    seeded(checkpoints, 94)
    found = assessor_of(checkpoints, Reader(ValueError("not the guard's schema"))).assess(request(checkpoints, 94))
    assert not found.passes


def test_a_configuration_github_does_not_answer_leaves_the_request_to_its_lease(checkpoints: Checkpoints) -> None:
    seeded(checkpoints, 89)
    with pytest.raises(WriterError, match="http_500"):
        assessor_of(checkpoints, Reader(WriterError("http_500"))).assess(request(checkpoints, 89))


def test_no_pull_request_no_default_branch_or_stale_facts_fail_closed(checkpoints: Checkpoints) -> None:
    assessor = assessor_of(checkpoints, Reader(CONFIG))
    assert assessor.assess(request(checkpoints, 95)).reasons == ("pull_unknown",)
    seeded(checkpoints, 96, default_branch=None)
    assert assessor.assess(request(checkpoints, 96)).reasons == ("default_branch_unknown",)
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET default_branch = 'develop'")
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET failure = 'read_failed' WHERE number = 96")
    stale = assessor.assess(request(checkpoints, 96))
    assert not stale.passes
    assert stale.method is None


def test_a_head_other_than_the_pinned_one_never_passes(checkpoints: Checkpoints) -> None:
    seeded(checkpoints, 97)
    found = assessor_of(checkpoints, Reader(CONFIG)).assess(request(checkpoints, 97, head_sha="d" * 40))
    assert not found.passes


def test_the_version_changes_with_the_shipped_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    before = rules_version()
    monkeypatch.setattr(approval, "SHIPPED", {**approval.SHIPPED, "extra": True})
    assert rules_version() != before
