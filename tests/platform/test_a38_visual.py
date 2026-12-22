"""The visual baseline carry of the A38 reviews (ADR-1525): `agent_cli.a38_visual` and its hub copy, the guard's
covering heads (`a38_review._covering_review_heads`, also through the approval gate's `evaluate_review_gate`), the
review rule of every merge and Ready (`agent_runner.github.review_rule`), the hub's auto-merge facts
(`agent_hub.automerge.rules.guard_reviews`) and the reviewer's command `agent a38 visual-record`, on the same answers
of GitHub.

The scene: a clean Review 1 and Review 2 name the reviewed head; the head changed only screenshot baselines of the
pinned adopter after it (one modified, one added, one removed); a visual review of exactly the head, posted by the
author's account with write access, approved each. Every negative case changes one fact of that scene and must take
the carry away (stale) or fail closed (unread).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import io
import json
import struct
import subprocess
import zlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from agent_cli import a38_review as guard
from agent_cli import a38_visual as visual
from agent_cli import a38_visual_record as record_cli
from agent_hub.automerge.rules import guard_reviews as hub
from agent_hub.automerge.rules import review as hub_review
from agent_hub.automerge.rules import visual_copy
from agent_runner.github import review_rule
from tests.platform.hub.automerge.rules.test_guard_reviews_parity import Api, RateLimit

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "a38_review_comments"
FIXTURE_HEAD = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"
REPO, NUMBER = "DFXswiss/app", 7
ROOT = "e2e/screenshots/baseline"
HEAD, NEWER, REVIEWED, BASE = "a" * 40, "e" * 40, "b" * 40, "0" * 40
SHA_A, SHA_B, SHA_C, OLD_A, BAD = "1" * 40, "2" * 40, "3" * 40, "9" * 40, "4" * 40
AUTHOR, GUARD, STRANGER = 11, 99, 12
REVIEWED_AT, HEAD_AT, VISUAL_AT = "2026-12-15T08:00:00Z", "2026-12-15T10:00:00Z", "2026-12-15T11:00:00Z"
MODULES = [visual, visual_copy]


@pytest.fixture(autouse=True)
def _no_kept_verdicts() -> Any:
    """The fakes give one blob SHA different contents from test to test, which GitHub never does: every test starts
    and ends with no kept verdict of the hub."""
    hub.VERDICTS.clear()
    yield
    hub.VERDICTS.clear()


def chunk(kind: bytes, data: bytes, crc: int | None = None) -> bytes:
    found = zlib.crc32(kind + data) if crc is None else crc
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", found)


IHDR = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
IDAT = chunk(b"IDAT", zlib.compress(b"\x00\x00"))
IEND = chunk(b"IEND", b"")
PNG_BYTES = visual.PNG_MAGIC + IHDR + IDAT + IEND
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 60
CHANGES = (
    visual.Change("added", f"{ROOT}/b.png", SHA_B),
    visual.Change("modified", f"{ROOT}/a.png", SHA_A),
    visual.Change("removed", f"{ROOT}/c.png", SHA_C),
)


def changes_in(module: ModuleType, changes: tuple[Any, ...] = CHANGES) -> tuple[Any, ...]:
    """`changes` as the `Change` objects of `module` (the two copies' classes do not compare with each other)."""
    return tuple(module.Change(change.status, change.path, change.sha, change.previous) for change in changes)


def png(text: bytes) -> bytes:
    """A whole PNG file that differs by a text chunk."""
    return visual.PNG_MAGIC + IHDR + chunk(b"tEXt", text) + IDAT + IEND


def blob(sha: str, raw: bytes = PNG_BYTES) -> tuple[int, Any]:
    return 200, {"sha": sha, "encoding": "base64", "content": base64.encodebytes(raw).decode(), "size": len(raw)}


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


PERMISSION = f"/repos/{REPO}/collaborators/author/permission"
POSTER = {"id": AUTHOR, "type": "User", "login": "author"}


def permission(level: str = "write", **user: Any) -> tuple[int, Any]:
    """GitHub's permission answer for the author, `user` replacing fields of the answer's user."""
    return 200, {"permission": level, "user": POSTER | user}


def comment(
    ident: int,
    text: str,
    created: str,
    user: int = AUTHOR,
    *,
    association: str = "MEMBER",
    kind: str = "User",
    login: str = "author",
) -> dict[str, Any]:
    return {
        "id": ident,
        "user": {"id": user, "type": kind, "login": login},
        "author_association": association,
        "created_at": created,
        "body": text,
    }


APPROVED = visual.record_body(HEAD, REVIEWED, CHANGES, approved=True)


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
        PERMISSION: permission(),
    }
    for sha in (SHA_A, SHA_B, SHA_C, OLD_A):
        answers[f"/repos/{REPO}/git/blobs/{sha}"] = blob(sha)
    answers |= trees(HEAD, {"a.png": ("100644", "blob", SHA_A), "b.png": ("100644", "blob", SHA_B)}, "c")
    answers |= trees(REVIEWED, {"a.png": ("100644", "blob", OLD_A), "c.png": ("100644", "blob", SHA_C)}, "d")
    comments = [
        comment(1, body("first-no-defect", REVIEWED), "2026-12-15T09:00:00Z"),
        comment(2, body("second-no-defect", REVIEWED), "2026-12-15T09:30:00Z"),
        comment(3, APPROVED, VISUAL_AT),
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
Change = Callable[[dict[str, Any], list[dict[str, Any]]], None]


def test_only_approved_baselines_after_the_review_keep_both_reviews() -> None:
    answers, comments = scene()
    assert guard_cover(answers, comments) == (COVERED, {REVIEWED})
    assert hub_cover(answers, comments) == (COVERED, {REVIEWED})


def test_without_the_out_set_the_carried_head_still_covers() -> None:
    """The approval gate's path (`evaluate_review_gate` calls without `visual`)."""
    answers, comments = scene()
    found = guard._covering_review_heads(
        Api(answers), REPO, HEAD, comments, base_sha=BASE, author_id=AUTHOR, guard_user_id=GUARD
    )
    assert found == COVERED
    hub_found = asyncio.run(
        hub.covering_review_heads(
            Api(answers).aget, REPO, HEAD, comments, base_sha=BASE, author_id=AUTHOR, guard_user_id=GUARD
        )
    )
    assert hub_found == COVERED


def _set(path: str, value: Any) -> Change:
    def change(answers: dict[str, Any], _comments: list[dict[str, Any]]) -> None:
        answers[path] = value

    return change


def _drop(path: str) -> Change:
    def change(answers: dict[str, Any], _comments: list[dict[str, Any]]) -> None:
        answers.pop(path, None)

    return change


def _files(changes: list[dict[str, Any]]) -> Change:
    path = f"/repos/{REPO}/compare/{REVIEWED}...{HEAD}"
    return _set(path, (200, {"status": "ahead", "behind_by": 0, "files": changes}))


def _visual(text: str, created: str = VISUAL_AT, user: int = AUTHOR, **poster: str) -> Change:
    def change(_answers: dict[str, Any], comments: list[dict[str, Any]]) -> None:
        comments[2] = comment(3, text, created, user, **poster)

    return change


def _also(text: str, created: str) -> Change:
    def change(_answers: dict[str, Any], comments: list[dict[str, Any]]) -> None:
        comments.append(comment(4, text, created))

    return change


def _head_tree(entries: dict[str, tuple[str, str, str]]) -> Change:
    def change(answers: dict[str, Any], _comments: list[dict[str, Any]]) -> None:
        answers |= trees(HEAD, entries, "c")

    return change


def _reviewed_tree(entries: dict[str, tuple[str, str, str]]) -> Change:
    def change(answers: dict[str, Any], _comments: list[dict[str, Any]]) -> None:
        answers |= trees(REVIEWED, entries, "d")

    return change


def _both(*changes: Change) -> Change:
    def change(answers: dict[str, Any], comments: list[dict[str, Any]]) -> None:
        for each in changes:
            each(answers, comments)

    return change


PY = {"status": "modified", "filename": "src/app.ts", "sha": SHA_A}
MD = {"status": "modified", "filename": "README.md", "sha": SHA_A}
REMOVED_OTHER = (*CHANGES[:2], visual.Change("removed", f"{ROOT}/c.png", BAD))
STALE_CASES: dict[str, Change] = {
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
    "visual review of another account than the author's": _visual(APPROVED, user=STRANGER, login="stranger"),
    "visual review leaves out the deletion": _visual(visual.record_body(HEAD, REVIEWED, CHANGES[:2], approved=True)),
    "visual review leaves out the addition": _visual(visual.record_body(HEAD, REVIEWED, CHANGES[1:], approved=True)),
    "visual review names another blob": _visual(
        visual.record_body(
            HEAD, REVIEWED, (*CHANGES[:1], visual.Change("modified", f"{ROOT}/a.png", OLD_A), CHANGES[2]), approved=True
        )
    ),
    "visual review inside a code review comment": _visual(APPROVED + "\n<!-- A38-REVIEW:v1 -->"),
    "an untrusted author (no association)": _visual(APPROVED, association="NONE"),
    "an untrusted author (first-time contributor)": _visual(APPROVED, association="FIRST_TIME_CONTRIBUTOR"),
    "a contributor without write access": _set(PERMISSION, permission("read")),
    "an author who is no collaborator": _set(PERMISSION, (404, {})),
    "a permission answer of another user ID": _set(PERMISSION, permission(id=STRANGER)),
    "a permission answer of another login": _set(PERMISSION, permission(login="stranger")),
    "a permission answer of a bot": _set(PERMISSION, permission(type="Bot")),
    "a permission answer whose ID is no integer": _set(PERMISSION, permission(id="11")),
    "an association out of form": _visual(APPROVED, association=["MEMBER"]),  # type: ignore[arg-type]
    "a bot that is not the platform's App": _visual(APPROVED, kind="Bot", login="github-actions[bot]"),
    "a login out of form": _visual(APPROVED, login="a/../b"),
    "code changed beside the baselines": _files([*compare_files(), PY]),
    "a large change of code (no unreadable reason for it)": _files(
        [{"status": "modified", "filename": f"src/f{index}.ts", "sha": SHA_A} for index in range(150)]
    ),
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
    "an added file missing at the head": _head_tree({"a.png": ("100644", "blob", SHA_A)}),
    "a removed file that was executable": _reviewed_tree(
        {"a.png": ("100644", "blob", OLD_A), "c.png": ("100755", "blob", SHA_C)}
    ),
    "a symlink turned into a file": _reviewed_tree(
        {"a.png": ("120000", "blob", OLD_A), "c.png": ("100644", "blob", SHA_C)}
    ),
    "a removed file other than the compare named": _both(
        _files(compare_files(REMOVED_OTHER)), _visual(visual.record_body(HEAD, REVIEWED, REMOVED_OTHER, approved=True))
    ),
    "an added file that is no PNG": _set(f"/repos/{REPO}/git/blobs/{SHA_B}", blob(SHA_B, JPEG_BYTES)),
    "a removed file that was no PNG": _set(f"/repos/{REPO}/git/blobs/{SHA_C}", blob(SHA_C, JPEG_BYTES)),
    "a replaced file that was no PNG": _set(f"/repos/{REPO}/git/blobs/{OLD_A}", blob(OLD_A, JPEG_BYTES)),
    "a PNG with a broken checksum": _set(
        f"/repos/{REPO}/git/blobs/{SHA_A}",
        blob(SHA_A, visual.PNG_MAGIC + IHDR + chunk(b"IDAT", b"x", crc=1) + IEND),
    ),
    "a PNG with data after its end": _set(f"/repos/{REPO}/git/blobs/{SHA_A}", blob(SHA_A, PNG_BYTES + b"<script>")),
    "a baseline larger than the bound": _set(
        f"/repos/{REPO}/git/blobs/{SHA_A}",
        (200, {"sha": SHA_A, "encoding": "base64", "content": "", "size": visual.MAX_BLOB_BYTES + 1}),
    ),
}
UNREAD_CASES: dict[str, Change] = {
    "a blob that does not read": _set(f"/repos/{REPO}/git/blobs/{SHA_A}", (500, {})),
    "a removed blob that does not read": _drop(f"/repos/{REPO}/git/blobs/{SHA_C}"),
    "a blob read that raises": _set(f"/repos/{REPO}/git/blobs/{SHA_A}", RuntimeError("boom")),
    "a blob answer of another blob": _set(f"/repos/{REPO}/git/blobs/{SHA_A}", blob(SHA_B)),
    "a blob answer of another size": _set(
        f"/repos/{REPO}/git/blobs/{SHA_A}",
        (200, {"sha": SHA_A, "encoding": "base64", "content": base64.b64encode(PNG_BYTES).decode(), "size": 3}),
    ),
    "a cut tree": _set(f"/repos/{REPO}/git/trees/{HEAD}", tree({"e2e": ("040000", "tree", "c" * 40)}, truncated=True)),
    "a tree that does not read": _set(f"/repos/{REPO}/git/trees/{REVIEWED}", (404, {})),
    "a directory missing from the tree": _set(f"/repos/{REPO}/git/trees/{HEAD}", tree({})),
    "a compare that may be cut": _files([PY] * visual.COMPARE_CAP),
    "too many baselines": _files(
        [
            {"status": "added", "filename": f"{ROOT}/x{index}.png", "sha": SHA_B}
            for index in range(visual.MAX_BASELINES + 1)
        ]
    ),
    "a compare entry without its blob": _files([{"status": "added", "filename": f"{ROOT}/b.png"}]),
    "a head commit time that does not read": _set(f"/repos/{REPO}/commits/{HEAD}", (500, {})),
    "a permission that does not read": _set(PERMISSION, (500, {})),
    "a permission answer out of form": _set(PERMISSION, (200, {"role_name": "write"})),
    "a permission answer without its user": _set(PERMISSION, (200, {"permission": "write"})),
}


@pytest.mark.parametrize("name", sorted(STALE_CASES))
def test_every_other_change_poster_or_review_takes_the_carry_away(name: str) -> None:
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


@pytest.mark.parametrize("association", ["OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR"])
@pytest.mark.parametrize("level", ["admin", "maintain", "write"])
def test_a_person_with_write_access_may_approve(association: str, level: str) -> None:
    answers, comments = scene()
    _visual(APPROVED, association=association)(answers, comments)
    answers[PERMISSION] = permission(level)
    assert guard_cover(answers, comments) == (COVERED, {REVIEWED})
    assert hub_cover(answers, comments) == (COVERED, {REVIEWED})


def test_the_platforms_app_approves_without_a_permission_read() -> None:
    answers, comments = scene()
    _visual(APPROVED, kind="Bot", login="dfx-agent[bot]", association="NONE")(answers, comments)
    del answers[PERMISSION]
    assert guard_cover(answers, comments) == (COVERED, {REVIEWED})
    assert hub_cover(answers, comments) == (COVERED, {REVIEWED})


def test_a_repository_that_is_no_adopter_keeps_the_rule_as_it_was() -> None:
    answers, comments = scene()
    other = {key.replace(REPO, "DFXswiss/api"): value for key, value in answers.items()}
    found = guard._covering_review_heads(
        Api(other), "DFXswiss/api", HEAD, comments, base_sha=BASE, author_id=AUTHOR, guard_user_id=GUARD
    )
    hub_found = asyncio.run(
        hub.covering_review_heads(
            Api(other).aget, "DFXswiss/api", HEAD, comments, base_sha=BASE, author_id=AUTHOR, guard_user_id=GUARD
        )
    )
    assert found == hub_found == STALE


def test_markdown_only_changes_keep_the_markdown_carry_alone() -> None:
    answers, comments = scene()
    _files([MD])(answers, comments)
    assert guard_cover(answers, comments) == (COVERED, set())
    assert hub_cover(answers, comments) == (COVERED, set())


def test_a_new_push_after_the_visual_review_needs_a_new_one() -> None:
    answers, comments = scene()
    newer = (*CHANGES, visual.Change("added", f"{ROOT}/d.png", BAD))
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


def _renamed(answers: dict[str, Any], comments: list[dict[str, Any]], before_mode: str = "100644") -> None:
    moved = (visual.Change("renamed", f"{ROOT}/sub/b.png", SHA_B, f"{ROOT}/c.png"),)
    _files(compare_files(moved))(answers, comments)
    answers |= trees(REVIEWED, {"c.png": (before_mode, "blob", SHA_C)}, "d")
    answers[f"/repos/{REPO}/git/trees/{'c2' * 20}"] = tree({"sub": ("040000", "tree", "5" * 40)})
    answers[f"/repos/{REPO}/git/trees/{'5' * 40}"] = tree({"b.png": ("100644", "blob", SHA_B)})
    comments[2] = comment(3, visual.record_body(HEAD, REVIEWED, moved, approved=True), VISUAL_AT)


def test_a_rename_inside_the_directory_is_carried_and_its_earlier_file_must_be_regular() -> None:
    answers, comments = scene()
    _renamed(answers, comments)
    assert guard_cover(answers, comments) == (COVERED, {REVIEWED})
    assert hub_cover(answers, comments) == (COVERED, {REVIEWED})
    _renamed(answers, comments, before_mode="100755")
    assert guard_cover(answers, comments) == (STALE, set())
    assert hub_cover(answers, comments) == (STALE, set())


# -- the merge, Ready, the approval gate and auto-merge read the same carry -------------------------------------------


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


def gate(answers: dict[str, Any], comments: list[dict[str, Any]]) -> list[str]:
    """The reasons of the approval gate's review judgement (`evaluate_review_gate`), without the thread query, which
    the fake does not answer."""
    _ok, reasons = guard.evaluate_review_gate(
        Api(answers, user=GUARD),
        repo=REPO,
        number=NUMBER,
        head=HEAD,
        base_sha=BASE,
        author_id=AUTHOR,
        comments=comments,
        markdown_only=False,
    )
    return [reason for reason in reasons if reason != "review thread query failed"]


def test_merge_ready_and_auto_merge_count_both_carried_reviews() -> None:
    answers, comments = scene()
    device, found = facts(answers, comments)
    assert (device.review1, device.review2, review_rule.code(device)) == ("ok", "clean", None)
    assert (found.review1, found.review2) == ("clean", "clean")
    assert found.first_head == REVIEWED  # the old review keeps naming the head it reviewed
    assert gate(answers, comments) == []


@pytest.mark.parametrize(
    "name",
    [
        "no visual review",
        "visual review rejected",
        "code changed beside the baselines",
        "a contributor without write access",
    ],
)
def test_merge_ready_and_auto_merge_refuse_without_the_carry(name: str) -> None:
    answers, comments = scene()
    STALE_CASES[name](answers, comments)
    device, found = facts(answers, comments)
    assert review_rule.code(device) == "review_head_mismatch"
    assert (found.review1, found.review2) == ("missing", "missing")
    assert gate(answers, comments) != []


@pytest.mark.parametrize(
    ("kept", "code"),
    [
        ((0, 2), "review2_missing"),  # Review 2 missing: a Review 1 and a visual review are not enough
        ((1, 2), "review1_missing"),  # Review 1 missing: a clean Review 2 and a visual review are not enough
    ],
)
def test_no_carry_without_both_clean_code_reviews(kept: tuple[int, int], code: str) -> None:
    answers, comments = scene()
    comments = [comments[index] for index in kept]
    device, found = facts(answers, comments)
    assert review_rule.code(device) == code
    assert (found.review1, found.review2) != ("clean", "clean")
    assert gate(answers, comments) != []


def test_no_carry_of_a_review_1_with_defects() -> None:
    answers, comments = scene()
    comments[0] = comment(1, body("first-defects", REVIEWED), "2026-12-15T09:00:00Z")
    device, found = facts(answers, comments)
    assert review_rule.code(device) in {"review1_missing", "review_head_mismatch"}
    assert found.review1 != "clean"


def test_no_carry_of_a_review_2_with_defects() -> None:
    answers, comments = scene()
    comments[1] = comment(2, body("second-blocking", REVIEWED), "2026-12-15T09:30:00Z")
    device, found = facts(answers, comments)
    assert review_rule.code(device) == "review2_defects"
    assert found.review2 == "defects"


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


# -- the module's parts, in both copies --------------------------------------------------------------------------------


@pytest.mark.parametrize("module", MODULES)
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
def test_the_paths_of_a_baseline(module: ModuleType, path: object, root: str | None) -> None:
    assert module.baseline_root((ROOT,), path) == root


@pytest.mark.parametrize("module", MODULES)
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
def test_an_adopter_directory_must_be_narrow(module: ModuleType, adopters: dict[str, tuple[str, ...]]) -> None:
    assert not module.roots_valid(adopters)
    assert module.roots_valid({"dfxswiss/app": (ROOT, "e2e/other/__snapshots__")})


@pytest.mark.parametrize("module", MODULES)
def test_the_lists_of_changes(module: ModuleType) -> None:
    assert module.visual_changes(REPO.upper(), compare_files()) == tuple(sorted(changes_in(module)))
    assert module.visual_changes("DFXswiss/api", compare_files()) == module.MIXED
    assert module.roots_of(5) == ()
    assert module.visual_changes(REPO, []) == module.MIXED
    assert module.visual_changes(REPO, "x") == module.INCOMPLETE
    assert module.visual_changes(REPO, ["x"]) == module.INCOMPLETE
    assert module.visual_changes(REPO, ["x", PY]) == module.MIXED  # a readable code change wins
    assert module.visual_changes(REPO, [{"status": 5, "filename": "a"}]) == module.INCOMPLETE
    renamed = {"status": "renamed", "filename": f"{ROOT}/a.png", "sha": SHA_A}
    assert module.visual_changes(REPO, [renamed]) == module.INCOMPLETE
    assert module.visual_changes(REPO, compare_files() + compare_files()[:1]) == module.INCOMPLETE
    upper = {"status": "added", "filename": f"{ROOT}/a.png", "sha": "A" * 40}
    assert module.visual_changes(REPO, [upper]) == module.INCOMPLETE


@pytest.mark.parametrize("module", MODULES)
def test_whole_png_files(module: ModuleType) -> None:
    assert module.png_valid(PNG_BYTES)
    assert not module.png_valid(JPEG_BYTES)
    assert not module.png_valid(PNG_BYTES[:-1])
    assert not module.png_valid(PNG_BYTES + IEND)
    assert not module.png_valid(module.PNG_MAGIC + IDAT + IHDR + IEND)  # IHDR not first
    assert not module.png_valid(module.PNG_MAGIC + chunk(b"IHDR", b"\x00" * 12) + IDAT + IEND)  # IHDR of 12 bytes
    assert not module.png_valid(module.PNG_MAGIC + IHDR + IDAT + chunk(b"IEND", b"x"))  # IEND with data
    assert not module.png_valid(module.PNG_MAGIC + IHDR + IDAT + IDAT)  # no IEND
    assert not module.png_valid(module.PNG_MAGIC + IHDR + struct.pack(">I", 10**6) + b"IDAT" + b"\x00" * 20)


@pytest.mark.parametrize("module", MODULES)
def test_png_blob_answers(module: ModuleType) -> None:
    def answer(raw: bytes = PNG_BYTES, **change: Any) -> dict[str, Any]:
        return {
            "sha": SHA_A,
            "encoding": "base64",
            "content": base64.encodebytes(raw).decode(),
            "size": len(raw),
        } | change

    assert module.is_png(answer(), SHA_A) is True
    assert module.is_png(answer(JPEG_BYTES), SHA_A) is False
    assert module.is_png(answer(content="!!!!"), SHA_A) is None
    assert module.is_png(answer(encoding="utf-8"), SHA_A) is None
    assert module.is_png(answer(size=True), SHA_A) is None
    assert module.is_png(answer(size=-1), SHA_A) is None
    assert module.is_png(answer(content=5), SHA_A) is None
    assert module.is_png(answer(size=module.MAX_BLOB_BYTES + 1), SHA_A) is False
    assert module.is_png("x", SHA_A) is None


@pytest.mark.parametrize("module", MODULES)
def test_the_tree_answers(module: ModuleType) -> None:
    assert module.tree_entries({"tree": []}) is None
    assert module.tree_entries({"truncated": False, "tree": "x"}) is None
    assert module.tree_entries({"truncated": False, "tree": ["x"]}) is None
    assert module.tree_entries({"truncated": False, "tree": [{"path": "a"}]}) is None
    assert module.tree_entries({"truncated": False, "tree": []}) == {}


@pytest.mark.parametrize("module", MODULES)
def test_the_poster_and_permission_answers(module: ModuleType) -> None:
    assert module.poster_check({"user": None}) is None
    assert module.poster_check({"user": {"login": 5}}) is None
    assert module.poster_check({"user": {"login": "x", "type": "User"}, "author_association": "OWNER"}) == "x"
    assert module.may_write("x", "author", AUTHOR) is None
    assert module.may_write({"permission": 5}, "author", AUTHOR) is None
    assert module.may_write({"permission": "write", "user": "x"}, "author", AUTHOR) is None
    assert module.may_write(permission("triage")[1], "author", AUTHOR) is False
    assert module.may_write(permission()[1], "author", AUTHOR) is True
    assert module.may_write(permission()[1], "author", "11") is False
    assert module.may_write(permission()[1], "other", AUTHOR) is False


def _record(**change: Any) -> str:
    text = visual.record_body(HEAD, REVIEWED, CHANGES, approved=True)
    start = text.index("```json\n") + len("```json\n")
    end = text.index("\n```", start)
    record = json.loads(text[start:end]) | change
    return text[:start] + json.dumps(record) + text[end:]


OUT_OF_FORM = [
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
    _record(files=["x"]),
    _record(files=[{"status": "added", "path": "x"}]),
    _record(files=[{"status": "added", "path": "x", "sha": SHA_A, "extra": 1}]),
    _record(files=[{"status": "renamed", "path": "x", "sha": SHA_A}]),
    _record(files=[{"status": "changed", "path": "x", "sha": SHA_A}]),
    _record(files=[{"status": "added", "path": 5, "sha": SHA_A}]),
    _record(files=[{"status": "added", "path": "x", "sha": "short"}]),
    _record(extra=1),
    _record(result=[]),
    _record(result={}),
    _record(files=[{"status": [], "path": "x", "sha": SHA_A}]),
    APPROVED.replace("```json\n{", "```json\n{]"),
]


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize("text", OUT_OF_FORM)
def test_records_out_of_form_are_no_visual_review(module: ModuleType, text: object) -> None:
    assert module.parse_record(text) is None


@pytest.mark.parametrize("module", MODULES)
def test_the_record_reads_back(module: ModuleType) -> None:
    moved = module.Change("renamed", f"{ROOT}/n.png", BAD, f"{ROOT}/o.png")
    text = module.record_body(HEAD, REVIEWED, (*changes_in(module), moved), approved=True)
    record = module.parse_record(text)
    assert record is not None
    assert (record["head"], record["base"], record["result"], record["defects"]) == (HEAD, REVIEWED, "approved", 0)
    assert {"status": "renamed", "path": f"{ROOT}/n.png", "sha": BAD, "previous": f"{ROOT}/o.png"} in record["files"]
    assert text.splitlines()[0] == "Visual review of 4 changed screenshot baselines at aaaaaaaaaaaa: approved."
    rejected = module.record_body(HEAD, REVIEWED, changes_in(module), approved=False, defects=2)
    assert rejected.splitlines()[0].endswith(": rejected.")


@pytest.mark.parametrize("module", MODULES)
def test_the_verdict(module: ModuleType) -> None:
    mine = changes_in(module)
    approved = module.record_body(HEAD, REVIEWED, mine, approved=True)
    good = comment(3, approved, VISUAL_AT)
    args: dict[str, Any] = {"head": HEAD, "base": REVIEWED, "changes": mine}
    run = module.verdict
    assert run([good], author_id=AUTHOR, guard_user_id=GUARD, committed_at=HEAD_AT, **args) == (module.OK, good)
    assert run([good], author_id=AUTHOR, guard_user_id=GUARD, committed_at="x", **args) == (module.MISSING, None)
    assert run([good], author_id=AUTHOR, guard_user_id=GUARD, committed_at=5, **args) == (module.MISSING, None)
    assert run([good], author_id=AUTHOR, guard_user_id=GUARD, committed_at="", **args) == (module.MISSING, None)
    assert run([good], author_id=GUARD, guard_user_id=GUARD, committed_at=HEAD_AT, **args) == (module.MISSING, None)
    naive = comment(3, approved, "2026-12-15T11:00:00")
    assert run([naive], author_id=AUTHOR, guard_user_id=GUARD, committed_at=HEAD_AT, **args)[0] == module.MISSING
    strange_id = comment(3, approved, VISUAL_AT) | {"user": {"id": "11"}}
    assert (
        run([strange_id, "x"], author_id=AUTHOR, guard_user_id=GUARD, committed_at=HEAD_AT, **args)[0] == module.MISSING
    )
    twice = comment(3, module.record_body(HEAD, REVIEWED, (*mine, mine[0]), approved=True), VISUAL_AT)
    assert run([twice], author_id=AUTHOR, guard_user_id=GUARD, committed_at=HEAD_AT, **args)[0] == module.MISMATCH
    older = comment(2, module.record_body(HEAD, REVIEWED, mine, approved=False), "2026-12-15T10:30:00Z")
    found = run([good, older], author_id=AUTHOR, guard_user_id=GUARD, committed_at=HEAD_AT, **args)
    assert found == (module.OK, good)  # an older record never replaces a newer one
    no_id = good | {"id": None}
    assert run([no_id], author_id=AUTHOR, guard_user_id=GUARD, committed_at=HEAD_AT, **args)[0] == module.OK


@pytest.mark.parametrize("module", MODULES)
def test_the_plan_refuses_names_out_of_form(module: ModuleType) -> None:
    def ran(**args: Any) -> str:
        steps = module.cover(REPO, args.get("reviewed", REVIEWED), args.get("head", HEAD), compare_files(), [],
                             author_id=AUTHOR, guard_user_id=GUARD)  # fmt: skip
        try:
            next(steps)
        except StopIteration as done:
            return str(done.value)
        return "read"

    assert ran(reviewed="short") == module.UNAVAILABLE
    assert ran(head="A" * 40) == module.UNAVAILABLE
    assert ran() == "read"


@pytest.mark.parametrize("module", MODULES)
def test_the_whole_plan_in_both_copies(module: ModuleType) -> None:
    answers, comments = scene()
    steps = module.cover(REPO, REVIEWED, HEAD, compare_files(), comments, author_id=AUTHOR, guard_user_id=GUARD)
    assert guard.drive_sync(Api(answers), steps) == module.COVERED


def test_the_hub_driver_takes_a_failed_read_as_no_answer() -> None:
    def plan() -> Any:
        answer = yield "/x"
        return str(answer)

    async def broken(_path: str) -> tuple[int, Any]:
        raise RuntimeError("boom")

    assert asyncio.run(hub.drive(broken, plan())) == "(0, None)"
    assert guard.drive_sync(Api({"/x": RuntimeError("boom")}), plan()) == "(0, None)"


# -- the reviewer's command `agent a38 visual-record` ------------------------------------------------------------------


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def clone(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "app"
    (repo / ROOT).mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    for name in ("a", "c", "k"):
        (repo / ROOT / f"{name}.png").write_bytes(png(name.encode()))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "reviewed")
    return repo, git(repo, "rev-parse", "HEAD")


def head_of(repo: Path) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "head")
    return git(repo, "rev-parse", "HEAD")


