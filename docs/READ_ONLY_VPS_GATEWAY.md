# Secure read-only VPS gateway

## Hostname responsibilities

- `www.institutionalea.com` is the public frontend.
- `api.institutionalea.com` is the central Vercel API. It verifies Supabase identity, entitlement and account ownership before calling the VPS.
- `mt5-api.institutionalea.com` is this VPS read-only gateway. It accepts only the server-to-server key and account ID from the central API; it is never called directly by browser code.

DNS for `mt5-api.institutionalea.com` must resolve to the Contabo VPS public IP. Do not point `api.institutionalea.com` at this VPS.

## Scope and safety

This gateway exposes only approved GET endpoints from the selected account's authenticated Companion instance. It does not expose Companion ports, accepts no POST/PUT/PATCH/DELETE requests, and is bound to loopback. Do not start the trading engine or MT5 as part of this gateway installation. Keep execution in DEMO with live trading disabled, and do not attach the current unreviewed EA.

The gateway supports legacy single-account mode and a multi-account router. In multi-account mode, one public gateway binds to 127.0.0.1:8766 and routes each verified `X-IEA-Account-Id` to exactly one Companion loopback host/port/token from the protected `IEA_ACCOUNT_ROUTES_JSON` map. Each account still has its own MT5 terminal, Wine prefix, Companion process, bridge and engine identity. The Vercel API rejects users with zero active accounts and requires an explicit accountId when more than one active account is owned. Provision real `trading_accounts` rows through the approved account-provisioning workflow; never fabricate account records.

## Required account environment

The account's protected /etc/institutional-ea/accounts/<slug>.env must contain:

- IEA_ACCOUNT_ID: exact public.trading_accounts.id for this isolated account.
- MT5_CONTROL_HOST=127.0.0.1
- MT5_CONTROL_PORT: Companion port (default 8765).
- MT5_COMPANION_TOKEN: a random token of at least 32 characters; use the same value for the Companion process and this gateway.
- VPS_ENGINE_API_KEY: a separate random token of at least 32 characters; configure the same value as a server-only Vercel environment variable.

Generate secrets on the VPS with openssl rand -hex 32. Never commit the resulting values, paste them into chat, or put them in frontend VITE_ variables. Keep the env file root-owned and readable only by the matching account service group (normally mode 0640).

## Companion monitoring-only startup (required for dashboard-only VPS)

For a read-only dashboard deployment, start the Companion with `--read-only-monitoring` (or set `IEA_READ_ONLY_MONITORING=1`). This mode **keeps the MT5 auto-connect and read synchronization loop active**, disables Telegram command polling, and rejects POST/PUT/PATCH/DELETE requests with HTTP 405 at the Companion API itself. It is monitoring-only, not disconnected. Keep the Companion bound to `127.0.0.1`; do not expose port 8765. The public gateway remains a separate allowlisted GET-only layer. Run the MT5 terminal in a verified DEMO account for account snapshots and candle reads; do not attach an EA or start order-execution services for this dashboard-only deployment.

Example command (run as the dedicated account service user, with its protected environment file loaded):

```bash
python -m companion.service.main --host 127.0.0.1 --port 8765 --project-root /opt/institutional-ea/app/engine --data-dir /var/lib/institutional-ea/demo --read-only-monitoring
```

Start only the account-scoped MT5 terminal/Companion services needed for read access. Do not start the strategy execution engine, trading bridge command path, or EA. Confirm the terminal is DEMO and that the Companion reports `CONNECTED` before expecting account or candle data.

## Multi-account gateway environment

