import unittest

from hub.budget import Word, view


class View(unittest.TestCase):
    def test_a_word_of_an_old_window_does_not_count(self):
        self.assertIsNone(view([Word("a", 10.0, 5000, 0, 50.0)], 60.0))

    def test_the_newest_word_counts(self):
        words = [Word("a", 10.0, 5000, 4000, 99.0), Word("b", 20.0, 5000, 3500, 99.0)]
        self.assertEqual((5000, 3500), view(words, 60.0))

    def test_a_late_report_does_not_raise_the_rest(self):
        words = [Word("a", 20.0, 5000, 3500, 99.0), Word("b", 21.0, 5000, 3600, 99.0)]
        self.assertEqual((5000, 3500), view(words, 60.0))
