# Ubuntu + Wine multi-account runtime

## Operating model
This runbook defines the isolated deployment model; it does not claim that a broker's MT5 terminal, Wine build, MQL5 sockets, or EA have passed live VPS validation. Validate every broker/server combination on demo first.

Run one stack per MT5 account: one Linux service user, one Wine prefix and terminal data directory, one EA configuration, one bridge process on unique loopback ports, one Python engine process, and one Supabase trading_account/bot_instance identity.

Never place multiple MT5 logins in one bridge process. The bridge binds to the first verified (login, broker server) identity and rejects any different identity. Set IEA_ACCOUNT_LOGIN and IEA_BROKER_SERVER for strict provisioning. Requests must resolve to an exact symbol or magic; no first-active-connection fallback remains. Conflicting symbol and magic routes are rejected.

## Host prerequisites
Use a supported Ubuntu LTS release, dedicated non-login service users, a pinned Wine version, Xvfb where required, and a separately tested MT5 terminal build. Install Python in a per-deployment virtual environment. Do not rely on the Windows-only MetaTrader5 Python package for Ubuntu.

Keep broker credentials inside the account's protected Wine terminal profile or secret store. Do not place passwords in Supabase metadata, environment files committed to Git, command-line arguments, or logs. Never expose the bridge ports to the internet.

## Install systemd templates

From the engine checkout on the VPS, run:

```bash
sudo bash deploy/scripts/install-systemd-templates.sh
```

The installer validates and installs the five service templates, then reloads systemd. It deliberately does not enable or start account instances: those must not start until the account-specific Linux user, private Wine prefix, MT5 terminal, application checkout, virtual environment, and protected environment file have all been provisioned and validated.

## Account provisioning
1. Create a unique internal account slug and Linux user iea-<slug>.
2. Provision /opt/institutional-ea/accounts/<slug>/app as a dedicated deployment checkout and a virtual environment under that account directory.
3. Create a private Wine prefix at /var/lib/institutional-ea/<slug>/wine and a terminal data directory under that account's private state.
4. Assign unique local ports. Example: account A 5555/5556, account B 5565/5566. Set the EA input InpServerPort to BRIDGE_PORT.
5. Copy deploy/systemd/account.env.example to /etc/institutional-ea/accounts/<slug>.env; set exact login and broker server. Set owner root, mode 0640, and grant read access only to the matching service group.
6. Install the two systemd templates. Enable bridge and engine instances for that slug. Start MT5 under the same service identity and Wine prefix using a separately reviewed terminal launch unit.
7. Attach the EA to permitted charts, keep InpTradingEnabled=false initially, and verify the bridge reports the exact login/server identity.
8. Only after demo acceptance tests may account-specific execution be enabled through the existing authorization process. Live trading stays disabled by default.

## Environment
Each account environment must set BRIDGE_HOST=127.0.0.1, unique BRIDGE_PORT and BRIDGE_IPC_PORT, exact IEA_ACCOUNT_LOGIN and IEA_BROKER_SERVER, EXECUTION_MODE=DEMO, LIVE_TRADING_ENABLED=false, and IEA_BRIDGE_ONLY=true.

The bridge runner rejects non-loopback bind addresses. The engine exits if its account-bound bridge is unavailable; it does not fall back to the native MetaTrader5 Python API on Ubuntu.

## Acceptance tests
- Two demo accounts on different broker servers, same symbol and same magic: each connects only to its own bridge process.
- Cross-account login or broker-server mismatch is rejected before registration.
- Wrong bridge port: engine remains stopped; no direct MT5 Python fallback.
- Missing login/server handshake fields: rejected.
- A trade request with no symbol/magic when multiple chart EAs are active is rejected as ambiguous.
- Symbol and magic resolving to different EAs is rejected.
- Bridge listener is loopback-only; external port scan shows no public listener.
- Restarting one account's bridge leaves other accounts unaffected.
- Test Wine/MT5 reconnect, market closure, terminal restart, and socket timeout recovery against the actual broker terminal build.

## Limitations
Per-account app configuration and state directories are required; do not run multiple accounts from one shared config directory. MT5 terminal must be started separately under each Wine prefix and provisioned with the EA. MetaEditor compilation is not supplied by Ubuntu; compile on a controlled Windows build host or validate a pinned MetaEditor-under-Wine toolchain before release.
