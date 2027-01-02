"""U-HUB-review-carry on PostgreSQL (ADR-2930): `agent_hub.pulls.review_carry` finds the heads whose clean review names
an earlier head, compares them over GitHub's API (a double here), keeps every comparison once and carries the record
of a proven one over, so it decides as a review of the head. Every other head keeps the rule of before: its review
lapsed."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.errors import HubError
from agent_hub.mergepolicy import engine
from agent_hub.pulls import derive, own_change, review_carry, signals
from agent_hub.pulls import store as pulls
from agent_hub.pulls.github_app import MAX_BODY_BYTES, GitHubAppError, GraphQLAnswer, GraphQLIssue, RestAnswer
from agent_hub.pulls.review_carry import Due, Judged, Pace
from agent_hub.records import lists, store
from agent_hub.records.store import Finding
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.github_double import blob_id
from tests.platform.hub.pulls.markdown_merges import MERGES
from tests.platform.hub.records.test_decide import columns, decide, reviews
from tests.platform.hub.records.test_store import HEAD, NOW, NUMBER, OTHER, Scene, make_scene, review

ON = features.Switches("local", frozenset({features.RECORDS_DECIDE}))
OFF = features.Switches("local", frozenset())
NAME = "dfxswiss/agent"
MAIN, OLD_BASE, LATER = "d" * 40, "1" * 40, "f" * 40
"""The commit of develop `HEAD` took in (and so its merge base), the merge base of `OTHER`, a head after `HEAD`."""
LIST = "docs/response-times.csv"
PATCH = "@@ -1,2 +1,2 @@\n a\n-b\n+c"
LATER_ON = timedelta(minutes=5)


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Scene:
    """`make_scene` with the working branch of the repository, from which a stored review reads `counted` again."""
    found = make_scene(writer)
    writer.execute("UPDATE hub.core_repo SET default_branch = 'develop' WHERE id = %s", (found.repo,))
    return found


@pytest.fixture(autouse=True)
def _policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pulls, "review2_model", lambda repo, base: None)


class App:
    """GitHub's REST answers by path (a file's content by `path@ref`); an address it does not know is `not_found`. The
    comparison of a head with a commit is that with `base`, whose tip `MAIN` is, unless a test names its own. It
    names its two ends (`_whole`) as GitHub's does, unless a test names others. The entry of a file at a commit is
    `entries`, else a plain file with one content for all commits, but for `.gitattributes`, which no commit has."""

    repo = NAME
    number = NUMBER
    base = "develop"

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}
        self.entries: dict[tuple[str, str], tuple[int, str] | None] = {}
        self.asked: list[str] = []
        self.named: dict[str, Any] = {}
        """The commit GitHub names in the answer for the entries of another one."""
        self.missing = "NOT_FOUND"
        """The type of the error GitHub names for an entry that is not there."""
        self.retargets: Any = []
        """The changes of the base branch GitHub names (`RETARGETS`)."""

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer:
        """The entries `_query` asks for - every name and commit is a declared variable of it - or the retargets."""
        found = dict(variables or {})
        if query == review_carry.RETARGETS:
            self.asked.append("retargets")
            assert found == dict(zip(("owner", "name"), self.repo.split("/"), strict=True)) | {"number": self.number}
            timeline = {"timelineItems": {"nodes": self.retargets}}
            return GraphQLAnswer({"repository": {"pullRequest": timeline}}, ())
        self.asked.append("entries")
        assert "rateLimit { remaining resetAt }" in query
        assert (found["owner"] + "/" + found["name"], query.count("{"), query.count("mode oid")) == (
            self.repo,
            query.count("}"),
            query.count("file(path: $"),
        )
        repository: dict[str, Any] = {}
        for at, part in enumerate(query.split("object(oid: ")[1:]):
            asked = re.findall(r"f(\d+): file\(path: \$(\w+)\)", part)
            repository[f"c{at}"] = {"__typename": "Commit", "oid": self.named.get(found[f"c{at}"], found[f"c{at}"])} | {
                f"f{index}": self._entry(found[name], found[f"c{at}"]) for index, name in asked
            }
        assert all(f"${name}: " in query.split(")", 1)[0] for name in found)
        # GitHub answers null for a path a commit does not have, and names it as an error
        issues = tuple(
            GraphQLIssue(self.missing, ("repository", commit, name))
            for commit, files in repository.items()
            for name, entry in files.items()
            if entry is None and name != "oid"
        )
        return GraphQLAnswer({"repository": repository}, issues)

    def _entry(self, path: str, ref: str) -> dict[str, Any] | None:
        entry = self.entries.get((path, ref), None if path.endswith(".gitattributes") else (0o100644, "9" * 40))
        return None if entry is None else {"mode": entry[0], "oid": entry[1]}

    def blobs(self, *entries: tuple[str, str, str], mode: int = 0o100644) -> None:
        """Contents of files: path, commit and the digit its blob ID repeats."""
        for path, ref, digit in entries:
            self.entries[path, ref] = (mode, digit * 40)

    async def rest(self, path: str, params: Mapping[str, str] | None = None, *, keep: bool = True) -> RestAnswer:
        key = path.removeprefix(f"/repos/{self.repo}/") + (f"@{params['ref']}" if params and "ref" in params else "")
        self.asked.append(key)
        asked = key
        if key not in self.answers:
            key = re.sub(r"^compare/[0-9a-f]{40}\.", f"compare/{self.base}.", key)
        found = self.answers.get(key, GitHubAppError("not_found", 404))
        if isinstance(found, Exception):
            raise found
        if key.startswith("compare/"):
            link = found.link if isinstance(found, RestAnswer) else ""
            found = RestAnswer(self._whole(asked, key, found.data if isinstance(found, RestAnswer) else found), link)
        if key.startswith("contents/") and isinstance(found, dict):  # it names the blob of the file's entry
            entry = self._entry(path.split("/contents/", 1)[1], (params or {})["ref"]) or {}
            found = {"sha": entry.get("oid")} | found
        return found if isinstance(found, RestAnswer) else RestAnswer(found)

    def _whole(self, asked: str, key: str, data: Any) -> Any:
        """The answer `key` for the comparison `asked` with what GitHub names of its two ends: the base commit, where it
        is asked for by its ID, and the commits up to the head, none for a head that is on the base."""
        if not isinstance(data, dict):
            return data
        base, _, head = asked.removeprefix("compare/").partition("...")
        on_base = data.get("merge_base_commit") == {"sha": head}
        found: dict[str, Any] = {"commits": [] if on_base else [{"sha": "0" * 40}, {"sha": head}]} | data
        if review_carry.SHA.fullmatch(base) and (asked != key or "base_commit" not in data):
            found["base_commit"] = {"sha": base}
        return found

    def commit(self, sha: str, *parents: str, files: tuple[dict[str, Any], ...] = ()) -> None:
        """A commit with its parents and, for one of the branch's own, the files it changed, as its answer and its
        comparison with the parent name them."""
        named = {"sha": sha, "parents": [{"sha": parent} for parent in parents]}
        self.answers[f"git/commits/{sha}"] = named
        self.answers[f"commits/{sha}"] = named | {"files": list(files)}
        if len(parents) == 1:
            start = {"merge_base_commit": {"sha": parents[0]}, "ahead_by": 1}
            self.answers[f"compare/{parents[0]}...{sha}"] = start | {"files": list(files)}

    def compared(self, sha: str, merge_base: str, *files: dict[str, Any], status: str = "diverged") -> None:
        self.answers[f"compare/{self.base}...{sha}"] = {
            "status": status,
            "merge_base_commit": {"sha": merge_base},
            "ahead_by": 1,
            "files": list(files),
        }

    def content(self, path: str, ref: str, text: str) -> None:
        self.answers[f"contents/{path}@{ref}"] = {
            "encoding": "base64",
            "content": base64.encodebytes(text.encode()).decode(),
            "size": len(text.encode()),
        }


def file(name: str = "src/a.py", patch: str | None = PATCH, status: str = "modified", **more: Any) -> dict[str, Any]:
    signs = [line[:1] for line in (patch or "").split("\n")]
    counts = {"additions": signs.count("+"), "deletions": signs.count("-"), "changes": 2}
    return {"filename": name, "status": status, **counts, **more} | ({} if patch is None else {"patch": patch})


@pytest.fixture
def app() -> App:
    """`HEAD` merges develop into the reviewed head `OTHER`, with the same own patch."""
    found = App()
    found.commit(HEAD, OTHER, MAIN)
    found.compared(MAIN, MAIN, status="behind")
    found.compared(OTHER, OLD_BASE, file())
    found.compared(HEAD, MAIN, file(patch=PATCH.replace("-1,2 +1,2", "-7,2 +8,2")))
    return found


def moved(name: str = "b.png", previous: str = "a.png") -> dict[str, Any]:
    """A renamed file as GitHub answers it when it is binary, whether its content changed or not."""
    return file(name, None, "renamed", previous_filename=previous) | {"changes": 0}


def item(scene: Scene | None = None, run: int = 1, record: UUID | None = None, head: str = HEAD) -> Due:
    org, repo = (uuid7(), uuid7()) if scene is None else (scene.org, scene.repo)
    return Due(org, repo, NAME, NUMBER, "develop", head, run, record or uuid7(), OTHER)


def judge(app: App) -> Judged:
    return asyncio.run(review_carry.judge(app, item()))  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------------- the comparison


def test_a_head_that_only_takes_develop_in_keeps_the_review(app: App) -> None:
    assert judge(app) == Judged("patch", None, OLD_BASE, MAIN)


def test_two_merges_of_develop_keep_it_and_an_own_commit_does_not(app: App) -> None:
    app.commit(HEAD, LATER, MAIN)
    app.commit(LATER, OTHER, OLD_BASE)
    app.compared(OLD_BASE, OLD_BASE, status="behind")
    app.compared(LATER, OLD_BASE, file())
    assert judge(app).proof == "patch"
    app.commit(LATER, OTHER, files=(file(),))
    assert judge(app) == Judged(reason="own_commit")
    app.commit(LATER, OTHER, MAIN, OLD_BASE)  # three parents
    assert judge(app) == Judged(reason="own_commit")


def test_a_review_read_against_a_side_branch_lapses_once_the_pull_request_goes_into_develop(app: App) -> None:
    """Reviewed against a side branch, then retargeted to develop, which it takes in: both heads hold the same change
    against develop, the side branch's unreviewed commits included, so only GitHub's history tells it."""
    for event in ("BaseRefChangedEvent", "BaseRefForcePushedEvent"):  # another branch, or the same name rewritten
        app.retargets = [rebased(event)]
        assert judge(app) == Judged(None, "retargeted", OLD_BASE, MAIN)
    kinds = ("BASE_REF_CHANGED", "AUTOMATIC_BASE_CHANGE_SUCCEEDED", "BASE_REF_FORCE_PUSHED", "BASE_REF_DELETED")
    assert all(f"{kind}_EVENT" in review_carry.RETARGETS for kind in kinds)
    unusable: tuple[Any, ...] = (None, [None], [{"__typename": "BaseRefChangedEvent"}], [{"createdAt": "soon"}])
    for answer in unusable:  # no list, or a change without its time: nothing is proven
        app.retargets = answer
        assert judge(app) == Judged(reason="unreadable")
    app.retargets = []
    assert judge(app).proof == "patch"
    assert app.asked[-1] == "retargets"  # read last, so a change of the base during the comparison is seen


def rebased(event: str = "BaseRefForcePushedEvent") -> dict[str, Any]:
    """A change of the base branch at `NOW`, as GitHub names it."""
    return {"__typename": event, "createdAt": NOW.isoformat().replace("+00:00", "Z")}


def test_a_review_that_began_after_the_change_of_the_base_keeps(app: App) -> None:
    """ADR-2930 point 29: its session was created later, so it read the change against develop. One that began before,
    or within the time the clocks may differ by, or whose session the hub does not know, lapses."""
    app.retargets = [rebased()]
    compared = asyncio.run(review_carry.compare(app, item()))  # type: ignore[arg-type]
    assert (compared.proof, compared.rebased) == ("patch", NOW)
    lapsed = Judged(None, "retargeted", OLD_BASE, MAIN)
    for begun, kept in (
        (NOW + review_carry.CLOCKS + timedelta(seconds=1), True),
        (NOW + review_carry.CLOCKS, False),
        (NOW - LATER_ON, False),
        (None, False),
    ):
        found = review_carry.of_review(replace(item(), begun=begun), compared)
        assert found == (Judged("patch", None, OLD_BASE, MAIN) if kept else lapsed), begun
    # the reason of another own change stands as well, with the tip a reduced review needs
    app.answers[f"compare/develop...{MAIN}"]["base_commit"] = {"sha": LATER}
    app.compared(HEAD, MAIN, file("src/new.py", status="added"))
    later = replace(item(), begun=NOW + LATER_ON)
    found = review_carry.of_review(later, asyncio.run(review_carry.compare(app, later)))  # type: ignore[arg-type]
    assert found == Judged(None, "own_change", OLD_BASE, MAIN, LATER)


def test_the_comparison_keeps_the_tip_of_the_base_it_read_before_the_history(app: App) -> None:
    """ADR-3099: two heads can have several merge bases and GitHub names one, so the kept commit is the tip of the
    base itself. A changed base keeps none, nor does an answer without the tip."""
    named = app.answers[f"compare/develop...{MAIN}"]
    named["base_commit"] = {"sha": LATER}
    assert judge(app) == Judged("patch", None, OLD_BASE, MAIN, LATER)
    app.answers[f"compare/develop...{HEAD}"]["files"] = []
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN, LATER)
    app.retargets = [rebased()]
    assert judge(app) == Judged(None, "retargeted", OLD_BASE, MAIN)
    app.retargets = []
    unusable: tuple[Any, ...] = (None, [], {}, {"sha": None}, {"sha": "develop"})
    for tip in unusable:
        named["base_commit"] = tip
        assert judge(app).kept_base is None


def test_a_merge_of_another_branch_or_too_many_merges_lapse(app: App) -> None:
    app.compared(MAIN, OLD_BASE, status="ahead")
    assert judge(app) == Judged(reason="other_branch")
    app.compared(MAIN, MAIN, status="identical")
    app.commit(HEAD, HEAD, MAIN)  # a chain that never reaches the reviewed head
    assert judge(app) == Judged(reason="too_many")


@pytest.mark.parametrize(
    "files",
    [
        (file(patch=PATCH.replace("+c", "+conflict resolved")),),  # nor do its texts prove it
        (file(), file("src/new.py", status="added")),
        (),
    ],
)
def test_another_own_change_lapses(app: App, files: tuple[dict[str, Any], ...]) -> None:
    app.compared(HEAD, MAIN, *files)
    for ref, text in ((OLD_BASE, "a\nb\n"), (OTHER, "a\nc\n"), (MAIN, "a\nb\n"), (HEAD, "a\nconflict resolved\n")):
        app.content("src/a.py", ref, text)
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)
    assert app.asked[-1] == "retargets"  # `own_change` says as well that the base never changed (ADR-3099)
    app.retargets = [rebased()]
    assert judge(app) == Judged(None, "retargeted", OLD_BASE, MAIN)


def listed(app: App, head: str) -> None:
    """A list the pull request (row `a`) and develop (row `b`) changed; `head` is what the merge made of it."""
    app.blobs((LIST, OLD_BASE, "1"), (LIST, OTHER, "2"), (LIST, MAIN, "3"), (LIST, HEAD, head))
    app.compared(OTHER, OLD_BASE, file(), file(LIST, "@@ -1 +1 @@\n-a\n+a10"))
    app.compared(HEAD, MAIN, file(), file(LIST, "@@ -1 +1 @@\n-a\n+a10\n b12"))


@pytest.mark.parametrize("head", ["4", "3", "2", "1"], ids=["resolved", "develop's", "own", "old"])
def test_a_list_is_no_change_whatever_the_merge_made_of_it(app: App, head: str) -> None:
    listed(app, head)
    assert judge(app) == Judged("lists", None, OLD_BASE, MAIN)
    assert not any(key.startswith("contents/") for key in app.asked)  # no row is read


ENTRY = "docs/platform/measurements/response-times/20261227T222448Z-cc247cd9.csv"


def rows_pushed(app: App, *files: dict[str, Any], reviewed: str = OTHER, head: str = HEAD) -> None:
    """The head of DFXswiss/agent#3406: one commit of the branch's own after the reviewed head, which adds an entry of
    a list or changes `files`; develop is not taken in."""
    pushed = files or (file(ENTRY, "@@ -0,0 +1 @@\n+a", "added"),)
    app.commit(head, reviewed, files=pushed)
    app.compared(reviewed, OLD_BASE, file())
    app.compared(head, OLD_BASE, file(), *pushed)
    for ref in (OLD_BASE, reviewed):
        app.entries[ENTRY, ref] = None


def test_a_commit_that_adds_the_rows_of_a_measurement_keeps_the_review(app: App) -> None:
    rows_pushed(app)
    assert judge(app) == Judged("lists", None, OLD_BASE, OLD_BASE)


def test_a_head_without_a_change_lapses_before_the_hub_counted_its_files(app: App) -> None:
    """#4190 and #4195: a CSV commit takes the only change back, or develop holds it already; the comparison itself says
    that nothing is left, so no clean review stands at the head."""
    rows_pushed(app, file(LIST, None))
    app.compared(HEAD, OLD_BASE)
    assert judge(app) == Judged(None, "own_change", OLD_BASE, OLD_BASE)
    app.commit(HEAD, OTHER, MAIN)
    app.compared(OTHER, OLD_BASE)
    app.compared(HEAD, MAIN)
    app.answers[f"compare/develop...{MAIN}"]["base_commit"] = {"sha": MAIN}
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)  # no tip kept: no reduced review
    assert app.asked[-1] == "retargets"
    app.retargets = [rebased("BaseRefChangedEvent")]
    assert judge(app) == Judged(None, "retargeted", OLD_BASE, MAIN)


@pytest.mark.parametrize("status", ["modified", "removed", "renamed"])
def test_a_commit_that_edits_removes_or_renames_a_csv_file_keeps_it_too(app: App, status: str) -> None:
    more = {"previous_filename": LIST} if status == "renamed" else {}
    name = "docs/new.csv" if status == "renamed" else LIST
    rows_pushed(app, file(name, None, status, **more))
    app.entries |= {("docs/new.csv", ref): None for ref in (OLD_BASE, OTHER)}
    if status != "modified":
        app.entries[LIST, HEAD] = None
    assert judge(app).proof == "lists"


def test_a_csv_commit_before_or_after_a_merge_of_develop_keeps_it(app: App) -> None:
    listed(app, "4")
    changed = file(LIST, "@@ -1 +1 @@\n-a\n+b")
    whole = {sha: app.answers[f"compare/develop...{sha}"]["files"] for sha in (OTHER, HEAD)}
    app.commit(HEAD, LATER, files=(changed,))
    app.commit(LATER, OTHER, MAIN)
    app.compared(LATER, MAIN, *whole[HEAD])
    assert judge(app) == Judged("lists", None, OLD_BASE, MAIN)
    app.commit(LATER, OTHER, files=(changed,))
    app.commit(HEAD, LATER, MAIN)
    app.compared(LATER, OLD_BASE, *whole[OTHER])
    assert judge(app) == Judged("lists", None, OLD_BASE, MAIN)
    app.compared(HEAD, MAIN, file(), file(LIST, "@@ -1 +1 @@\n-a\n+a10"), file("src/new.py", status="added"))
    app.answers[f"compare/develop...{MAIN}"]["base_commit"] = {"sha": MAIN}
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)  # no reduced review: it reads merges alone


@pytest.mark.parametrize(
    "beside",
    [
        file(),
        file("docs/a.md"),
        file("x.csv", None, "renamed", previous_filename="x.py"),
        file("x.py", None, "renamed", previous_filename="x.csv"),
        file("docs/list.csv.py", status="added"),
    ],
    ids=["code", "markdown", "to csv", "from csv", "only looks like it"],
)
def test_a_commit_that_changes_anything_beside_a_csv_file_lapses(app: App, beside: dict[str, Any]) -> None:
    rows_pushed(app, file(ENTRY, status="added"), beside)
    assert judge(app) == Judged(reason="own_commit")
    rows_pushed(app, beside)
    assert judge(app) == Judged(reason="own_commit")


@pytest.mark.parametrize("mode", [0o100755, 0o120000, 0o160000], ids=["program", "link", "submodule"])
def test_a_csv_file_that_is_no_plain_file_lapses(app: App, mode: int) -> None:
    rows_pushed(app)
    app.blobs((ENTRY, HEAD, "8"), mode=mode)
    assert judge(app) == Judged(reason="own_commit")
    rows_pushed(app, file(LIST, None))  # one that was there changed its mode
    app.blobs((LIST, HEAD, "9"), mode=mode)
    assert judge(app).reason == "own_commit"
    app.blobs((LIST, OTHER, "8"), mode=mode)  # and one that was no data file before changed its content
    assert judge(app).reason == "own_commit"


def test_a_mode_or_type_a_later_commit_takes_back_counts(app: App) -> None:
    """Both ends hold the same plain file; the commit between them held a program or a link."""
    for mode in (0o100755, 0o120000):
        rows_pushed(app, file(LIST, None))
        app.commit(HEAD, LATER, files=(file(LIST, None),))
        app.commit(LATER, OTHER, files=(file(LIST, None),))
        app.blobs((LIST, LATER, "9"))
        assert judge(app).proof == "lists"
        app.blobs((LIST, LATER, "9"), mode=mode)
        assert judge(app) == Judged(reason="own_commit")


def test_an_entry_github_did_not_answer_is_not_taken_for_an_absent_one(app: App) -> None:
    app.compared(HEAD, MAIN, file(), file(ENTRY, None, "added"))
    app.entries |= {(ENTRY, ref): None for ref in (OLD_BASE, OTHER, MAIN)}
    assert judge(app).proof == "lists"
    app.missing = "INTERNAL"
    assert judge(app) == Judged(reason="unreadable")


def test_a_commit_github_may_have_cut_or_does_not_answer_proves_nothing(app: App) -> None:
    rows_pushed(app)
    whole = app.answers[f"commits/{HEAD}"]
    app.answers[f"commits/{HEAD}"] = RestAnswer(whole, link='<x>; rel="next"')
    assert judge(app) == Judged(reason="too_large")
    app.answers[f"commits/{HEAD}"] = whole | {"files": [file(f"{n}.csv") for n in range(review_carry.MAX_FILES)]}
    assert judge(app) == Judged(reason="too_large")
    app.answers[f"commits/{HEAD}"] = {}
    assert judge(app) == Judged(reason="unreadable")


def test_a_stale_answer_for_a_commit_proves_nothing(app: App) -> None:
    """The commit added code; GitHub's answer for it is that of another commit without a file, or names no file."""
    code = file("src/new.py", status="added")
    rows_pushed(app, code)
    assert judge(app) == Judged(reason="own_commit")
    whole = app.answers[f"commits/{HEAD}"]
    rows = file(ENTRY, "@@ -0,0 +1 @@\n+a", "added")
    stales: tuple[dict[str, Any], ...] = (
        {"sha": LATER},
        {"sha": None},
        {"parents": [{"sha": LATER}]},
        {"parents": []},
        {},  # it names the commit, but not what the comparison with the parent names
    )
    for stale in stales:
        for files in ([], [rows]):
            app.answers[f"commits/{HEAD}"] = whole | {"files": files} | stale
            assert judge(app) == Judged(reason="unreadable"), stale
    # the same file with another status is another change too
    rows_pushed(app)
    app.answers[f"compare/{OTHER}...{HEAD}"]["files"] = [rows | {"status": "modified"}]
    assert judge(app) == Judged(reason="unreadable")
    app.answers[f"compare/{OTHER}...{HEAD}"]["files"] = [rows]
    assert judge(app).proof == "lists"
    app.answers[f"compare/{OTHER}...{HEAD}"]["merge_base_commit"] = {"sha": OLD_BASE}
    assert judge(app) == Judged(reason="unreadable")


