import asyncio
import threading
from typing import Any
from unittest import TestCase, mock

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

    def test_the_walks_run_in_the_bulkio_pool(self) -> None:
        for name in ("flatten", "listing_root"):
            real = getattr(gitobj, name)
            threads: list[str] = []

            def walk(entries: Any, real: Any = real, threads: list[str] = threads) -> Any:
                threads.append(threading.current_thread().name)
                return real(entries)

            client = Client()
            with mock.patch.object(gitobj, name, walk):
                asyncio.run(commit.parent_files(client, "c" * 40))
            self.assertTrue(threads and all(found.startswith("bulkio") for found in threads), name)
