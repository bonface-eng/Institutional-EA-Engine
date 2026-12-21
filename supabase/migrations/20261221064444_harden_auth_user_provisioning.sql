-- Institutional EA auth provisioning hardening.
-- Preserve existing user records; only fill missing profiles.
-- raw_user_meta_data is user-editable and MUST NOT grant roles or subscriptions.

CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $function$
DECLARE
  v_first_name text;
  v_last_name text;
  v_role text;
  v_subscription_tier text;
BEGIN
  IF NEW.email IS NULL THEN
    RETURN NEW;
  END IF;

  v_first_name := COALESCE(NULLIF(trim(NEW.raw_user_meta_data ->> 'first_name'), ''), 'Trader');
  v_last_name := COALESCE(NULLIF(trim(NEW.raw_user_meta_data ->> 'last_name'), ''), 'Alpha');

  -- app_metadata is server-managed. Never authorize from raw_user_meta_data.
  v_role := CASE
    WHEN NEW.raw_app_meta_data ->> 'role' = 'admin' THEN 'admin'
    ELSE 'trader'
  END;
  v_subscription_tier := COALESCE(
    NULLIF(trim(NEW.raw_app_meta_data ->> 'subscription_tier'), ''),
    'PRO'
  );

  INSERT INTO public.users (
    id, email, password_hash, first_name, last_name, role,
    timezone, currency, subscription_tier, is_active
  )
  VALUES (
    NEW.id::text, NEW.email, '', v_first_name, v_last_name, v_role,
    COALESCE(NULLIF(NEW.raw_user_meta_data ->> 'timezone', ''), 'UTC'),
    COALESCE(NULLIF(NEW.raw_user_meta_data ->> 'currency', ''), 'USD'),
    v_subscription_tier, 1
  )
  ON CONFLICT (id) DO UPDATE
    SET email = EXCLUDED.email,
        updated_at = CURRENT_TIMESTAMP;

  INSERT INTO public.profiles (id, full_name, email, role)
  VALUES (
    NEW.id,
    COALESCE(NULLIF(trim(NEW.raw_user_meta_data ->> 'full_name'), ''), split_part(NEW.email, '@', 1)),
    lower(NEW.email),
    'user'
  )
  ON CONFLICT (id) DO NOTHING;

  INSERT INTO public.user_profiles (
    id, user_id, bio, favorite_pairs, preferred_sessions, max_daily_risk_pct
  )
  VALUES (
    gen_random_uuid()::text, NEW.id::text, 'Alpha Coach Trader',
    'EURUSD,GBPUSD,XAUUSD,US30,NAS100', 'London,New York', 2.0
  )
  ON CONFLICT DO NOTHING;

  INSERT INTO public.trader_progression (
    id, user_id, current_xp, current_level, current_streak_days,
    longest_streak_days, total_trades_reviewed, rule_compliance_rate
  )
  VALUES (
    gen_random_uuid()::text, NEW.id::text, 0, 1, 0, 0, 0, 100.0
  )
  ON CONFLICT DO NOTHING;

  INSERT INTO public.risk_rules (
    id, user_id, max_daily_loss_amount, max_daily_loss_pct,
    max_weekly_loss_amount, max_trades_per_day, max_risk_per_trade_pct,
    max_consecutive_losses, max_drawdown_pct, max_position_size, is_active
  )
  VALUES (
    gen_random_uuid()::text, NEW.id::text, 500.0, 2.0, 1500.0,
    5, 1.0, 3, 5.0, 5.0, 1
  )
  ON CONFLICT DO NOTHING;

  RETURN NEW;
END;
$function$;

-- Two identical AFTER INSERT triggers previously invoked this same handler.
-- Keep the canonical trigger and remove only the redundant duplicate.
DROP TRIGGER IF EXISTS on_auth_user_created_arcadefx ON auth.users;

-- Idempotently provision missing profiles for existing Auth users.
-- Existing profiles and their role assignments are never overwritten.
INSERT INTO public.profiles (id, full_name, email, role)
SELECT
  u.id,
  COALESCE(
    NULLIF(trim(u.raw_user_meta_data ->> 'full_name'), ''),
    split_part(u.email, '@', 1),
    'Trader'
  ),
  lower(u.email),
  'user'
FROM auth.users AS u
WHERE u.email IS NOT NULL
ON CONFLICT (id) DO NOTHING;

-- Explicit ownership and function privileges: only the Auth trigger path
-- should invoke this privileged provisioning routine.
REVOKE ALL ON FUNCTION public.handle_new_user() FROM PUBLIC, anon, authenticated;
