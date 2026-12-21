# Institutional EA — production hardening status

## Changes in this release

- Auth provisioning no longer trusts user-editable `raw_user_meta_data` for the application role or subscription tier. Only server-managed `raw_app_meta_data` is considered; the ordinary signup role remains `trader`.
- The signup trigger now provisions the `profiles` row as well as the existing `users`, `user_profiles`, progression, and risk defaults.
- Existing profiles are backfilled with `ON CONFLICT DO NOTHING`; no existing profile role, user, trading account, subscription, payment, wallet, or trade row is overwritten.
- The redundant duplicate Auth signup trigger is removed; the canonical `on_auth_user_created` trigger remains.
- The privileged trigger function has an explicit safe search path and direct client EXECUTE grants are revoked.

## Deployment safety

This migration does not enable live trading, alter broker credentials, modify balances, or change existing subscriptions. Verify signup with a new test identity, verify an existing user can still sign in, and confirm that a user-supplied `role=admin` or `subscription_tier` in user metadata is ignored.

## Remaining release blockers

- The repository README references `mql5/Experts/PythonBridgeEA.mq5`, but the checked-in `main` tree contains no MQL5 source. Do not compile, package, or deploy an invented EA. Recover the original source and validate it with MetaEditor before declaring the bridge end-to-end ready.
- Bridge connection registry still requires a multi-account identity review and integration tests. A magic number alone is not a globally unique account identity.
- The Ubuntu/Wine + MetaTrader 5 runtime has not been proven in this repository's CI or a live demo-terminal test.
- Supabase security/performance advisor findings outside this migration remain open for function-by-function review. Do not blanket-revoke RPC access or add generic RLS policies without confirming every frontend and Edge Function consumer.
- No production trading, payment, or withdrawal activation is authorized by this change.