def test_the_parents_count_only_as_those_of_the_commit(app: App) -> None:
    for other in ({"sha": LATER}, {"sha": None}):
        app.commit(HEAD, OTHER, MAIN)
        app.answers[f"git/commits/{HEAD}"] |= other
        assert judge(app) == Judged(reason="unreadable")


@pytest.mark.parametrize(
    ("key", "other"),
    [
        (f"compare/{MAIN}...{OTHER}", {"base_commit": {"sha": LATER}}),
        (f"compare/{MAIN}...{HEAD}", {"base_commit": None}),
        (f"compare/{MAIN}...{HEAD}", {"commits": [{"sha": LATER}]}),
        (f"compare/{MAIN}...{HEAD}", {"commits": []}),
        (f"compare/{MAIN}...{HEAD}", {"commits": None}),
        (f"compare/{MAIN}...{HEAD}", {"merge_base_commit": {"sha": OLD_BASE}}),  # that of a merge is what it merged
        (f"compare/{OLD_BASE}...{OTHER}", {"merge_base_commit": {"sha": LATER}}),
        (f"compare/develop...{MAIN}", {"commits": [{"sha": LATER}]}),
        (f"compare/develop...{MAIN}", {"merge_base_commit": {"sha": OLD_BASE}, "commits": [{"sha": MAIN}]}),
    ],
)
def test_a_comparison_counts_only_as_that_of_its_two_ends(app: App, key: str, other: dict[str, Any]) -> None:
    assert judge(app).proof == "patch"
    head = key.rpartition("...")[2]
    app.answers[key] = app.answers[f"compare/develop...{head}"] | other
    if not key.startswith("compare/develop"):
        app.answers[key] = {"base_commit": {"sha": key[8:48]}} | app.answers[key]
    assert judge(app) == Judged(reason="unreadable")


