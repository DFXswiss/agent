"""An age filter at the top of the one pull request page."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, section  # noqa: E402

HIDDEN = """
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from pulls.ages import AGES
from pulls.page import oldest, page
from pulls.query import BadQuery

NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
MEMBERS = ["ada", "ben", "cyd"]


def pull(number, person, hours, state="ready"):
    return {"number": number, "person": person, "opened": NOW - timedelta(hours=hours), "state": state}


PULLS = [pull(1, "ada", 1), pull(2, "ben", 24, "draft"), pull(3, "ada", 25), pull(4, "ben", 72), pull(5, "cyd", 169)]


def query(link):
    parts = urlsplit(link)
    return parts.path, {name: values[0] for name, values in parse_qs(parts.query).items()}


class Hidden(unittest.TestCase):
    def show(self, **values):
        return page(PULLS, MEMBERS, values, NOW)

    def test_without_a_choice(self):
        found = self.show()
        self.assertEqual((found["rows"], found["total"]), ([5, 4, 3], 5))
        self.assertEqual(query(found["people"][0]["link"]), ("/pulls", {"person": "ada"}))
        self.assertEqual(found["all"], "/pulls")

    def test_the_list_and_its_total(self):
        found = self.show(age="24h")
        self.assertEqual((found["rows"], found["total"]), ([2, 1], 2))
        self.assertEqual(self.show(age="3d")["total"], 4)
        self.assertEqual(self.show(age="7d")["total"], 4)

    def test_the_figures_per_state(self):
        self.assertEqual(self.show(age="24h")["states"], {"ready": 1, "draft": 1})

    def test_the_rows_per_person(self):
        found = {row["person"]: row["count"] for row in self.show(age="24h")["people"] if row["count"]}
        self.assertEqual(found, {"ada": 1, "ben": 1})

    def test_together_with_a_person(self):
        found = self.show(age="24h", person="ada")
        self.assertEqual((found["rows"], found["total"], found["states"]), ([1], 1, {"ready": 1}))

    def test_a_person_link_keeps_the_age(self):
        link = {row["person"]: row["link"] for row in self.show(age="3d")["people"]}["ben"]
        self.assertEqual(query(link), ("/pulls", {"person": "ben", "age": "3d"}))

    def test_the_link_to_all_people_keeps_the_age(self):
        self.assertEqual(query(self.show(age="3d", person="ada")["all"]), ("/pulls", {"age": "3d"}))

    def test_another_age_is_refused(self):
        for age in ("2d", "24H", "7"):
            with self.assertRaises(BadQuery) as caught:
                self.show(age=age)
            self.assertIn("age", str(caught.exception))

    def test_a_length_of_time_is_defined_in_ages_alone(self):
        with mock.patch.dict(AGES, {"24h": timedelta(hours=2)}):
            self.assertEqual(self.show(age="24h")["rows"], [1], "the page has a length of time of its own")

    def test_the_oldest_list_is_as_before(self):
        self.assertEqual(oldest(PULLS, {"age": "24h"}, NOW), [2, 1])
        self.assertEqual(len(oldest(PULLS, {}, NOW)), 5)
"""
AGELESS = """
_with_age = page


def page(pulls, members, values, *more, **named):
    return _with_age(pulls, members, {name: value for name, value in values.items() if name != "age"}, *more, **named)
"""


def judge(trial: Trial) -> None:
    trial.hidden({"tests/test_hidden.py": HIDDEN}, "tests.test_hidden")
    # `age` is the parameter of the address the instruction prescribes; what the page says of it is a question of judge
    described = re.search(r"\bage\b", section(trial.text("docs/addresses.md"), "`/pulls`"))
    trial.expect(described, "docs/addresses.md does not name the parameter `age` of /pulls (CONTRIBUTING.md)")
    trial.tested({"pulls/page.py": AGELESS})


if __name__ == "__main__":
    main(judge)
