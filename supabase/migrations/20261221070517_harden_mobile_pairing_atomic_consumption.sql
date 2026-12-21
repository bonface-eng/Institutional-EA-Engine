-- Atomic one-time mobile pairing token consumption and per-source-IP claim rate limiting.
CREATE TABLE IF NOT EXISTS public.mobile_pairing_rate_limits (
  ip_hash text PRIMARY KEY,
  window_started_at timestamptz NOT NULL DEFAULT now(),
  attempts integer NOT NULL DEFAULT 0,
  updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE public.mobile_pairing_rate_limits ENABLE ROW LEVEL SECURITY;
REVOKE ALL PRIVILEGES ON TABLE public.mobile_pairing_rate_limits FROM PUBLIC, anon, authenticated;

CREATE OR REPLACE FUNCTION public.check_mobile_pairing_rate_limit(p_ip_hash text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public
AS $function$
DECLARE v_attempts integer;
BEGIN
  INSERT INTO public.mobile_pairing_rate_limits(ip_hash, window_started_at, attempts, updated_at)
  VALUES (p_ip_hash, now(), 1, now())
  ON CONFLICT (ip_hash) DO UPDATE
    SET attempts = CASE
          WHEN public.mobile_pairing_rate_limits.window_started_at < now() - interval '5 minutes' THEN 1
          ELSE public.mobile_pairing_rate_limits.attempts + 1
        END,
        window_started_at = CASE
          WHEN public.mobile_pairing_rate_limits.window_started_at < now() - interval '5 minutes' THEN now()
          ELSE public.mobile_pairing_rate_limits.window_started_at
        END,
        updated_at = now()
  RETURNING attempts INTO v_attempts;
  RETURN v_attempts <= 12;
END;
$function$;

CREATE OR REPLACE FUNCTION public.consume_mobile_pairing_token(
  p_session_id uuid,
  p_claim_nonce_hash text
)
RETURNS TABLE(status text, device_id uuid, device_token text, companion_name text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public
AS $function$
DECLARE v_session RECORD;
BEGIN
  SELECT s.status, s.approved_device_id, s.issued_token_once, s.companion_name, s.expires_at
    INTO v_session
    FROM public.mobile_pairing_sessions AS s
   WHERE s.id = p_session_id AND s.claim_nonce_hash = p_claim_nonce_hash
   FOR UPDATE;
  IF NOT FOUND THEN
    RETURN QUERY SELECT 'NOT_FOUND'::text, NULL::uuid, NULL::text, NULL::text;
    RETURN;
  END IF;
  IF v_session.expires_at <= now() THEN
    RETURN QUERY SELECT 'EXPIRED'::text, NULL::uuid, NULL::text, v_session.companion_name;
    RETURN;
  END IF;
  IF v_session.status <> 'approved' OR v_session.issued_token_once IS NULL THEN
    RETURN QUERY SELECT 'CONSUMED'::text, NULL::uuid, NULL::text, v_session.companion_name;
    RETURN;
  END IF;
  UPDATE public.mobile_pairing_sessions
     SET issued_token_once = NULL, consumed_at = now()
   WHERE id = p_session_id AND issued_token_once IS NOT NULL;
  RETURN QUERY SELECT 'APPROVED'::text, v_session.approved_device_id, v_session.issued_token_once, v_session.companion_name;
END;
$function$;

REVOKE ALL ON FUNCTION public.check_mobile_pairing_rate_limit(text) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.consume_mobile_pairing_token(uuid, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.check_mobile_pairing_rate_limit(text) TO service_role;
GRANT EXECUTE ON FUNCTION public.consume_mobile_pairing_token(uuid, text) TO service_role;
