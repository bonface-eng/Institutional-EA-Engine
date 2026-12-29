# Authenticated account-scoped VPS control gateway

> The legacy filename is retained so existing systemd installations do not break. This gateway is **not read-only**: it exposes a strict allowlist of authenticated GET and POST operations for the account-bound Companion service.

## Request path

1. The web application sends the signed-in user's request to the Vercel API.
2. The Vercel API validates the Supabase session, account ownership, and product entitlement.
3. The Vercel API forwards the request to `https://mt5-api.institutionalea.com` with the server-only `VPS_ENGINE_API_KEY` and the selected `X-IEA-Account-Id`.
4. Nginx proxies to the loopback-only gateway on `127.0.0.1:8766`.
5. The gateway resolves that account to exactly one loopback Companion instance and forwards the request using that account's Companion token.
6. The Companion validates its own token and dispatches only its implemented control routes.

Ports 8765, 5555, and 5556 must remain private. Do not expose them through UFW, public DNS, or Nginx.

## Supported operations

The gateway permits only the read routes in `ALLOWED_PATHS` and the explicit POST routes in `MUTATION_PATHS` in `scripts/public_readonly_gateway.py`. It does not proxy arbitrary paths or methods.

Operational controls include engine start/stop/restart/pause/resume/emergency stop, MT5 connect/disconnect/sync and protected EA deployment, position modification/closure, pending-order cancellation, validated configuration changes, allowlisted operations, error resolution, log clearing, alerts, and supported mobile/ATI operations.

POST requests must be JSON objects no larger than 64 KiB. Client-supplied terminal or filesystem paths are rejected. Emergency-stop, clear-emergency-stop, close-all, and cancel-all operations require explicit confirmation. The Companion remains the authoritative validator for each operation.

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

## Account execution profiles

The protected per-account file is `/etc/institutional-ea/accounts/<account>.env`. The Companion systemd template loads this file so that the Companion, engine child process, and bridge use the same account-scoped identity.

Safe defaults:

```ini
IEA_ACCOUNT_LOGIN=12345678
IEA_BROKER_SERVER=Broker-Demo
IEA_ACCOUNT_PROFILE=DEMO
EXECUTION_MODE=DEMO
LIVE_TRADING_ENABLED=false
IEA_BRIDGE_ONLY=true
IEA_CENT_DISPLAY_FACTOR=1
IEA_PROP_FIRM_RULESET=
```

A non-demo profile must be provisioned individually and must match the actual MT5 account identity:

| Profile | Execution mode | Required checks |
|---|---|---|
| `DEMO` | `DEMO` | Broker reports DEMO; live flag remains false |
| `LIVE` | `REAL` | Broker reports REAL; login and server match protected account env |
| `PROP` | `PROP` | Explicit prop profile and configured firm rules; account identity must match |
| `CENT` | `REAL` | Broker-verified cent denomination and factor greater than 1 |
| `RETAIL` | `RETAIL` | Explicit account identity and live authorization |

Only after the account, EA, risk profile, and broker compatibility have been verified should an operator set `LIVE_TRADING_ENABLED=true` for that account. The dashboard configuration must also request the corresponding execution mode. The engine refuses live start unless both the protected environment and configuration authorize it, the MT5 login/server match, and the EA bridge confirms the account. The EA is explicitly enabled only after those checks; stopping or emergency-stopping the engine sends DISABLE to the EA.

The engine includes separate LIVE, PROP, and RETAIL risk profiles and cent-account denomination detection. A generic PROP profile is not a substitute for a firm's current rulebook: configure and verify that firm's daily loss, overall drawdown, trailing/static drawdown, news, weekend, minimum-day, and lot-size restrictions before enabling a funded or evaluation account. Do not assume that every prop firm allows the same instruments or execution style.

## Companion service

The account Companion must run without a read-only flag. The supported unit template is `deploy/systemd/institutional-ea-companion@.service`; it loads the account environment and the Companion token file, binds to loopback, and keeps systemd filesystem protections enabled.

The public gateway service remains loopback-only and runs as a separate restricted user. Keep Nginx as the only public HTTPS entry point.

## EA deployment bootstrap

The protected EA deployment operation uses `MT5_EXECUTABLE_PATH` and `MT5_DATA_DIR` from the account environment; browser-supplied filesystem paths are rejected. On Linux, compilation is attempted with Wine and `xvfb-run` when available. The first EA installation is a bootstrap exception: the bridge cannot authenticate before an EA is attached, so the initial source copy/compile/chart attachment must be performed locally by an operator. Once the EA is connected and the account profile is verified, subsequent deployments can use the authenticated API.

## Validation before live use

- Confirm the selected Supabase account belongs to the signed-in user.
- Confirm the gateway routes the account ID to the correct Companion token/port.
- Confirm the MT5 bridge handshake matches both `IEA_ACCOUNT_LOGIN` and `IEA_BROKER_SERVER`.
- Confirm the EA source is reviewed and compiled for the account's profile; do not overwrite an untracked VPS EA source without comparing it.
- Confirm the broker reports the expected trade mode, currency, margin mode, contract size, volume step, symbol names, and trading permissions.
- Confirm the correct risk profile and firm-specific restrictions are active.
- Verify start, pause, resume, stop, emergency-stop, close, and cancellation on a dedicated test account before using funded capital.
- Keep live authorization false for every account not explicitly provisioned.

## Secret handling

Never commit Companion tokens, `VPS_ENGINE_API_KEY`, broker passwords, Telegram credentials, Supabase service-role keys, or private signing keys. Keep environment files root-owned and readable only by the required service account/group. Rotate any secret that has been pasted into chat, a ticket, a log, or a repository.
