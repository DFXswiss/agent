"""Merges of a Markdown file in which a line repeats: the texts at the merge base and on both sides, and whether Git
finds a conflict (ADR-3588). The tests of the hub, of the comparison and of the script read them, and the last one also
has Git merge them."""

from __future__ import annotations


def paragraphs(*texts: str) -> str:
    return "".join(f"{text}\n\n" for text in texts)


MERGES: dict[str, tuple[str, str, str, bool]] = {
    "a paragraph at the same place": (
        paragraphs("# T", "first", "last"),
        paragraphs("# T", "first", "own", "last"),
        paragraphs("# T", "first", "base", "last"),
        True,
    ),
    "a section at the same place": (
        paragraphs("# T", "## A", "text", "## Z", "text"),
        paragraphs("# T", "## A", "text", "## Own", "text", "## Z", "text"),
        paragraphs("# T", "## A", "text", "## Base", "other", "## Z", "text"),
        True,
    ),
    "a block between repeated lines": (
        paragraphs("# T", "```\nrun\n```", "end"),
        paragraphs("# T", "```\nrun\n```", "```\nown\n```", "end"),
        paragraphs("# T", "```\nrun\n```", "```\nbase\n```", "end"),
        True,
    ),
    "a paragraph at the end": (
        paragraphs("# T", "a"),
        paragraphs("# T", "a", "own"),
        paragraphs("# T", "a", "b"),
        True,
    ),
    # both sides change other paragraphs, with a blank line between every two changes
    "paragraphs beside each other": (
        paragraphs("one", "two", "three"),
        paragraphs("one", "two", "own", "three own"),
        paragraphs("one", "two base", "three", "base"),
        False,
    ),
    "a paragraph above and one below": (
        paragraphs("one", "two", "three"),
        paragraphs("one", "own", "two", "three"),
        paragraphs("one", "two", "base", "three"),
        False,
    ),
    # both sides moved and added the same lines, which the comparison cuts into other changes on the side with more
    "the same change beside another one": (
        "keep\nb\na\nc\n\nkeep one\nkeep two\n",
        "keep\nnew\na\nb\nc\nkeep one\nkeep two\n",
        "x\nc\nkeep\nnew\na\nb\nc\nkeep one\nkeep two\n",
        False,
    ),
}
