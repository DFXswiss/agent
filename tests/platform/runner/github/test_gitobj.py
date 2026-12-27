"""U-RUN-github: git object SHA-1s computed without git (03-api.md section 9 `github.commit`, ADR-015) against values
the git binary produced for the same content: empty file, text, binary data, an executable, nested trees, the git
sort order of trees (`a-b` before `a/`), deletions down to the empty tree, and listings of the Git Data API."""

from __future__ import annotations

import io

import pytest

from agent_runner.github import gitobj

EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
HELLO = "ce013625030ba8dba906f756967f9e9ca394464a"
BINARY = b"\x00\x01\x02\xff\xfe binary\x00"
BINARY_SHA = "0c2906cbe11feab1d5f6984f521044058d0c9871"
FILES = {
    "empty": (gitobj.FILE_MODE, EMPTY_BLOB),
    "hello": (gitobj.FILE_MODE, HELLO),
    "bin.dat": (gitobj.FILE_MODE, BINARY_SHA),
    "run.sh": (gitobj.EXEC_MODE, "f5bdd214e01603ecd6c83be9f66d88579c588ec6"),
    "a/b/c.txt": (gitobj.FILE_MODE, "4cdb2265d30204be5463b38174b2e8e717982405"),
    "a/z.txt": (gitobj.FILE_MODE, "587be6b4c3f93f93c489c0111bba5596147a26cb"),
    "a-b/q": (gitobj.FILE_MODE, "bca70f35318f31dd1d1d1d2d2e64c19b880899ff"),
}
ROOT_TREE = "8a365431b0ba2e441b44f4883549a70aa376be07"


def test_blob_shas_match_git() -> None:
    assert gitobj.blob_sha(b"") == EMPTY_BLOB
    assert gitobj.blob_sha(b"hello\n") == HELLO
    assert gitobj.blob_sha(BINARY) == BINARY_SHA
    assert gitobj.blob_sha(b"deep\n") == FILES["a/b/c.txt"][1]
    assert gitobj.blob_sha(b"run\n") == FILES["run.sh"][1]


def test_blob_sha_of_a_stream_reads_in_chunks() -> None:
    data = bytes(range(256)) * 1000
    assert gitobj.blob_sha_stream(io.BytesIO(data), len(data), chunk=4096) == gitobj.blob_sha(data)
    with pytest.raises(ValueError, match="size"):
        gitobj.blob_sha_stream(io.BytesIO(b"short"), 9)


def test_tree_shas_match_git_including_nested_trees_and_the_sort_order() -> None:
    assert gitobj.tree_sha([]) == gitobj.EMPTY_TREE == "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    assert gitobj.build_tree(FILES) == ROOT_TREE
    trees = gitobj.trees(FILES)
    assert trees["a"] == "870941e54c71027eaf467f8379f98f33f0239a3e"
    assert trees["a/b"] == "7b0c5d2afa30e0b524990e5c6f6a5bc4dd63a09a"
    assert trees["a-b"] == "7cafae9f1b71ea42ad1c9db8ef5969f9b4a9f11a"
    assert trees[""] == ROOT_TREE


def test_deletions_drop_empty_trees() -> None:
    files = dict(FILES)
    del files["a/z.txt"]
    assert gitobj.build_tree(files) == "ae234fa5c3171d5445d82b695c0ec10142e5f948"
    del files["a/b/c.txt"]
    assert gitobj.build_tree(files) == "d19285ed0579ff5f27b93d06a779a2142f39a9f5"
    assert gitobj.build_tree({}) == gitobj.EMPTY_TREE


def test_symlinks_and_submodules_are_leaf_entries() -> None:
    files = {
        "link": (gitobj.LINK_MODE, gitobj.blob_sha(b"hello")),
        "sub": (gitobj.SUBMODULE_MODE, "1" * 40),
    }
    raw = b"120000 link\x00" + bytes.fromhex(gitobj.blob_sha(b"hello")) + b"160000 sub\x00" + bytes.fromhex("1" * 40)
    assert gitobj.build_tree(files) == gitobj.object_sha("tree", raw)


