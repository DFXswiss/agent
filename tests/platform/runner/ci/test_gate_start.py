"""U-RUN-ci (ADR-1145, Review 1 of DFXswiss/agent#1145): the CI controller starts the gate of the light checks of
GitHub Actions (`ci-after-review-1.yml`) when the label `ci` came after the Review 1 comment - also when a person set it
on GitHub, which no workflow trigger sees (ADR-902 decision D1 rules out a `labeled` trigger, not this start) - once
per pull request and head, kept in the ledger across a restart, and never when the comment event started the gate
already."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from agent_runner.ci.controller import Controller
from agent_runner.ci.github import Pull

from .kit import SHA
from .test_controller import NEW, _controller, _tick


def labelled(sha: str = SHA, *, number: int = 7, draft: bool = True, labels: tuple[str, ...] = ("CI",)) -> Pull:
    return Pull(number, sha, "develop", draft=draft, labels=labels)


def test_ci_set_on_github_after_the_comment_starts_the_gate_once(tmp_path: Path) -> None:
    """The #1142 case: the Review 1 comment of the head exists, then a person sets `ci` on the draft - the controller
    dispatches the gate once for that head, not again on the next polls."""
    control, link, github, _clock, logs = _controller(tmp_path)
    github.open = [labelled()]
    link.first[SHA] = True
    _tick(control)  # the head is accepted; its Review 1 comment is found in the tick
    _tick(control)
    _tick(control)
    assert github.gates == [(7, "develop")]
    assert f"ci.gate number=7 sha={SHA[:12]} outcome=dispatched" in logs
    assert list(control.gated) == [(control.config.repositories[0].key, 7, SHA)]


def test_a_new_head_gets_its_own_start(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    github.open = [labelled()]
    link.first[SHA] = link.first[NEW] = True
    _tick(control)
    _tick(control)
    github.open = [labelled(NEW)]
    _tick(control)
    _tick(control)
    assert github.gates == [(7, "develop"), (7, "develop")]


def test_a_head_whose_comment_started_the_gate_gets_no_second_start(tmp_path: Path) -> None:
    """The label came first: the comment event started the gate, which dispatched the light checks of the head."""
    control, link, github, _clock, logs = _controller(tmp_path)
    github.open = [labelled()]
    github.dispatch_runs.add(SHA)
    link.first[SHA] = True
    _tick(control)
    _tick(control)
    _tick(control)
    assert github.gates == []
    assert logs.count(f"ci.gate number=7 sha={SHA[:12]} outcome=ran") == 1


def test_no_start_without_a_review_1_or_on_a_draft_without_the_label(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    github.open = [labelled()]
    link.first[SHA] = False
    _tick(control)
    _tick(control)
    assert github.gates == []
    github.open = [labelled(labels=("bug",))]
    github.reviewed.add(SHA)
    link.first[SHA] = True
    _tick(control)
    _tick(control)
    assert github.gates == []


def test_a_pull_request_the_controller_does_not_follow_is_read_at_github(tmp_path: Path) -> None:
    """A pull request no session of the platform opened is not followed (its checks are refused), but its gate is the
    repository's: GitHub's comments, judged by the guard's own check (`first_review`), are read at most once per poll
    interval while no Review 1 is found."""
    control, _link, github, clock, _logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    pull = labelled(NEW, number=9)

    def gate() -> None:
        asyncio.run(control._gate(repository, pull))

    gate()
    gate()
    assert github.reviews == [(9, NEW)]  # within the poll interval GitHub is not read again
    assert github.gates == []
    github.reviewed.add(NEW)
    clock[0] += control.config.poll_seconds
    gate()
    gate()
    assert github.gates == [(9, "develop")]
    assert github.reviews == [(9, NEW), (9, NEW)]


def test_a_failed_start_is_asked_again_after_the_poll_interval(tmp_path: Path) -> None:
    control, _link, github, clock, logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    pull = labelled(NEW, number=9)
    github.reviewed.add(NEW)
    github.fail["dispatch_gate"] = ["forbidden"]
    asyncio.run(control._gate(repository, pull))
    assert "ci.github_failed call=gate error=forbidden" in logs
    assert control.metrics.github["gate"] == 1
    assert github.gates == []
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))
    assert github.gates == [(9, "develop")]


def test_a_repository_without_the_gate_is_started_once_too(tmp_path: Path) -> None:
    control, _link, github, _clock, logs = _controller(tmp_path)
    github.reviewed.add(NEW)
    github.gate_outcome = "absent"
    repository = control.config.repositories[0]
    asyncio.run(control._gate(repository, labelled(NEW, number=9)))
    asyncio.run(control._gate(repository, labelled(NEW, number=9)))
    assert github.gates == [(9, "develop")]
    assert f"ci.gate number=9 sha={NEW[:12]} outcome=absent" in logs


def test_the_started_heads_survive_a_restart(tmp_path: Path) -> None:
    control, link, github, clock, logs = _controller(tmp_path)
    github.open = [labelled()]
    link.first[SHA] = True
    for _round in range(3):
        _tick(control)
    assert github.gates == [(7, "develop")]
    ledger = json.loads(control.ledger.read_text(encoding="utf-8"))
    assert ledger["gated"][0][1:] == [7, SHA]
    restarted = Controller(control.config, link, github, logs.append, clock=lambda: clock[0], wall=lambda: 1_000_000.0)
    _tick(restarted)
    _tick(restarted)
    assert github.gates == [(7, "develop")]


def test_a_ledger_entry_that_does_not_fit_is_left_out(tmp_path: Path) -> None:
    control, _link, _github, _clock, _logs = _controller(tmp_path)
    key = control.config.repositories[0].key
    control._load_gated([[key, 7, SHA], [key, "7", SHA], [key, 7, "abc"], "x", [key, True, SHA], [key, 7]])
    control._load_gated("not a list")
    assert list(control.gated) == [(key, 7, SHA)]


def test_a_pull_request_that_is_no_draft_and_whose_comment_did_not_start_the_gate_gets_it(tmp_path: Path) -> None:
    """A Review 1 comment whose spaced JSON the gate's job condition skipped (the CI controller's parser reads it)."""
    control, link, github, _clock, _logs = _controller(tmp_path)
    github.open = [labelled(draft=False, labels=())]
    link.first[SHA] = True
    _tick(control)
    _tick(control)
    assert github.gates == [(7, "develop")]
