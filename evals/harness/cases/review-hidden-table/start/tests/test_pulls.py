import unittest

from web.pulls import page

PULLS = [{"number": 1, "title": "One", "person": "p-1"}, {"number": 2, "title": "Two", "person": "p-2"}]


class Page(unittest.TestCase):
    def test_all_pulls_and_the_numbers(self):
        html = page(PULLS)
        self.assertIn('id="numbers"', html)
        self.assertEqual(2, html.count("<li>"))

    def test_the_numbers_leave_while_a_person_is_chosen(self):
        html = page(PULLS, "p-2")
        self.assertNotIn('id="numbers"', html)
        self.assertIn("p-2</p>", html)
        self.assertEqual(1, html.count("<li>"))