def run_cli(repo: Path, reviewed: str, head: str, tmp_path: Path, *extra: str) -> tuple[int, dict[str, Any] | None]:
    parser = argparse.ArgumentParser()
    record_cli.add_visual_parser(parser.add_subparsers())
    args = parser.parse_args(
        ["visual-record", "--repo", str(repo), "--repository", REPO, "--reviewed", reviewed, "--head", head, *extra]
    )
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = args.func(args)
    return code, json.loads(out.getvalue()) if code == 0 else None


def test_the_command_writes_the_evidence_and_the_images(clone: tuple[Path, str], tmp_path: Path) -> None:
    repo, reviewed = clone
    (repo / ROOT / "a.png").write_bytes(png(b"a2"))
    (repo / ROOT / "b.png").write_bytes(png(b"b"))
    (repo / ROOT / "c.png").unlink()
    head = head_of(repo)
    output = tmp_path / "visual.md"
    code, found = run_cli(repo, reviewed, head, tmp_path, "--images", str(tmp_path / "img"), "--result", "approved",
                          "--output", str(output))  # fmt: skip
    assert code == 0
    assert found is not None
    assert [change["status"] for change in found["changes"]] == ["added", "modified", "removed"]
    assert len(found["images"]) == 4  # a (both), b (head), c (reviewed)
    record = visual.parse_record(output.read_text(encoding="utf-8"))
    assert record is not None
    assert (record["head"], record["base"], record["result"]) == (head, reviewed, "approved")
    blobs = {change["path"]: change["sha"] for change in found["changes"]}
    assert blobs[f"{ROOT}/c.png"] == git(repo, "rev-parse", f"{reviewed}:{ROOT}/c.png")
    code, _found = run_cli(repo, reviewed, head, tmp_path, "--result", "rejected", "--output", str(output))
    rejected = visual.parse_record(output.read_text(encoding="utf-8"))
    assert code == 0
    assert rejected is not None
    assert (rejected["result"], rejected["defects"]) == ("rejected", 1)
    assert run_cli(repo, reviewed, head, tmp_path)[0] == 0