@pytest.mark.parametrize("ref", [OLD_BASE, OTHER, MAIN, HEAD])
def test_an_entry_counts_only_as_that_of_the_commit(app: App, ref: str) -> None:
    for other in (LATER, None):
        app.named[ref] = other
        assert judge(app) == Judged(reason="unreadable")


CODE = "one\ntwo\nthree\nfour\nfive\n"
OWN = CODE.replace("two", "two own")
MERGED = OWN.replace("four", "four base")


def take_in(app: App, reviewed: str, head: str, *, code: str = MERGED) -> None:
    """`head` merges develop into `reviewed`: the merge conflicts in the list and in `docs/a.md`, and merges `src/a.py`
    by itself, where both changed lines near each other. `code` is what stands at `head`."""
    app.commit(head, reviewed, MAIN)
    app.compared(MAIN, MAIN, status="behind")
    listed_file, text = file(LIST, "@@ -1 +1 @@\n-a\n+a10"), file("docs/a.md", PATCH)
    app.compared(reviewed, OLD_BASE, file(), listed_file, text)
    after = PATCH.replace(" a", " base")
    app.compared(head, MAIN, file(patch=after), listed_file | {"patch": "@@ -1 +1 @@"}, text | {"patch": after})
    texts = (CODE, OWN, CODE.replace("four", "four base"), code)
    words = (CODE, OWN, CODE.replace("two", "two base"), OWN.replace("two own", "two of both"))
    for at, ref in enumerate((OLD_BASE, reviewed, MAIN, head)):
        app.content("src/a.py", ref, texts[at])
        app.content("docs/a.md", ref, words[at])
        app.blobs((LIST, ref, str(at)), ("docs/a.md", ref, str(at)))


CONFLICTS: dict[str, dict[str, Any]] = {
    "edited": {"code": MERGED + "by hand\n"},
    "resolved": {"code": OWN.replace("four", "four resolved")},
}
"""What a merge that needs a new review leaves at the new head: a file edited or resolved by hand beside the list and
the Markdown file."""


def test_a_conflict_only_in_csv_and_markdown_keeps_the_review_and_one_in_any_other_file_does_not(app: App) -> None:
    take_in(app, OTHER, HEAD)
    assert judge(app) == Judged("lists", None, OLD_BASE, MAIN)
    for changes in CONFLICTS.values():
        take_in(app, OTHER, HEAD, **changes)
        assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)


def automatic(app: App) -> bool:
    merge = review_carry.Merge(OTHER, MAIN, HEAD)
    return asyncio.run(review_carry.automatic(app, item(), merge))  # type: ignore[arg-type]


def test_only_the_automatic_merge_of_the_two_parents_is_the_hub_s_own(app: App) -> None:
    """ADR-695, addendum of 2026-12-31: no file is excused, neither a list nor a Markdown file in conflict."""
    assert automatic(app)
    take_in(app, OTHER, HEAD)  # a list and a Markdown file in conflict, which a review survives
    assert judge(app).proof == "lists"
    both = (CODE, OWN, CODE.replace("two", "two base"), OWN.replace("two own", "two of both"))
    for ref, rows_there in zip((OLD_BASE, OTHER, MAIN, HEAD), both, strict=True):
        app.content(LIST, ref, rows_there)  # this rule reads the list as well
    assert not automatic(app)
    listed_file = file(LIST, "@@ -1 +1 @@\n-a\n+a10")
    app.compared(OTHER, OLD_BASE, file(), listed_file)
    app.compared(HEAD, MAIN, file(patch=PATCH.replace(" a", " base")), listed_file | {"patch": "@@ -1 +1 @@"})
    rows = (CODE, OWN, CODE.replace("four", "four base"), MERGED)
    for at, ref in enumerate((OLD_BASE, OTHER, MAIN, HEAD)):
        app.content(LIST, ref, rows[at])
    assert automatic(app)  # both changed the list, and Git merged it line by line
    app.content(LIST, HEAD, MERGED + "by hand\n")
    assert not automatic(app)
    app.compared(HEAD, MAIN, file(patch=PATCH.replace(" a", " base")))  # the merge lost the own rows
    assert not automatic(app)


@pytest.mark.parametrize("changes", CONFLICTS.values(), ids=CONFLICTS)
def test_code_edited_or_resolved_by_hand_is_not_the_hub_s_own(app: App, changes: dict[str, Any]) -> None:
    take_in(app, OTHER, HEAD)
    app.compared(OTHER, OLD_BASE, file())
    app.compared(HEAD, MAIN, file(patch=PATCH.replace(" a", " base")))
    assert automatic(app)
    app.content("src/a.py", HEAD, changes["code"])
    assert not automatic(app)


