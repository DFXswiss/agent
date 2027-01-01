"""What the text of a coordinator's prompt says, read as a session reads it.

A session gets words and no driver state, so a job whose text names another pull request, head, run or action than the
hub decided is a defect no state shows. `read` splits a prompt into its jobs, `wrong` compares one with the hub's own
decision. The words are written here on their own and not taken from `agent_hub.coordinator.texts`: a text that loses
its action must fail, whatever its constants say then.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from agent_hub.coordinator import machine

_JOB = re.compile(
    r"^Platform job (?P<kind>\w+) of the working mode coordinator for (?P<what>.+) \(job (?P<id>[0-9a-f-]{36})\):$",
    re.MULTILINE,
)
_PULL = re.compile(r"pull request (?P<repo>[\w.-]+/[\w.-]+)#(?P<number>\d+)(?: at head (?P<head>[0-9a-f]{12,40}))?")
_RUN_ID = re.compile(r'"run_id": (\d+)')
_RERUN = "re-run its run once with github.rerun, each of"
_NO_RERUN = "Do not re-run this"
_RETRY = "github.rerun"
NO_RETRY = frozenset({"dfxswiss/agent"})
"""The simulated repositories (lower case) that leave no session a retry of a red run: the hub alone starts again what a
runner or a time limit ended. No job for them, of whatever kind, may ask for one."""
_PUSH = "push to the same branch"
_REVIEWS = {machine.REVIEW_1: 1, machine.REVIEW_2: 2}
_STOPPED = "The coordinator stopped at this head: "
_HELD = "one thing keeps it from its merge: "
_UNFIT = "This head cannot be merged as it is: "
"""How the job for migrations begins that comes before a review of the head (ADR-4700)."""


@dataclass(frozen=True)
class Told:
    """One job as its text names it; `repo`, `number` and `head` are None where the text has none."""

    ident: str
    kind: str
    repo: str | None
    number: int | None
    head: str | None
    text: str

    @property
    def runs(self) -> tuple[int, ...]:
        """The runs the text asks to start again."""
        return tuple(map(int, _RUN_ID.findall(self.text))) if _RERUN in self.text else ()


def read(text: str) -> list[Told]:
    """The jobs of a prompt in their order."""
    heads = list(_JOB.finditer(text))
    ends = [*(one.start() for one in heads[1:]), len(text)]
    found = []
    for head, end in zip(heads, ends, strict=True):
        pull = _PULL.fullmatch(head["what"])
        repo, number, sha = (None, None, None) if pull is None else (pull["repo"], int(pull["number"]), pull["head"])
        found.append(Told(head["id"], head["kind"], repo, number, sha, text[head.end() : end]))
    return found


_REPAIR = ("Find the cause: ", "Repair the cause on the same branch", "push: the new head starts the steps")
_ASKED: Mapping[str, tuple[str, ...]] = {
    machine.NO_VERDICT: (f"{_STOPPED}review run ", " gave no valid result", *_REPAIR),
    machine.ROUNDS_REASON: (f"{_STOPPED}it took ", " rounds of fixes", *_REPAIR),
    machine.NO_PUSH: (f"{_STOPPED}no new head came within ", *_REPAIR),
    machine.CHECKS_REASON: (f"{_STOPPED}the checks of the head did not finish", *_REPAIR),
    machine.PR_TEXT: (
        _HELD,
        "its title or text does not keep the repository's rules",
        "correct them with github.update_pull_request",
    ),
    machine.SUMMARY_MISSING: (
        _HELD,
        "its text lacks a summary block",
        "Add the missing summary with github.update_pull_request",
    ),
    machine.CHANGES_REQUESTED: (
        _HELD,
        "a reviewer on GitHub requests changes",
        "make every change it asks for",
        "commit and push",
    ),
    machine.NOT_MERGED: (_HELD, "it was not marked ready or merged", "Find what holds it", "Remove it."),
    machine.MIGRATIONS: (_HELD, "its migrations do not fit", "give each migration of the branch its place"),
    machine.MERGE_RING: (
        _HELD,
        "name each other as the earlier one",
        "correct the line of this one with github.update_pull_request",
    ),
    machine.MERGE_STOPPED: (_HELD, "its merge was refused again and again", "push a new head"),
}
"""For each reason of the job `ask` the words that name it and those that ask for its step."""


def _asked(order: machine.Order) -> tuple[str, ...]:
    """The words the job `ask` needs so that the session takes the step of its reason."""
    words = _ASKED.get(order.reason or "", ())
    if order.reason == machine.NO_VERDICT:
        return (f"{_STOPPED}review run {order.run} gave", *words)
    if order.reason == machine.MIGRATIONS and order.run is not None:
        later = f"orders Review {order.run} only for the new head"
        return (_UNFIT, later, *(one for one in words if one != _HELD))
    return words


def _action(order: machine.Order, repo: str, number: int) -> tuple[str, ...]:
    """The words of the job's one action; without one of them a session could not do it."""
    name, run = f"{repo}#{number}", _REVIEWS.get(order.kind)
    if run is not None:
        return (
            "Request subagent.request with ",
            f'"Review {run} of {name} at {order.head[:12]}"',
            f"Review {run} (A38 review run {run}) of pull request {name} at head {order.head} ",
        )
    return {
        machine.FIX_REVIEW: (f"Review {order.run} of this head found defects", _PUSH),
        machine.FIX_CHECKS: ("A check of this head failed", _PUSH),
        machine.CONFLICT: (f'github.merge_base with {{"repo": "{repo}", "number": {number}}}', _PUSH),
        machine.CLOSING: ("request github.update_pull_request with draft false",),
        machine.ASK: _asked(order),
        machine.HAND_BACK: ("Run its process yourself",),
        machine.WRITE_BACK: ("The hub could not ",),
    }.get(order.kind, ())


def _reruns(told: Told, order: machine.Order) -> bool:
    """Whether the text asks for exactly the runs of the job, each once, or says that the session starts none."""
    if not told.runs:
        return _NO_RERUN in told.text
    asked = set(told.runs)
    return len(asked) == len(told.runs) and asked == {run for run, _attempt in order.runs}


def _faults(told: Told, order: machine.Order, repo: str | None, number: int | None) -> Iterator[str]:
    """Everything the text says otherwise, the plainest first."""
    if told.kind != order.kind:
        yield f"the text names the job {told.kind}"
    named = repo is not None and number is not None
    # a pull request the hub cannot name has only its hand-back, whose words name none either
    if (told.number, (told.repo or "").lower()) != ((number, str(repo).lower()) if named else (None, "")):
        yield f"the text names {told.repo}#{told.number}"
    if named and (told.head or "") != order.head[:12]:
        yield f"the text names the head {told.head}"
    for words in _action(order, repo or "", number or 0):
        if words not in told.text:
            yield f"the text lacks {words.strip()[:60]!r}"
    if order.kind == machine.ASK and order.reason not in _ASKED:
        yield f"the trial does not know what the question {order.reason} asks for"
    if (repo or "").lower() in NO_RETRY and _RETRY in told.text:
        yield "the text asks for a retry the repository forbids"
    if order.kind == machine.RERUN and not _reruns(told, order):
        yield f"the text asks for the runs {list(told.runs)}"


def wrong(told: Told | None, order: machine.Order, repo: str | None, number: int | None) -> str | None:
    """What the text says otherwise than the hub decided for `repo`#`number`; None when a session does the job by it."""
    return "the text does not have the job" if told is None else next(_faults(told, order, repo, number), None)
