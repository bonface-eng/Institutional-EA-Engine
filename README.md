# Institutional EA Engine

## Current production domain boundary

- Public frontend: `https://www.institutionalea.com`
- Central application API (Vercel): `https://api.institutionalea.com`
- Contabo VPS authenticated account-control gateway: `https://mt5-api.institutionalea.com` (VPS `213.199.46.25`)

This repository's current Ubuntu/Python account-control gateway is exposed only through the `mt5-api.institutionalea.com` Nginx virtual host. The central API is hosted by Vercel and calls this gateway server-to-server. Do not configure the VPS Nginx site or VPS DNS to claim `api.institutionalea.com`. The browser must never call the VPS gateway directly.

For the authoritative deployment steps, follow [`docs/READ_ONLY_VPS_GATEWAY.md`](docs/READ_ONLY_VPS_GATEWAY.md). Older Windows/NSSM gateway notes elsewhere in this README are historical and do not describe the current Contabo Ubuntu deployment.

---

# Institutional Multi-Timeframe MT5 Algorithmic Day-Trading Bot

[![Platform](https://img.shields.io/badge/Platform-MetaTrader%205%20%7C%20Python%203.10%2B-blue.svg)]()
[![Architecture](https://img.shields.io/badge/Architecture-Python%20%2B%20MQL5%20%2B%20Companion-orange.svg)]()

Institutional EA is a MetaTrader 5 trading system with a Python strategy and risk engine, an MQL5 bridge, a Windows control companion, and a read-only Android companion. It contains multi-timeframe market-structure and liquidity analysis, configurable position sizing and portfolio checks, broker order validation, trade management, notifications, and monitoring tools.

The repository also includes research and optional components for volatility/regime analysis, strategy evaluation, and adaptive learning. Their presence does not mean every module is enabled in a given configuration, that results are calibrated for every broker, or that the system is profitable. Trading results and execution quality must be evaluated on the intended broker and account using controlled demo testing.

---

## 1. System Architecture

```
                    ┌──────────────────────────────────────────────┐
                    │               MetaTrader 5                   │
                    │  ┌────────────────────────────────────────┐  │
                    │  │           PythonBridgeEA.mq5           │  │
                    │  │  - Account, symbol and market data     │  │
                    │  │  - Native order checks and execution   │  │
                    │  │  - Position and order responses        │  │
                    │  └──────────────────┬─────────────────────┘  │
                    └─────────────────────┼────────────────────────┘
                                          │ Local TCP socket bridge
                    ┌─────────────────────┴────────────────────────┐
                    │            Python Algorithmic Engine         │
                    │  ┌────────────────────────────────────────┐  │
                    │  │ src/core + src/smc + src/strategies    │  │
                    │  │  - Data analysis and setup generation  │  │
                    │  └──────────────────┬─────────────────────┘  │
                    │                     │                        │
                    │  ┌──────────────────┴─────────────────────┐  │
                    │  │ src/risk + src/execution              │  │
                    │  │  - Sizing, risk checks and order flow  │  │
                    │  │  - Position and trade lifecycle logic │  │
                    │  └──────────────────┬─────────────────────┘  │
                    │                     │                        │
                    │  ┌──────────────────┴─────────────────────┐  │
                    │  │ src/notifications/ and companion events│  │
                    │  │  - Telegram notifications and commands │  │
                    │  │  - Companion state and event streams  │  │
                    │  └──────────────────┬─────────────────────┘  │
                    └─────────────────────┼────────────────────────┘
                                          ├── Windows Companion (Electron/React)
                                          ├── Android Companion (Expo, read-only)
                                          └── Telegram Bot API (optional)
```

### Directory Structure
```
├── mql5/
│   ├── Experts/PythonBridgeEA.mq5   # Native MT5 Expert Advisor bridge (compiled with MetaEditor)
│   └── Sounds/                     # Native audio cues (signal.wav, trade.wav, alert.wav)
├── src/
│   ├── core/                       # Orchestrator, data contracts, sessions and config
│   ├── data/                       # Multi-timeframe loader, UTC conversion, broker cost model
│   ├── smc/                        # Liquidity levels, market structure, FVG/OB, MTF analyzer
│   ├── regime/                     # Regime classification components
│   ├── risk/                       # Position sizing, portfolio risk and trade management
│   ├── manual_mgmt/                # Manual-position detection, assessment and management
│   ├── execution/                  # Pre-trade checks, MT5 bridge client and order management
│   │   └── analytics/              # Execution cost, spread and idempotency components
│   ├── monitoring/                 # CLI dashboard, CUSUM decay guard, PSI feature drift, deal reconciler
│   ├── notifications/              # Telegram feed manager, transport, commands, formatting
│   └── learning/                   # Research, evaluation and adaptive-learning components
├── companion/
│   ├── database/                   # Embedded SQLite WAL schema, migrations & CompanionRepository
│   ├── service/                    # Local control service, MT5 sync and event streams
│   │   ├── api/                    # Authenticated REST API and SSE server
│   │   ├── configuration/          # Config validation and history
│   │   ├── mt5/                    # MT5 sync, account checks and deployment helpers
│   │   ├── operations/             # Fixed-allowlist PowerShell & script Operations Runner
│   │   ├── orchestration/          # Single-instance EngineController (start/pause/stop/emergency)
│   │   └── security/               # Token auth, localhost bind guard & secret redaction
│   ├── electron/                   # Electron main & preload IPC bridge
│   └── src/                        # React + TypeScript desktop companion UI
├── apps/arcadefx/                  # Arcade Fx / Institutional EA companion web portal & API
├── apps/mobile/                    # Expo Android/iOS read-only companion
├── apps/web/                       # Vite web app for account and product flows
├── supabase/                       # Cloud pairing, sync and account-related functions
├── config/
│   ├── account_tiers.json          # Configured account-size profiles and thresholds
│   ├── account_profiles.json       # DEMO, LIVE, and PROP firm parameters
│   ├── instruments.json            # Per-instrument settings, broker aliases and thresholds
│   ├── settings.json               # Runtime mode, symbols and bridge settings
│   ├── risk_config.json            # Daily-loss entry lock, sizing and portfolio limits
│   ├── sessions.json               # London, NY, Asian session definitions
│   ├── symbols.json                # Per-symbol minimum history and parameters
│   └── strategy_config.json        # Strategy behavior and analysis settings
├── scripts/
│   ├── start_supervisor.bat        # Launches supervisor (bridge server + trading bot)
│   ├── supervisor.py               # Process supervisor with heartbeat & auto-recovery
│   ├── run_bridge_server.py        # Starts standalone IPC bridge server
│   ├── start_bot.py                # Authoritative application entry point
│   ├── run_validation.py           # Quantitative validation suite (DSR, PBO, Monte Carlo)
│   ├── generate_sizing_table.py    # Sizing matrix generator for $5-$50k accounts
│   ├── promotion_check.py          # Stage 8 empirical promotion gate evaluation (fail-closed)
│   ├── verify_deep.py              # Deep architecture and regression test
│   └── verify_all.py               # Comprehensive end-to-end regression suite
├── tests/                          # Python tests; JS/TS tests are in workspaces and packages
├── reports/                        # Sizing matrices, market profiles, validation reports
├── docs/                           # ARCHITECTURE.md, STRATEGY.md, SECURITY.md
├── CHANGELOG.md                    # Detailed version history and defect resolutions
├── requirements.txt                # Pinned Python package dependencies
└── README.md                       # Complete deployment & operations manual
```

---

## 2. Prerequisites & Requirements

- **Operating System:** Windows 10, Windows 11, or Windows Server 2019/2022.
- **MetaTrader 5:** Build 4150 or newer with 64-bit `metaeditor64.exe`.
- **Python:** Python 3.10 or newer (tested on Python 3.12 64-bit).
- **Network / Proxy (Optional):** SOCKS5 / HTTP proxy supported via `.env` for environments requiring routed connections.

### Python Dependencies
Install required packages via `pip`:
```bash
pip install -r requirements.txt
```
Key libraries:
- `MetaTrader5` (Official MT5 Python IPC library)
- `python-dotenv` (Secure environment credential loader)
- `numpy` (Fast vector calculations for liquidity and volatility)
- `requests` (HTTP transport fallback)

---

## 3. Installation & Setup

### Step 1: Copy and Compile the MQL5 EA
1. Open MetaTrader 5 and press `F4` to open **MetaEditor**.
2. Copy `mql5/Experts/PythonBridgeEA.mq5` into your MetaTrader 5 terminal directory:
   `<MT5_DATA_FOLDER>/MQL5/Experts/PythonBridgeEA.mq5`
3. Copy audio files from `mql5/Sounds/` into `<MT5_DATA_FOLDER>/MQL5/Sounds/`.
4. In MetaEditor, open `PythonBridgeEA.mq5` and click **Compile** (`F7`).
   *Ensure the compiler outputs: `0 errors, 0 warnings`.*

### Step 2: Configure MetaTrader 5 Terminal Permissions
1. In MetaTrader 5, navigate to **Tools** > **Options** (`Ctrl+O`) > **Expert Advisors**.
2. Check **Allow Algo Trading**.
3. Check **Allow WebRequest for listed URL** and add:
   ```
   https://api.telegram.org
   ```
4. Attach `PythonBridgeEA` to **ONE chart only**, using a symbol approved by the configured trading universe (for example, `XAUUSD`). The EA chart timeframe is not a substitute for the Python engine's configured analysis timeframes.

### Step 3: Configure Environment Secrets (.env)
Copy the template `.env.example` to `.env`:
```bash
copy .env.example .env
```
Edit `.env` with your secure credentials:
```ini
# Telegram Bot Token from @BotFather
TELEGRAM_BOT_TOKEN=123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ_example
# Authorized numeric Telegram Chat ID
TELEGRAM_CHAT_ID=123456789
TELEGRAM_ENABLED=true
# Optional proxy URL (e.g. socks5h://127.0.0.1:1080)
TELEGRAM_PROXY=

# Socket Bridge Settings
BRIDGE_HOST=127.0.0.1
BRIDGE_PORT=5555

# Execution Mode: DEMO | LIVE | PROP
EXECUTION_MODE=DEMO
```

> [!WARNING]
> Never commit `.env` or any file containing live tokens to git. `.env` is explicitly ignored in `.gitignore`.

---

## 4. Running the System

### Option A: Running the Standalone Bridge Server
To run the IPC bridge server that connects MT5 to Telegram and logs events:
```bash
python scripts/run_bridge_server.py
```

### Option B: Running the Full Automated Strategy Pipeline
```bash
python scripts/start_bot.py
```

### Option C: Running the Institutional EA Cloud Bot Agent (Interactive Pairing)
Connect your MT5 machine to the [Institutional EA Cloud](https://Institutional EA Cloud) cloud dashboard:
```bash
# Interactive pairing prompt:
python agent/mt5_bot_agent.py

# Or via Windows VPS launcher:
start_mt5_agent.bat

# Or with one-time pairing code directly:
python agent/mt5_bot_agent.py --pair <6-CHAR-CODE>
```
1. Open [https://Institutional EA Cloud](https://Institutional EA Cloud)
2. Navigate to **MT5 Bot** > **Pair MT5 Machine**
3. Click **Generate 10-Minute Pairing Code**
4. Enter the 6-character code into the agent terminal
5. Upon successful verification, the agent connects to the local MT5 terminal, starts telemetry heartbeats, and begins listening for signed cloud control commands (Start, Pause, Resume, Stop, Emergency Actions).

### Option D: Institutional EA Companion Control Centre (Windows Desktop App)
The Companion App (`companion/`) is the central orchestration and control centre for the trading engine, backed by an authenticated Python Local Control Service (`companion/service/`, bound strictly to `127.0.0.1:8765`) and embedded SQLite WAL persistence (`companion/database/`):
```bash
# Run the Python Local Control Service directly:
.\.venv\Scripts\python.exe -m companion.service.main --host 127.0.0.1 --port 8765

# Or launch the Electron Companion Desktop App (auto-starts the Control Service):
cd companion
npm start
```
Key Capabilities:
- **Trading and monitoring interface:** Dashboard, engine controls, market watch, signals, positions and orders, trade history, risk, configuration, MT5 connection, operations, logs, analytics, health, and settings.
- **Demo-first configuration:** The Python app defaults to DEMO. Selecting a real execution mode requires `LIVE_TRADING_ENABLED=true`; account-mode checks also exist in execution and companion paths. Verify the effective config and account mode before use.
- **Fixed-Allowlist Operations Centre:** Executes approved PowerShell and Python maintenance/test operations without arbitrary command execution, with secret redaction and full SQLite audit trails.
- **Persistent Error Centre:** Tracks `ACTIVE` issues with recommended recovery actions and preserves `RESOLVED` history in SQLite.

### Android companion and pairing

The Expo mobile app is intended for read-only monitoring. It can pair to the desktop companion over the local network or use the cloud pairing/sync flow. Pairing issues a separate mobile device credential; local credentials are stored as hashes by the companion service, and paired devices can be revoked. The sync API exposes snapshots and event updates for account, positions, orders, trades, charts, and activity. Mobile does not provide order execution or risk-setting controls. See [docs/MOBILE_REMOTE_ACCESS.md](docs/MOBILE_REMOTE_ACCESS.md) and [docs/mobile-sync.md](docs/mobile-sync.md).

The web app under `apps/web/` contains website, account, and subscription-related flows. It is distinct from the Windows trading companion and local MT5 execution bridge.



---

## 5. Account Profiles & Risk Controls

Risk configuration is loaded from `config/risk_config.json`; account-profile settings are in `config/account_profiles.json`. Values differ by profile and can also be overridden by the selected configuration directory or environment. Review the effective configuration before connecting a terminal.

### Signal analysis

The primary market-structure pipeline combines weekly/daily reference levels, swing structure, liquidity interactions, fair value gaps, order blocks, and lower-timeframe confirmation. Additional components provide session-liquidity, SMT, volatility/regime, and strategy-specific analysis. Which checks are active depends on the runtime configuration.

The multi-timeframe analyzer gives directional votes the following weights: W1 = 1, D1 = 2, H4 = 4, H1 = 2, and M15 = 1. A bullish or bearish score of at least 7 is classified as strong bias; a score of at least 5 is weak bias; otherwise the result is ranging. This weighted classification is one input to setup evaluation. It is not a win probability or a guarantee of direction. See [src/smc/mtf_analyzer.py](src/smc/mtf_analyzer.py) and [src/smc/strategy_engine.py](src/smc/strategy_engine.py).

### Current configuration and daily-loss behavior
The checked-in `config/risk_config.json` sets `risk_percentage` to `0.25`, `max_risk_per_trade_percent` to `2.0`, `max_daily_loss_enabled` to `true`, and `max_daily_loss_percent` to `1.0`. The daily-loss guard currently **blocks new entries after the configured UTC-day equity-loss threshold is reached**. It does not currently reduce size in tiers. The engine keeps its day-start equity baseline and daily-loss state in persisted risk state.

There is also a top-level `MAX_DAILY_LOSS_ENABLED` setting in `config/settings.json`. It maps to a separate legacy field; the portfolio risk engine uses the nested `risk_config.json` setting. Keep both values consistent in deployments to avoid confusing status screens or operators.

### Position-sizing calculation

The sizing engine starts with risk money from the selected account capital basis and risk percentage:

```text
risk_money = capital_base × risk_percent / 100
```

It estimates the stop-loss cash risk for one lot using MT5 `OrderCalcProfit` when available, otherwise symbol tick-size/tick-value data. It adds estimated spread cost and the current fixed commission assumption of 7.0 native-currency units per lot, then calculates and floors raw volume to the broker's lot step:

```text
raw_volume = risk_money / (stop_loss_risk_per_lot + spread_estimate_per_lot + commission_estimate_per_lot)
volume = floor(raw_volume / volume_step) × volume_step
```

The result is bounded by broker symbol limits and may be reduced for margin. A valid stop loss is required. If the floored volume is below the broker's minimum, or another sizing check fails, the sizing engine returns a rejected result; it does not force the minimum lot through. A minimum lot can therefore represent risk above the requested risk budget if it were traded manually, so verify account and symbol suitability before use.

These calculations depend on broker-provided contract specifications and the availability/quality of MT5 data. The fallback estimates and commission assumption are not a guarantee of exact realized loss, fill price, or slippage.

### Other entry and portfolio checks

The entry pipeline also evaluates stop/target validity, reward-to-risk, symbol/session rules, portfolio exposure/capacity, margin, and broker preflight results. Layering uses the order-entry path for strategy-created layers, but manual-management add-ons are sized by their own assessor and passed to the executor separately. Do not assume every entry source shares identical sizing logic.

When the bridge is connected, the order manager can run MT5 `OrderCheck` before submission, handles selected transient failures, reconciles uncertain responses against broker positions/orders, and verifies the resulting position. A preflight timeout may proceed to controlled submission. These checks improve observability and recovery; they cannot guarantee the requested fill price, eliminate slippage, or prevent broker-side rejection.

---

## 6. Startup, Market Data and Readiness

The MQL5 EA opens the configured local socket connection to the Python bridge and exposes account, symbol, candle, order-check, and execution operations. The Python engine requests the configured timeframes, checks for minimum market-history availability, and applies symbol, schedule, spread, risk, and execution checks during the trading cycle. Some freshness and execution filters are configuration-dependent. Check the startup logs and companion health view to confirm the terminal, bridge, and data are actually available; an installed EA or a running process alone does not prove trading readiness.

---

## 7. Structured Telegram Notification Layer & Commands

The bot uses structured notification events, routing policies, and centralized templates under `src/notifications/` (see [`docs/NOTIFICATIONS.md`](docs/NOTIFICATIONS.md)). Delivery depends on Telegram configuration and network availability; local logs and companion events are separate from Telegram delivery.

- **Tier 1 — `LOUD` (Immediate push with sound)**: `TradeSetup`, `TradeOpened`, `TargetHit`, `StopLossHit`, `OrderRejected`, `ConnectionLost`, `DailyLossLimitHit`, `DrawdownWarning`, `MarginWarning`, `BotStopped`, `UnauthorizedAccess`, and escalated `CRITICAL` alerts.
- **Tier 2 — `SILENT` (`disable_notification=true`)**: `BreakEvenMoved`, `PartialClosed`, `SessionOpen`, `SessionClose`, `NewsBlackout`, `DailySummary`, `WeeklySummary`, `BotStarted`, `BotPaused`, `BotResumed`, `ConnectionRestored`, `SpreadWarning`, `DailyLossWarning`, `WarmupProgress`, `ConfigChanged`, `HealthOK`.
- **Tier 3 — `ON_DEMAND` (Logged on disk; never pushed by default)**: Per-bar `NO SETUP`, `SetupSkipped` filter reasons, and raw bar diagnostics (available via `/logs [N]` or `/last [N]`).

### Live Trade Threading, Noise Policy & Security
- **Live Trade Card & Threading**: Posts `TRADE SETUP`, edits the card in-place with a live timeline as the trade opens, moves to break-even, banks partial TP, and closes, and threads replies via `reply_to_message_id` (with automatic fallback to a new card if `editMessageText` fails).
- **Single Pinned Status Card & Transition Alerting**: Replaces 5/15-minute heartbeat spam with one Pinned Status Card edited in place + optional hourly `HealthOK` check + state-transition alerts (`OK -> WARNING -> CRITICAL -> RECOVERED`) with cooldowns and repeat merging.
- **Zero Secrets**: Account numbers are masked (`****0001`), MT5 retcodes are mapped to plain English, and tokens/keys are automatically redacted.

### Telegram Remote Commands & Inline Buttons
*All commands and inline callback buttons (`Pause`, `Resume`, `Status`, `Positions`, `Close All` two-step confirmation) are strictly restricted to the authorized `TELEGRAM_CHAT_ID` configured in `.env`.*

| Command | Arguments | Description |
|---|---|---|
| `/status` | *(none)* | Clean status card (mode, connection, session, balance, equity, today P&L + R, DD, open positions, fast-mode state) + inline action buttons. |
| `/positions` | *(none)* | Formatted open positions (entry, SL, TP, floating P&L, risk) with automatic retry and friendly fallback. |
| `/today` \| `/week` | *(none)* | Daily or weekly performance & risk summary card. |
| `/health` | *(none)* | Bridge connection, queue depth, `Suppressed Alert Duplicates` counter, quiet hours, and market-watch status. |
| `/marketwatch` | `on` \| `off` | Toggle optional hourly market-watch digest. |
| `/quiet` | `<hours>` | Silence non-critical alerts for `<hours>` (`0` to disable). |
| `/logs` \| `/last` | `[N]` | Show the last $N$ on-demand activity log lines (default 20). |
| `/preview_alerts` | *(none)* | Sends 1 sample of all 28 structured message types labelled `🧪 [SAMPLE]`. |
| `/pause` \| `/resume` | *(none)* | Pause or resume automated market scanning and entries. |
| `/closeall` \| `/flatten` | *(none)* | Close all open positions (`/closeall` requires two-step confirmation). |

---

## 8. Testing & Quality Verification

Test and build outcomes depend on the current commit and local environment. Do not treat older test-count badges or report files as current verification. On 2026-11-30, the isolated full Python test run on the reviewed branch completed with **43 failed, 747 passed, and 2 skipped**; the JavaScript workspace suite completed with **98 passed**, and desktop, web, and mobile TypeScript checks passed. This is not a fully passing Python baseline. Resolve and review the Python failures before treating the repository as release-verified. These results are local automated checks only; they do not establish profitability or live-broker execution accuracy.

### Run Unit and Integration Tests
```bash
.\.venv\Scripts\python.exe -m pytest --ignore=tests/test_golden_master.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_companion_control_service.py -q
```

### Run Comprehensive Deep Regression Suite
```bash
python scripts/verify_deep.py
```

### Run Continuous Scalping Upgrade & 20-Trade Suite
```bash
python scripts/run_20_trade_validation_suite.py
python -m unittest tests/test_continuous_scalping_upgrade.py -v
```

### Run Risk Sizing and Noise Suppression Verification
```bash
python scripts/verify_risk_and_noise.py
```

### Validate EA Compilation
From the command line using MetaEditor 64:
```powershell
& "C:\Program Files\JustMarkets MetaTrader 5\metaeditor64.exe" /compile:"mql5\Experts\PythonBridgeEA.mq5" /log:"compile.log"
Get-Content compile.log
```
*Expected: `0 errors, 0 warnings`.*

---

## 9. Windows Supervisor Helpers

The repository includes Windows scripts and a process supervisor (`scripts/supervisor.py`) for launching and monitoring the bridge and bot processes. Configure the terminal path, account mode, startup behavior, and recovery policy for the target machine. Process supervision cannot guarantee broker connectivity, market-data freshness, uninterrupted operation, or safe trading without monitoring:

- **Dual-Process Supervision:** Runs `python scripts/run_bridge_server.py` and `python scripts/start_bot.py` independently.
- **MT5 Process Gating:** Monitors `terminal64.exe` (or configured `MT5_TERMINAL_PATH`). Children run while MT5 is active and gracefully stop when MT5 exits, restarting automatically when MT5 reopens.
- **Independent Crash Backoff:** Each process has independent exponential backoff (2s $\rightarrow$ 60s), auto-resetting to 2s after 60s of stable execution.
- **Start Order & Port Readiness:** Waits for Bridge Socket ports (5555/5556) to be accepting connections before starting the bot engine.
- **Single-Instance Locking:** Enforces named Windows Mutex (`Local\InstitutionalEA_MT5_Supervisor_Mutex`) and PID lockfile with automatic stale-lock reclamation and orphan child termination.
- **Zero Console Popups:** Runs invisibly (`CREATE_NO_WINDOW`) with stdout/stderr piped to rotating 5 MB log files in `logs/` (`supervisor.log`, `bridge.log`, `bot.log`).

### Commands

#### 1. Install Autonomous Autostart (Windows Task Scheduler / Startup Folder)
```powershell
# Standard User Installation (Runs on user logon with zero-admin fallback):
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1

# Administrator / VPS Boot Installation (Runs on system boot whether logged on or not):
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -AtStartup -RunWhetherOrNotLoggedOn
```

#### 2. Manual One-Click Start
```cmd
:: Background mode (zero console popups):
scripts\start_supervisor.bat

:: Interactive debug mode (visible console):
scripts\start_supervisor.bat --visible
```

#### 3. Inspect Status and Live Health
```powershell
powershell -ExecutionPolicy Bypass -File scripts\status.ps1
```

#### 4. Uninstall
```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall_autostart.ps1
```

### Configuration Options (`.env` / `config/settings.json`)

| Variable | Default | Purpose |
|---|---|---|
| `SUPERVISOR_REQUIRE_MT5` | `true` | Gate bot/bridge execution to MT5 terminal process presence (`true`/`false`) |
| `MT5_TERMINAL_PATH` | *(empty)* | Optional absolute path to specific MT5 `terminal64.exe` |
| `SUPERVISOR_REQUIRE_EA_HEARTBEAT` | `false` | Optional gating to fresh EA heartbeat file (`MQL5/Files/institutional_ea_heartbeat.txt`) |
| `EA_HEARTBEAT_PATH` | *(auto)* | Path to EA heartbeat file |
| `SUPERVISOR_POLL_INTERVAL` | `3` | Polling and health check interval in seconds |
| `SUPERVISOR_PYTHON_PATH` | *(auto)* | Optional path to custom Python interpreter |
| `BRIDGE_HOST` | `127.0.0.1` | Local IP address for bridge server |
| `BRIDGE_PORT` | `5555` | TCP port for PythonBridgeEA socket |
| `BRIDGE_SUB_PORT` | `5556` | IPC socket port for bot orchestrator communication |


---

## 10. Manual Position Adoption & Trade Management

The repository contains a **Manual Position Management Subsystem** in `src/manual_mgmt/`. It classifies broker positions, assesses configured management actions, records ownership/state, and can request stop changes, partial closes, closes, or add-on entries through its executor. Actual behavior depends on the selected management mode and configuration.

### Key Capabilities
- **Deterministic Classification:** Categorizes account positions into `BOT_OWN`, `MANUAL`, `OTHER_EA`, `EXCLUDED`, or `UNKNOWN`.
- **Position classification:** Distinguishes bot-owned, manual, other-EA, excluded, and unknown positions using position metadata and registry state.
- **Protective management:** The assessor can propose protective stops, break-even changes, trailing stops, and close/partial-close actions under configured policies.
- **User changes and ownership:** Policy and registry logic track user changes and can suspend management according to the configured ownership rules.
- **Separate add-on path:** Manual-management add-ons are calculated by the assessor and sent by the executor; they do not currently pass through the main `PositionSizingEngine` path. Treat this as a separate sizing path when reviewing risk settings.
- **Account-mode checks:** The subsystem includes real-account management policy checks. Confirm the effective configuration and behavior on a demo account before relying on it.

```powershell
# Run the Manual Position Replay Harness:
python scripts/run_manual_replay.py --mode PROTECT --entry 1.1000 --sl 0.0 --steps 12

# Run the manual-management tests:
python -m unittest -v tests/test_manual_management.py
```
For complete operational procedures, refer to [docs/manual_management_runbook.md](docs/manual_management_runbook.md).

---

---

## 11. Supported Trading Universe and Symbol Mapping

The checked-in runtime settings list `XAUUSD` and `BTCUSD`, and the primary orchestrator enforces the specialized approved-symbol universe. `config/instruments.json` contains instrument-specific settings and broker aliases; listing an instrument or alias there does not by itself authorize it for automated entries. Confirm the canonical universe and effective configuration before enabling a new symbol.

Broker symbol names may include suffixes or aliases. The symbol-universe and broker-resolution code maps supported broker names to canonical symbols and checks the result at the engine and bridge boundaries. Broker-specific mappings vary; verify the resolved symbol and contract properties from the connected demo terminal before trading.

Trading schedules can limit new entries by instrument and time window. Existing-position management is handled separately from candidate scanning. See [config/settings.json](config/settings.json), [src/core/symbol_universe.py](src/core/symbol_universe.py), and [src/core/trading_schedule.py](src/core/trading_schedule.py).

---

## 12. Web Portal, Landing Page & Optimized WebP Illustrations

The repository contains two Vite + React + TypeScript web workspaces:
- **`apps/arcadefx/`**: Full Institutional EA / Arcade Fx companion web portal (`apps/arcadefx/frontend/`, React 18 + Tailwind CSS + VitePWA) paired with the Express/TypeScript API (`apps/arcadefx/backend/`).
- **`apps/web/`**: Standalone `@institutional-ea/web` account, pricing, and protected-installer download SPA.

### Landing-Page Structure (`apps/arcadefx/frontend/src/pages/LandingPage.tsx`)
1. **Header (`PublicNavbar.tsx`)**: Canonical gold **ArcadeFX** SVG logo (`arcadefx-logo.svg`), primary navigation (`Features`, `Platforms`, `Methodology`, `Security`, `Pricing`, `FAQ`), shared dark/light theme toggle, auth actions, and responsive mobile drawer.
2. **Hero**: ArcadeFX MT5 trading companion overview, auth-aware primary CTA, and local companion architecture summary.
3. **Product & Market Visual Showcases (`#features`)**: Three responsive text-and-illustration showcases for Forex/MT5 execution, Prop Firm & multi-account risk controls, and multi-device equities/market disclosures.
4. **Subscription & Digital Asset Checkout (`#pricing`)**: Cryptocurrency wallet visual alongside `SubscriptionPricing` (`$50 USD` monthly / `$300 USD` annual via TRON `TRC20` USDT) with inline `CloudSubscriptionCheckout` for authenticated users and package-preserving `/register` handoff for guests.
5. **Transparency Policy, FAQ (`#faq`) & Footer (`PublicFooter.tsx`)**: Empirical track-record policy, accessible FAQ accordion, internal product/resource/legal routes, and financial risk disclosure.

### Canonical Landing-Page Illustration & Brand Assets
All four landing-page illustrations live in one canonical directory at `apps/arcadefx/frontend/public/assets/illustrations/` alongside the optimized ArcadeFX logo SVGs (`public/assets/arcadefx-logo.svg`, `public/assets/arcadefx-mark.svg`, `public/favicon.svg`):
- `trading-workstation-hero.svg` (`736×597`) — Lightweight transparent SVG wrapper embedding an alpha-matted WebP trading workstation photograph (`#forex-trading-showcase`)
- `funded-trading-platform.webp` (`735×578`) — Funded, prop-firm & multi-account showcase (`#funded-trading-showcase`)
- `cryptocurrency-wallet.webp` (`736×736`) — Direct USDT (`TRC20`) digital-asset settlement (`#pricing`)
- `stock-trading-platform.webp` (`768×786`) — Multi-device charting & institutional equity disclosures (`#stock-markets-showcase`)

Each asset is a matte-cleaned, 32-bit RGBA alpha-transparent WebP image preserving native aspect ratios with theme-aware ambient glow and shadows across dark and light modes.

### Web Installation, Build & Verification Commands
```bash
# Monorepo workspaces (root)
npm install --legacy-peer-deps
npm run build:web
npm run test:all
python scripts/verify-brand-assets.py

# Arcade Fx / Institutional EA Portal (apps/arcadefx)
cd apps/arcadefx/frontend
npm run build
npm run test:landing
npm run test:auth
npm run test:dashboard-nav

cd ../backend
npm run build
npm test
```

---

## 13. Risk Disclaimer

> [!CAUTION]
> **HIGH RISK INVESTMENT WARNING:**
> Algorithmic trading in financial instruments, foreign exchange (Forex), commodities, and contracts for difference (CFDs) carries a high level of risk and may not be suitable for all investors. The high degree of leverage can work against you as well as for you. Before deciding to trade foreign exchange or CFDs, you should carefully consider your investment objectives, level of experience, and risk appetite.
>
> Past performance is no guarantee of future results. No software or automated algorithm can guarantee profits or eliminate the risk of loss. You should never trade with borrowed capital or money that you cannot afford to lose. The developers and contributors of this software assume no liability for financial losses incurred through its deployment.

---
Copyright (c) 2026 Gackstone. All rights reserved. See [LICENSE](LICENSE).
