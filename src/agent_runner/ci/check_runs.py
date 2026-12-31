"""The controller's own check runs, kept over a restart (ADR-4550): which check run stands for which check of which
head, so each one the controller created is also ended by it.

GitHub leaves an unfinished check run of an App `queued` or `in_progress` for up to 14 days, never moves a completed
one back, and tells the hub of a run's creation and end only. So `ci.github.AppGitHub` creates a run for each phase a
reader has to see (waiting, running) and has to know, also after a restart, which of its runs still wait for their end.

`Book` holds one `Place` per repository, commit and name, and the commit statuses of the App that stand on the same
commits (`Book.standing`). It is one file in the controller's spool (`FILE`), beside the ledger: written atomically
(mode 0600) after every change and also before a creation is sent (`Place.asked`), so a creation whose answer never came
is looked for in the hub's record of GitHub (`ci.reports`) and never repeated blindly. A file that is missing or does
not read is an empty book: what stands on the open heads is then taken from that record, once per commit
(`Book.standing`). This module calls nothing; `ci.github` does."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FILE = "check-runs.json"
"""The book's file in the controller's spool."""
Key = tuple[str, str, str]
"""Repository key, commit SHA and name of the check run (the status context)."""
Commit = tuple[str, str]
"""Repository key and commit SHA."""
PHASES = frozenset({"queued", "in_progress", "completed"})


@dataclass(frozen=True)
class Word:
    """What the controller reported: a status' state, its description and its link."""

    state: str
    description: str
    link: str | None = None

    def says(self, other: Word | None) -> bool:
        """The same report, whatever page it links to."""
        return other is not None and (self.state, self.description) == (other.state, other.description)

    def entry(self) -> list[str | None]:
        return [self.state, self.description, self.link]


@dataclass
class Place:
    """One name on one commit."""

    word: Word | None = None
    """The last report of the controller, whether GitHub took it or not."""
    run: int | None = None
    """The newest check run of the name GitHub confirmed."""
    phase: str | None = None
    """The status that run has at GitHub (`PHASES`)."""
    shown: Word | None = None
    """The report that run shows; None for one found again that does not say what was sent."""
    older: list[int] = field(default_factory=list)
    """Earlier runs of the name that may still be unfinished: each is ended, again on every poll until GitHub takes
    it."""
    asked: bool = False
    """A creation was sent and its answer is not known."""
    sent: Word | None = None
    """The report that creation carried."""
    asked_at: float | None = None
    """When it was sent (Unix seconds)."""
    unsure: float | None = None
    """Since when a run of the name may stand at GitHub that no place knows: another one was created although nothing
    proved the first one missing (`AppGitHub._late`)."""

    @property
    def open(self) -> bool:
        """The newest run is unfinished, or may be."""
        return self.asked or (self.run is not None and self.phase != "completed")

    @property
    def settled(self) -> bool:
        """Nothing of the place is left to do at GitHub."""
        return not self.open and not self.older and self.unsure is None

    def answered(self) -> None:
        """The creation is settled: its run is known, or it made none."""
        self.asked, self.sent, self.asked_at = False, None, None

    def entry(self, key: Key) -> dict[str, Any]:
        found: dict[str, Any] = {"at": list(key), "run": self.run, "phase": self.phase}
        if self.word is not None:
            found["word"] = self.word.entry()
        if self.shown is not None:
            found["shown"] = self.shown.entry()
        if self.older:
            found["older"] = self.older
        if self.asked:
            found["asked"] = True
            found["asked_at"] = self.asked_at
            found["sent"] = None if self.sent is None else self.sent.entry()
        if self.unsure is not None:
            found["unsure"] = self.unsure
        return found


def _word_of(value: object) -> Word | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    state, description, link = value
    if not isinstance(state, str) or not isinstance(description, str) or not (link is None or isinstance(link, str)):
        return None
    return Word(state, description, link)


