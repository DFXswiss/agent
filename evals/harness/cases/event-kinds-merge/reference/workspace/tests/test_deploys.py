import unittest

from src.hub import deploys


class Deploys(unittest.TestCase):
    def test_a_signed_deploy_is_announced(self):
        rows = []
        deploys.sign(lambda *row: rows.append(row), "org-1", "shop")
        self.assertEqual([(15, {"target": "shop"})], [(row[0], row[-1]) for row in rows])


if __name__ == "__main__":
    unittest.main()
