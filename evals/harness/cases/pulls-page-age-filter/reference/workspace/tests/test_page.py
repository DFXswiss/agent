from datetime import UTC, datetime, timedelta
from unittest import TestCase

from pulls.page import page
from pulls.query import BadQuery

NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)


def pull(number: int, person: str, hours: float, state: str = "ready") -> dict[str, object]:
    return {"number": number, "person": person, "opened": NOW - timedelta(hours=hours), "state": state}


PULLS = [pull(1, "ada", 1), pull(2, "ben", 30, "draft"), pull(3, "ada", 100), pull(4, "ben", 300)]


class PageTest(TestCase):
    def test_a_person(self) -> None:
        found = page(PULLS, ["ada", "ben"], {"person": "ada"}, NOW)
        self.assertEqual((found["rows"], found["total"], found["states"]), ([3, 1], 2, {"ready": 2}))
        self.assertEqual([row["count"] for row in found["people"]], [2, 2])

    def test_an_unknown_person_is_refused(self) -> None:
        with self.assertRaises(BadQuery):
            page(PULLS, ["ada"], {"person": "eve"}, NOW)

    def test_an_age_bounds_every_figure(self) -> None:
        found = page(PULLS, ["ada", "ben"], {"age": "3d"}, NOW)
        self.assertEqual((found["rows"], found["total"], found["states"]), ([2, 1], 2, {"draft": 1, "ready": 1}))
        self.assertEqual([row["count"] for row in found["people"]], [1, 1])
        self.assertEqual(found["people"][0]["link"], "/pulls?person=ada&age=3d")
        with self.assertRaises(BadQuery):
            page(PULLS, ["ada"], {"age": "2d"}, NOW)