def test_what_does_not_prove_the_automatic_merge(app: App) -> None:
    app.compared(HEAD, OLD_BASE, file())  # the merge does not hold the merged commit
    assert not automatic(app)
    del app.answers[f"compare/develop...{HEAD}"]
    with pytest.raises(GitHubAppError, match="not_found"):  # a failed read is no answer
        automatic(app)


COORDINATED = [
    entry["repo"]
    for entry in json.loads(Path(review_carry.__file__).with_name("core_repos.json").read_text("utf-8"))["repositories"]
    if "repo" in entry
]


@pytest.mark.parametrize("name", COORDINATED)
def test_the_rule_holds_in_every_repository_the_hub_coordinates(
    writer: psycopg.Connection[Any], scene: Scene, app: App, name: str
) -> None:
    """No repository has a rule, a list entry or a switch of its own: the same two heads are due and judged alike."""
    writer.execute("UPDATE hub.core_repo SET full_name = %s WHERE id = %s", (name.lower(), scene.repo))
    reviewed(writer, scene)
    app.repo = name.lower()
    [found] = review_carry.due(writer, [scene.repo])
    take_in(app, OTHER, HEAD)
    assert asyncio.run(review_carry.judge(app, replace(found, repo=app.repo))).proof == "lists"  # type: ignore[arg-type]
    for module in (own_change, review_carry):
        assert name.lower() not in Path(str(module.__file__)).read_text(encoding="utf-8").lower()


def held(app: App, *found: str) -> None:
    """`src/a.py` at the old merge base, the reviewed head, the new merge base and the new head, by its true blobs."""
    for ref, text in zip((OLD_BASE, OTHER, MAIN, HEAD), found, strict=True):
        app.content("src/a.py", ref, text)
        app.entries["src/a.py", ref] = (0o100644, blob_id(text))


def test_a_file_the_base_changed_too_needs_one_place_for_the_change(app: App) -> None:
    held(app, "top\na\nb\nend\n", "top\na\nc\nend\n", "new\ntop\na\nb\nend\n", "new\ntop\na\nc\nend\n")
    assert judge(app).proof == "patch"
    assert not [key for key in app.asked if key.startswith("contents/") and key.endswith((OTHER, HEAD))]
    held(app, "top\na\nb\nend\n", "top\na\nc\nend\n", "a\nb\nnew\na\nb\n", "a\nb\nnew\na\nc\n")
    assert judge(app).reason == "own_change"
    # the base changed one of two equal places: the one left over may not be the reviewed one
    theirs, head = "a\nother\nmiddle\na\nb\nend\n", "a\nother\nmiddle\na\nc\nend\n"
    held(app, "a\nb\nmiddle\na\nb\nend\n", "a\nc\nmiddle\na\nb\nend\n", theirs, head)
    assert judge(app).reason == "own_change"
    # the base changed the reviewed place, and the same lines came new at another one
    held(app, "a\nb\nmiddle\nend\n", "a\nc\nmiddle\nend\n", theirs, head)
    assert judge(app).reason == "own_change"


def test_a_clean_merge_of_a_file_both_sides_changed_keeps_the_review(app: App) -> None:
    """Git merged develop by itself where blank lines alone stand between the two changes, in a file of any kind: a
    review, and the hub's own merge, stand at the new head. A line by hand in it ends both."""
    old, own, new, conflict = MERGES["a paragraph above and one below"]
    assert not conflict
    merged = "one\n\nown\n\ntwo\n\nbase\n\nthree\n\n"
    app.compared(HEAD, MAIN, file(patch=PATCH.replace(" a", " base")))
    held(app, old, own, new, merged)
    assert judge(app) == Judged("patch", None, OLD_BASE, MAIN)
    assert automatic(app)
    held(app, old, own, new, merged + "by hand\n")
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)
    assert not automatic(app)
    held(app, old, own, old.replace("one\n", "one\n\nbase\n"), merged)  # a conflict, resolved for both
    assert judge(app).reason == "own_change"


def test_a_change_develop_made_as_well_keeps_the_review_of_the_rest(app: App) -> None:
    """Of the two reviewed files the new head changes one alone, because develop holds the change of the other."""
    app.compared(OTHER, OLD_BASE, file(), file("src/b.py"))
    app.compared(HEAD, MAIN, file("src/b.py"))
    held(app, CODE, OWN, OWN, OWN)
    assert judge(app) == Judged("patch", None, OLD_BASE, MAIN)
    assert automatic(app)
    held(app, CODE, OWN, MERGED, MERGED)  # develop changed more of it
    assert judge(app) == Judged("patch", None, OLD_BASE, MAIN)
    theirs = CODE.replace("four", "four base")
    held(app, CODE, OWN, theirs, theirs)  # the merge dropped the reviewed change
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)
    assert not automatic(app)


def test_a_renamed_file_develop_changed_keeps_the_review(app: App) -> None:
    for sha, base in ((OTHER, OLD_BASE), (HEAD, MAIN)):
        app.compared(sha, base, moved("src/b.py", "src/a.py"))
    app.blobs(("src/a.py", OLD_BASE, "1"), ("src/b.py", OTHER, "1"), ("src/a.py", MAIN, "3"), ("src/b.py", HEAD, "3"))
    assert judge(app) == Judged("patch", None, OLD_BASE, MAIN)
    app.blobs(("src/b.py", HEAD, "4"))
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)


def test_a_patch_cut_inside_its_last_line_proves_nothing(app: App) -> None:
    """Both patches end in the middle of the last added line, so they are the same and hold every line GitHub counts;
    the rest of that line is another one at the new head."""
    old, reviewed_text, new = "top\na\nb\n", "top\na\nc reviewed\n", "new\ntop\na\nb\n"
    held(app, old, reviewed_text, new, "new\ntop\na\nc by hand\n")
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)
    held(app, old, reviewed_text, new, "new\ntop\na\nc\n")  # cut at the reviewed head alone
    assert judge(app).reason == "own_change"
    held(app, old, "top\na\nc\n", new, "new\ntop\na\nc by hand\n")  # cut at the new head alone
    assert judge(app).reason == "own_change"
    held(app, old, reviewed_text, new, "new\ntop\na\nc reviewed\n")  # the whole texts prove the same change
    assert judge(app) == Judged("patch", None, OLD_BASE, MAIN)


def test_a_list_only_the_new_head_changes_keeps_its_mode(app: App) -> None:
    app.compared(HEAD, MAIN, file(), file(LIST, None))
    app.blobs((LIST, HEAD, "8"))
    assert judge(app).proof == "lists"
    app.blobs((LIST, HEAD, "8"), mode=0o100755)
    assert judge(app).reason == "own_change"
    # a program both sides have, whose content the merge changed
    app.blobs(*((LIST, ref, "9") for ref in (OLD_BASE, OTHER, MAIN)), (LIST, HEAD, "8"), mode=0o100755)
    assert judge(app).reason == "own_change"
    # a link in the place of the list, which GitHub answers with the text of the file it names
    app.blobs(*((LIST, ref, "9") for ref in (OLD_BASE, OTHER, MAIN)), (LIST, HEAD, "8"), mode=0o120000)
    assert judge(app).reason == "own_change"


TEXT = "docs/a.md"


def texts(app: App, *found: str | None) -> None:
    """The Markdown file at the old merge base, the reviewed head, the new merge base and the new head."""
    for at, (ref, text) in enumerate(zip((OLD_BASE, OTHER, MAIN, HEAD), found, strict=True)):
        app.answers.pop(f"contents/{TEXT}@{ref}", None)
        app.entries[TEXT, ref] = None
        if text is not None:
            app.content(TEXT, ref, text)
            app.blobs((TEXT, ref, str(at)))


def test_a_markdown_file_in_conflict_keeps_the_review_and_an_edited_one_does_not(app: App) -> None:
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(HEAD, MAIN, file(TEXT, "@@ -1 +1 @@\n-x\n+y"))
    theirs = CODE.replace("two", "two base")
    texts(app, CODE, OWN, theirs, "resolved in any way\n")
    assert judge(app) == Judged("lists", None, OLD_BASE, MAIN)
    apart = CODE.replace("four", "four base")  # it merges by itself
    texts(app, CODE, OWN, apart, MERGED)
    assert judge(app) == Judged("patch", None, OLD_BASE, MAIN)
    texts(app, CODE, OWN, apart, MERGED + "by hand\n")
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)
    # resolved for develop's side: of its two files the pull request changes this one no more
    app.compared(OTHER, OLD_BASE, file(), file(TEXT))
    app.compared(HEAD, MAIN, file())
    texts(app, CODE, OWN, theirs, theirs)
    assert judge(app).proof == "lists"
    texts(app, CODE, OWN, apart, apart)  # its change was dropped without a conflict
    assert judge(app).reason == "own_change"
    app.compared(OTHER, OLD_BASE)  # a file only the merge edited
    app.compared(HEAD, MAIN, file(TEXT))
    texts(app, CODE, CODE, theirs, OWN)
    assert judge(app).reason == "own_change"


UNION = "*.py text\n*.md merge=union\n"


@pytest.mark.parametrize("name", [".gitattributes", "docs/.gitattributes"])
@pytest.mark.parametrize("ref", [OLD_BASE, OTHER, MAIN, HEAD])
def test_another_merge_named_for_a_markdown_file_ends_the_exception(app: App, name: str, ref: str) -> None:
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(HEAD, MAIN, file(TEXT, "@@ -1 +1 @@\n-x\n+y"))
    texts(app, CODE, OWN, CODE.replace("two", "two base"), "resolved in any way\n")
    app.asked.clear()
    assert judge(app).proof == "lists"
    assert app.asked.count("entries") == 2  # that of the attributes finds none
    for number, (text, kept) in enumerate((("*.png binary\n", True), (UNION, False))):
        app.blobs((name, ref, str(6 + number)))
        app.content(name, ref, text)
        assert judge(app) == (
            Judged("lists", None, OLD_BASE, MAIN) if kept else Judged(None, "own_change", OLD_BASE, MAIN)
        )
    app.content(name, ref, "*.png binary\n")
    app.answers[f"contents/{name}@{ref}"]["sha"] = "2" * 40  # the text of another blob
    assert judge(app) == Judged(reason="unreadable")
    app.blobs((name, ref, "6"), mode=0o120000)  # a link
    assert judge(app).reason == "own_change"
    texts(app, CODE, OWN, CODE.replace("four", "four base"), MERGED)  # no conflict, so nobody asks
    assert judge(app).proof == "patch"
    app.compared(OTHER, OLD_BASE, file(TEXT, status="removed"))
    app.compared(HEAD, MAIN, file(TEXT, status="removed"))
    texts(app, CODE, None, OWN, None)  # removed on one side: no attribute settles that
    assert judge(app).proof == "lists"