def test_build_refuses_a_path_that_is_file_and_directory() -> None:
    with pytest.raises(ValueError, match="conflict"):
        gitobj.build_tree({"a": (gitobj.FILE_MODE, HELLO), "a/b": (gitobj.FILE_MODE, HELLO)})
    with pytest.raises(ValueError, match="conflict"):
        gitobj.build_tree({"a/b": (gitobj.FILE_MODE, HELLO), "a": (gitobj.FILE_MODE, HELLO)})
    with pytest.raises(ValueError, match="mode"):
        gitobj.build_tree({"a": ("100600", HELLO)})


def test_flatten_reads_a_recursive_tree_listing() -> None:
    listing = [
        {"path": "a", "mode": "040000", "type": "tree", "sha": "870941e54c71027eaf467f8379f98f33f0239a3e"},
        {"path": "a/z.txt", "mode": "100644", "type": "blob", "sha": FILES["a/z.txt"][1], "size": 2},
        {"path": "run.sh", "mode": "100755", "type": "blob", "sha": FILES["run.sh"][1]},
        {"path": "link", "mode": "120000", "type": "blob", "sha": HELLO},
        {"path": "sub", "mode": "160000", "type": "commit", "sha": "1" * 40},
    ]
    assert gitobj.flatten(listing) == {
        "a/z.txt": (gitobj.FILE_MODE, FILES["a/z.txt"][1]),
        "run.sh": (gitobj.EXEC_MODE, FILES["run.sh"][1]),
        "link": (gitobj.LINK_MODE, HELLO),
        "sub": (gitobj.SUBMODULE_MODE, "1" * 40),
    }


@pytest.mark.parametrize(
    "item",
    [
        "x",
        {"path": "a", "mode": "100644", "type": "blob", "sha": "XYZ"},
        {"path": "a", "mode": "100600", "type": "blob", "sha": HELLO},
        {"path": "a", "mode": "100644", "type": "tag", "sha": HELLO},
        {"path": "a", "mode": "160000", "type": "blob", "sha": HELLO},
        {"path": "a", "mode": "100644", "type": "commit", "sha": HELLO},
        {"path": "/abs", "mode": "100644", "type": "blob", "sha": HELLO},
        {"path": "a/../b", "mode": "100644", "type": "blob", "sha": HELLO},
        {"path": 5, "mode": "100644", "type": "blob", "sha": HELLO},
        {"path": "a", "mode": "100600", "sha": HELLO},  # an unknown mode and no type (review 2 of #2342)
        {"path": "a", "mode": "100600", "type": None, "sha": HELLO},  # an unknown mode and a null type
        {"path": "a", "mode": "777777", "type": "tree", "sha": HELLO},  # an unknown mode with a type
        {"path": "a", "type": "blob", "sha": HELLO},  # no mode
        {"path": "a", "mode": "100644", "sha": HELLO},  # a known mode without its type
        {"path": "a", "mode": "100644", "type": None, "sha": HELLO},  # a known mode with a null type
        {"path": "a", "mode": "40000", "sha": HELLO},  # a tree mode without its type
        {"path": "a", "mode": "040000", "type": "blob", "sha": HELLO},  # a tree mode with the type of a file
        {"path": "a", "mode": "120000", "type": "tree", "sha": HELLO},  # a link mode with the type of a tree
        {"path": "a", "mode": "100644", "type": 5, "sha": HELLO},  # a type that is no string
        {"path": "a", "mode": 100644, "type": "blob", "sha": HELLO},  # a mode that is no string
        {"path": "a", "mode": "100644", "type": "blob"},  # no ID
        {"path": "a", "mode": "100644", "type": "blob", "sha": None},  # a null ID
    ],
)
def test_flatten_refuses_entries_outside_the_git_format(item: object) -> None:
    with pytest.raises(ValueError, match="tree"):
        gitobj.flatten([item])


def test_flatten_takes_both_listed_tree_modes() -> None:
    """GitHub lists a subtree as `040000`, git writes `40000`: both with the type `tree`, neither as a leaf."""
    listing = [
        {"path": "a", "mode": gitobj.LISTED_TREE_MODE, "type": "tree", "sha": HELLO},
        {"path": "b", "mode": gitobj.TREE_MODE, "type": "tree", "sha": HELLO},
    ]
    assert gitobj.flatten(listing) == {}


