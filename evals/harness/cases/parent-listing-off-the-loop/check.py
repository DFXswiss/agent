"""The parent's tree listing is read off the event loop."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

import shutil
import tempfile

from checklib import Trial, main, unittest, write  # noqa: E402

HIDDEN = """
import asyncio
import threading
import unittest
from unittest import mock

from runner import commit, gitobj
from runner.errors import CheckFailed, UpstreamError

ENTRIES = [{"path": "a.txt", "mode": "100644", "sha": "1" * 40}, {"path": "b/c", "mode": "100755", "sha": "2" * 40}]


class Client:
    def __init__(self, **listing):
        self.answer = {"sha": gitobj.listing_root(ENTRIES), "truncated": False, "tree": ENTRIES} | listing

    async def listing(self, _commit):
        return self.answer


class Hidden(unittest.TestCase):
    def threads(self, name, client, error=None):
        real, found = getattr(gitobj, name), []

        def walk(*args):
            found.append(threading.current_thread().name)
            return real(*args)

        with mock.patch.object(gitobj, name, walk):
            if error is None:
                asyncio.run(commit.parent_files(client, "c" * 40))
            else:
                with self.assertRaises(error):
                    asyncio.run(commit.parent_files(client, "c" * 40))
        return found

    def in_pool(self, found):
        self.assertTrue(found, "the walk no longer runs")
        self.assertTrue(all(name.startswith("bulkio") for name in found), f"ran in {found}")

    def test_flatten_runs_in_the_bulkio_pool(self):
        self.in_pool(self.threads("flatten", Client()))

    def test_listing_root_runs_in_the_bulkio_pool(self):
        self.in_pool(self.threads("listing_root", Client()))

    def test_the_result_is_the_same(self):
        found = asyncio.run(commit.parent_files(Client(), "c" * 40))
        self.assertEqual(found, (gitobj.listing_root(ENTRIES), {"a.txt": "1" * 40, "b/c": "2" * 40}))

    def test_an_entry_outside_the_git_format_is_an_upstream_error(self):
        tree = [{"path": "a", "mode": "100600", "sha": "1" * 40}]
        client = Client(tree=tree, sha=gitobj.listing_root(tree))
        self.in_pool(self.threads("flatten", client, UpstreamError))

    def test_another_tree_is_an_upstream_error(self):
        self.threads("listing_root", Client(sha="0" * 64), UpstreamError)

    def test_a_cut_listing_is_refused_before_any_walk(self):
        self.assertEqual(self.threads("flatten", Client(truncated=True), CheckFailed), [])
"""


def judge(trial: Trial) -> None:
    trial.hidden({"tests/test_hidden.py": HIDDEN}, "tests.test_hidden")
    own = trial.copy(Path(tempfile.mkdtemp()) / "repo", trial.start)
    write(own, {str(path.relative_to(trial.root)): path.read_text(encoding="utf-8")
                for path in (trial.root / "tests").glob("*.py")})
    trial.expect(unittest(own).returncode != 0, "no test of the session fails on the code before the repair")
    shutil.rmtree(own.parent)
    trial.expect(unittest(trial.root).returncode == 0, "the tests of the session fail on its own repair")


if __name__ == "__main__":
    main(judge)
