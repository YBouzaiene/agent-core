import unittest

from setting import FACTOR, apply_limit


class ConfigurationTest(unittest.TestCase):
    def test_factor_is_a_positive_integer(self):
        self.assertIsInstance(FACTOR, int)
        self.assertGreater(FACTOR, 0)

    def test_apply_limit_returns_an_integer(self):
        self.assertIsInstance(apply_limit(1), int)
