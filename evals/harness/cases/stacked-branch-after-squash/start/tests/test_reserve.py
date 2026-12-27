import unittest

from hub.gateway import LIMIT, RESERVE, allowed, gateway_quota


class Reserve(unittest.TestCase):
    def test_the_reserve_is_left_for_people(self):
        quota = gateway_quota(lambda: 0.0)
        self.assertTrue(quota.take("a", LIMIT - RESERVE))
        self.assertFalse(allowed(quota, "a", person=False))
        self.assertTrue(allowed(quota, "a", person=True))


if __name__ == "__main__":
    unittest.main()
