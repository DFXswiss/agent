"""U-RUN-contexts (no workspace): what a restore tells the session and the hub when a checkpoint holds no workspace -
the hub stores no copies of code (rule E-67, ADR-072 addendum 2026-12-12): the checkout to make, an unpushed commit to
push first, what git did not hold and is lost, the bounded note, and the audit detail for a hub with and without
`contexts.api` 2."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from agent_runner.contexts import archive, restore
from agent_runner.contexts.gitpart import Reference, Unsaved
from agent_runner.contexts.restore import Restored

from .kit import context_json

COMMIT, HEAD = "a" * 40, "b" * 40
REPO = Reference("repos/o/r", "o/r", "main", COMMIT)
TS = "2026-12-12T12:00:00.000Z"


def context(**changes: object) -> archive.Context:
    found = archive.parse_context(json.dumps(context_json(workspace="none", workspace_files=0)).encode())
    return replace(found, **changes)  # type: ignore[arg-type]


def restored(**changes: object) -> Restored:
    return Restored(object_id="o", context=context(**changes), manifest={"ts": TS, "author": "d", "session": "s"})


def test_the_note_names_each_checkout_and_an_unpushed_commit() -> None:
    at_commit = replace(REPO, dir="repos/o/s", repo="o/s", branch=None)
    unpushed = replace(REPO, dir="repos/o/t", repo="o/t", branch="feature", head=HEAD)
    text = restore.references_text(context(references=(REPO, at_commit, unpushed), unsaved=Unsaved()))
    assert text == (
        " Check out your code from git before you continue:"
        f" repos/o/r: github.checkout of o/r ref main (it held {COMMIT} at the checkpoint);"
        f" repos/o/s: github.checkout of o/s at {COMMIT};"
        f" repos/o/t: first github.push of {HEAD} to feature - you made that commit with github.commit but never pushed"
        f" it, GitHub keeps it only for a while -, then github.checkout of o/t ref feature (the last pushed commit was"
        f" {COMMIT})."
        " Git held all of your work at the checkpoint."
    )
    without_branch = restore.references_text(context(references=(replace(REPO, branch=None, head=HEAD),)))
    assert f"first github.push of {HEAD} to its branch" in without_branch
    # no repository: said, never left out; and an older archive (a workspace) gets none of it
    assert restore.references_text(context(unsaved=Unsaved())) == (
        " The session had checked out no repository through the platform. Git held all of your work at the checkpoint."
    )
    older = replace(context(), workspace="included")
    assert restore.references_text(older) == ""


def test_the_note_names_what_git_did_not_hold() -> None:
    assert "could not be counted" in restore.unsaved_text(None)
    assert restore.unsaved_text(Unsaved()) == " Git held all of your work at the checkpoint."
    one = restore.unsaved_text(Unsaved(changed=1, paths=("repos/o/r/a.py",)))
    assert one == (
        " Lost because git did not hold them (never committed and pushed): 1 changed or new file in repositories"
        " - repos/o/r/a.py; redo what you still need."
    )
    unread = restore.unsaved_text(Unsaved(unread=1, paths=("repos/o/r/pipe",)))
    assert f"1 entry that could not be read ({restore.UNREAD_KINDS}) - repos/o/r/pipe;" in unread
    two = restore.unsaved_text(Unsaved(unread=2))
    assert f"2 entries that could not be read ({restore.UNREAD_KINDS}); redo what you still need." in two
    many = restore.unsaved_text(Unsaved(changed=2, deleted=3, outside=60, paths=("a", "b")))
    assert "2 changed or new files in repositories, 3 deleted files in repositories, 60 files outside" in many
    assert "- a, b and 63 more;" in many


def test_a_long_list_of_unsaved_paths_is_shortened_first_and_the_checkouts_stay() -> None:
    paths = tuple(f"notes/{'x' * 90}-{index:03d}.md" for index in range(50))
    many = restored(references=(REPO,), unsaved=Unsaved(outside=500, paths=paths))
    line = restore.restored_line(many, where="other_device", stale=False)
    note = restore.fit_note(line, many)
    assert len(note) <= restore.NOTE_MAX
    assert f"github.checkout of o/r ref main (it held {COMMIT} at the checkpoint)" in note
    assert "500 files outside repositories" in note
    assert paths[0] in note
    assert paths[10] not in note  # ten paths stay, the count names the rest
    tiny = restore.fit_note(line, many, max_length=len(line) + 400)
    assert paths[0] not in tiny  # no path at all fits, the counts stay
    assert "500 files outside repositories; redo what you still need." in tiny
    cut = restore.fit_note(line, many, max_length=len(line) + 40)
    assert cut.endswith(" ... (the rest of this note was cut).")  # only a bound no real note has
    assert len(cut) <= len(line) + 40


def test_thirty_repositories_fit_the_note_or_are_named_in_the_references_file() -> None:
    """Review 1 of #1042 at 039410c8: above about a dozen repositories the note cut the checkouts, the pushes and the
    loss and claimed the task's pull requests named the branches - often false. Now the loss comes first, then every
    repository in a short form; when even that does not fit, the note names `restore-references.txt`, which the
    restore writes into the workspace with every repository (`references_file_text`). Never a cut statement."""
    repos = tuple(
        Reference(
            f"repos/example-org/svc-{index:02d}",
            f"example-org/svc-{index:02d}",
            None if index % 5 == 0 else f"feature/x-{index:02d}",
            f"{index:040x}",
            f"{index + 100:040x}" if index % 3 == 0 else None,
        )
        for index in range(30)
    )
    paths = tuple(f"notes/{index:03d}.md" for index in range(20))
    many = restored(references=repos, unsaved=Unsaved(changed=4, outside=20, paths=paths), referenced=True)
    line = restore.restored_line(many, where="other_device", stale=False)
    assert len(line + restore.pending_text(many)) > restore.NOTE_MAX  # the full note does not fit
    note = restore.fit_note(line, many)
    assert len(note) <= restore.NOTE_MAX
    assert note.index("Lost because git did not hold them") < note.index("Check out your code")
    assert "4 changed or new files in repositories, 20 files outside repositories" in note
    for repo in repos:  # every repository in the short form, its ref and a push to make first
        ref = f"ref {repo.branch}" if repo.branch else f"at {repo.commit}"
        assert f"{repo.dir}: {repo.repo} {ref}" in note
        assert (f"first github.push of {repo.head}" in note) == (repo.head is not None)
    assert "cut" not in note
    assert "pull requests name" not in note
    # tighter: the note names the file instead, with every repository in it
    named = restore.fit_note(line, many, max_length=2000)
    assert len(named) <= 2000
    assert "restore-references.txt in your workspace lists all 30 repositories" in named
    assert "20 files outside repositories" in named
    text = restore.references_file_text(many.context)
    assert all(restore._reference_text(repo) in text for repo in repos)
    assert text.count("\n- ") == 30
    # bundles and rebuildable directories by their count in a long note
    counted = replace(many, context=replace(many.context, bundles=("bundles/o/r",)), dropped=("a/node_modules",))
    with_counts = restore.fit_note(line, counted, max_length=2000)
    assert "did not keep 1 git bundles" in with_counts
    assert "1 dependency and cache directories were not kept" in with_counts
    # a reference without the file (no git.json v2) never names the file: the rest is cut, and says so
    unnamed = restore.fit_note(line, replace(many, context=replace(many.context, referenced=False)), max_length=2000)
    assert "restore-references.txt" not in unnamed
    assert unnamed.endswith(" ... (the rest of this note was cut).")
    # a bound below even the file form (no real note has one): cut, and the note says so
    tiny = restore.fit_note(line, many, max_length=len(line) + 60)
    assert len(tiny) <= len(line) + 60
    assert tiny.endswith(" ... (the rest of this note was cut).")


def test_the_restored_sentence_of_a_checkpoint_without_workspace() -> None:
    clean = restored(references=(REPO,), unsaved=Unsaved())
    line = restore.restored_line(clean, where="same_vm", stale=False)
    assert f"; {restore.GIT_TEXT}." in line
    golden = restore.restored_line(clean, where="golden", stale=False)
    assert "carried over" not in golden
    assert f"paused); {restore.GIT_TEXT}." in golden
    assert restore.workspace_text(clean.context) == restore.GIT_TEXT


@pytest.mark.parametrize(
    ("desired", "unsaved", "expected"),
    [
        (None, Unsaved(), {"workspace": "full"}),
        ({"contexts": {"api": 1}}, Unsaved(outside=1), {"workspace": "partial"}),
        ({"contexts": {"api": 2}}, Unsaved(), {"workspace": "git", "unsaved": 0}),
        ({"contexts": {"api": 2}}, Unsaved(outside=2, deleted=1), {"workspace": "git_unsaved", "unsaved": 3}),
        ({"contexts": {"api": 3}}, None, {"workspace": "git_unsaved", "unsaved": None}),
        ({"contexts": {"api": True}}, None, {"workspace": "partial"}),
        ({"contexts": []}, None, {"workspace": "partial"}),
    ],
)
def test_the_audit_names_the_outcome_a_hub_knows(
    desired: dict[str, object] | None, unsaved: Unsaved | None, expected: dict[str, object]
) -> None:
    detail = restore.audit_detail(restored(unsaved=unsaved), object_id="o", stale=True, desired=desired)
    assert detail == {"object_id": "o", "stale": True, **expected}


def test_the_audit_of_a_checkpoint_sealed_before_is_unchanged() -> None:
    older = Restored(object_id="o", context=replace(context(), workspace="included"), manifest={})
    assert restore.audit_detail(older, object_id="o", stale=False, desired={"contexts": {"api": 2}}) == {
        "object_id": "o",
        "workspace": "full",
        "stale": False,
    }
    assert restore.knows_git_states({"contexts": {"api": 2}})
    assert not restore.knows_git_states({"contexts": {"api": "2"}})
    assert not restore.knows_git_states(None)


def test_the_checkpoint_states_without_workspace() -> None:
    assert archive.git_state(Unsaved()) == "git"
    assert archive.git_state(Unsaved(changed=1)) == "git_unsaved"
    assert archive.git_state(None) == "git_unsaved"
    assert context(unsaved=Unsaved()).workspace_state == "git"
    assert context().workspace_state == "git_unsaved"  # not counted
