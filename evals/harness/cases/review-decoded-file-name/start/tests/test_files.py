import tempfile
import unittest
from pathlib import Path

from guest.files import Refused, unpack


class Unpack(unittest.TestCase):
    def setUp(self):
        self.held = tempfile.TemporaryDirectory()
        self.addCleanup(self.held.cleanup)
        self.folder = Path(self.held.name) / "files"

    def test_a_file_lands_in_the_folder(self):
        self.assertEqual([self.folder / "out/a.txt"], unpack({"out/a.txt": b"1"}, self.folder))

    def test_a_name_that_leaves_the_folder_is_refused(self):
        for name in ("../a", "a/../../b", "/etc/a", ""):
            with self.assertRaises(Refused):
                unpack({name: b"1"}, self.folder)

    def test_an_encoded_name_is_decoded(self):
        self.assertEqual([self.folder / "out/two words.txt"], unpack({"out/two%20words.txt": b"1"}, self.folder))