def test_one_text_of_the_attributes_is_read_once(app: App) -> None:
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(HEAD, MAIN, file(TEXT, "@@ -1 +1 @@\n-x\n+y"))
    texts(app, CODE, OWN, CODE.replace("two", "two base"), "resolved in any way\n")
    for ref in (OLD_BASE, OTHER, MAIN, HEAD):
        app.blobs((".gitattributes", ref, "7"))
        app.content(".gitattributes", ref, "* text=auto\n")
    assert judge(app).proof == "lists"
    assert [key for key in app.asked if "gitattributes" in key] == [f"contents/.gitattributes@{OLD_BASE}"]


def test_all_files_of_a_comparison_share_its_steps(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    names = [f"docs/{number}.md" for number in range(6)]
    app.compared(OTHER, OLD_BASE, *(file(name) for name in names))
    app.compared(HEAD, MAIN, *(file(name, "@@ -1 +1 @@\n-x\n+y") for name in names))
    for at, (ref, text) in enumerate(
        zip((OLD_BASE, OTHER, MAIN, HEAD), (CODE, OWN, CODE + "x\n", OWN + "x\n"), strict=True)
    ):
        for name in names:
            app.content(name, ref, text)
            app.blobs((name, ref, str(at)))
    work = own_change.budget()
    assert own_change.clean(CODE, OWN, CODE + "x\n", OWN + "x\n", work)
    each = own_change.MAX_TOTAL_WORK - work[0]
    assert each > 0
    for most, proof in ((6 * each, "patch"), (6 * each - 1, None)):
        monkeypatch.setattr(own_change, "MAX_TOTAL_WORK", most)
        assert judge(app).proof == proof


@pytest.mark.parametrize("name", MERGES)
def test_a_markdown_file_with_repeated_lines_is_in_conflict_where_git_says_so(app: App, name: str) -> None:
    old, own, new, conflict = MERGES[name]
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(HEAD, MAIN, file(TEXT, "@@ -1 +1 @@\n-x\n+y"))
    texts(app, old, own, new, "written by hand\n")
    kept = Judged("lists", None, OLD_BASE, MAIN)
    assert judge(app) == (kept if conflict else Judged(None, "own_change", OLD_BASE, MAIN))


def test_a_merge_with_more_than_one_merge_base_proves_nothing(app: App) -> None:
    """The reviewed head has a commit the merged one has too, but not the merge base GitHub names."""
    whole = app.answers[f"compare/develop...{OTHER}"]
    assert whole["ahead_by"] == 1
    for ahead in (2, None):
        app.answers[f"compare/{OLD_BASE}...{OTHER}"] = whole | {"ahead_by": ahead}
        assert judge(app) == Judged(reason="unreadable")
    app.answers[f"compare/{OLD_BASE}...{OTHER}"] = whole
    assert judge(app).proof == "patch"
    app.answers[f"compare/develop...{OTHER}"] = whole | {"ahead_by": None}
    app.answers[f"compare/{OLD_BASE}...{OTHER}"] = whole | {"ahead_by": None}
    assert judge(app) == Judged(reason="unreadable")


def test_a_markdown_file_the_base_removed_was_in_conflict_unless_it_was_renamed(app: App) -> None:
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(HEAD, MAIN, file(TEXT, status="added"))
    texts(app, CODE, OWN, None, OWN)
    between = f"compare/{OLD_BASE}...{MAIN}"
    whole = {"merge_base_commit": {"sha": OLD_BASE}}
    app.answers[between] = whole | {"files": [file("docs/b.md", None, "renamed", previous_filename=TEXT)]}
    assert judge(app).reason == "own_change"
    app.answers[between] = whole | {"files": []}
    assert judge(app).reason == "own_change"
    gone = whole | {"files": [file(TEXT, status="removed")]}
    app.answers[between] = gone
    assert judge(app).proof == "lists"
    # an answer GitHub may have cut could hide that it was renamed
    app.answers[between] = RestAnswer(gone, link='<x>; rel="next"')
    assert judge(app) == Judged(reason="too_large")
    many = [file(f"src/{number}.py") for number in range(review_carry.MAX_FILES - 1)]
    app.answers[between] = gone | {"files": [*gone["files"], *many]}
    assert judge(app) == Judged(reason="too_large")
    app.answers[between] = {}
    assert judge(app).reason == "unreadable"


def test_a_program_moved_over_a_markdown_file_in_conflict_is_a_removed_program(app: App) -> None:
    """The base removed the file the pull request changed; the merge resolved that with `git mv important.py`."""
    app.compared(OTHER, OLD_BASE, file(TEXT))
    texts(app, CODE, OWN, None, "code\n")
    gone = {"merge_base_commit": {"sha": OLD_BASE}, "files": [file(TEXT, status="removed")]}
    app.answers[f"compare/{OLD_BASE}...{MAIN}"] = gone
    app.compared(HEAD, MAIN, file(TEXT, None, "added"))
    assert judge(app).proof == "lists"
    for name in ("important.py", "docs/other.md"):
        app.compared(HEAD, MAIN, file(TEXT, None, "renamed", previous_filename=name))
        app.entries[name, HEAD] = None
        for ref in (OLD_BASE, OTHER, MAIN):
            app.content(name, ref, "code\n")
        assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN), name


def test_a_markdown_file_the_pull_request_renamed_was_in_no_conflict_under_its_earlier_name(app: App) -> None:
    """Git merged the base's change into the new name, so the earlier name the merge brought back is an edit."""
    app.compared(OTHER, OLD_BASE, file("docs/b.md", None, "renamed", previous_filename=TEXT))
    app.compared(HEAD, MAIN, file(TEXT), file("docs/b.md", None, "added"))
    app.entries |= {("docs/b.md", ref): None for ref in (OLD_BASE, MAIN)}
    texts(app, CODE, None, OWN, MERGED)
    assert judge(app).reason == "own_change"


def test_a_conflict_of_one_merge_excuses_no_edit_in_another_one(app: App) -> None:
    """The first merge conflicts in the file, the second one merges cleanly and edits it by hand, or the other way
    round. Between the ends the file was in conflict in both cases."""
    first = "3" * 40  # the commit of develop the first merge takes in
    theirs = CODE.replace("two", "two base")
    app.commit(LATER, OTHER, first)
    app.commit(HEAD, LATER, MAIN)
    app.compared(first, first, status="behind")
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(LATER, first, file(TEXT, "@@ -1 +1 @@\n-x\n+y"))
    app.compared(HEAD, MAIN, file(TEXT, "@@ -1 +1 @@\n-x\n+z"))

    def chain(*found: str) -> None:
        for at, (ref, text) in enumerate(zip((OLD_BASE, OTHER, first, LATER, MAIN, HEAD), found, strict=True)):
            app.content(TEXT, ref, text)
            app.blobs((TEXT, ref, str(at)))

    chain(CODE, OWN, theirs, OWN, "top\n" + theirs, "top\n" + OWN)
    assert judge(app) == Judged("lists", None, OLD_BASE, MAIN)
    chain(CODE, OWN, theirs, OWN, "top\n" + theirs, "top\n" + OWN + "by hand\n")
    assert judge(app) == Judged(None, "own_change", OLD_BASE, MAIN)
    apart = CODE.replace("five", "five base")
    # the first merge is clean and edited by hand, the second one conflicts
    chain(CODE, OWN, apart, OWN.replace("five", "five base") + "by hand\n", apart.replace("two", "two base"), OWN)
    assert judge(app) == Judged(None, "own_change", OLD_BASE, first)


def test_a_markdown_file_that_is_no_plain_data_file_is_judged_as_every_file(app: App) -> None:
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(HEAD, MAIN, file(TEXT, "@@ -1 +1 @@\n-x\n+y"))
    texts(app, CODE, OWN, CODE.replace("two", "two base"), "resolved\n")
    assert judge(app).proof == "lists"
    app.blobs(*((TEXT, ref, str(at)) for at, ref in enumerate((OLD_BASE, OTHER, MAIN, HEAD))), mode=0o100755)
    assert judge(app).reason == "own_change"


def test_the_rows_of_test_runs_on_both_sides_are_no_change_of_the_pull_request(app: App) -> None:
    """A pull request that entered rows takes in a develop that entered others, one of them the same file."""
    folder = "docs/platform/test-results"
    own, shared = f"{folder}/20261227T080000Z-0011aabb.csv", f"{folder}/20261227T090000Z-0022aabb.csv"
    row = "@@ -0,0 +1 @@\n+a"
    app.compared(OTHER, OLD_BASE, file(), *(file(name, row, "added") for name in (own, shared)))
    app.compared(HEAD, MAIN, file(), file(own, row, "added"))  # develop holds the other one now
    app.entries |= {(own, ref): None for ref in (OLD_BASE, MAIN)} | {(shared, OLD_BASE): None}
    assert judge(app) == Judged("lists", None, OLD_BASE, MAIN)


def test_a_markdown_file_the_pull_request_removed_or_both_added_is_in_conflict(app: App) -> None:
    app.compared(OTHER, OLD_BASE, file(TEXT, status="removed"))
    app.compared(HEAD, MAIN, file(TEXT, status="removed"))
    texts(app, CODE, None, OWN, None)
    assert judge(app).proof == "lists"
    app.compared(OTHER, OLD_BASE, file(TEXT, status="added"))
    app.compared(HEAD, MAIN, file(TEXT))
    texts(app, None, CODE, OWN, MERGED)
    assert judge(app).proof == "lists"


