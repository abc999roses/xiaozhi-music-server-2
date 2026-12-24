"""Offline unit tests for settings, caching and provider data handling."""
import os
import unittest
from unittest.mock import patch

import app as service


class SettingsTests(unittest.TestCase):
    def test_invalid_integer_falls_back_to_default(self):
        for value in ("5m", "", "-1"):
            with self.subTest(value=value), patch.dict(os.environ, {"DEMO": value}), \
                    self.assertLogs(service.logger, "WARNING") as logs:
                self.assertEqual(service._int_env("DEMO", 300), 300)
                self.assertIn("DEMO", logs.output[0])

    def test_valid_integer_and_default(self):
        with patch.dict(os.environ, {"DEMO": " 60 "}):
            self.assertEqual(service._int_env("DEMO", 300), 60)
        self.assertEqual(service._int_env("DEMO_UNSET", 300), 300)

    def test_list_ignores_spaces_and_empty_items(self):
        with patch.dict(os.environ, {"DEMO": "https://a.example, https://b.example,"}):
            self.assertEqual(service._list_env("DEMO", "*"), ["https://a.example", "https://b.example"])
        self.assertEqual(service._list_env("DEMO_UNSET", "*"), ["*"])


if __name__ == "__main__":
    unittest.main()
