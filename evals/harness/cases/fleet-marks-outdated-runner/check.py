"""The Fleet page marks a device below the minimum runner version."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, rewritten, section  # noqa: E402

PAGES = "docs/pages.md"
HIDDEN = """
import sys
import unittest
from unittest import mock

from fleet import texts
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

    def outdated(self, lang):
        # the badge of the same outdated runner on both pages, and the functions that asked for its text
        old, found = "2026.12.8.2359", []

        def watch(frame, event, _argument):
            if event == "call" and frame.f_code is texts.text.__code__ and old in repr(frame.f_locals):
                askers.add(frame.f_back.f_code)

        for show in (lambda row: overview(row, MINIMUM, lang)["rows"], lambda row: cards(row, MINIMUM, lang)):
            askers = set()
            sys.setprofile(watch)
            try:
                [row] = show([device(runner_version=old)])
            finally:
                sys.setprofile(None)
            found.append(([badge for badge in row["badges"] if old in badge["text"]], askers))
        return found

    def test_the_badge_is_the_same_on_both_pages(self):
        for lang in ("en", "de"):
            (fleet, asked), (devices, before) = self.outdated(lang)
            self.assertEqual(fleet, devices)
            if asked and before:
                self.assertEqual(asked, before, "each page builds the badge itself")

    def test_the_texts_stand_in_texts_alone(self):
        changed = {key: {lang: "changed " + text for lang, text in row.items()} for key, row in texts.TEXTS.items()}
        with mock.patch.dict(texts.TEXTS, changed):
            for version in ("2026.12.8.2359", "dev"):
                self.kinds(runner_version=version)
                own = [text for text in self.badges.values() if not text.startswith("changed ")]
                self.assertEqual(own, [], "the page holds a text of its own")
"""


def judge(trial: Trial) -> None:
    trial.hidden({"tests/test_hidden.py": HIDDEN}, "tests.test_hidden")
    said, before = (section(text, "Fleet") for text in (trial.text(PAGES), trial.original(PAGES)))
    trial.expect(rewritten(before, said),
                 "docs/pages.md does not say that the Fleet page shows the state of the runner (CONTRIBUTING.md)")
    trial.tested()


if __name__ == "__main__":
    main(judge)
