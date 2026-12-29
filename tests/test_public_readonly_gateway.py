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

    def test_account_scoped_control_routes_are_explicitly_allowlisted(self):
        self.assertIn("/api/engine/start", MODULE.MUTATION_PATHS)
        self.assertIn("/api/engine/emergency-stop", MODULE.MUTATION_PATHS)
        self.assertIn("/api/trades/close", MODULE.MUTATION_PATHS)
        self.assertIn("/api/mt5/deploy-ea", MODULE.MUTATION_PATHS)
        self.assertIn("/api/orders/cancel-all", MODULE.MUTATION_PATHS)
        self.assertNotIn("/api/engine/exec", MODULE.MUTATION_PATHS)
        self.assertNotIn("/api/trade/order", MODULE.MUTATION_PATHS)

    def test_mutation_body_is_bounded_json_and_rejects_filesystem_paths(self):
        import json
        body = json.dumps({"confirmed": True}).encode("utf-8")
        self.assertEqual(
            MODULE.parse_mutation_body(body, "application/json", str(len(body))),
            {"confirmed": True},
        )
        self.assertIsNone(MODULE.parse_mutation_body(body, "text/plain", str(len(body))))
        unsafe = json.dumps({"terminal_path": "/tmp/other-terminal.exe"}).encode("utf-8")
        self.assertIsNone(MODULE.parse_mutation_body(unsafe, "application/json", str(len(unsafe))))
        self.assertIsNone(MODULE.parse_mutation_body(body, "application/json", str(len(body) + 1)))
        self.assertIsNone(MODULE.parse_mutation_body(b"x" * (MODULE.MAX_MUTATION_BODY_BYTES + 1), "application/json", str(MODULE.MAX_MUTATION_BODY_BYTES + 1)))

    def test_gateway_requires_loopback(self):
        self.assertTrue(MODULE.is_loopback("127.0.0.1"))
        self.assertTrue(MODULE.is_loopback("localhost"))
        self.assertFalse(MODULE.is_loopback("0.0.0.0"))
        self.assertFalse(MODULE.is_loopback("213.199.46.25"))

    def test_constant_time_auth_comparison(self):
        self.assertTrue(MODULE.constant_time_equal("a" * 32, "a" * 32))
        self.assertFalse(MODULE.constant_time_equal("a" * 32, "b" * 32))
        self.assertFalse(MODULE.constant_time_equal("", "a" * 32))

    def test_multi_account_routes_are_isolated_and_loopback_only(self):
        import json
        routes = MODULE.load_account_routes(json.dumps({
            "account-a": {"host": "127.0.0.1", "port": 8765, "token": "a" * 32},
            "account-b": {"host": "localhost", "port": 8775, "token": "b" * 32},
        }))
        config = {"account_routes": routes, "account_id": "", "companion_host": "127.0.0.1", "companion_port": 8765, "companion_token": "legacy"}
        self.assertEqual(MODULE.resolve_account_route(config, "account-a")["companion_port"], 8765)
        self.assertEqual(MODULE.resolve_account_route(config, "account-b")["companion_port"], 8775)
        self.assertNotEqual(MODULE.resolve_account_route(config, "account-a")["companion_token"], MODULE.resolve_account_route(config, "account-b")["companion_token"])
        self.assertIsNone(MODULE.resolve_account_route(config, "account-c"))

    def test_multi_account_routes_reject_public_hosts_and_weak_tokens(self):
        import json
        with self.assertRaises(ValueError):
            MODULE.load_account_routes(json.dumps({"a": {"host": "0.0.0.0", "port": 8765, "token": "x" * 32}}))
        with self.assertRaises(ValueError):
            MODULE.load_account_routes(json.dumps({"a": {"host": "127.0.0.1", "port": 8765, "token": "short"}}))
        with self.assertRaises(ValueError):
            MODULE.load_account_routes("not-json")

    def test_legacy_single_account_route_remains_supported(self):
        config = {"account_routes": {}, "account_id": "account-a", "companion_host": "127.0.0.1", "companion_port": 8765, "companion_token": "t" * 32}
        self.assertEqual(MODULE.resolve_account_route(config, "account-a")["companion_port"], 8765)
        self.assertIsNone(MODULE.resolve_account_route(config, "account-b"))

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
