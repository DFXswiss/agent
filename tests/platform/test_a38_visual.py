"""The visual baseline carry of the A38 reviews (ADR-1525): `agent_cli.a38_visual`, the guard's covering heads
(`a38_review._covering_review_heads`), the review rule of every merge and Ready (`agent_runner.github.review_rule`) and
the hub's auto-merge facts (`agent_hub.automerge.rules.guard_reviews`), on the same answers of GitHub.

The scene: a clean Review 1 and Review 2 name the reviewed head; the head changed only screenshot baselines of the
pinned adopter after it (one modified, one added, one removed); a visual review of exactly the head approved each.
Every negative case changes one fact of that scene and must take the carry away (stale) or fail closed (unread).
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_cli import a38_review as guard
from agent_cli import a38_visual as visual
from agent_hub.automerge.rules import guard_reviews as hub
from agent_hub.automerge.rules import review as hub_review
from agent_runner.github import review_rule
from tests.platform.hub.automerge.rules.test_guard_reviews_parity import Api, RateLimit

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "a38_review_comments"
FIXTURE_HEAD = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"
REPO, NUMBER = "DFXswiss/app", 7
ROOT = "e2e/screenshots/baseline"
HEAD, NEWER, REVIEWED, BASE = "a" * 40, "e" * 40, "b" * 40, "0" * 40
SHA_A, SHA_B, SHA_C, OLD_A = "1" * 40, "2" * 40, "3" * 40, "9" * 40
AUTHOR, GUARD, STRANGER = 11, 99, 12
REVIEWED_AT, HEAD_AT = "2026-12-15T08:00:00Z", "2026-12-15T10:00:00Z"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 17).decode()
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x00" * 30).decode()
CHANGES = (
    visual.Change("added", f"{ROOT}/b.png", SHA_B),
    visual.Change("modified", f"{ROOT}/a.png", SHA_A),
    visual.Change("removed", f"{ROOT}/c.png", SHA_C),
)


def body(name: str, head: str) -> str:
    return (FIXTURES / f"{name}.txt").read_text(encoding="utf-8").replace(FIXTURE_HEAD, head)


def compare_files(changes: tuple[visual.Change, ...] = CHANGES) -> list[dict[str, Any]]:
    found = []
    for change in changes:
        entry: dict[str, Any] = {"status": change.status, "filename": change.path, "sha": change.sha}
        if change.previous:
            entry["previous_filename"] = change.previous
        found.append(entry)
    return found


def tree(entries: dict[str, tuple[str, str, str]], truncated: bool = False) -> tuple[int, Any]:
    items = [{"path": name, "mode": mode, "type": kind, "sha": sha} for name, (mode, kind, sha) in entries.items()]
    return 200, {"truncated": truncated, "tree": items}


def trees(commit: str, files: dict[str, tuple[str, str, str]], tag: str) -> dict[str, Any]:
    """The tree answers of `ROOT` at `commit`, walked from the commit; `tag` keeps the tree SHAs of commits apart."""
    shas = [tag * 40, (tag + "1") * 20, (tag + "2") * 20]
    return {
        f"/repos/{REPO}/git/trees/{commit}": tree({"e2e": ("040000", "tree", shas[0])}),
        f"/repos/{REPO}/git/trees/{shas[0]}": tree({"screenshots": ("040000", "tree", shas[1])}),
        f"/repos/{REPO}/git/trees/{shas[1]}": tree({"baseline": ("040000", "tree", shas[2])}),
        f"/repos/{REPO}/git/trees/{shas[2]}": tree(files),
    }


def commit(date: str) -> tuple[int, Any]:
    return 200, {"commit": {"committer": {"date": date}}}


def comment(ident: int, text: str, created: str, user: int = AUTHOR) -> dict[str, Any]:
    return {"id": ident, "user": {"id": user, "type": "User"}, "created_at": created, "body": text}


def scene() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    answers: dict[str, Any] = {
        f"/repos/{REPO}/compare/{REVIEWED}...{HEAD}": (
            200,
            {"status": "ahead", "behind_by": 0, "files": compare_files()},
        ),
        f"/repos/{REPO}/compare/{BASE}...{REVIEWED}": (200, {"status": "ahead", "behind_by": 0, "files": []}),
        f"/repos/{REPO}/commits/{REVIEWED}": commit(REVIEWED_AT),
        f"/repos/{REPO}/commits/{HEAD}": commit(HEAD_AT),
        f"/repos/{REPO}/contents/REVIEW.md?ref={BASE}": (200, {}),
        f"/repos/{REPO}/git/blobs/{SHA_A}": (200, {"sha": SHA_A, "encoding": "base64", "content": PNG}),
        f"/repos/{REPO}/git/blobs/{SHA_B}": (200, {"sha": SHA_B, "encoding": "base64", "content": PNG}),
    }
    answers |= trees(HEAD, {"a.png": ("100644", "blob", SHA_A), "b.png": ("100644", "blob", SHA_B)}, "c")
    answers |= trees(REVIEWED, {"a.png": ("100644", "blob", OLD_A), "c.png": ("100644", "blob", SHA_C)}, "d")
    comments = [
        comment(1, body("first-no-defect", REVIEWED), "2026-12-15T09:00:00Z"),
        comment(2, body("second-no-defect", REVIEWED), "2026-12-15T09:30:00Z"),
        comment(3, visual.record_body(HEAD, REVIEWED, CHANGES, approved=True), "2026-12-15T11:00:00Z"),
    ]
    return answers, comments


def guard_cover(answers: dict[str, Any], comments: list[dict[str, Any]], head: str = HEAD) -> Any:
    carried: set[str] = set()
    found = guard._covering_review_heads(
        Api(answers), REPO, head, comments, base_sha=BASE, author_id=AUTHOR, guard_user_id=GUARD, visual=carried
    )
    return found, carried


def hub_cover(answers: dict[str, Any], comments: list[dict[str, Any]], head: str = HEAD) -> Any:
    carried: set[str] = set()
    found = asyncio.run(
        hub.covering_review_heads(
            Api(answers).aget,
            REPO,
            head,
            comments,
            base_sha=BASE,
            author_id=AUTHOR,
            guard_user_id=GUARD,
            visual=carried,
        )
    )
    return found, carried


Cover = tuple[dict[str, str], frozenset[str], frozenset[str]]
COVERED: Cover = ({REVIEWED: REVIEWED_AT}, frozenset(), frozenset())
STALE: Cover = ({}, frozenset(), frozenset({REVIEWED}))
UNREAD: Cover = ({}, frozenset({REVIEWED}), frozenset())


def test_only_approved_baselines_after_the_review_keep_both_reviews() -> None:
    answers, comments = scene()
    assert guard_cover(answers, comments) == (COVERED, {REVIEWED})
    assert hub_cover(answers, comments) == (COVERED, {REVIEWED})


def _set(path: str, value: Any) -> Callable[[dict[str, Any], list[dict[str, Any]]], None]:
    def change(answers: dict[str, Any], _comments: list[dict[str, Any]]) -> None:
        answers[path] = value

    return change


def _files(changes: list[dict[str, Any]]) -> Callable[[dict[str, Any], list[dict[str, Any]]], None]:
    path = f"/repos/{REPO}/compare/{REVIEWED}...{HEAD}"
    return _set(path, (200, {"status": "ahead", "behind_by": 0, "files": changes}))


def _visual(text: str, created: str = "2026-12-15T11:00:00Z", user: int = AUTHOR) -> Any:
    def change(_answers: dict[str, Any], comments: list[dict[str, Any]]) -> None:
        comments[2] = comment(3, text, created, user)

    return change


def _also(text: str, created: str) -> Any:
    def change(_answers: dict[str, Any], comments: list[dict[str, Any]]) -> None:
        comments.append(comment(4, text, created))

    return change


def _head_tree(entries: dict[str, tuple[str, str, str]]) -> Any:
    def change(answers: dict[str, Any], _comments: list[dict[str, Any]]) -> None:
        answers |= trees(HEAD, entries, "c")

    return change


def _reviewed_tree(entries: dict[str, tuple[str, str, str]]) -> Any:
    def change(answers: dict[str, Any], _comments: list[dict[str, Any]]) -> None:
        answers |= trees(REVIEWED, entries, "d")

    return change


PY = {"status": "modified", "filename": "src/app.ts", "sha": SHA_A}
MD = {"status": "modified", "filename": "README.md", "sha": SHA_A}
APPROVED = visual.record_body(HEAD, REVIEWED, CHANGES, approved=True)
STALE_CASES: dict[str, Any] = {
    "no visual review": _visual("Looks fine."),
    "visual review written before the head existed (no relabel)": _visual(APPROVED, "2026-12-15T09:45:00Z"),
    "visual review of another head (a new push)": _visual(visual.record_body(NEWER, REVIEWED, CHANGES, approved=True)),
    "visual review against another reviewed head": _visual(visual.record_body(HEAD, BASE, CHANGES, approved=True)),
    "visual review rejected": _visual(visual.record_body(HEAD, REVIEWED, CHANGES, approved=False)),
    "visual review approved with defects": _visual(
        visual.record_body(HEAD, REVIEWED, CHANGES, approved=True, defects=1)
    ),
    "a newer rejection withdraws the approval": _also(
        visual.record_body(HEAD, REVIEWED, CHANGES, approved=False), "2026-12-15T12:00:00Z"
    ),
    "visual review of a stranger": _visual(APPROVED, user=STRANGER),
    "visual review leaves out the deletion": _visual(visual.record_body(HEAD, REVIEWED, CHANGES[:2], approved=True)),
    "visual review leaves out the addition": _visual(visual.record_body(HEAD, REVIEWED, CHANGES[1:], approved=True)),
    "visual review names another blob": _visual(
        visual.record_body(
            HEAD, REVIEWED, (*CHANGES[:1], visual.Change("modified", f"{ROOT}/a.png", OLD_A), CHANGES[2]), approved=True
        )
    ),
    "visual review inside a code review comment": _visual(APPROVED + "\n<!-- A38-REVIEW:v1 -->"),
    "code changed beside the baselines": _files([*compare_files(), PY]),
    "Markdown changed beside the baselines": _files([*compare_files(), MD]),
    "a mode change": _files([{"status": "changed", "filename": f"{ROOT}/a.png", "sha": SHA_A}]),
    "a copy": _files(
        [{"status": "copied", "filename": f"{ROOT}/d.png", "previous_filename": f"{ROOT}/a.png", "sha": SHA_A}]
    ),
    "a rename out of the baseline directory": _files(
        [{"status": "renamed", "filename": f"{ROOT}/a.png", "previous_filename": "src/assets/a.png", "sha": SHA_A}]
    ),
    "a path that climbs out of the directory": _files(
        [{"status": "modified", "filename": f"{ROOT}/../../../src/a.png", "sha": SHA_A}]
    ),
    "a directory that only starts like the approved one": _files(
        [{"status": "modified", "filename": "e2e/screenshots/baseline2/a.png", "sha": SHA_A}]
    ),
    "a directory in another case": _files(
        [{"status": "modified", "filename": "E2E/screenshots/baseline/a.png", "sha": SHA_A}]
    ),
    "a hidden file": _files([{"status": "modified", "filename": f"{ROOT}/.a.png", "sha": SHA_A}]),
    "an upper-case extension": _files([{"status": "modified", "filename": f"{ROOT}/a.PNG", "sha": SHA_A}]),
    "a script named like an image": _files([{"status": "modified", "filename": f"{ROOT}/a.png.js", "sha": SHA_A}]),
    "an executable baseline": _head_tree({"a.png": ("100755", "blob", SHA_A), "b.png": ("100644", "blob", SHA_B)}),
    "a symlink baseline": _head_tree({"a.png": ("120000", "blob", SHA_A), "b.png": ("100644", "blob", SHA_B)}),
    "a submodule in place of a baseline": _head_tree(
        {"a.png": ("160000", "commit", SHA_A), "b.png": ("100644", "blob", SHA_B)}
    ),
    "a head blob other than the compare named": _head_tree(
        {"a.png": ("100644", "blob", OLD_A), "b.png": ("100644", "blob", SHA_B)}
    ),
    "a removed file that was executable": _reviewed_tree(
        {"a.png": ("100644", "blob", OLD_A), "c.png": ("100755", "blob", SHA_C)}
    ),
    "a symlink turned into a file": _reviewed_tree(
        {"a.png": ("120000", "blob", OLD_A), "c.png": ("100644", "blob", SHA_C)}
    ),
    "a file that is no PNG": _set(
        f"/repos/{REPO}/git/blobs/{SHA_B}", (200, {"sha": SHA_B, "encoding": "base64", "content": JPEG})
    ),
}
UNREAD_CASES: dict[str, Any] = {
    "a blob that does not read": _set(f"/repos/{REPO}/git/blobs/{SHA_A}", (500, {})),
    "a blob read that raises": _set(f"/repos/{REPO}/git/blobs/{SHA_A}", RuntimeError("boom")),
    "a blob answer of another blob": _set(
        f"/repos/{REPO}/git/blobs/{SHA_A}", (200, {"sha": SHA_B, "encoding": "base64", "content": PNG})
    ),
    "a cut tree": _set(f"/repos/{REPO}/git/trees/{HEAD}", tree({"e2e": ("040000", "tree", "c" * 40)}, truncated=True)),
    "a tree that does not read": _set(f"/repos/{REPO}/git/trees/{REVIEWED}", (404, {})),
    "a compare that may be cut": _files([PY] * visual.COMPARE_CAP),
    "too many baselines": _files(
        [
            {"status": "added", "filename": f"{ROOT}/x{index}.png", "sha": SHA_B}
            for index in range(visual.MAX_BASELINES + 1)
        ]
    ),
    "a compare entry without its blob": _files([{"status": "added", "filename": f"{ROOT}/b.png"}]),
    "a head commit time that does not read": _set(f"/repos/{REPO}/commits/{HEAD}", (500, {})),
}


@pytest.mark.parametrize("name", sorted(STALE_CASES))
def test_every_other_change_or_review_takes_the_carry_away(name: str) -> None:
    answers, comments = scene()
    STALE_CASES[name](answers, comments)
    assert guard_cover(answers, comments) == (STALE, set())
    assert hub_cover(answers, comments) == (STALE, set())


@pytest.mark.parametrize("name", sorted(UNREAD_CASES))
def test_incomplete_evidence_fails_closed(name: str) -> None:
    answers, comments = scene()
    UNREAD_CASES[name](answers, comments)
    assert guard_cover(answers, comments) == (UNREAD, set())
    assert hub_cover(answers, comments) == (UNREAD, set())


def test_a_repository_that_is_no_adopter_keeps_the_rule_as_it_was() -> None:
    answers, comments = scene()
    other = {key.replace(REPO, "DFXswiss/api"): value for key, value in answers.items()}
    for run in (guard_cover, hub_cover):
        found = (
            guard._covering_review_heads(
                Api(other), "DFXswiss/api", HEAD, comments, base_sha=BASE, author_id=AUTHOR, guard_user_id=GUARD
            )
            if run is guard_cover
            else asyncio.run(
                hub.covering_review_heads(
                    Api(other).aget,
                    "DFXswiss/api",
                    HEAD,
                    comments,
                    base_sha=BASE,
                    author_id=AUTHOR,
                    guard_user_id=GUARD,
                )
            )
        )
        assert found == STALE


def test_markdown_only_changes_keep_the_markdown_carry_alone() -> None:
    answers, comments = scene()
    _files([MD])(answers, comments)
    assert guard_cover(answers, comments) == (COVERED, set())
    assert hub_cover(answers, comments) == (COVERED, set())


def test_a_new_push_after_the_visual_review_needs_a_new_one() -> None:
    answers, comments = scene()
    newer = (*CHANGES, visual.Change("added", f"{ROOT}/d.png", "4" * 40))
    answers[f"/repos/{REPO}/compare/{REVIEWED}...{NEWER}"] = (
        200,
        {"status": "ahead", "behind_by": 0, "files": compare_files(newer)},
    )
    answers[f"/repos/{REPO}/commits/{NEWER}"] = commit("2026-12-15T12:00:00Z")
    assert guard_cover(answers, comments, NEWER) == (STALE, set())
    assert hub_cover(answers, comments, NEWER) == (STALE, set())


def test_a_rate_limit_is_passed_on() -> None:
    answers, comments = scene()
    answers[f"/repos/{REPO}/git/blobs/{SHA_A}"] = RateLimit()
    with pytest.raises(RateLimit):
        guard_cover(answers, comments)
    with pytest.raises(hub.RateLimited):
        hub_cover(answers, comments)


def test_a_rename_inside_the_directory_is_carried() -> None:
    answers, comments = scene()
    moved = (visual.Change("renamed", f"{ROOT}/sub/b.png", SHA_B, f"{ROOT}/c.png"),)
    _files(compare_files(moved))(answers, comments)
    answers |= trees(REVIEWED, {"c.png": ("100644", "blob", SHA_C)}, "d")
    answers[f"/repos/{REPO}/git/trees/{'c2' * 20}"] = tree({"sub": ("040000", "tree", "5" * 40)})
    answers[f"/repos/{REPO}/git/trees/{'5' * 40}"] = tree({"b.png": ("100644", "blob", SHA_B)})
    comments[2] = comment(3, visual.record_body(HEAD, REVIEWED, moved, approved=True), "2026-12-15T11:00:00Z")
    assert guard_cover(answers, comments) == (COVERED, {REVIEWED})
    assert hub_cover(answers, comments) == (COVERED, {REVIEWED})


# -- the merge, Ready and auto-merge read the same carry ---------------------------------------------------------------


def pull(head: str) -> dict[str, Any]:
    return {
        "number": NUMBER,
        "state": "open",
        "draft": False,
        "title": "t",
        "body": "",
        "user": {"id": AUTHOR, "login": "author", "type": "User"},
        "head": {"sha": head, "ref": "feat", "repo": {"full_name": REPO}},
        "base": {
            "sha": BASE,
            "ref": "develop",
            "repo": {"full_name": REPO, "private": False, "default_branch": "develop"},
        },
    }


def facts(answers: dict[str, Any], comments: list[dict[str, Any]]) -> tuple[review_rule.Reviews, hub.GuardReviews]:
    answers = dict(answers)
    answers[f"/repos/{REPO}/pulls/{NUMBER}"] = (200, pull(HEAD))
    answers[f"/repos/{REPO}/issues/{NUMBER}/comments"] = comments
    answers[f"/repos/{REPO}/pulls/{NUMBER}/files"] = [{"status": "modified", "filename": "src/app.ts"}]
    device = review_rule.read_sync(Api(answers, user=GUARD), REPO, NUMBER, HEAD)
    found = asyncio.run(
        hub.guard_reviews(
            Api(answers).aget,
            REPO,
            HEAD,
            hub.Snapshot(AUTHOR, HEAD, BASE),
            comments=comments,
            files=answers[f"/repos/{REPO}/pulls/{NUMBER}/files"],
            guard_user_id=0,
            model=None,
        )
    )
    return device, found


def test_merge_and_auto_merge_count_both_carried_reviews() -> None:
    answers, comments = scene()
    device, found = facts(answers, comments)
    assert (device.review1, device.review2, review_rule.code(device)) == ("ok", "clean", None)
    assert (found.review1, found.review2) == ("clean", "clean")
    assert found.first_head == REVIEWED  # the old review keeps naming the head it reviewed


@pytest.mark.parametrize("name", ["no visual review", "visual review rejected", "code changed beside the baselines"])
def test_merge_and_auto_merge_refuse_without_the_carry(name: str) -> None:
    answers, comments = scene()
    STALE_CASES[name](answers, comments)
    device, found = facts(answers, comments)
    assert review_rule.code(device) == "review_head_mismatch"
    assert (found.review1, found.review2) == ("missing", "missing")


def test_merge_fails_closed_on_incomplete_evidence() -> None:
    answers, comments = scene()
    UNREAD_CASES["a blob that does not read"](answers, comments)
    device, found = facts(answers, comments)
    assert review_rule.code(device) == "review_unreadable"
    assert (found.review1, found.review2) == ("missing", "missing")


def test_a_markdown_carry_still_counts_for_no_review_2_of_a_merge() -> None:
    answers, comments = scene()
    _files([MD])(answers, comments)
    device, found = facts(answers, comments)
    assert (device.review1, device.review2) == ("ok", "stale")
    assert (found.review1, found.review2) == ("missing", "missing")


def test_the_carried_heads_of_review_2_agree_with_the_hub() -> None:
    second = comment(2, body("second-no-defect", REVIEWED), "2026-12-15T09:30:00Z")
    for carried in (frozenset(), frozenset({REVIEWED}), frozenset({OLD_A})):
        for status in ("clear", "absent", "blocking"):
            expected = review_rule.review2_of(status, second, None, head=HEAD, carried=carried)
            assert hub_review.review2_of(status, second, None, head=HEAD, carried=carried) == expected
        assert hub.judged(second, HEAD, carried) == ("clean" if REVIEWED in carried else "missing")
    assert review_rule.review2_of("clear", second, None, head=HEAD, carried=frozenset({REVIEWED})) == "clean"
    assert review_rule.review2_of("clear", second, None, head=HEAD) == "stale"


# -- the module's parts ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "root"),
    [
        (f"{ROOT}/a.png", ROOT),
        (f"{ROOT}/home/dark-mode_1.2.png", ROOT),
        (f"{ROOT}/a.png/", None),
        (f"{ROOT}//a.png", None),
        (f"{ROOT}/./a.png", None),
        (f"{ROOT}/../a.png", None),
        (f"{ROOT}/sub/../a.png", None),
        (f"{ROOT}/a b.png", None),
        (f"{ROOT}/a\\b.png", None),
        (f"{ROOT}/ä.png", None),
        (f"{ROOT}/a.png\n", None),
        (f"{ROOT}/.png", None),
        (f"{ROOT}/a.jpg", None),
        (f"{ROOT}/a", None),
        (f"{ROOT}/.git/a.png", None),
        (f"{ROOT}/{'a' * 1100}.png", None),
        (f"src/{ROOT}/a.png", None),
        (f"/{ROOT}/a.png", None),
        (ROOT, None),
        (f"{ROOT}.png", None),
        (None, None),
        (5, None),
    ],
)
def test_the_paths_of_a_baseline(path: object, root: str | None) -> None:
    assert visual.baseline_root((ROOT,), path) == root


@pytest.mark.parametrize(
    "adopters",
    [
        {"DFXswiss/app": (ROOT,)},
        {"dfxswiss/app": ()},
        {"dfxswiss": (ROOT,)},
        {"dfxswiss/app": ("public/images",)},
        {"dfxswiss/app": ("e2e/../baseline",)},
        {"dfxswiss/app": ("E2E/baseline",)},
        {"dfxswiss/app": ("e2e/baseline", "e2e/baseline/dark")},
        {"dfxswiss/app": ("/e2e/baseline",)},
    ],
)
def test_an_adopter_directory_must_be_narrow(adopters: dict[str, tuple[str, ...]]) -> None:
    assert not visual.roots_valid(adopters)


def test_the_lists_of_changes() -> None:
    assert visual.visual_changes(REPO.upper(), compare_files()) == tuple(sorted(CHANGES))
    assert visual.visual_changes("DFXswiss/api", compare_files()) == visual.MIXED
    assert visual.visual_changes(REPO, []) == visual.MIXED
    assert visual.visual_changes(REPO, "x") == visual.INCOMPLETE
    assert visual.visual_changes(REPO, ["x"]) == visual.INCOMPLETE
    assert visual.visual_changes(REPO, [{"status": 5, "filename": "a"}]) == visual.INCOMPLETE
    assert (
        visual.visual_changes(REPO, [{"status": "renamed", "filename": f"{ROOT}/a.png", "sha": SHA_A}])
        == visual.INCOMPLETE
    )
    assert visual.visual_changes(REPO, compare_files() + compare_files()[:1]) == visual.INCOMPLETE
    assert (
        visual.visual_changes(REPO, [{"status": "added", "filename": f"{ROOT}/a.png", "sha": "A" * 40}])
        == visual.INCOMPLETE
    )


def test_png_blobs() -> None:
    assert visual.is_png({"sha": SHA_A, "encoding": "base64", "content": PNG}, SHA_A) is True
    assert (
        visual.is_png(
            {"sha": SHA_A, "encoding": "base64", "content": "\n".join(PNG[i : i + 8] for i in range(0, len(PNG), 8))},
            SHA_A,
        )
        is True
    )
    assert visual.is_png({"sha": SHA_A, "encoding": "base64", "content": JPEG}, SHA_A) is False
    short = base64.b64encode(b"\x89PNG").decode()
    assert visual.is_png({"sha": SHA_A, "encoding": "base64", "content": short}, SHA_A) is False
    assert visual.is_png({"sha": SHA_A, "encoding": "base64", "content": "!!!!"}, SHA_A) is None
    assert visual.is_png({"sha": SHA_A, "encoding": "utf-8", "content": PNG}, SHA_A) is None
    assert visual.is_png({"sha": SHA_A, "encoding": "base64"}, SHA_A) is None
    assert visual.is_png("x", SHA_A) is None


def test_the_tree_answers() -> None:
    assert visual.tree_entries({"tree": []}) is None
    assert visual.tree_entries({"truncated": False, "tree": "x"}) is None
    assert visual.tree_entries({"truncated": False, "tree": ["x"]}) is None
    assert visual.tree_entries({"truncated": False, "tree": [{"path": "a"}]}) is None
    assert visual.tree_entries({"truncated": False, "tree": []}) == {}


def _record(**change: Any) -> str:
    text = visual.record_body(HEAD, REVIEWED, CHANGES, approved=True)
    start = text.index("```json\n") + len("```json\n")
    end = text.index("\n```", start)
    record = json.loads(text[start:end]) | change
    return text[:start] + json.dumps(record) + text[end:]


@pytest.mark.parametrize(
    "text",
    [
        None,
        "plain text",
        APPROVED.replace(visual.VISUAL_END, ""),
        APPROVED + visual.VISUAL_BEGIN,
        visual.VISUAL_END
        + APPROVED.replace(visual.VISUAL_END, "").replace(visual.VISUAL_BEGIN, "", 1)
        + visual.VISUAL_BEGIN,
        APPROVED.replace("```json", "```"),
        APPROVED.replace("</details>", "```json\n{}\n```\n</details>"),
        APPROVED + "\n<!-- DFX-LOCAL-CI:v1 -->",
        _record(schema="a38-visual-review/v2"),
        _record(head=HEAD.upper()),
        _record(base="short"),
        _record(result="maybe"),
        _record(defects=True),
        _record(defects=-1),
        _record(files="x"),
        _record(files=[{"status": "added", "path": "x"}]),
        _record(files=[{"status": "added", "path": "x", "sha": SHA_A, "extra": 1}]),
        _record(files=[{"status": "renamed", "path": "x", "sha": SHA_A}]),
        _record(extra=1),
        APPROVED.replace('"defects":0', '"defects":0,"defects":0').replace("```json\n{", "```json\n{]"),
    ],
)
def test_records_out_of_form_are_no_visual_review(text: object) -> None:
    assert visual.parse_record(text) is None


def test_the_record_reads_back() -> None:
    record = visual.parse_record(APPROVED)
    assert record is not None
    assert (record["head"], record["base"], record["result"], record["defects"]) == (HEAD, REVIEWED, "approved", 0)
    assert APPROVED.splitlines()[0].startswith("Visual review of 3 changed screenshot baselines at aaaaaaaaaaaa")


def test_the_verdict_needs_a_readable_head_time_and_an_author_who_is_not_the_guard() -> None:
    comments = [comment(3, APPROVED, "2026-12-15T11:00:00Z")]
    args: dict[str, Any] = {"head": HEAD, "base": REVIEWED, "changes": CHANGES}
    assert visual.verdict(comments, author_id=AUTHOR, guard_user_id=GUARD, committed_at=HEAD_AT, **args) == visual.OK
    assert visual.verdict(comments, author_id=AUTHOR, guard_user_id=GUARD, committed_at="x", **args) == visual.MISSING
    assert (
        visual.verdict(comments, author_id=GUARD, guard_user_id=GUARD, committed_at=HEAD_AT, **args) == visual.MISSING
    )
    naive = [comment(3, APPROVED, "2026-12-15T11:00:00")]
    assert visual.verdict(naive, author_id=AUTHOR, guard_user_id=GUARD, committed_at=HEAD_AT, **args) == visual.MISSING
    twice = [
        comment(3, visual.record_body(HEAD, REVIEWED, (*CHANGES, CHANGES[0]), approved=True), "2026-12-15T11:00:00Z")
    ]
    assert visual.verdict(twice, author_id=AUTHOR, guard_user_id=GUARD, committed_at=HEAD_AT, **args) == visual.MISMATCH


def test_the_hub_driver_takes_a_failed_read_as_no_answer() -> None:
    def plan() -> Any:
        answer = yield "/x"
        return str(answer)

    async def broken(_path: str) -> tuple[int, Any]:
        raise RuntimeError("boom")

    assert asyncio.run(hub.drive(broken, plan())) == "(0, None)"
    assert guard.drive_sync(Api({"/x": RuntimeError("boom")}), plan()) == "(0, None)"
