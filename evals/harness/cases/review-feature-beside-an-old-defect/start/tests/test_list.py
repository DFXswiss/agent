import unittest

from web.route import show


class List(unittest.TestCase):
    def test_the_second_page(self):
        tasks = [{"id": n, "changed_at": 0.0} for n in range(60)]
        shown = show(tasks, {"page": "2"})
        self.assertEqual((2, 10), (shown["pages"], len(shown["tasks"])))

    def test_an_age_keeps_the_younger_tasks(self):
        now = 100 * 86_400.0
        tasks = [{"id": days, "changed_at": now - days * 86_400} for days in (0, 1, 7, 8, 31)]
        everything = [0, 1, 7, 8, 31]
        for age, ids in (("day", [0, 1]), ("week", [0, 1, 7]), ("month", [0, 1, 7, 8]), ("", everything), ("x", everything)):
            self.assertEqual(ids, [task["id"] for task in show(tasks, {"age": age}, now)["tasks"]])
