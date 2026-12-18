"""U-HUB-mergepolicy (ADR-1658 decision 7): the golden differential corpus - every repository of the mandate, every
stage of its profile, success, denial, waiting, stale state and outages - gives exactly its golden file, and the
comparison with auto-merge's decision has zero unexplained differences, the condition before any enforcement.

Red on the old state: there was no corpus, so no difference between a new rule and the guard could be seen before it
decided a merge.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_hub.mergepolicy.assess import assess
from agent_hub.mergepolicy.shadow import enforceable, summary
from tests.platform.hub.mergepolicy import corpus

STAGES_OF = {
    "three_stage": {"feature", "release_staging", "release_main", "unknown"},
    "two_stage": {"feature", "release_main", "unknown"},
    "main_direct": {"main_direct", "unknown"},
}


@pytest.mark.parametrize("repo", corpus.REPOS, ids=[repo.name for repo in corpus.REPOS])
def test_each_repository_gives_its_golden_file(repo: corpus.Repo) -> None:
    expected = json.loads(corpus.path_of(repo).read_text())
    assert corpus.document(repo) == expected


@pytest.mark.parametrize("repo", corpus.REPOS, ids=[repo.name for repo in corpus.REPOS])
def test_each_repository_covers_every_stage_of_its_profile(repo: corpus.Repo) -> None:
    # the cases whose trusted file does not read are `undeclared` by design (`corpus._special_cases`)
    found = [corpus.run(case)[0] for case in corpus.cases(repo) if not case.name.startswith("config_unreadable")]
    profiles = {assessment.profile for assessment in found}
    assert len(profiles) == 1
    (profile,) = profiles
    assert {assessment.stage for assessment in found} == STAGES_OF[profile]
    verdicts = {assessment.verdict for assessment in found}
    assert {"person", "wait", "blocked", "unknown"} <= verdicts
    if profile != "main_direct":
        assert "merge" in verdicts


def test_the_corpus_has_zero_unexplained_differences() -> None:
    comparisons = [corpus.run(case)[2] for repo in corpus.REPOS for case in corpus.cases(repo)]
    counts = summary(comparisons)
    assert "unexplained" not in counts, counts
    assert enforceable(comparisons)
    assert counts["agree"] > 0
    assert counts["explained"] > 0


def test_the_corpus_names_every_repository_of_the_mandate() -> None:
    names = [repo.name for repo in corpus.REPOS]
    public = ["DFXswiss/agent", "DFXswiss/app", "DFXswiss/front-api", "DFXswiss/wallet-api", "DFXswiss/packages"]
    assert names == [*public, "DFXswiss/docs", "example/private-api", "example/private-notes"]
    assert sorted(path.name for path in corpus.GOLDEN.glob("*.json")) == sorted(
        f"{name.replace('/', '__')}.json" for name in names
    )


def test_a_replay_gives_the_same_assessment() -> None:
    """The same inputs twice - a repeated build, a repeated report - give the same assessment to the byte."""
    for repo in corpus.REPOS:
        for case in corpus.cases(repo):
            first, second = assess(case.inputs), assess(case.inputs)
            assert json.dumps(first.to_json(), sort_keys=True) == json.dumps(second.to_json(), sort_keys=True)


def test_no_merge_without_an_unattended_authorization_or_outside_feature() -> None:
    """The guard's safety properties in the corpus: `merge` only for a feature head that passes every rule with a class
    or a merge order; never for a release, a repository without CI, stale facts or an unknown stage."""
    for repo in corpus.REPOS:
        for case in corpus.cases(repo):
            found = assess(case.inputs)
            if found.verdict == "merge":
                assert found.stage == "feature"
                assert found.authorization == "unattended"
                assert all(rule.outcome == "pass" for rule in found.rules)
            if found.stage != "feature":
                assert found.authorization == "person_order"


def test_write_writes_every_golden_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(corpus, "GOLDEN", tmp_path / "golden")
    lines: list[str] = []
    assert corpus.write(lines.append) == len(corpus.REPOS)
    assert len(lines) == len(corpus.REPOS)
    for repo in corpus.REPOS:
        assert json.loads(corpus.path_of(repo).read_text()) == corpus.document(repo)
