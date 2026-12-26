from unittest import TestCase

from capacity.chart import points
from capacity.formula import Sample
from capacity.tile import tile

HALF = Sample(8, 0.5, 0.0)


class CapacityTest(TestCase):
    def test_one_device(self) -> None:
        self.assertEqual(points([[HALF], []]), [50.0, None])

    def test_a_device_without_a_figure(self) -> None:
        self.assertEqual(points([[HALF, Sample(8, None, 0.1)]]), [None])
        self.assertIsNone(tile([HALF, Sample(8, None, 0.1)])["percent"])

    def test_devices_are_weighted_by_their_cores(self) -> None:
        step = [HALF, Sample(24, 0.0, 0.0)]
        self.assertEqual(points([step]), [87.5])
        self.assertEqual(tile(step), {"percent": 88, "low": False})
        self.assertEqual(points([[HALF, Sample(None, 0.0, 0.0)]]), [None])