For multiple accounts, run one router service rather than one gateway template instance per account (the template's default listener port is shared and cannot be bound by several instances). Create a dedicated `iea-gateway` service user and a root-owned `/etc/institutional-ea/public-gateway.env` readable only by that group (mode 0640). Configure:

- `VPS_ENGINE_API_KEY`: shared server-to-server key, at least 32 random characters.
- `IEA_ACCOUNT_ROUTES_JSON`: JSON object keyed by the exact `trading_accounts.id`. Each value contains `host` (must be loopback), `port` (that account's unique Companion port), and `token` (that account's unique Companion token, at least 32 characters).

Example structure only — replace every placeholder on the VPS; never commit actual credentials:

```dotenv
VPS_ENGINE_API_KEY=<unique-server-to-server-secret>
IEA_ACCOUNT_ROUTES_JSON='{"account-a":{"host":"127.0.0.1","port":8765,"token":"<account-a-companion-token>"},"account-b":{"host":"127.0.0.1","port":8775,"token":"<account-b-companion-token>"}}'
```

Install `deploy/systemd/institutional-ea-public-gateway.service` and enable `institutional-ea-public-gateway.service`. Do not set `IEA_ACCOUNT_ID` or `MT5_COMPANION_TOKEN` in this mode. The router validates account IDs, loopback-only hosts, valid ports and minimum token lengths at startup; unknown account IDs are rejected. The Vercel server uses the common `VPS_ENGINE_API_KEY`, and its verified account ID selects the isolated route.

## Install after account provisioning

1. Confirm the Companion service is already configured for this account, listens only on 127.0.0.1:<MT5_CONTROL_PORT>, and uses the same MT5_COMPANION_TOKEN.
2. Install deploy/systemd/institutional-ea-public-gateway@.service into /etc/systemd/system/.
3. Install deploy/nginx/mt5-api.institutionalea.com.conf.example as the Nginx site for mt5-api.institutionalea.com.
4. Validate Nginx with sudo nginx -t, reload only after it passes, and enable the gateway instance only after the account env file and Companion service are verified.
5. Permit inbound TCP 80/443 only. Never open ports 8765 or 8766 to the internet.
6. After DNS resolves to this VPS and the HTTP proxy responds correctly, issue TLS with Certbot for mt5-api.institutionalea.com; then enforce HTTPS.

## Safe Nginx hostname migration

The previous deployment may have an enabled Nginx site named `api.institutionalea.com`. Back it up before changing anything. Do not overwrite it until the new DNS/Vercel ownership has been planned.

Example commands (adjust the checkout path only if the engine repository is installed elsewhere):

```bash
sudo cp -a /etc/nginx/sites-available/api.institutionalea.com /root/api.institutionalea.com.pre-migration.bak 2>/dev/null || true
sudo install -m 0644 /opt/institutional-ea/app/engine/deploy/nginx/mt5-api.institutionalea.com.conf.example /etc/nginx/sites-available/mt5-api.institutionalea.com
sudo ln -sfn /etc/nginx/sites-available/mt5-api.institutionalea.com /etc/nginx/sites-enabled/mt5-api.institutionalea.com
sudo nginx -t
```

Only after `nginx -t` succeeds, reload Nginx:

```bash
sudo systemctl reload nginx
```

Once `mt5-api.institutionalea.com` resolves to this VPS and HTTP routing works, issue its certificate:

```bash
sudo certbot --nginx -d mt5-api.institutionalea.com
sudo nginx -t && sudo systemctl reload nginx
```

After confirming the Vercel project has claimed `api.institutionalea.com` and its DNS record points to Vercel, disable the old VPS Nginx site for that hostname (keep the backup):

```bash
if [ -L /etc/nginx/sites-enabled/api.institutionalea.com ]; then
  sudo rm /etc/nginx/sites-enabled/api.institutionalea.com
fi
sudo nginx -t && sudo systemctl reload nginx
```

Do not remove or rename the VPS gateway service, Companion service, account environment files, or MT5 terminal data as part of this hostname migration. Do not expose ports 8765 or 8766.

## Central API (Vercel) server environment

Set these as server-side environment variables (Production and Preview only if required):

- SUPABASE_URL=https://<project-ref>.supabase.co
- SUPABASE_ANON_KEY=<publishable-or-legacy-anon-key>
- VPS_ENGINE_BASE_URL=https://mt5-api.institutionalea.com
- VPS_ENGINE_API_KEY=<same secret as VPS_ENGINE_API_KEY in the account env file>

Do not set SUPABASE_SERVICE_ROLE_KEY for this integration. The Vercel function verifies the bearer token with Supabase Auth and queries trading_accounts using the user's own token so RLS applies.

## Read-only endpoints

The gateway allowlist includes /api/status, /api/engine/status, /api/health, /api/health/selfcheck, /api/mt5/snapshot, /api/trades/history, /api/trades/replay, /api/trades/screenshots, /api/alerts, /api/audit, /api/market/candles, /api/chart/drawings, /api/analytics/equity, /api/signals, /api/logs, /api/events, /api/mobile-sync/cloud-bundle, and /api/sync/health.

Every request must include both Authorization: Bearer <VPS_ENGINE_API_KEY> and X-IEA-Account-Id: <configured-account-id>. The gateway replaces the authorization header with the private Companion token when calling localhost. The browser never receives either VPS secret.

## Acceptance tests before using real account data

- Unauthenticated request to https://mt5-api.institutionalea.com/api/status without the VPS key is rejected.
- Wrong X-IEA-Account-Id is rejected.
- Every mutation method returns HTTP 405.
- A request to /api/engine/start returns HTTP 404.
- ss -lntp shows Companion and gateway bound only to 127.0.0.1.
- Nginx exposes only 80/443; 8765/8766 remain closed externally.
- An authenticated owner can read their account data; a second user cannot.
- SSE reconnect works and returns only sanitized read-only events.
- No EA/order execution is enabled during integration acceptance.

The gateway alone does not create a trading_accounts row or start MT5. Provision the account through the approved account-provisioning workflow first.
