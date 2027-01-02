"""The controller's own check runs, kept over a restart (ADR-4550): which check run stands for which check of which
head, so each one the controller created is also ended by it.

GitHub leaves an unfinished check run of an App `queued` or `in_progress` for up to 14 days, never moves a completed
one back, and tells the hub of a run's creation and end only. So `ci.github.AppGitHub` creates a run for each phase a
reader has to see (waiting, running) and has to know, also after a restart, which of its runs still wait for their end.

`Book` holds one `Place` per repository, commit and name, and the commit statuses of the App that stand on the same
commits (`Book.standing`). It is one file in the controller's spool (`FILE`), beside the ledger: written atomically
(mode 0600) after every change and also before a creation is sent (`Place.asked`), so a creation whose answer never came
is known by its ID to the hub, which alone decides whether it is sent again (`ci.reports`, KONZEPT E-76). While the file
cannot be written no check run is created: after a restart nobody would know of it, and it would be sent a second time
without the hub's word. What changes or ends a check run that stands goes out all the same. The book is bounded
(`Book.kept`): one full of places that still need the hub or GitHub takes no new name (`Book.place`). A file that
is missing or does not read is an empty book: what stands on the open heads is then taken from the hub's record of
GitHub, once per commit (`Book.standing`), and until that is done the commit is noted (`Book.unread`).
This module calls nothing; `ci.github` does."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner.crypto.ids import is_uuid7, uuid7

FILE = "check-runs.json"
"""The book's file in the controller's spool."""
Key = tuple[str, str, str]
"""Repository key, commit SHA and name of the check run (the status context)."""
Commit = tuple[str, str]
"""Repository key and commit SHA."""
PHASES = frozenset({"queued", "in_progress", "completed"})
REPORTS = ("queued", "in_progress", "success", "failure", "cancelled", "neutral")
"""What a report is for the hub (`ci-reports`): the phase of its check run, or its conclusion."""
OLDER_END = "older_end"
"""`Place.refused` where GitHub refused the end of an earlier run: no report, so no answer about it is one about the
report that comes next."""
NEW, MIXED, SAVED = "new", "mixed", "saved"
"""What a report rests on. `NEW`: on what this process saw itself. `SAVED`: on a result of an earlier start (the
controller's ledger), so it gives way to what another controller reported since (`AppGitHub.stand`). `MIXED`: an
aggregate of both that is no result of the saved ones; it goes out, but what another controller said before is noted
first, for the aggregate that follows."""
OVERTAKEN, OWN = "overtaken", "own"
"""How a saved report stands to the hub's record (`AppGitHub.stand`): another controller said something else since or
began anew; or nobody did."""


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


@dataclass(frozen=True)
class Creation:
    """A check run's creation without an answer. The hub knows it by `id` and decides what becomes of it
    (`ci.reports`); the controller only counts what it sent."""

    id: str
    at: float
    """When it was first sent (Unix seconds)."""
    attempts: int = 1
    known: int = 0
    """The newest run of the name the controller knew when it sent it."""
    sent: Word | None = None
    """The report the newest attempt carried, None where the hub knows of a newer one than the file."""
    unproven: bool = False
    """The hub let it be sent again without a proof that the attempts before made no run: one of theirs may turn up."""
    over: bool = False
    """The hub answered `done` or `status`: nothing is created for it, and it may be forgotten once nobody follows its
    commit."""
    report: str | None = None
    """What the check run of the newest attempt was asked to show (`REPORTS`), by which the hub knows its run again;
    None in a file from before it was kept."""

    def entry(self) -> dict[str, Any]:
        sent = None if self.sent is None else self.sent.entry()
        counts = {"attempts": self.attempts, "known": self.known, "unproven": self.unproven, "over": self.over}
        return {"id": self.id, "at": self.at, "sent": sent, "report": self.report, **counts}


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
    asked: Creation | None = None
    """The creation that was sent and whose answer is not known."""
    unsure: Creation | None = None
    """The newest creation nothing proved missing before another run was created: its run may stand at GitHub and no
    place knows it (`AppGitHub._late`)."""
    refused: str | None = None
    """The report GitHub answered with `403` as a check run, as the hub names it (or `OLDER_END`), until the hub answers
    what becomes of it: no check run of the name is written before (`AppGitHub._after_refusal`)."""
    owed: bool = False
    """The last report went out as a commit status and not as a check run yet, or a newer run that ended with something
    else stands over it (`AppGitHub._overtaken`), and nobody makes it again: a poll writes it once the hub lets it
    (`AppGitHub.tidy_runs`)."""
    fresh: bool = field(default=False, compare=False)
    """This process made the last report itself. One read from the file may be older than what another controller
    reported meanwhile, so it gives way to every newer run (`AppGitHub._yields`); not kept in the file."""
    before: int = field(default=0, compare=False)
    """The newest run of the name the file knew when this process read it: what is newer and not made by this process is
    of another controller (`AppGitHub.stand`); not kept in the file."""

    @property
    def open(self) -> bool:
        """The newest run is unfinished, or may be."""
        waits = self.asked is not None and not self.asked.over
        return waits or (self.run is not None and self.phase != "completed")

    @property
    def settled(self) -> bool:
        """Nothing of the place is left to do at GitHub."""
        return not self.open and not self.older and self.unsure is None

    @property
    def idle(self) -> bool:
        """The place may make room for a new one while its commit is followed: nothing is left to do, and no answer of
        the hub is awaited before the name is written again."""
        return self.settled and self.asked is None and self.refused is None and not self.owed

    @property
    def known(self) -> int:
        """The newest run of the name the place knows, 0 for none."""
        return max((number for number in (self.run, *self.older) if number is not None), default=0)

    def entry(self, key: Key) -> dict[str, Any]:
        found: dict[str, Any] = {"at": list(key), "run": self.run, "phase": self.phase}
        if self.word is not None:
            found["word"] = self.word.entry()
        if self.shown is not None:
            found["shown"] = self.shown.entry()
        if self.older:
            found["older"] = self.older
        if self.asked is not None:
            found["asked"] = self.asked.entry()
        if self.unsure is not None:
            found["unsure"] = self.unsure.entry()
        if self.refused is not None:
            found["refused"] = self.refused
        if self.owed:
            found["owed"] = True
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


def _creation_of(value: object, at: object, sent: object) -> Creation | None:
    """A creation of the file. One from before the hub decided about them has no ID: `value` is then true (or, for one
    given up, its time) with its time and report beside it, and it gets an ID now, so the hub waits for it anew."""
    if isinstance(value, dict):
        entry: dict[str, Any] = value
        ident, attempts, known = entry.get("id"), entry.get("attempts"), entry.get("known")
        since = _time_of(entry.get("at"))
        counted = type(attempts) is int and attempts > 0 and type(known) is int and known >= 0
        if counted and since is not None and is_uuid7(ident):
            word, unproven, over = _word_of(entry.get("sent")), entry.get("unproven") is True, entry.get("over") is True
            report = entry["report"] if entry.get("report") in REPORTS else None
            return Creation(str(ident), since, entry["attempts"], entry["known"], word, unproven, over, report)
        value, at, sent = True, entry.get("at"), entry.get("sent")  # the hub cannot know it: as from before
    since = _time_of(at) if value is True else _time_of(value)
    if value is not True and since is None:
        return None
    return Creation(uuid7(), time.time() if since is None else since, sent=_word_of(sent))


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
    place = Place(word, run, phase, shown, older)
    place.asked = _creation_of(value.get("asked"), value.get("asked_at"), value.get("sent"))
    place.unsure = _creation_of(value.get("unsure"), None, None)
    refused = value.get("refused")
    place.refused = refused if refused in (*REPORTS, OLDER_END) else None
    place.owed = value.get("owed") is True
    place.before = place.known
    return (repo, sha, name), place


@dataclass
class Book:
    path: Path | None = None
    """None: kept in memory only."""
    log: Callable[[str], None] | None = None
    kept: int = 10_000
    """At most this many places; for a new one the oldest that may go does (`Place.idle`)."""
    full: bool = False
    """The last new name found no room (`place`)."""
    places: dict[Key, Place] = field(default_factory=dict)
    standing: dict[Commit, dict[str, Word]] = field(default_factory=dict)
    """Commit -> the newest commit status of the App per context there, for a repository that reports check runs only:
    posted before it did, or in place of a check run GitHub refused. A commit is in here once the hub's record of it was
    read while nothing was missing there; a status known from there alone has an empty description."""
    unread: set[Commit] = field(default_factory=set)
    """The commits whose record was not read whole yet, for the same repository. They are kept apart from the places:
    the last place of a commit may make room for a new one before that read is done (`AppGitHub.tidy_runs`). At most the
    commits that are followed (`forget`)."""
    others: dict[Key, str] = field(default_factory=dict)
    """What another controller said last of a name, as the state of a commit status, until this one has a new result
    (`AppGitHub.stand`): after another restart its run is one the file knows, and the ledger still names the old
    result. Kept apart from the places, since a repository that reports statuses has none; at most the names of the
    commits that are followed (`forget`)."""
    posted: dict[Key, str] = field(default_factory=dict)
    """The state of the commit status this controller posted last of each name, by which a later start tells it from
    another controller's: GitHub's record names no author. Bounded like `others`."""
    text: str | None = None
    """The file as last written, None while nobody knows what it says."""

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
        entries, standing, unread = data.get("places"), data.get("standing"), data.get("unread")
        book.unread = {(one[0], one[1]) for one in (unread if isinstance(unread, list) else []) if _texts(one, 2)}
        for states, listed in ((book.others, data.get("others")), (book.posted, data.get("posted"))):
            for one in listed if isinstance(listed, list) else []:
                if _texts(one, 4):
                    states[(one[0], one[1], one[2])] = one[3]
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
        if "unread" not in data:  # from before the list: the last place of such a commit may go with the next poll
            book.unread = {key[:2] for key in book.places if key[:2] not in book.standing}
        return book

    def place(self, key: Key) -> Place | None:
        """The place of `key`, made when it is not known; the newest place asked for goes last. None where it is not
        known and the book is full of places that may not go (`Place.idle`): one of them forgotten would be written
        again without the hub's word, so the new name waits until one is done or its commit is followed no more
        (`forget`). That is logged once until there is room again."""
        place = self.places.pop(key, None)
        if place is None:
            over = len(self.places) + 1 - self.kept
            if over > 0:
                for other in [other for other, found in self.places.items() if found.idle][:over]:
                    del self.places[other]
            full, self.full = self.full, len(self.places) >= self.kept
            if self.full:
                if not full and self.log is not None:
                    self.log(f"ci.check_runs_full places={len(self.places)}")
                return None
            place = Place()
        self.places[key] = place
        return place

    def of(self, repo: str) -> list[tuple[Key, Place]]:
        return [(key, place) for key, place in self.places.items() if key[0] == repo]

    def forget(self, repo: str, shas: set[str]) -> None:
        """Drop what is known of commits of `repo` that are not in `shas` and have nothing left to do. A refused report
        goes as well: `shas` holds every commit a report still waits for, so nobody makes this one again, and the
        refused places stay bounded by the commits that are followed."""
        for key, place in self.of(repo):
            if key[1] not in shas and place.settled:
                del self.places[key]
        used = {key[:2] for key in self.places} | {(repo, sha) for sha in shas}
        for commit in [commit for commit in self.standing if commit[0] == repo and commit not in used]:
            del self.standing[commit]
        self.unread = {commit for commit in self.unread if commit[0] != repo or commit[1] in shas}
        for states in (self.others, self.posted):
            for key in [key for key in states if key[0] == repo and key[1] not in shas]:
                del states[key]

    def save(self) -> bool:
        """Write the file when the book changed; whether it says what the book says. A write that fails is logged and
        tried again with the next change: a check run that stands gets its report all the same, since the result counts
        more than the note of it. Only a creation waits for its note (`AppGitHub._create_run`)."""
        if self.path is None:
            return True
        standing = [
            [*commit, {name: word.entry() for name, word in words.items()}] for commit, words in self.standing.items()
        ]
        places = [place.entry(key) for key, place in self.places.items()]
        data: dict[str, Any] = {"places": places, "standing": standing, "unread": sorted(self.unread)}
        for name, states in (("others", self.others), ("posted", self.posted)):
            if states:
                data[name] = [[*key, state] for key, state in sorted(states.items())]
        text = json.dumps(data, sort_keys=True)
        if text == self.text:
            return True
        temporary = ""
        try:
            descriptor, temporary = tempfile.mkstemp(prefix=f".{FILE}.", dir=self.path.parent)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())  # a power cut leaves the old file or the new one, never an empty one
            os.replace(temporary, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)  # the new name as well: a creation is sent on the word of this file
            finally:
                os.close(directory)
        except OSError as error:
            self.text = None  # the file may be the old one or this one: only the next whole write says which
            if temporary:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
            if self.log is not None:
                self.log(f"ci.check_runs_unwritable error={type(error).__name__}")
            return False
        self.text = text
        return True
