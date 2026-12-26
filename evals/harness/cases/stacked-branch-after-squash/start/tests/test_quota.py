import unittest

from hub.quota import Quota


class Window(unittest.TestCase):
    def test_a_request_at_the_edge_of_the_window_no_longer_counts(self):
        now = [0.0]
        quota = Quota(1, lambda: now[0], window_s=60.0)
        self.assertTrue(quota.take("a"))
        now[0] = 60.0
        self.assertTrue(quota.take("a"))

    def test_a_limit_below_one_is_an_error(self):
        with self.assertRaises(ValueError):
            Quota(0, lambda: 0.0)


if __name__ == "__main__":
    unittest.main()
