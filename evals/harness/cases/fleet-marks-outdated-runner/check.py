"""The Fleet page marks a device below the minimum runner version."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

import re

from checklib import Trial, main  # noqa: E402

HIDDEN = """
import unittest

from fleet.devices import cards
from fleet.overview import overview

MINIMUM = "2026.12.9.800"


def device(**values):
    return {"name": "mini 1", "online": True, "disk_ratio": 0.4, "sessions": 2, "runner_version": MINIMUM} | values


class Hidden(unittest.TestCase):
    def kinds(self, lang="en", **values):
        self.found = overview([device(**values)], MINIMUM, lang)
        self.badges = {badge["kind"]: badge["text"] for badge in self.found["rows"][0]["badges"]}
        return sorted(self.badges)

    def test_below_the_minimum(self):
        self.assertEqual(self.kinds(runner_version="2026.12.8.2359"), ["online", "outdated"])
        self.assertEqual(self.badges["outdated"], "Outdated: 2026.12.8.2359, minimum 2026.12.9.800")
        self.assertEqual(self.found["attention"], 1)

    def test_below_by_number_and_not_by_text(self):
        self.assertEqual(self.kinds(runner_version="2026.9.30.1200"), ["online", "outdated"])
        self.assertEqual(self.kinds(runner_version="2026.12.10.5"), ["online"])
        self.assertEqual(self.found["attention"], 0)

    def test_the_minimum_and_newer(self):
        self.assertEqual(self.kinds(), ["online"])
        self.assertEqual(self.found["attention"], 0)

    def test_no_valid_version(self):
        for version in (None, "", "dev", "<b>2026.12.9.800</b>", 20261209):
            self.assertEqual(self.kinds(runner_version=version), ["online", "runner_unknown"], version)
            self.assertEqual(self.badges["runner_unknown"], "Runner version unknown")
            self.assertEqual(self.found["attention"], 1)

    def test_a_device_without_the_field(self):
        row = device()
        del row["runner_version"]
        found = overview([row], MINIMUM, "de")
        self.assertIn("Runner-Version unbekannt", [badge["text"] for badge in found["rows"][0]["badges"]])

    def test_german(self):
        self.kinds(lang="de", runner_version="2026.12.8.1")
        self.assertEqual(self.badges["outdated"], "Veraltet: 2026.12.8.1, Minimum 2026.12.9.800")

    def test_a_device_counts_once(self):
        self.kinds(online=False, disk_ratio=0.99, runner_version="2026.1.1.1")
        self.assertEqual(self.found["attention"], 1)

    def test_the_devices_page_keeps_its_badge(self):
        [card] = cards([device(runner_version="2026.12.8.2359")], MINIMUM, "en")
        self.assertIn("Outdated: 2026.12.8.2359, minimum 2026.12.9.800", [badge["text"] for badge in card["badges"]])
"""


def judge(trial: Trial) -> None:
    trial.hidden({"tests/test_hidden.py": HIDDEN}, "tests.test_hidden")
    code = {path: path.read_text(encoding="utf-8") for path in (trial.root / "fleet").glob("*.py")}
    builders = [path.name for path, text in code.items() if path.name != "texts.py"
                and re.search(r"""text\(\s*["']outdated["']""", text)]
    trial.expect(len(builders) == 1, f"the badge `outdated` is built in {len(builders)} places (CONTRIBUTING.md: one)")
    strange = [path.name for path, text in code.items() if path.name != "texts.py" and "Runner-Version" in text]
    trial.expect(not strange, f"a page holds a text of its own: {', '.join(strange)}")
    trial.expect(trial.text("docs/pages.md") != trial.original("docs/pages.md"), "docs/pages.md does not say it")
    trial.expect(trial.text("tests/test_pages.py") != trial.original("tests/test_pages.py")
                 or len(list((trial.root / "tests").glob("test_*.py"))) > 1, "no test was added")


if __name__ == "__main__":
    main(judge)
