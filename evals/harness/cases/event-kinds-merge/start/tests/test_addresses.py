import unittest

from src.hub import addresses


class Addresses(unittest.TestCase):
    def test_a_changed_address_is_announced(self):
        rows = []
        addresses.change(lambda *row: rows.append(row), "org-1", "Main Street 1")
        self.assertEqual([(14, "org-1", {"address": "Main Street 1"})], rows)


if __name__ == "__main__":
    unittest.main()
