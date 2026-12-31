#!/usr/bin/env python3
"""Authenticated, allowlisted account-control gateway to isolated Companion instances.

This process binds to 127.0.0.1 behind Nginx, never exposes Companion ports,
and binds each request to one Supabase trading-account ID.
"""
from __future__ import annotations

import hmac
import http.client
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit


ALLOWED_PATHS = {
    "/api/status",
    "/api/engine/status",
    "/api/config",
    "/api/config/history",
    "/api/operations",
    "/api/errors",
    "/api/risk/decisions",
    "/api/alerts/settings",
    "/api/btcusd/status",
    "/api/ati/status",
    "/api/ati/audits",
    "/api/ati/candidates",
    "/api/ati/execution",
    "/api/ati/reports/daily",
    "/api/ati/reports/weekly",
    "/api/health",
    "/api/health/selfcheck",
    "/api/mt5/snapshot",
    "/api/trades/history",
    "/api/trades/replay",
    "/api/trades/screenshots",
    "/api/alerts",
    "/api/audit",
    "/api/market/candles",
    "/api/chart/drawings",
    "/api/analytics/equity",
    "/api/signals",
    "/api/logs",
    "/api/events",
    "/api/mobile-sync/cloud-bundle",
    "/api/sync/health",
}

QUERY_KEYS = {
    "/api/errors": {"status"},
    "/api/logs": {"limit", "severity", "instrument", "component", "ticket", "correlation_id"},
    "/api/trades/replay": {"ticket", "tf"},
    "/api/trades/screenshots": {"ticket"},
    "/api/market/candles": {"symbol", "tf", "count", "from", "to"},
    "/api/chart/drawings": {"symbol", "tf", "count"},
    "/api/mobile-sync/cloud-bundle": {"candles", "drawings", "limit"},
}


def constant_time_equal(left: str, right: str) -> bool:
    return bool(left and right) and hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def is_loopback(host: str) -> bool:
    return host.strip().lower() in {"127.0.0.1", "localhost", "::1"}


