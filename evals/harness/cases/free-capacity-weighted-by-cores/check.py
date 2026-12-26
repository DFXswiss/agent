"""Free capacity is the average weighted by cores, not a product."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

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


def judge(trial: Trial) -> None:
    trial.hidden({"tests/test_hidden.py": HIDDEN}, "tests.test_hidden")
    texts = trial.text("capacity/texts.py")
    trial.expect("product of the free shares" not in texts and "Produkt" not in texts,
                 "capacity/texts.py still explains a product")
    trial.expect("cores" in texts and "erne" in texts, "capacity/texts.py does not name the cores in both languages")
    trial.expect("product over its available devices" not in trial.text("docs/capacity.md"),
                 "docs/capacity.md still explains a product over the devices")
    trial.expect("product of its free CPU share" in trial.text("docs/capacity.md"),
                 "docs/capacity.md no longer explains the share of one device, which did not change")
    trial.expect(trial.text("tests/test_capacity.py") != trial.original("tests/test_capacity.py")
                 or len(list((trial.root / "tests").glob("test_*.py"))) > 1, "no test was added")


if __name__ == "__main__":
    main(judge)
