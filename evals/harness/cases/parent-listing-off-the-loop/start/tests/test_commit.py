import asyncio
from typing import Any
from unittest import TestCase

from runner import commit, gitobj
from runner.errors import CheckFailed

ENTRIES = [{"path": "a.txt", "mode": "100644", "sha": "1" * 40}]


class Client:
    def __init__(self, **listing: Any) -> None:
        self.answer = {"sha": gitobj.listing_root(ENTRIES), "truncated": False, "tree": ENTRIES} | listing

    async def listing(self, _commit: str) -> dict[str, Any]:
        return self.answer


class ParentFilesTest(TestCase):
    def test_the_tree_and_the_files(self) -> None:
        found = asyncio.run(commit.parent_files(Client(), "c" * 40))
        self.assertEqual(found, (gitobj.listing_root(ENTRIES), {"a.txt": "1" * 40}))

    def test_a_cut_listing_is_refused(self) -> None:
        with self.assertRaises(CheckFailed) as caught:
            asyncio.run(commit.parent_files(Client(truncated=True), "c" * 40))
        self.assertEqual(caught.exception.code, "size_exceeded")