def load_account_routes(raw: str) -> dict[str, dict[str, object]]:
    """Parse the protected gateway account map without accepting public upstreams."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("IEA_ACCOUNT_ROUTES_JSON must be valid JSON") from exc
    if not isinstance(parsed, dict) or not parsed:
        raise ValueError("IEA_ACCOUNT_ROUTES_JSON must be a non-empty object")

    routes: dict[str, dict[str, object]] = {}
    for account_id, route in parsed.items():
        if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", account_id):
            raise ValueError("Invalid account ID in IEA_ACCOUNT_ROUTES_JSON")
        if not isinstance(route, dict):
            raise ValueError("Each account route must be an object")
        host = str(route.get("host", "127.0.0.1")).strip()
        token = str(route.get("token", ""))
        try:
            port = int(route.get("port", 0))
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid Companion port in account route") from exc
        if not is_loopback(host):
            raise ValueError("Account Companion hosts must be loopback-only")
        if not 1 <= port <= 65535:
            raise ValueError("Invalid Companion port in account route")
        if len(token) < 32:
            raise ValueError("Each account Companion token must contain at least 32 characters")
        routes[account_id] = {"companion_host": host, "companion_port": port, "companion_token": token}
    return routes


def resolve_account_route(config: dict, account_id: str) -> dict[str, object] | None:
    """Resolve exactly one account to its private Companion socket."""
    routes = config.get("account_routes") or {}
    if routes:
        return routes.get(account_id)
    if account_id != config.get("account_id"):
        return None
    return {
        "companion_host": config["companion_host"],
        "companion_port": config["companion_port"],
        "companion_token": config["companion_token"],
    }


def validate_query(path: str, raw_query: str) -> str | None:
    parsed = parse_qs(raw_query, keep_blank_values=False, strict_parsing=False)
    allowed = QUERY_KEYS.get(path, set())
    if any(key not in allowed for key in parsed):
        return None

    clean: dict[str, str] = {}
    for key, values in parsed.items():
        if len(values) != 1:
            return None
        value = values[0]
        if len(value) > 120 or any(ord(ch) < 32 for ch in value):
            return None
        clean[key] = value

    if path in {"/api/logs", "/api/mobile-sync/cloud-bundle"} and "limit" in clean:
        try:
            maximum = 500 if path == "/api/logs" else 120
            clean["limit"] = str(max(1, min(maximum, int(clean["limit"]))))
        except ValueError:
            return None
    if path in {"/api/trades/replay", "/api/trades/screenshots"}:
        if "ticket" in clean and not re.fullmatch(r"[0-9]{1,20}", clean["ticket"]):
            return None
    if path == "/api/trades/replay":
        if "tf" in clean and not re.fullmatch(r"(M1|M5|M15|M30|H1|H4|D1|W1|MN1)", clean["tf"].upper()):
            return None
    if path == "/api/logs":
        if "severity" in clean and clean["severity"].upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            return None
        for key in ("instrument", "component", "correlation_id"):
            if key in clean and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", clean[key]):
                return None
        if "ticket" in clean and not re.fullmatch(r"[0-9]{1,20}", clean["ticket"]):
            return None
    if path in {"/api/market/candles", "/api/chart/drawings"}:
        if "symbol" in clean and not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", clean["symbol"]):
            return None
        if "tf" in clean and not re.fullmatch(r"(M1|M5|M15|M30|H1|H4|D1|W1|MN1)", clean["tf"].upper()):
            return None
        if "count" in clean:
            try:
                clean["count"] = str(max(1, min(500, int(clean["count"]))))
            except ValueError:
                return None
        for key in ("from", "to"):
            if key in clean and not re.fullmatch(r"[0-9T:Z+.-]{1,40}", clean[key]):
                return None
    if path == "/api/mobile-sync/cloud-bundle":
        for key in ("candles", "drawings"):
            if key in clean and clean[key] not in {"0", "1"}:
                return None

    return urlencode(clean)


class AccountControlGatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "IEA-ReadOnly-Gateway"
    sys_version = ""

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:
        cfg = self.server.gateway_config
        parsed = urlsplit(self.path)
        path = parsed.path

        # Liveness endpoint intentionally bypasses account/API authentication and
        # returns no account, credential, or upstream details. Keep it safe for
        # load balancers and local service supervisors.
        if path in ("/healthz", "/health"):
            self.send_json(200, {
                "status": "ok",
                "service": "institutional-ea-public-gateway",
            })
            return

        if path not in ALLOWED_PATHS:
            self.send_json(404, {"error": "NOT_FOUND"})
            return

        auth = self.headers.get("Authorization", "")
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not constant_time_equal(bearer, cfg["api_key"]):
            self.send_json(401, {"error": "UNAUTHORIZED"})
            return

        requested_account = self.headers.get("X-IEA-Account-Id", "").strip()
        account_route = resolve_account_route(cfg, requested_account)
        if not account_route:
            self.send_json(403, {"error": "ACCOUNT_ROUTE_MISMATCH"})
            return

        query = validate_query(path, parsed.query)
        if query is None:
            self.send_json(400, {"error": "INVALID_QUERY"})
            return

        upstream_path = path + (("?" + query) if query else "")
        headers = {
            "Authorization": "Bearer " + str(account_route["companion_token"]),
            "Accept": "text/event-stream" if path == "/api/events" else "application/json",
            "Cache-Control": "no-store",
        }
        connection = http.client.HTTPConnection(
            str(account_route["companion_host"]), int(account_route["companion_port"]), timeout=90 if path == "/api/events" else 12
        )
        try:
            connection.request("GET", upstream_path, headers=headers)
            upstream = connection.getresponse()
            content_type = upstream.getheader("Content-Type", "application/json")

            if path == "/api/events":
                self.send_response(upstream.status)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache, no-transform")
                self.send_header("Connection", "keep-alive")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                while True:
                    chunk = upstream.read(4096)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
                return

            body = upstream.read(8 * 1024 * 1024 + 1)
            if len(body) > 8 * 1024 * 1024:
                self.send_json(502, {"error": "UPSTREAM_RESPONSE_TOO_LARGE"})
                return
            self.send_response(upstream.status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (OSError, http.client.HTTPException, BrokenPipeError, ConnectionResetError):
            try:
                self.send_json(503, {"error": "COMPANION_UNAVAILABLE"})
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            connection.close()

    def do_POST(self) -> None:
        self._deny_mutation()

    def _deny_mutation(self) -> None:
        self.send_json(405, {"error": "METHOD_NOT_ALLOWED"})

    def do_PUT(self) -> None:
        self._deny_mutation()

    def do_PATCH(self) -> None:
        self._deny_mutation()

    def do_DELETE(self) -> None:
        self._deny_mutation()

    def do_OPTIONS(self) -> None:
        self._deny_mutation()

    def do_HEAD(self) -> None:
        self._deny_mutation()


class AccountControlGatewayServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    bind_host = os.environ.get("IEA_PUBLIC_GATEWAY_HOST", "127.0.0.1").strip()
    bind_port = int(os.environ.get("IEA_PUBLIC_GATEWAY_PORT", "8766"))
    companion_host = os.environ.get("MT5_CONTROL_HOST", "127.0.0.1").strip()
    companion_port = int(os.environ.get("MT5_CONTROL_PORT", "8765"))
    api_key = os.environ.get("VPS_ENGINE_API_KEY", "")
    companion_token = os.environ.get("MT5_COMPANION_TOKEN", "")
    account_id = os.environ.get("IEA_ACCOUNT_ID", "").strip()
    account_routes = load_account_routes(os.environ.get("IEA_ACCOUNT_ROUTES_JSON", ""))

    if not is_loopback(bind_host) or not is_loopback(companion_host):
        raise SystemExit("Refusing non-loopback gateway or Companion binding.")
    if not (1 <= bind_port <= 65535 and 1 <= companion_port <= 65535):
        raise SystemExit("Invalid gateway or Companion port.")
    if len(api_key) < 32:
        raise SystemExit("VPS_ENGINE_API_KEY must contain at least 32 characters.")
    if account_routes:
        if account_id or companion_token:
            raise SystemExit("Use either IEA_ACCOUNT_ROUTES_JSON or the legacy single-account variables, not both.")
    elif len(companion_token) < 32 or not account_id:
        raise SystemExit("Single-account mode requires MT5_COMPANION_TOKEN (32+ chars) and IEA_ACCOUNT_ID.")

    server = AccountControlGatewayServer((bind_host, bind_port), AccountControlGatewayHandler)
    server.gateway_config = {
        "api_key": api_key,
        "companion_token": companion_token,
        "account_id": account_id,
        "account_routes": account_routes,
        "companion_host": companion_host,
        "companion_port": companion_port,
    }
    account_count = len(account_routes) if account_routes else 1
    print(f"Authenticated VPS control gateway listening on {bind_host}:{bind_port} for {account_count} configured account route(s).")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