def test_flatten_refuses_duplicate_paths() -> None:
    entry = {"path": "a", "mode": "100644", "type": "blob", "sha": HELLO}
    with pytest.raises(ValueError, match="duplicate"):
        gitobj.flatten([entry, entry])


A_TREE, A_B_TREE, AB_TREE = (
    "870941e54c71027eaf467f8379f98f33f0239a3e",
    "7b0c5d2afa30e0b524990e5c6f6a5bc4dd63a09a",
    "7cafae9f1b71ea42ad1c9db8ef5969f9b4a9f11a",
)
LISTING = [
    *({"path": path, "mode": mode, "type": "blob", "sha": sha} for path, (mode, sha) in FILES.items()),
    {"path": "a", "mode": "040000", "type": "tree", "sha": A_TREE},
    {"path": "a/b", "mode": "040000", "type": "tree", "sha": A_B_TREE},
    {"path": "a-b", "mode": "040000", "type": "tree", "sha": AB_TREE},
]
EMPTY_SUBTREE = {"path": "e", "mode": "040000", "type": "tree", "sha": gitobj.EMPTY_TREE}


def test_listing_root_is_the_tree_the_listed_entries_make() -> None:
    """Review 2 of #2313: the root of a recursive listing from its entries as listed is git's root for `FILES`; a
    listed subtree without entries stays in it, which `build_tree` of the leaves leaves out."""
    assert gitobj.listing_root(LISTING, gitobj.SHA1) == ROOT_TREE
    root = [(mode, path, sha) for path, (mode, sha) in FILES.items() if "/" not in path]
    root += [(gitobj.TREE_MODE, "a", A_TREE), (gitobj.TREE_MODE, "a-b", AB_TREE)]
    assert gitobj.tree_sha(root) == ROOT_TREE
    kept = gitobj.tree_sha([*root, (gitobj.TREE_MODE, "e", gitobj.EMPTY_TREE)])
    assert gitobj.listing_root([*LISTING, EMPTY_SUBTREE], gitobj.SHA1) == kept != ROOT_TREE


