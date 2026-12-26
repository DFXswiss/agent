import unittest

from tool.ci import start


class Start(unittest.TestCase):
    def test_a_start(self):
        self.assertEqual((0, "started the checks of a#1"), start(lambda pull: {"started": True}, "a#1"))

    def test_a_refusal_names_its_reason(self):
        known = "no Review 1 names the head yet"
        for reason, said in (("no_review", known), ("new_one", "new_one"), (None, "no reason given")):
            found = start(lambda pull, reason=reason: {"started": False, "reason": reason}, "a#1")
            self.assertEqual((1, f"the hub refused to start the checks of a#1: {said}"), found)
