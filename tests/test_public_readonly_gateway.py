import importlib.util
import pathlib
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "public_readonly_gateway.py"
SPEC = importlib.util.spec_from_file_location("public_readonly_gateway", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class PublicReadOnlyGatewayTests(unittest.TestCase):
    def test_only_allowlisted_get_paths_are_available(self):
        self.assertIn("/api/status", MODULE.ALLOWED_PATHS)
        self.assertIn("/api/health/selfcheck", MODULE.ALLOWED_PATHS)
        self.assertIn("/api/events", MODULE.ALLOWED_PATHS)
        self.assertIn("/api/trades/replay", MODULE.ALLOWED_PATHS)
        self.assertNotIn("/api/mobile-sync/status", MODULE.ALLOWED_PATHS)
        self.assertNotIn("/api/engine/start", MODULE.ALLOWED_PATHS)
        self.assertNotIn("/api/trade/order", MODULE.ALLOWED_PATHS)

    def test_gateway_requires_loopback(self):
        self.assertTrue(MODULE.is_loopback("127.0.0.1"))
        self.assertTrue(MODULE.is_loopback("localhost"))
        self.assertFalse(MODULE.is_loopback("0.0.0.0"))
        self.assertFalse(MODULE.is_loopback("213.199.46.25"))

    def test_constant_time_auth_comparison(self):
        self.assertTrue(MODULE.constant_time_equal("a" * 32, "a" * 32))
        self.assertFalse(MODULE.constant_time_equal("a" * 32, "b" * 32))
        self.assertFalse(MODULE.constant_time_equal("", "a" * 32))

    def test_query_parameters_are_allowlisted_and_bounded(self):
        self.assertEqual(MODULE.validate_query("/api/logs", "limit=999"), "limit=500")
        self.assertIsNone(MODULE.validate_query("/api/logs", "token=secret"))
        self.assertIsNone(MODULE.validate_query("/api/market/candles", "tf=INVALID"))
        self.assertIsNone(MODULE.validate_query("/api/trades/replay", "ticket=not-a-ticket"))
        self.assertEqual(MODULE.validate_query("/api/trades/replay", "ticket=12345&tf=M5"), "ticket=12345&tf=M5")
        self.assertEqual(MODULE.validate_query("/api/mobile-sync/cloud-bundle", "limit=999"), "limit=120")
        self.assertEqual(
            MODULE.validate_query("/api/market/candles", "symbol=XAUUSD&tf=M5&count=100"),
            "symbol=XAUUSD&tf=M5&count=100",
        )


if __name__ == "__main__":
    unittest.main()