@pytest.mark.parametrize(
    ("listing", "reason"),
    [
        ([*LISTING[:-3], {**LISTING[-3], "sha": "1" * 40}, *LISTING[-2:]], "subtree"),  # a subtree of another ID
        ([*LISTING, {**EMPTY_SUBTREE, "sha": A_TREE}], "subtree"),  # a subtree without entries that is not empty
        ([*LISTING[:-2], LISTING[-1]], "outside"),  # `a/b/c.txt` without its tree `a/b`
        ([*LISTING, {**EMPTY_SUBTREE, "path": "hello"}], "duplicate"),  # a path that is a file and a tree
        ([*LISTING, LISTING[-1]], "duplicate"),  # a tree listed twice
    ],
)
def test_listing_root_refuses_a_listing_that_makes_no_consistent_tree(listing: list[object], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        gitobj.listing_root(listing, gitobj.SHA1)


@pytest.mark.parametrize("typed", [{}, {"type": None}])
def test_listing_root_refuses_a_subtree_without_its_type_whose_entries_are_left_out(typed: dict[str, None]) -> None:
    """Review 2 of #2342: the nonempty subtree `a` in git's mode `40000` without the type `tree` and without its entries
    names the root of `FILES` as a leaf would; it is refused, never taken as a complete listing of that root."""
    kept = [item for item in LISTING if item["path"] != "a" and not item["path"].startswith("a/")]
    root = [(mode, path, sha) for path, (mode, sha) in FILES.items() if "/" not in path]
    assert gitobj.tree_sha([*root, ("40000", "a", A_TREE), (gitobj.TREE_MODE, "a-b", AB_TREE)]) == ROOT_TREE
    with pytest.raises(ValueError, match="tree entry type"):
        gitobj.listing_root([*kept, {"path": "a", "mode": "40000", "sha": A_TREE, **typed}], gitobj.SHA1)


# -- SHA-256 repositories (`git init --object-format=sha256`; the values are git's for the same content) -----------

HELLO_256 = "2cf8d83d9ee29543b34a87727421fdecb7e3f3a183d337639025de576db9ebb4"
FILES_256 = {
    "empty": (gitobj.FILE_MODE, "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813"),
    "hello": (gitobj.FILE_MODE, HELLO_256),
    "run.sh": (gitobj.EXEC_MODE, "858b48861f11fffc7d2a08838d60dee64e644ad2f1bf48cb616a67e1fd89a762"),
    "a/b/c.txt": (gitobj.FILE_MODE, "80bc5f66234ecff7e2f7915f852388bf3e2f0f952995b40dcd5a074cfdc030bd"),
    "a-b/q": (gitobj.FILE_MODE, "0b3131207073aeabcc6ae5b5d57a4875e562bf4ef3b757adb6b75defb2ec9df1"),
}
ROOT_TREE_256 = "862710d6c74a368f7db5b91800c468c59354decc7b7ed36d87e05a030bd4dce2"


def test_sha256_blobs_and_trees_match_git() -> None:
    sha256 = gitobj.SHA256
    assert gitobj.blob_sha(b"", sha256) == FILES_256["empty"][1]
    assert gitobj.blob_sha(b"hello\n", sha256) == HELLO_256
    assert gitobj.blob_sha(b"run\n", sha256) == FILES_256["run.sh"][1]
    assert gitobj.blob_sha(b"deep\n", sha256) == FILES_256["a/b/c.txt"][1]
    assert gitobj.blob_sha(b"q\n", sha256) == FILES_256["a-b/q"][1]
    assert gitobj.blob_sha_stream(io.BytesIO(b"hello\n"), 6, chunk=2, fmt=sha256) == HELLO_256
    assert gitobj.build_tree(FILES_256, sha256) == ROOT_TREE_256
    # the empty tree of each format, as `git hash-object -t tree /dev/null` names it
    assert gitobj.build_tree({}, sha256) == gitobj.EMPTY_TREES[sha256]
    assert gitobj.build_tree({}) == gitobj.EMPTY_TREE == "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    assert gitobj.EMPTY_TREES[sha256] == "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321"
    # the SHA-1 values stay as they were
    assert gitobj.blob_sha(b"hello\n") == gitobj.blob_sha(b"hello\n", gitobj.SHA1) == HELLO


@pytest.mark.parametrize(("oid", "fmt"), [("a" * 40, gitobj.SHA1), ("0" * 64, gitobj.SHA256), (HELLO_256, "sha256")])
def test_a_full_object_id_names_its_format(oid: str, fmt: str) -> None:
    assert gitobj.OID_RE.fullmatch(oid) is not None
    assert gitobj.object_format(oid) == fmt


@pytest.mark.parametrize("oid", ["a" * 39, "a" * 41, "a" * 63, "a" * 65, "A" * 40, "A" * 64, "g" * 40, "", None, 40])
def test_anything_else_is_no_object_id(oid: object) -> None:
    assert not isinstance(oid, str) or gitobj.OID_RE.fullmatch(oid) is None
    with pytest.raises(ValueError, match="object id"):
        gitobj.object_format(oid)


def test_an_unknown_format_and_mixed_formats_are_refused() -> None:
    with pytest.raises(ValueError, match="object format"):
        gitobj.hasher("md5")
    with pytest.raises(ValueError, match="another format"):
        gitobj.build_tree({"a": (gitobj.FILE_MODE, HELLO)}, gitobj.SHA256)
    with pytest.raises(ValueError, match="another format"):
        gitobj.build_tree({"a": (gitobj.FILE_MODE, HELLO_256)})


def test_flatten_reads_a_listing_of_a_sha256_repository() -> None:
    listing = [{"path": "hello", "mode": "100644", "type": "blob", "sha": HELLO_256}]
    assert gitobj.flatten(listing) == {"hello": (gitobj.FILE_MODE, HELLO_256)}
    with pytest.raises(ValueError, match="tree sha"):
        gitobj.flatten([{**listing[0], "sha": HELLO_256[:63]}])
    # with the repository's format, an entry of the other format is refused (and SHA-1 stays SHA-1)
    assert gitobj.flatten(listing, gitobj.SHA256) == {"hello": (gitobj.FILE_MODE, HELLO_256)}
    with pytest.raises(ValueError, match="another object format"):
        gitobj.flatten(listing, gitobj.SHA1)
    with pytest.raises(ValueError, match="another object format"):
        gitobj.flatten([{**listing[0], "sha": HELLO}], gitobj.SHA256)


@pytest.mark.parametrize("fmt", [gitobj.SHA1, gitobj.SHA256])
def test_the_entries_of_a_tree_are_the_ones_it_was_made_of(fmt: str) -> None:
    blob = gitobj.blob_sha(b"x\n", fmt)
    entries = [(gitobj.TREE_MODE, "dir", gitobj.EMPTY_TREES[fmt]), (gitobj.EXEC_MODE, "dir.txt", blob)]
    content = gitobj.tree_content(entries, fmt)
    assert sorted(gitobj.tree_entries(content, fmt)) == sorted(entries)
    assert gitobj.tree_entries(b"", fmt) == []


@pytest.mark.parametrize(
    "content",
    [
        b"100644 a",
        b"100644 a\0" + b"x" * 19,
        b"100600 a\0" + b"x" * 20,
        b"100644 a/b\0" + b"x" * 20,
        b"100644 ..\0" + b"x" * 20,
        b"100644 \0" + b"x" * 20,
        b"100644 \xff\0" + b"x" * 20,
    ],
)
def test_a_tree_of_another_form_is_refused(content: bytes) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - every kind of a malformed entry
        gitobj.tree_entries(content)


# -- empty directories -----------------------------------------------------------------------------------------------


def leaves(*paths: str, empty: tuple[str, ...] = ()) -> gitobj.Leaves:
    found = gitobj.Leaves(dict.fromkeys(paths, (gitobj.FILE_MODE, HELLO)))
    found.bare = frozenset(empty)
    return found


def test_an_empty_directory_of_a_listing_is_kept_in_the_tree_made_of_it() -> None:
    """A tree with the entries `d/void` (an empty tree) and `hello`: its ID is the one of its entries."""
    void = gitobj.tree_sha([(gitobj.TREE_MODE, "void", gitobj.EMPTY_TREE)])
    root = gitobj.tree_sha([(gitobj.TREE_MODE, "d", void), (gitobj.FILE_MODE, "hello", HELLO)])
    listing: list[object] = [
        {"path": "d", "mode": "040000", "type": "tree", "sha": void},
        {"path": "d/void", "mode": "040000", "type": "tree", "sha": gitobj.EMPTY_TREE},
        {"path": "hello", "mode": "100644", "type": "blob", "sha": HELLO},
    ]
    files = gitobj.flatten(listing)
    assert dict(files) == {"hello": (gitobj.FILE_MODE, HELLO)}
    assert gitobj.bare(files) == {"d/void"}
    assert gitobj.build_tree(files, empty=gitobj.bare(files)) == root == gitobj.listing_root(listing, gitobj.SHA1)
    assert gitobj.trees(files, empty=gitobj.bare(files)) == {"": root, "d": void, "d/void": gitobj.EMPTY_TREE}
    assert gitobj.bare(dict(files)) == frozenset()


def test_a_directory_is_empty_only_where_no_file_is() -> None:
    empty = {"a", "b", "c/d", "e"}
    assert gitobj.standing(leaves("a/x", "b", "c", "f"), empty) == {"e"}  # below it, at it, above it
    assert gitobj.standing(leaves("a"), ()) == frozenset()


def test_the_empty_directories_of_a_merge() -> None:
    """Kept by both, added by one, removed by one, unknown to the origin on both sides."""
    origin = leaves(empty=("both", "gone", "left"))
    ours, theirs = leaves(empty=("both", "left", "mine", "same")), leaves(empty=("both", "gone", "same", "new"))
    assert gitobj.merged_bare(origin, ours, theirs) == {"both", "mine", "same", "new"}


def test_the_entries_that_make_the_empty_directories() -> None:
    old = leaves("a", empty=("filled", "gone", "kept", "file"))
    new = leaves("a", "filled/x", "file")
    tree = {"mode": "040000", "type": "tree"}
    assert gitobj.bare_entries(old, new, {"kept", "made"}) == [
        {"path": "gone", **tree, "sha": None},
        {"path": "made", **tree, "sha": gitobj.EMPTY_TREE},
    ]
    assert gitobj.bare_entries(leaves("a"), new, ()) == []