def test_the_command_never_lets_one_image_replace_another(clone: tuple[Path, str], tmp_path: Path) -> None:
    """`sub/x.png` and `sub__x.png` once wrote to the same file name; each keeps its own path now."""
    repo, reviewed = clone
    (repo / ROOT / "sub").mkdir()
    (repo / ROOT / "sub" / "x.png").write_bytes(png(b"nested"))
    (repo / ROOT / "sub__x.png").write_bytes(png(b"flat"))
    images = tmp_path / "img"
    code, found = run_cli(repo, reviewed, head_of(repo), tmp_path, "--images", str(images))
    assert code == 0
    assert found is not None
    assert len(set(found["images"])) == len(found["images"]) == 2
    assert (images / ROOT / "sub" / "x.head.png").read_bytes() == png(b"nested")
    assert (images / ROOT / "sub__x.head.png").read_bytes() == png(b"flat")


@pytest.mark.parametrize(
    ("first", "second", "reason"),
    [
        ("Case.png", "case.png", "would be one file where case does not count"),
        ("x.png", "x.head.png/y.png", "would lie below the image"),
        ("x.png", "X.head.png/y.png", "would lie below the image"),
    ],
)
def test_the_command_refuses_images_that_would_still_meet(
    clone: tuple[Path, str], tmp_path: Path, first: str, second: str, reason: str
) -> None:
    """Names that differ only by case are one file on macOS, and an image cannot be the directory of another: the
    command refuses such a range before it writes any image, and without `--images` it is no export problem."""
    repo, reviewed = clone
    for name in (first, second):
        (repo / ROOT / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / ROOT / name).write_bytes(png(name.encode()))
    head = head_of(repo)
    images = tmp_path / "img"
    parser = argparse.ArgumentParser()
    record_cli.add_visual_parser(parser.add_subparsers())
    args = parser.parse_args(["visual-record", "--repo", str(repo), "--repository", REPO, "--reviewed", reviewed,
                              "--head", head, "--images", str(images)])  # fmt: skip
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        assert args.func(args) == 2
    assert reason in err.getvalue()
    assert not images.exists()
    assert run_cli(repo, reviewed, head, tmp_path)[0] == 0