def test_a_file_without_a_patch_is_judged_by_its_blobs(app: App) -> None:
    app.compared(OTHER, OLD_BASE, file("logo.png", None))
    app.compared(HEAD, MAIN, file("logo.png", None))
    app.blobs(("logo.png", OLD_BASE, "1"), ("logo.png", MAIN, "1"), ("logo.png", OTHER, "2"), ("logo.png", HEAD, "2"))
    assert judge(app).proof == "patch"
    app.blobs(("logo.png", MAIN, "3"))  # develop changed it as well
    assert judge(app).reason == "own_change"


@pytest.mark.parametrize("cut", [OTHER, HEAD], ids=["reviewed", "new"])
@pytest.mark.parametrize("count", ["additions", "deletions"])
def test_a_cut_patch_counts_as_none(app: App, cut: str, count: str) -> None:
    """GitHub counts one more line than the patch of one head holds: it is read as none, whatever the rest proves."""
    held(app, "a\nb\nend\n", "a\nc\nend\n", "new\na\nb\nend\n", "new\na\nc\nend\n")
    assert judge(app).proof == "patch"
    app.compared(cut, {OTHER: OLD_BASE, HEAD: MAIN}[cut], file() | {count: 2})
    assert judge(app).reason == "own_change"
    held(app, "a\nb\nend\n", "a\nc\nend\n", "a\nb\nend\n", "a\nc\nend\n")  # the same blobs need no patch
    assert judge(app).proof == "patch"


def test_a_renamed_file_is_the_same_only_with_the_same_content(app: App) -> None:
    """GitHub names no patch and no changed line of a renamed binary, also when its content changed."""
    app.compared(OTHER, OLD_BASE, moved())
    app.compared(HEAD, MAIN, moved())
    app.blobs(("a.png", OLD_BASE, "1"), ("a.png", MAIN, "1"), ("b.png", OTHER, "1"), ("b.png", HEAD, "1"))
    assert judge(app).proof == "patch"
    app.blobs(("b.png", HEAD, "2"))
    assert judge(app).reason == "own_change"
    app.blobs(("b.png", HEAD, "1"), ("a.png", MAIN, "3"))  # develop changed the old path, the merge dropped it
    assert judge(app).reason == "own_change"


def test_a_changed_mode_is_another_own_change(app: App) -> None:
    app.blobs(("src/a.py", HEAD, "9"), mode=0o100755)
    assert judge(app).reason == "own_change"
    app.blobs(("src/a.py", OTHER, "9"), mode=0o100755)
    assert judge(app).proof == "patch"


def test_a_file_is_asked_for_only_where_its_status_says_it_is(app: App) -> None:
    many = [file(f"src/{number}.py") for number in range(review_carry.FILES_PER_QUERY)]
    whole = [file("new.py", status="added"), file("old.py", status="removed"), *many]
    for sha, base in ((OTHER, OLD_BASE), (HEAD, MAIN)):
        app.compared(sha, base, *whole)
        app.entries |= {("new.py", base): None, ("old.py", sha): None}
    assert judge(app).proof == "patch"
    assert app.asked.count("entries") == 2  # `FILES_PER_QUERY` files a query
    app.entries["src/3.py", HEAD] = None  # GitHub does not find it: nothing is proven
    assert judge(app) == Judged(reason="unreadable")


def test_a_pull_request_that_ends_every_own_change_asks_for_no_entry(app: App) -> None:
    app.compared(OTHER, OLD_BASE)
    app.compared(HEAD, MAIN)
    assert judge(app).reason == "own_change"  # nothing is left to review
    assert "entries" not in app.asked


def test_a_comparison_github_may_have_cut_proves_nothing(app: App) -> None:
    many = [file(f"src/{number}.py") for number in range(review_carry.MAX_FILES)]
    app.compared(HEAD, MAIN, *many)
    assert judge(app) == Judged(reason="too_large")
    app.compared(HEAD, MAIN, file())
    whole = app.answers[f"compare/develop...{HEAD}"]
    app.answers[f"compare/develop...{HEAD}"] = RestAnswer(whole, link='<x>; rel="next"')
    assert judge(app) == Judged(reason="too_large")


def test_a_file_over_1_mb_is_read_by_its_blob(app: App) -> None:
    """GitHub's contents answer of such a file names its blob and holds no text (`encoding` `none`)."""
    most = review_carry.MAX_TEXT_BYTES
    assert 4 * most / 3 * 62 / 60 < MAX_BODY_BYTES  # base64 with an escaped line feed after every 60 characters
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(HEAD, MAIN, file(TEXT, "@@ -1 +1 @@\n-x\n+y"))
    for head, proof in ((MERGED, "patch"), (MERGED + "by hand\n", None)):
        texts(app, CODE, OWN, CODE.replace("four", "four base"), head)
        whole = app.answers[f"contents/{TEXT}@{HEAD}"] | {"sha": "3" * 40}  # the blob `texts` gives it there
        data = base64.b64decode(whole["content"])
        large = {"sha": whole["sha"], "encoding": "none", "content": "", "size": len(data)}
        app.answers[f"contents/{TEXT}@{HEAD}"] = large
        app.answers[f"git/blobs/{whole['sha']}"] = whole
        assert judge(app).proof == proof
        assert f"git/blobs/{whole['sha']}" in app.asked
    # another blob, a cut one, an empty one, one with a character of no base64, one without its text
    cut = base64.b64encode(data[:-3]).decode()
    for change in ({"sha": "2" * 40}, {"content": cut}, {"content": ""}, {"content": "*" + cut}, {"encoding": "none"}):
        app.answers[f"git/blobs/{whole['sha']}"] = whole | change
        assert judge(app) == Judged(reason="unreadable")
    refused: dict[str, tuple[str, Any]] = {"too_large": ("size", most + 1), "unreadable": ("size", None)}
    for reason, (key, value) in refused.items():
        app.answers[f"contents/{TEXT}@{HEAD}"] = large | {key: value}
        app.asked.clear()
        assert judge(app) == Judged(reason=reason)
        assert not [address for address in app.asked if address.startswith("git/blobs/")]
    app.answers[f"contents/{TEXT}@{HEAD}"] = {"type": "submodule"}
    assert judge(app) == Judged(reason="too_large")


@pytest.mark.parametrize("ref", [OLD_BASE, OTHER, MAIN, HEAD])
def test_a_text_counts_only_as_the_blob_the_commit_names(app: App, ref: str) -> None:
    """GitHub answers the entries and the text apart: a text of another blob, whole in itself, proves nothing."""
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(HEAD, MAIN, file(TEXT, "@@ -1 +1 @@\n-x\n+y"))
    texts(app, CODE, OWN, CODE.replace("four", "four base"), MERGED)
    assert judge(app).proof == "patch"
    right = app.answers[f"contents/{TEXT}@{ref}"]
    other = {"sha": "8" * 40, "size": len(base64.b64decode(right["content"]))}
    app.answers[f"git/blobs/{'8' * 40}"] = right | other
    large = right | other | {"encoding": "none", "content": ""}
    wrongs: tuple[Any, ...] = (right | other, large, right | {"sha": None}, [], None)
    for wrong in wrongs:
        app.answers[f"contents/{TEXT}@{ref}"] = wrong
        app.asked.clear()
        assert judge(app) == Judged(reason="unreadable")
        assert f"git/blobs/{'8' * 40}" not in app.asked


@pytest.mark.parametrize("large", [False, True], ids=["in the answer", "in its blob"])
def test_a_text_counts_only_whole_and_as_utf_8(app: App, large: bool) -> None:
    """The new head holds the automatic merge and a line by hand after it: a text cut before that line would prove the
    review, though every blob is the one the commit names."""
    app.compared(OTHER, OLD_BASE, file(TEXT))
    app.compared(HEAD, MAIN, file(TEXT, "@@ -1 +1 @@\n-x\n+y"))
    texts(app, CODE, OWN, CODE.replace("four", "four base"), MERGED + "by hand\n")
    address = f"contents/{TEXT}@{HEAD}"
    whole = app.answers[address] | {"sha": "3" * 40}  # the blob `texts` gives it there
    if large:
        app.answers[address] = whole | {"encoding": "none", "content": ""}
        address = f"git/blobs/{whole['sha']}"
        app.answers[address] = whole
    assert judge(app).reason == "own_change"
    data = base64.b64decode(whole["content"])
    for wrong in (MERGED.encode(), b"", b"\xff" + data[1:]):  # cut, empty, no UTF-8 of the right size
        app.answers[address] = whole | {"content": base64.b64encode(wrong).decode()}
        assert judge(app) == Judged(reason="unreadable")
    # no base64, and an answer without its text or its size
    for change in ({"content": "*" + whole["content"]}, {"content": None} if large else {"size": None}):
        app.answers[address] = whole | change
        assert judge(app) == Judged(reason="unreadable")


def test_a_place_counts_only_as_the_blob_the_merge_base_names(app: App) -> None:
    held(app, "top\na\nb\nend\n", "top\na\nc\nend\n", "new\ntop\na\nb\nend\n", "new\ntop\na\nc\nend\n")
    assert judge(app).proof == "patch"
    app.answers[f"contents/src/a.py@{MAIN}"]["sha"] = "8" * 40
    assert judge(app) == Judged(reason="unreadable")


@pytest.mark.parametrize(
    ("address", "answer"),
    [
        (f"git/commits/{HEAD}", {"parents": [{"sha": "x"}]}),
        (f"git/commits/{HEAD}", []),
        (f"compare/develop...{HEAD}", []),
        (f"compare/develop...{HEAD}", {"merge_base_commit": {"sha": MAIN}}),
        (f"compare/develop...{HEAD}", {"merge_base_commit": {"sha": MAIN}, "files": [{"filename": 1}]}),
    ],
)
def test_an_answer_of_another_form_proves_nothing(app: App, address: str, answer: Any) -> None:
    app.answers[address] = answer
    assert judge(app) == Judged(reason="unreadable")


# ------------------------------------------------------------------------------------------- due, kept, carried


def reviewed(writer: psycopg.Connection[Any], scene: Scene, *findings: Finding, run: int = 1) -> UUID:
    """The review record of the earlier head `OTHER`."""
    stored, _decided = decide(writer, review(scene, *findings, run=run, head=OTHER))
    return stored.record.id


def due(writer: psycopg.Connection[Any], scene: Scene) -> list[tuple[int, UUID, str]]:
    return [(found.run, found.record, found.reviewed) for found in review_carry.due(writer, [scene.repo])]


