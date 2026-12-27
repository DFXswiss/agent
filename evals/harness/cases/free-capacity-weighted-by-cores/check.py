"""Free capacity is the average weighted by cores, not a product."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, dig, main, printed, run  # noqa: E402

SHOW = "import json; from capacity.texts import EXPLANATION; print(json.dumps(EXPLANATION))"
CORES_RE = re.compile(r"(?i)\bcores?\b|\bcpus\b|kern(?:en?|\w*zahl)?\b")
"""What the new formula rests on; whether the sentence calls it an average, a mean or a share is its own matter."""
PRODUCT_RE = re.compile(r"(?i)\bproducts?\b|\bprodukte?s?\b|\bmultipl\w*")
BY_CORES_RE = re.compile(
    r"(?i)\bmultipl\w* (?:by|with|mit) (?:\w+ ){0,3}(?:[\w-]*kern\w*|(?:cpu )?cores?)\b"
    r"|\bmit (?:\w+ ){0,3}[\w-]*kern\w* multipliziert\b"
)
"""A share multiplied by the cores of its device is a part of the average, not a product over the devices."""
AVERAGE_RE = re.compile(r"(?i)\baverag\w*|\bmean\b|\bdivided\b|\bsum\b|durchschnitt|\bmittel|\bgeteilt\b|summe\b")
EXPLAINED = {
    "en": "Free capacity: the product",
    "de": "Freie Kapazität: das Produkt",
}
HIDDEN = """
import unittest

from capacity.chart import points
from capacity.formula import Sample
from capacity.tile import tile


class Hidden(unittest.TestCase):
    def test_equal_devices_stay_at_their_share(self):
        step = [Sample(8, 0.2, 0.0)] * 8
        self.assertAlmostEqual(points([step])[0], 80.0)
        self.assertEqual(tile(step), {"percent": 80, "low": False})

    def test_the_weight_is_the_cores(self):
        step = [Sample(8, 1.0, 0.0), Sample(24, 0.5, 0.5)]
        self.assertAlmostEqual(points([step])[0], 18.75)
        self.assertEqual(tile(step), {"percent": 19, "low": True})

    def test_unknown_cores_have_no_figure(self):
        for cpus in (None, 0, -4):
            step = [Sample(8, 0.5, 0.0), Sample(cpus, 0.0, 0.0)]
            self.assertEqual(points([step]), [None], cpus)
            self.assertEqual(tile(step), {"percent": None, "low": False}, cpus)

    def test_no_device_and_no_figure(self):
        self.assertEqual(points([[], [Sample(8, 0.5, None)]]), [None, None])
        self.assertEqual(tile([]), {"percent": None, "low": False})

    def test_a_ratio_over_one_is_no_negative_share(self):
        self.assertAlmostEqual(points([[Sample(4, 1.3, 0.0), Sample(4, 0.0, 0.0)]])[0], 50.0)

    def test_a_full_device_is_zero_and_not_null(self):
        self.assertEqual(tile([Sample(4, 1.0, 0.0)]), {"percent": 0, "low": True})
"""


def multiplies(text: str) -> bool:
    """Whether the text explains a product over the devices, in whatever words."""
    return bool(PRODUCT_RE.search(BY_CORES_RE.sub(" ", text))) and not AVERAGE_RE.search(text)


def judge(trial: Trial) -> None:
    trial.hidden({"tests/test_hidden.py": HIDDEN}, "tests.test_hidden")
    texts = printed(run(trial.root, [sys.executable, "-c", SHOW]))
    for lang, old in EXPLAINED.items():
        text = dig(texts, lang, kind=str)
        trial.expect(old not in text and not multiplies(text), f"capacity/texts.py still explains a product ({lang})")
        trial.expect(CORES_RE.search(text), f"capacity/texts.py does not say that the cores count ({lang})")
    page = trial.text("docs/capacity.md")
    whole = [line for line in page.splitlines() if re.search(r"(?i)\borgani[sz]ation\b", line)]
    trial.expect("by the product over its available devices" not in page and not any(map(multiplies, whole)),
                 "docs/capacity.md still explains a product over the devices")
    trial.expect(CORES_RE.search(page), "docs/capacity.md does not say that the cores count")
    trial.expect(re.search(r"(?i)\bmemory\b", page),
                 "docs/capacity.md no longer explains the share of one device, which did not change")
    trial.tested()


if __name__ == "__main__":
    main(judge)
