import os
import unittest
from unittest.mock import patch

from package.api.adaptive_concurrency import AdaptiveConcurrencyController


class TestAdaptiveConcurrencySiteCaps(unittest.TestCase):
    def setUp(self):
        # Clear env vars
        os.environ.pop("CLOUD_DETAIL_CONCURRENCY", None)
        os.environ.pop("CONTAINER_ACTIVE_JOBS", None)

    def test_site_concurrency_caps(self):
        # When active_jobs is 1, normal concurrency is 15
        base_concurrency = AdaptiveConcurrencyController.calculate_detail_concurrency(active_jobs=1)
        self.assertEqual(base_concurrency, 15)

        expected_caps = {
            "mitsui": 8,
            "nomura": 8,
            "sumifu": 8,
            "century21": 8,
            "mec": 6,
            "daikyo": 6,
            "tokyu": 4,
            "fukuya": 4,
            "totate": 4,
            "smtrc": 2,
            "kenbiya": 1,
        }
        for company, cap in expected_caps.items():
            self.assertEqual(
                AdaptiveConcurrencyController.get_effective_concurrency(company=company, active_jobs=1),
                cap,
                msg=f"Unexpected concurrency cap for {company}",
            )

        # Uncapped site should remain 15
        self.assertEqual(
            AdaptiveConcurrencyController.get_effective_concurrency(company="seibu", active_jobs=1),
            15,
        )

    def test_site_concurrency_caps_under_throttling(self):
        with patch.object(AdaptiveConcurrencyController, "is_throttled", return_value=True):
            # When throttled, normal is 2. Higher caps are clamped to 2; kenbiya stays 1.
            self.assertEqual(AdaptiveConcurrencyController.get_effective_concurrency(company="nomura"), 2)
            self.assertEqual(AdaptiveConcurrencyController.get_effective_concurrency(company="tokyu"), 2)
            self.assertEqual(AdaptiveConcurrencyController.get_effective_concurrency(company="kenbiya"), 1)


if __name__ == "__main__":
    unittest.main()