def test_the_command_writes_full_shas_for_names_and_short_shas(clone: tuple[Path, str], tmp_path: Path) -> None:
    repo, reviewed = clone
    (repo / ROOT / "a.png").write_bytes(png(b"a3"))
    head = head_of(repo)
    output = tmp_path / "visual.md"
    code, found = run_cli(repo, reviewed[:8], "HEAD", tmp_path, "--result", "approved", "--output", str(output))
    assert code == 0
    assert found is not None
    assert (found["reviewed"], found["head"]) == (reviewed, head)
    record = visual.parse_record(output.read_text(encoding="utf-8"))
    assert record is not None
    assert (record["base"], record["head"]) == (reviewed, head)
    assert run_cli(repo, reviewed, "no-such-branch", tmp_path)[0] == 2


def test_the_command_renames_inside_the_directory(clone: tuple[Path, str], tmp_path: Path) -> None:
    repo, reviewed = clone
    git(repo, "mv", f"{ROOT}/k.png", f"{ROOT}/m.png")
    code, found = run_cli(repo, reviewed, head_of(repo), tmp_path)
    assert code == 0
    assert found is not None
    assert found["changes"][0]["status"] == "renamed"


@pytest.mark.parametrize(
    "change",
    ["code", "markdown", "not a png", "executable", "symlink", "was executable", "unrelated", "too many"],
)
def test_the_command_refuses_what_the_gates_do_not_carry(clone: tuple[Path, str], tmp_path: Path, change: str) -> None:
    repo, reviewed = clone
    if change == "code":
        (repo / "app.ts").write_text("x")
    elif change == "markdown":
        (repo / "README.md").write_text("x")
    elif change == "not a png":
        (repo / ROOT / "a.png").write_bytes(JPEG_BYTES)
    elif change == "executable":
        git(repo, "update-index", "--chmod=+x", f"{ROOT}/a.png")
        git(repo, "commit", "-qm", "x")
    elif change == "symlink":
        (repo / ROOT / "s.png").symlink_to("a.png")
    elif change == "was executable":
        git(repo, "update-index", "--chmod=+x", f"{ROOT}/c.png")
        git(repo, "commit", "-qm", "x")
        reviewed = git(repo, "rev-parse", "HEAD")
        (repo / ROOT / "c.png").unlink()
    elif change == "unrelated":
        git(repo, "checkout", "-q", "--orphan", "other")
        (repo / ROOT / "z.png").write_bytes(PNG_BYTES)
    else:
        for index in range(visual.MAX_BASELINES + 1):
            (repo / ROOT / f"x{index}.png").write_bytes(png(f"x{index}".encode()))
    head = head_of(repo) if change not in {"executable"} else git(repo, "rev-parse", "HEAD")
    assert run_cli(repo, reviewed, head, tmp_path)[0] == 2