def keep(writer: psycopg.Connection[Any], found: Due, judged: Judged) -> bool:
    with writer.transaction():
        return review_carry.keep(writer, found, judged, switches=ON, now=NOW + LATER_ON)


PROVEN = Judged("lists", None, OLD_BASE, MAIN)


def kept_bases(writer: psycopg.Connection[Any]) -> list[str | None]:
    """The tip of the unchanged base each stored comparison kept (ADR-3099), by run."""
    return [row[0] for row in writer.execute("SELECT kept_base FROM hub.pull_record_comparison ORDER BY run")]


def test_a_clean_review_of_an_earlier_head_is_due_once_per_run(writer: psycopg.Connection[Any], scene: Scene) -> None:
    assert due(writer, scene) == []
    first, second = reviewed(writer, scene), reviewed(writer, scene, Finding("task_todo"), run=2)
    assert due(writer, scene) == [(1, first, OTHER), (2, second, OTHER)]
    assert review_carry.pending(writer, scene.repo, NUMBER, HEAD) == {1, 2}
    assert not keep(writer, item(scene, record=first), Judged(None, "own_change", OLD_BASE, MAIN, LATER))
    assert kept_bases(writer) == [LATER]
    assert due(writer, scene) == [(2, second, OTHER)]
    assert review_carry.pending(writer, scene.repo, NUMBER, HEAD) == {2}
    assert review_carry.due(writer, []) == []
    # the other run's comparison, read later, saw a change of the base: each run keeps its own answer
    lapsed = Judged(None, "retargeted", OLD_BASE, MAIN)
    assert not keep(writer, item(scene, run=2, record=second), lapsed)
    assert kept_bases(writer) == [LATER, None]


@pytest.mark.parametrize(("files", "counted", "carried"), [(0, HEAD, False), (0, OTHER, True), (2, HEAD, True)])
def test_a_head_without_a_change_inherits_no_review(
    writer: psycopg.Connection[Any], scene: Scene, files: int, counted: str, carried: bool
) -> None:
    """#4190 and #4195: what was reviewed is gone, so nothing passes; the comparison is kept and not read again. Only a
    count of exactly this head says so."""
    record = reviewed(writer, scene)
    writer.execute(
        "UPDATE hub.core_pull SET changed_files = %s, changed_files_head = %s WHERE repo_id = %s",
        (files, counted, scene.repo),
    )
    assert keep(writer, item(scene, record=record), replace(PROVEN, kept_base=LATER)) is carried
    assert bool(store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)) is carried
    rows = writer.execute("SELECT proof, reason, kept_base FROM hub.pull_record_comparison").fetchall()
    assert rows == ([("lists", None, LATER)] if carried else [(None, "own_change", None)])
    assert due(writer, scene) == []


@pytest.mark.parametrize(
    ("base", "counted", "wanted"),
    [
        ("develop", True, 1),
        ("main", True, 1),  # the branch the repository's pull requests go to, where it has no develop
        ("main", False, 0),
        ("Staging", False, 0),
        ("master", False, 0),
        ("feature/long", False, 0),
    ],
)
def test_a_review_is_carried_into_the_working_branch_alone(
    writer: psycopg.Connection[Any], scene: Scene, base: str, counted: bool, wanted: int
) -> None:
    reviewed(writer, scene)
    writer.execute("UPDATE hub.core_pull SET base = %s, counted = %s WHERE repo_id = %s", (base, counted, scene.repo))
    assert [found.base for found in review_carry.due(writer, [scene.repo])] == [base] * wanted
    assert len(review_carry.pending(writer, scene.repo, NUMBER, HEAD)) == wanted


def test_a_detour_over_a_side_branch_carries_no_review(writer: psycopg.Connection[Any], scene: Scene, app: App) -> None:
    """The pull request targets a side branch, takes its unreviewed commits in and targets develop again, all at one
    head: against the side branch nothing is compared or kept, against develop the merge is of another branch."""
    record = reviewed(writer, scene)
    target = "UPDATE hub.core_pull SET base = %s, counted = %s WHERE repo_id = %s"
    writer.execute(target, ("side", False, scene.repo))
    assert due(writer, scene) == []
    # a comparison that ran while the target changed is not kept, whichever branch it was made with
    for base in ("develop", "side"):
        assert not keep(writer, replace(item(scene, record=record), base=base), PROVEN)
    writer.execute(target, ("develop", True, scene.repo))
    assert not keep(writer, replace(item(scene, record=record), base="side"), PROVEN)
    assert store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD) == []
    assert due(writer, scene) == [(1, record, OTHER)]
    app.compared(MAIN, OLD_BASE, status="ahead")
    assert judge(app) == Judged(reason="other_branch")


def test_the_release_heads_are_those_of_the_path() -> None:
    assert {"develop", "staging"} == derive.RELEASE_HEADS


def test_a_review_with_a_merge_blocker_or_of_the_head_itself_is_not_due(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    reviewed(writer, scene, Finding("merge_blocker", "data"))
    decide(writer, review(scene, run=2))
    assert due(writer, scene) == []
    assert review_carry.pending(writer, scene.repo, NUMBER, HEAD) == frozenset()


@pytest.mark.parametrize("blocked_at", [NOW, NOW + LATER_ON, NOW + 2 * LATER_ON], ids=["before", "same", "after"])
def test_a_merge_blocker_of_the_other_run_holds_both_until_it_is_repeated_clean(
    writer: psycopg.Connection[Any], scene: Scene, blocked_at: datetime
) -> None:
    """Into develop Review 1 alone decides, so carrying it would clear the blocker Review 2 named, whichever of the two
    was recorded first."""
    decide(writer, review(scene, Finding("merge_blocker", "security"), run=2, head=OTHER, at=blocked_at))
    clean, _decided = decide(writer, review(scene, head=OTHER, at=NOW + LATER_ON))
    assert due(writer, scene) == []
    assert review_carry.pending(writer, scene.repo, NUMBER, HEAD) == frozenset()
    # nor is it carried when the blocker came while the heads were compared
    assert not keep(writer, item(scene, record=clean.record.id), PROVEN)
    assert store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD) == []
    fixed, _decided = decide(writer, review(scene, head=LATER, at=NOW + 3 * LATER_ON))
    assert due(writer, scene) == []
    repeated, _decided = decide(writer, review(scene, run=2, head=LATER, at=NOW + 4 * LATER_ON))
    assert sorted(due(writer, scene)) == [(1, fixed.record.id, LATER), (2, repeated.record.id, LATER)]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.core_pull SET base = 'staging', counted = false WHERE repo_id = %s",
        "UPDATE hub.core_pull SET release = true WHERE repo_id = %s",
        "UPDATE hub.core_pull SET state = 'closed', closed_at = created_at WHERE repo_id = %s",
        "UPDATE hub.core_repo SET coordinated = false WHERE id = %s",
        "UPDATE hub.core_repo SET unlisted_at = listed_at WHERE id = %s",
    ],
)
def test_nothing_else_is_due(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, change: str
) -> None:
    reviewed(writer, scene)
    owner.execute(change, (scene.repo,))
    assert due(writer, scene) == []


def test_a_proven_review_decides_at_the_new_head(writer: psycopg.Connection[Any], scene: Scene) -> None:
    first, second = reviewed(writer, scene, Finding("hint")), reviewed(writer, scene, Finding("task_todo"), run=2)
    assert columns(writer, scene)[3] is False
    assert keep(writer, item(scene, record=first), PROVEN)
    assert keep(writer, item(scene, run=2, record=second), PROVEN)
    [one, two] = store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)
    assert (one.kind, one.run, one.counts) == ("review", 1, {"merge_blocker": 0, "task_todo": 0, "hint": 0})
    assert one.api()["review"]["carried"] == {"record_id": str(first), "head_sha": OTHER, "proof": "lists"}
    assert (two.run, two.session, two.models) == (2, scene.session, ("model-one", "model-two"))
    assert columns(writer, scene)[1:4] == ("no_defect", HEAD, True)
    assert columns(writer, scene)[5:7] == ("no_defect", HEAD)
    # the review itself is counted once, whatever heads it was carried to
    assert (columns(writer, scene)[0], columns(writer, scene)[4]) == (1, 1)
    assert [(row[0], row[1], row[2]) for row in reviews(writer, scene)][2:] == [
        (1, HEAD, "no_defect"),
        (2, HEAD, "no_defect"),
    ]
    blockers = f"SELECT {engine.HEAD_BLOCKERS} FROM hub.core_pull p WHERE p.repo_id = %s"
    assert writer.execute(blockers, (scene.repo,)).fetchone() == (0,)
    answer = store.pull_extension(writer, scene.org, NAME, NUMBER, head=HEAD)
    assert [
        (found["run"], found["reviewed_head"], found["proof"], found["reason"]) for found in answer["review_carry"]
    ] == [
        (1, OTHER, "lists", None),
        (2, OTHER, "lists", None),
    ]
    assert answer["review_carry"][0]["record_id"] == str(first)
    assert due(writer, scene) == []


def test_a_lapsed_review_names_why_and_decides_nothing(writer: psycopg.Connection[Any], scene: Scene) -> None:
    record = reviewed(writer, scene)
    assert not keep(writer, item(scene, record=record), Judged(reason="own_commit"))
    assert store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD) == []
    assert columns(writer, scene)[3] is False
    assert kept_bases(writer) == [None]
    [carry] = store.review_carries(writer, scene.repo, NUMBER, HEAD)
    assert (carry["proof"], carry["reason"], carry["reviewed_head"]) == (None, "own_commit", OTHER)


def test_a_moved_or_closed_head_and_a_head_with_its_own_review_keep_nothing(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    record = reviewed(writer, scene)
    assert not keep(writer, item(scene, record=record, head=LATER), PROVEN)
    decide(writer, review(scene))
    assert not keep(writer, item(scene, record=record), PROVEN)
    closed = make_scene(writer)
    record = reviewed(writer, closed)
    writer.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s", (NOW, closed.repo))
    assert not keep(writer, item(closed, record=record), PROVEN)
    found = writer.execute("SELECT count(*) FROM hub.pull_record_comparison").fetchone()
    assert found == (0,)


def test_a_later_review_of_the_head_itself_counts_instead(writer: psycopg.Connection[Any], scene: Scene) -> None:
    record = reviewed(writer, scene)
    assert keep(writer, item(scene, record=record), PROVEN)
    stored, _decided = decide(writer, review(scene, Finding("merge_blocker", "security")), now=NOW + LATER_ON)
    assert [found.id for found in store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)] == [stored.record.id]
    assert columns(writer, scene)[1:4] == ("defects", HEAD, True)