def _time_of(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _texts(value: object, count: int) -> bool:
    return isinstance(value, list) and len(value) == count and all(isinstance(part, str) for part in value)


def place_of(value: object) -> tuple[Key, Place] | None:
    """An entry of the file's `places`, None when it does not fit."""
    if not isinstance(value, dict) or not _texts(value.get("at"), 3):
        return None
    run, phase, older = value.get("run"), value.get("phase"), value.get("older", [])
    if not (run is None or type(run) is int) or (run is None) != (phase is None):
        return None
    if phase is not None and phase not in PHASES:
        return None
    if not isinstance(older, list) or not all(type(number) is int for number in older):
        return None
    repo, sha, name = value["at"]
    word, shown = _word_of(value.get("word")), _word_of(value.get("shown"))
    place = Place(word, run, phase, shown, older, value.get("asked") is True, unsure=_time_of(value.get("unsure")))
    if place.asked:  # a file from before these two fields has neither: the wait then begins with the next look
        place.sent, place.asked_at = _word_of(value.get("sent")), _time_of(value.get("asked_at"))
    return (repo, sha, name), place


@dataclass
class Book:
    path: Path | None = None
    """None: kept in memory only."""
    log: Callable[[str], None] | None = None
    kept: int = 10_000
    """At most this many places; the oldest one with nothing left to do goes first."""
    places: dict[Key, Place] = field(default_factory=dict)
    standing: dict[Commit, dict[str, Word]] = field(default_factory=dict)
    """Commit -> the newest commit status of the App per context there, for a repository that reports check runs only:
    posted before it did, or in place of a check run GitHub refused. A commit is in here once the hub's record of it was
    read while nothing was missing there; a status known from there alone has an empty description."""
    text: str | None = None
    """The file as last written."""

    @classmethod
    def at(cls, path: Path, log: Callable[[str], None]) -> Book:
        """The book of the file `path`; an entry that does not fit is left out."""
        book = cls(path, log)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return book
        except (OSError, ValueError) as error:
            log(f"ci.check_runs_unreadable error={type(error).__name__}")
            return book
        if not isinstance(data, dict):
            log("ci.check_runs_unreadable error=form")
            return book
        entries, standing = data.get("places"), data.get("standing")
        for entry in entries if isinstance(entries, list) else []:
            place = place_of(entry)
            if place is not None:
                book.places[place[0]] = place[1]
        for entry in standing if isinstance(standing, list) else []:
            if not isinstance(entry, list) or len(entry) != 3 or not _texts(entry[:2], 2):
                continue
            words = entry[2] if isinstance(entry[2], dict) else {}
            read = {str(name): _word_of(word) for name, word in words.items()}
            book.standing[(entry[0], entry[1])] = {name: word for name, word in read.items() if word is not None}
        return book

    def place(self, key: Key) -> Place:
        """The place of `key`, made when it is not known; the newest place asked for goes last."""
        place = self.places.pop(key, None) or Place()
        self.places[key] = place
        if len(self.places) > self.kept:
            done = [other for other, found in self.places.items() if found.settled and other != key]
            for other in done[: len(self.places) - self.kept]:
                del self.places[other]
        return place

    def of(self, repo: str) -> list[tuple[Key, Place]]:
        return [(key, place) for key, place in self.places.items() if key[0] == repo]

    def forget(self, repo: str, shas: set[str]) -> None:
        """Drop what is known of commits of `repo` that are not in `shas` and have nothing left to do."""
        for key, place in self.of(repo):
            if key[1] not in shas and place.settled:
                del self.places[key]
        used = {key[:2] for key in self.places} | {(repo, sha) for sha in shas}
        for commit in [commit for commit in self.standing if commit[0] == repo and commit not in used]:
            del self.standing[commit]

    def save(self) -> None:
        """Write the file when the book changed. A write that fails is logged and tried again with the next change:
        the report goes to GitHub all the same, since the result counts more than the note of it."""
        if self.path is None:
            return
        standing = [
            [*commit, {name: word.entry() for name, word in words.items()}] for commit, words in self.standing.items()
        ]
        data = {"places": [place.entry(key) for key, place in self.places.items()], "standing": standing}
        text = json.dumps(data, sort_keys=True)
        if text == self.text:
            return
        temporary = ""
        try:
            descriptor, temporary = tempfile.mkstemp(prefix=f".{FILE}.", dir=self.path.parent)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())  # a power cut leaves the old file or the new one, never an empty one
            os.replace(temporary, self.path)
        except OSError as error:
            if temporary:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
            if self.log is not None:
                self.log(f"ci.check_runs_unwritable error={type(error).__name__}")
            return
        self.text = text
