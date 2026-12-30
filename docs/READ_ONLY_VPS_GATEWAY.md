# Authenticated account-scoped read-only VPS gateway

The gateway is intentionally **read-only**. It proxies only the explicit GET routes in
`ALLOWED_PATHS` in `scripts/public_readonly_gateway.py`. Every POST, PUT, PATCH,
DELETE, OPTIONS, and HEAD request is rejected with HTTP 405. The gateway does not
forward engine start/stop, MT5 connection, order, position, configuration-apply,
deployment, or other state-changing operations.

## Request path

1. The web application sends a signed-in user's read request to the Vercel API.
2. The Vercel API validates the Supabase session, account ownership, and product entitlement.
3. The Vercel API forwards the request to `https://mt5-api.institutionalea.com` with the server-only `VPS_ENGINE_API_KEY` and the selected `X-IEA-Account-Id`.
4. Nginx proxies to the loopback-only gateway on `127.0.0.1:8766`.
5. The gateway resolves that account to exactly one loopback Companion instance and forwards the GET request using that account's Companion token.
6. The Companion returns monitoring data. Its control endpoints are not reachable through this gateway.

Ports 8765, 5555, and 5556 must remain private. Do not expose them through UFW, public DNS, or Nginx.

## Supported operations

Only explicitly allowlisted GET requests are forwarded. Query parameters are separately
allowlisted and bounded. Arbitrary paths, query parameters, and all non-GET methods are
rejected. This gateway is not an operational control plane and must not be used to start,
stop, pause, resume, connect, disconnect, synchronize, deploy, modify, close, or cancel
trades or orders.

## Account isolation

For a single account, configure the gateway with:

- `IEA_ACCOUNT_ID`
- `MT5_CONTROL_HOST=127.0.0.1`
- `MT5_CONTROL_PORT`
- `MT5_COMPANION_TOKEN` (at least 32 random characters)
- `VPS_ENGINE_API_KEY` (at least 32 random characters)

For multiple accounts, use `IEA_ACCOUNT_ROUTES_JSON` and omit the legacy single-account variables. The value is a JSON object keyed by the Supabase `trading_accounts.id`:

```json
{
  "account-uuid-1": {"host": "127.0.0.1", "port": 8765, "token": "32-or-more-random-characters"},
  "account-uuid-2": {"host": "127.0.0.1", "port": 8775, "token": "32-or-more-random-characters"}
}
```

Every upstream host must be loopback-only, each port must be valid, and each Companion token must be at least 32 characters. Do not put real secrets in this example or commit actual values.

## Safe account profile

Keep every account in monitoring-only mode while the web integration is being validated.
Do not enable live trading or expose trading controls. Keep `LIVE_TRADING_ENABLED=false`
and do not start the engine or EA during this integration stage.

## Companion service

The account Companion must bind to loopback. The public gateway service runs as a separate
restricted user. Keep Nginx as the only public HTTPS entry point.

## Validation before use

- Confirm the selected Supabase account belongs to the signed-in user.
- Confirm the gateway routes the account ID to the correct Companion token/port.
- Confirm the authenticated gateway returns monitoring data for the intended account only.
- Confirm unauthenticated requests return 401 and unknown account IDs return 403.
- Confirm every non-GET method is rejected with 405.
- Confirm the MT5 bridge and EA remain stopped and live authorization remains false.

## Secret handling

Never commit Companion tokens, `VPS_ENGINE_API_KEY`, broker passwords, Telegram credentials, Supabase service-role keys, or private signing keys. Keep environment files root-owned and readable only by the required service account/group. Rotate any secret that has been pasted into chat, a ticket, a log, or a repository.