def test_the_command_refuses_a_baseline_larger_than_the_gates_read(
    clone: tuple[Path, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, reviewed = clone
    (repo / ROOT / "a.png").write_bytes(png(b"a large one"))
    head = head_of(repo)
    monkeypatch.setattr(visual, "MAX_BLOB_BYTES", len(png(b"a")) + 1)
    assert run_cli(repo, reviewed, head, tmp_path)[0] == 2


def test_a_record_with_unhashable_values_is_no_review_and_raises_nothing() -> None:
    """One such comment of the author must not block every later valid approval: it counts as no visual review."""
    answers, comments = scene()
    comments.append(comment(5, _record(result=[]), "2026-12-15T12:00:00Z"))
    assert guard_cover(answers, comments) == (COVERED, {REVIEWED})
    assert hub_cover(answers, comments) == (COVERED, {REVIEWED})


def test_a_visual_review_with_crlf_line_ends_counts() -> None:
    """A comment posted through GitHub's web form is stored with CRLF; the record still counts (Review 2 of #1525)."""
    answers, comments = scene()
    comments[2] = comment(3, APPROVED.replace("\n", "\r\n"), VISUAL_AT)
    assert guard_cover(answers, comments) == (COVERED, {REVIEWED})
    assert hub_cover(answers, comments) == (COVERED, {REVIEWED})
    for module in MODULES:
        assert module.parse_record(APPROVED.replace("\n", "\r\n")) is not None


def test_the_largest_blob_answer_fits_every_reader() -> None:
    """A baseline of `MAX_BLOB_BYTES` reads in the hub too: GitHub's blob answer (base64 with a line break every 60
    characters, in JSON) stays under the hub's answer cap, the smallest of the readers (Review 2 of #1525)."""
    from agent_hub.pulls import github_app  # noqa: PLC0415

    encoded = base64.b64encode(b"\x00" * visual.MAX_BLOB_BYTES).decode()
    content = "".join(encoded[at : at + 60] + "\n" for at in range(0, len(encoded), 60))  # GitHub's lines
    envelope = {"sha": SHA_A, "node_id": "x" * 64, "size": visual.MAX_BLOB_BYTES, "url": "u" * 200}
    answer = json.dumps(envelope | {"encoding": "base64", "content": content}).encode()
    assert len(answer) < github_app.MAX_BODY_BYTES
    assert visual_copy.MAX_BLOB_BYTES == visual.MAX_BLOB_BYTES


def test_the_hub_reads_a_blob_without_keeping_it() -> None:
    """No file content stays in the reader's ETag cache (E-67, Review 2 of #1525); every other answer is kept."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415

    class App:
        def __init__(self) -> None:
            self.kept: list[tuple[str, bool]] = []

        async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> Any:
            self.kept.append((path, keep))
            return type("Answer", (), {"data": {"path": path}})()

    app = App()
    read = hubfacts.AppRead(app, lambda: datetime.now(UTC))  # type: ignore[arg-type]
    assert asyncio.run(read.get(f"/repos/{REPO}/git/blobs/{SHA_A}")) == {"path": f"/repos/{REPO}/git/blobs/{SHA_A}"}
    asyncio.run(read.get(f"/repos/{REPO}/git/trees/{HEAD}"))
    assert app.kept == [(f"/repos/{REPO}/git/blobs/{SHA_A}", False), (f"/repos/{REPO}/git/trees/{HEAD}", True)]


def test_a_later_build_of_the_hub_reads_no_blob_again() -> None:
    """The hub reads blobs without their ETag, so it keeps the verdict per blob SHA and reads each once (Review 1 of
    #1843); the guard, which keeps no verdict, reads them every time."""
    answers, comments = scene()
    blobs = [path for path in answers if "/git/blobs/" in path]
    seen: list[str] = []
    api = Api(answers)

    async def counting(path: str) -> tuple[int, Any]:
        seen.append(path)
        return await api.aget(path)

    for _ in range(2):
        found = asyncio.run(
            hub.covering_review_heads(
                counting, REPO, HEAD, comments, base_sha=BASE, author_id=AUTHOR, guard_user_id=GUARD
            )
        )
        assert found == COVERED
    read = [path for path in seen if "/git/blobs/" in path]
    assert sorted(read) == sorted(blobs)  # every blob once, over two builds
    assert len(hub.VERDICTS) == len(blobs)
    assert all(key.startswith("dfxswiss/app@") for key in hub.VERDICTS)


def test_an_unreadable_blob_leaves_no_verdict() -> None:
    answers, comments = scene()
    UNREAD_CASES["a blob that does not read"](answers, comments)
    assert hub_cover(answers, comments) == (UNREAD, set())
    assert f"dfxswiss/app@{SHA_A}" not in hub.VERDICTS


@pytest.mark.parametrize("module", MODULES)
def test_both_copies_take_a_verdict_map(module: ModuleType) -> None:
    """Each copy of `cover` stores a readable verdict, reads no blob for a known one, and stores none for a blob that
    does not read."""
    answers, comments = scene()
    verdicts: dict[str, bool] = {}

    def run(found: dict[str, Any]) -> str:
        steps = module.cover(
            REPO, REVIEWED, HEAD, compare_files(), comments, author_id=AUTHOR, guard_user_id=GUARD, verdicts=verdicts
        )
        return str(guard.drive_sync(Api(found), steps))

    assert run(answers) == module.COVERED
    assert verdicts == dict.fromkeys((f"dfxswiss/app@{sha}" for sha in (SHA_A, SHA_B, SHA_C, OLD_A)), True)
    no_blobs = {path: answer for path, answer in answers.items() if "/git/blobs/" not in path}
    assert run(no_blobs) == module.COVERED  # every verdict known: no blob read at all
    verdicts.clear()
    assert run(no_blobs) == module.UNAVAILABLE
    assert verdicts == {}


def test_the_verdicts_stay_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub, "VERDICTS_MAX", 2)
    verdicts = hub.Verdicts()
    for key in ("a", "b", "c"):
        verdicts[key] = True
    verdicts["b"] = False
    assert list(verdicts.items()) == [("c", True), ("b", False)]


def test_the_git_entries_of_copies_and_type_changes() -> None:
    copied = f":100644 100644 {SHA_A} {SHA_A} C100\0{ROOT}/a.png\0{ROOT}/d.png\0"
    typed = f":100644 120000 {SHA_A} {SHA_B} T\0{ROOT}/e.png\0"
    raw = (copied + typed).encode()
    found = record_cli.entries_of(raw)
    assert [entry["status"] for entry in found] == ["copied", "changed"]
    assert found[0]["previous_filename"] == f"{ROOT}/a.png"
