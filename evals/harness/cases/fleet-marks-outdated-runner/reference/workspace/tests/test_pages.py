from typing import Any
from unittest import TestCase

from fleet.devices import cards
from fleet.overview import overview

MINIMUM = "2026.12.9.800"


def device(**values: Any) -> dict[str, Any]:
    base = {"name": "mini 1", "online": True, "disk_ratio": 0.4, "sessions": 2, "runner_version": MINIMUM}
    return base | values


class PagesTest(TestCase):
    def test_the_card_names_both_versions(self) -> None:
        [card] = cards([device(runner_version="2026.12.8.2359")], MINIMUM, "en")
        self.assertEqual(card["badges"][1]["text"], "Outdated: 2026.12.8.2359, minimum 2026.12.9.800")

    def test_a_full_disk_needs_attention(self) -> None:
        found = overview([device(), device(disk_ratio=0.95)], MINIMUM, "en")
        self.assertEqual(found["attention"], 1)

    def test_the_fleet_marks_an_outdated_and_an_unknown_runner(self) -> None:
        found = overview([device(runner_version="2026.12.8.2359"), device(runner_version=None), device()], MINIMUM, "de")
        kinds = [[badge["kind"] for badge in row["badges"]] for row in found["rows"]]
        self.assertEqual(kinds, [["online", "outdated"], ["online", "runner_unknown"], ["online"]])
        self.assertEqual(found["attention"], 2)
