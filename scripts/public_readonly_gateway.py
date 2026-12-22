#!/usr/bin/env python3
"""Authenticated, allowlisted, read-only HTTP gateway to one Companion instance.

This process is intended to bind to 127.0.0.1 behind Nginx. It never exposes
the Companion port, never accepts mutations, and binds each instance to one
Supabase trading-account ID.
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


class ReadOnlyGatewayHandler(BaseHTTPRequestHandler):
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
        self.send_header("X-Read-Only-Mode", "enforced")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:
        cfg = self.server.gateway_config
        parsed = urlsplit(self.path)
        path = parsed.path

        if path not in ALLOWED_PATHS:
            self.send_json(404, {"error": "NOT_FOUND"})
            return

        auth = self.headers.get("Authorization", "")
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not constant_time_equal(bearer, cfg["api_key"]):
            self.send_json(401, {"error": "UNAUTHORIZED"})
            return

        requested_account = self.headers.get("X-IEA-Account-Id", "").strip()
        if not constant_time_equal(requested_account, cfg["account_id"]):
            self.send_json(403, {"error": "ACCOUNT_ROUTE_MISMATCH"})
            return

        query = validate_query(path, parsed.query)
        if query is None:
            self.send_json(400, {"error": "INVALID_QUERY"})
            return

        upstream_path = path + (("?" + query) if query else "")
        headers = {
            "Authorization": "Bearer " + cfg["companion_token"],
            "Accept": "text/event-stream" if path == "/api/events" else "application/json",
            "Cache-Control": "no-store",
        }
        connection = http.client.HTTPConnection(
            cfg["companion_host"], cfg["companion_port"], timeout=90 if path == "/api/events" else 12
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
                self.send_header("X-Read-Only-Mode", "enforced")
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
            self.send_header("X-Read-Only-Mode", "enforced")
            self.end_headers()
            self.wfile.write(body)
        except (OSError, http.client.HTTPException, BrokenPipeError, ConnectionResetError):
            try:
                self.send_json(503, {"error": "COMPANION_UNAVAILABLE"})
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            connection.close()

    def _deny_mutation(self) -> None:
        self.close_connection = True
        self.send_json(405, {"error": "READ_ONLY_ENFORCED"})

    def do_POST(self) -> None:
        self._deny_mutation()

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


class ReadOnlyGatewayServer(ThreadingHTTPServer):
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

    if not is_loopback(bind_host) or not is_loopback(companion_host):
        raise SystemExit("Refusing non-loopback gateway or Companion binding.")
    if not (1 <= bind_port <= 65535 and 1 <= companion_port <= 65535):
        raise SystemExit("Invalid gateway or Companion port.")
    if len(api_key) < 32 or len(companion_token) < 32 or not account_id:
        raise SystemExit("VPS_ENGINE_API_KEY, MT5_COMPANION_TOKEN (32+ chars), and IEA_ACCOUNT_ID are required.")

    server = ReadOnlyGatewayServer((bind_host, bind_port), ReadOnlyGatewayHandler)
    server.gateway_config = {
        "api_key": api_key,
        "companion_token": companion_token,
        "account_id": account_id,
        "companion_host": companion_host,
        "companion_port": companion_port,
    }
    print(f"Read-only VPS gateway listening on {bind_host}:{bind_port} for one configured account.")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
