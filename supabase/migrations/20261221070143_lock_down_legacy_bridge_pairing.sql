-- Lock down the legacy bridge pairing RPC and tables.
-- The deployed mobile-pairing Edge Function uses mobile_pairing_sessions/mobile_paired_devices
-- and is intentionally separate; this migration does not modify that flow.
REVOKE ALL PRIVILEGES ON TABLE public.bridge_pairing_sessions FROM PUBLIC, anon;
REVOKE ALL PRIVILEGES ON TABLE public.bridge_devices FROM PUBLIC, anon;
GRANT SELECT, INSERT, UPDATE ON TABLE public.bridge_pairing_sessions TO authenticated;
DROP POLICY IF EXISTS "Public can create pairing sessions" ON public.bridge_pairing_sessions;
DROP POLICY IF EXISTS "Public can view pending pairing session by code" ON public.bridge_pairing_sessions;
DROP POLICY IF EXISTS "Users can authorize own pairing session" ON public.bridge_pairing_sessions;
DROP POLICY IF EXISTS "Authenticated users manage own pairing sessions" ON public.bridge_pairing_sessions;
CREATE POLICY "Authenticated users manage own pairing sessions"
  ON public.bridge_pairing_sessions FOR ALL TO authenticated
  USING (user_id = (SELECT auth.uid())::text)
  WITH CHECK (user_id = (SELECT auth.uid())::text);
CREATE OR REPLACE FUNCTION public.consume_pairing_session(p_session_code text)
RETURNS TABLE(status text, device_token text, device_name text, user_id text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, auth
AS $function$
DECLARE v_session RECORD;
BEGIN
  IF auth.uid() IS NULL THEN
    RETURN QUERY SELECT 'NOT_FOUND'::text, NULL::text, NULL::text, NULL::text;
    RETURN;
  END IF;
  SELECT s.id, s.status, s.device_token, s.device_name, s.user_id, s.expires_at
    INTO v_session
    FROM public.bridge_pairing_sessions AS s
   WHERE s.session_code = p_session_code AND s.user_id = auth.uid()::text
   FOR UPDATE;
  IF NOT FOUND THEN
    RETURN QUERY SELECT 'NOT_FOUND'::text, NULL::text, NULL::text, NULL::text;
    RETURN;
  END IF;
  IF v_session.expires_at < CURRENT_TIMESTAMP AND v_session.status = 'PENDING' THEN
    UPDATE public.bridge_pairing_sessions SET status = 'EXPIRED' WHERE id = v_session.id;
    RETURN QUERY SELECT 'EXPIRED'::text, NULL::text, v_session.device_name, NULL::text;
    RETURN;
  END IF;
  IF v_session.status = 'AUTHORIZED' AND v_session.device_token IS NOT NULL THEN
    UPDATE public.bridge_pairing_sessions
       SET status = 'COMPLETED', device_token = NULL
     WHERE id = v_session.id AND status = 'AUTHORIZED';
    RETURN QUERY SELECT 'AUTHORIZED'::text, v_session.device_token, v_session.device_name, v_session.user_id;
    RETURN;
  END IF;
  RETURN QUERY SELECT v_session.status::text, NULL::text, v_session.device_name, v_session.user_id;
END;
$function$;
REVOKE ALL ON FUNCTION public.consume_pairing_session(text) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.consume_pairing_session(text) TO authenticated;