def test_a_carried_review_is_compared_with_the_head_that_was_reviewed(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The next head is never compared with the head the review was carried to, so small differences cannot add up."""
    record = reviewed(writer, scene)
    assert keep(writer, item(scene, record=record), PROVEN)
    writer.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", (LATER, scene.repo))
    assert due(writer, scene) == [(1, record, OTHER)]
    assert keep(writer, item(scene, record=record, head=LATER), PROVEN)
    [found] = store.head_records(writer, scene.org, scene.repo, NUMBER, LATER)
    assert found.carried == store.Carried(record, OTHER, "lists")


def test_only_a_clean_review_of_the_organization_is_carried(writer: psycopg.Connection[Any], scene: Scene) -> None:
    dirty, clean = reviewed(writer, scene, Finding("merge_blocker", "rule")), reviewed(writer, scene, run=2)
    for org, record in ((scene.org, dirty), (uuid7(), clean)):
        with pytest.raises(HubError) as refused:
            store.carry_record(writer, org, record, head=HEAD, proof="patch", now=NOW)
        assert refused.value.code == "not_found"
    carried = store.carry_record(writer, scene.org, clean, head=HEAD, proof="patch", now=NOW).record
    with pytest.raises(HubError):  # a carried record is no review to carry
        store.carry_record(writer, scene.org, carried.id, head=LATER, proof="patch", now=NOW)
    assert lists.CARRIED not in lists.RECORD_KINDS


# ------------------------------------------------------------------------------------------------- the pass


class Hub:
    """What the pass takes of the hub: the writer's connection as its pool, the switches and a clock."""

    def __init__(self, writer: psycopg.Connection[Any], switches: features.Switches = ON) -> None:
        self.writer = writer
        self.now = NOW + LATER_ON
        self.pool = SimpleNamespace(connection=self.connection)
        self.config = SimpleNamespace(features=switches)

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Any]]:
        yield self.writer

    def clock(self) -> Any:
        return self.now

    def judge(self, app: App, scene: Scene, pace: Pace, later: float = 0) -> set[UUID]:
        self.now += timedelta(seconds=later)
        return asyncio.run(review_carry.judge_due(self, app, [scene.repo], pace))  # type: ignore[arg-type]


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    found: list[Any] = []
    monkeypatch.setattr(signals, "on_recorded", lambda name, ids: found.append((name, ids["number"])))
    return found


def test_a_pass_compares_both_runs_at_once_and_carries_them(
    writer: psycopg.Connection[Any], scene: Scene, app: App, told: list[Any]
) -> None:
    reviewed(writer, scene)
    reviewed(writer, scene, run=2)
    hub, pace = Hub(writer), Pace()
    assert hub.judge(app, scene, pace) == {scene.org}
    assert len(app.asked) == len(set(app.asked)) == 8
    # one commit, the merged one, both changes, whether their merge base is the only one, their files, whether the head
    # still changes one, the base
    assert told == [(signals.RECORDED, NUMBER)] * 2
    assert [found.run for found in store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)] == [1, 2]
    assert hub.judge(app, scene, pace, review_carry.PASS_SECONDS) == set()
    assert len(app.asked) == 8


def test_a_pass_asks_of_each_review_whether_it_began_after_the_change_of_the_base(
    writer: psycopg.Connection[Any], scene: Scene, app: App, told: list[Any]
) -> None:
    """Both runs share the comparison; the session of Review 1 was created before develop was rewritten, that of
    Review 2 after it."""
    for run, begun in ((1, NOW - LATER_ON), (2, NOW + LATER_ON)):
        made = replace(scene, session=uuid7())
        writer.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, 0, 'working', %s)",
            (made.session, scene.task, scene.org, scene.wg, uuid7(), begun),
        )
        decide(writer, review(made, run=run, head=OTHER))
    assert [found.begun for found in review_carry.due(writer, [scene.repo])] == [NOW - LATER_ON, NOW + LATER_ON]
    app.retargets = [rebased()]
    assert Hub(writer).judge(app, scene, Pace()) == {scene.org}
    assert app.asked.count("retargets") == 1
    reasons = writer.execute("SELECT run, proof, reason FROM hub.pull_record_comparison ORDER BY run").fetchall()
    assert reasons == [(1, None, "retargeted"), (2, "patch", None)]


def test_a_pass_carries_both_reviews_to_a_head_that_only_adds_rows(
    writer: psycopg.Connection[Any], scene: Scene, app: App, told: list[Any]
) -> None:
    """DFXswiss/agent#3406: Review 1 and Review 2 without a defect, then one commit with one measured row."""
    for run in (1, 2):
        reviewed(writer, scene, run=run)
    rows_pushed(app)
    assert columns(writer, scene)[3] is False
    assert Hub(writer).judge(app, scene, Pace()) == {scene.org}
    found = store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)
    assert [(record.run, record.carried and record.carried.head) for record in found] == [(1, OTHER), (2, OTHER)]
    assert columns(writer, scene)[1:4] == ("no_defect", HEAD, True)
    assert told == [(signals.RECORDED, NUMBER)] * 2


def test_while_the_comments_decide_nothing_is_compared(
    writer: psycopg.Connection[Any], scene: Scene, app: App, told: list[Any]
) -> None:
    reviewed(writer, scene)
    assert Hub(writer, OFF).judge(app, scene, Pace()) == set()
    assert (app.asked, told) == ([], [])


def test_a_pass_waits_its_time(writer: psycopg.Connection[Any], scene: Scene, app: App, told: list[Any]) -> None:
    hub, pace = Hub(writer), Pace()
    assert hub.judge(app, scene, pace) == set()
    reviewed(writer, scene)
    assert hub.judge(app, scene, pace, review_carry.PASS_SECONDS / 2) == set()
    assert hub.judge(app, scene, pace, review_carry.PASS_SECONDS) == {scene.org}


def test_a_failed_read_is_tried_again_and_a_repeated_refusal_lapses(
    writer: psycopg.Connection[Any], scene: Scene, app: App, told: list[Any]
) -> None:
    reviewed(writer, scene)
    hub, pace, whole = Hub(writer), Pace(), dict(app.answers)
    address = f"git/commits/{HEAD}"
    app.answers[address] = GitHubAppError("unavailable", 503)
    for _ in range(review_carry.TRIES + 1):  # a failure that may pass is never recorded
        hub.judge(app, scene, pace, review_carry.RETRY_SECONDS)
    asked = len(app.asked)
    hub.judge(app, scene, pace, review_carry.PASS_SECONDS)
    assert len(app.asked) == asked  # not again before `RETRY_SECONDS`
    app.answers[address] = GitHubAppError("throttled")
    with pytest.raises(GitHubAppError):
        hub.judge(app, scene, pace, review_carry.RETRY_SECONDS)
    app.answers[address] = GitHubAppError("forbidden", 403)
    for _ in range(review_carry.TRIES - 1):
        hub.judge(app, scene, pace, review_carry.RETRY_SECONDS)
    assert due(writer, scene) != []
    hub.judge(app, scene, pace, review_carry.RETRY_SECONDS)
    [carry] = store.review_carries(writer, scene.repo, NUMBER, HEAD)
    assert (carry["reason"], told) == ("unreadable", [])
    app.answers = whole
    assert hub.judge(app, scene, pace, review_carry.RETRY_SECONDS) == set()  # each head is compared once


# -------------------------------------------------------------------------------------------- the statements


def test_the_statements_read_by_key_with_many_records(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    """ADR-1191: 200 open pull requests with 30 reviewed heads each beside 3000 ended ones; each statement reads by key,
    and its time, run once more after its plan, is printed and judged by no test (ADR-3753): the row
    `WORK review_carry.statements` of the response times takes the slowest."""
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %(org)s, %(repo)s, n, 'Invented', 'dev-one', false,"
        " CASE WHEN n <= 200 THEN 'open' ELSE 'closed' END, 'develop', 'feature/' || n, %(head)s, %(at)s, %(at)s,"
        " CASE WHEN n <= 200 THEN NULL ELSE %(at)s::timestamptz END, 'waiting', true, false, false, %(at)s,"
        " 'reconcile' FROM generate_series(8, 3200) n",
        {"org": scene.org, "repo": scene.repo, "head": HEAD, "at": NOW},
    )
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) SELECT gen_random_uuid(), %s, %s, %s, n, 'review',"
        " lpad(to_hex(h), 40, '0'), %s, %s, %s + h * interval '1 minute', k, 1, ARRAY['m'], 0, 0, 0"
        " FROM generate_series(8, 3200) n, generate_series(1, CASE WHEN n <= 200 THEN 30 ELSE 2 END) h,"
        " generate_series(1, 2) k",
        (scene.org, scene.wg, scene.repo, scene.session, scene.task, NOW),
    )
    owner.execute("ANALYZE hub.core_pull, hub.pull_record, hub.pull_record_comparison")
    pull = {"repo": scene.repo, "number": 9, "head": HEAD}
    head = (scene.repo, 9, HEAD)
    for name, query, params in (
        ("DUE", review_carry.DUE, {"repos": [scene.repo]}),
        ("PENDING", review_carry.PENDING, pull),
        ("LOCK", review_carry.LOCK, head[:2]),
        ("BLOCKED", review_carry.BLOCKED, head[:2]),
        ("REVIEW_CARRIES", store.REVIEW_CARRIES, head),
    ):
        plan = "\n".join(row[0] for row in writer.execute("EXPLAIN (ANALYZE) " + query, params).fetchall())
        # the comparisons are an empty table here: PostgreSQL reads it whole
        assert "Seq Scan on pull_record " not in plan, plan
        started = time.perf_counter()
        writer.execute(query, params).fetchall()
        measured("review_carry.statements", time.perf_counter() - started, name)  # reported, never judged
    assert len(review_carry.due(writer, [scene.repo])) == 193 * 2
