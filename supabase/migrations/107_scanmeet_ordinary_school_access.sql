-- Ordinary meeting access is independent of Exam Live and billing.
CREATE FUNCTION public.scanmeet_set_ordinary_school_access(
  p_npsn text, p_actor uuid, p_allow boolean, p_version timestamptz
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  targets uuid[];
  license public.scanmeet_school_entitlements%ROWTYPE;
  stamp timestamptz;
BEGIN
  IF p_npsn IS NULL OR p_npsn !~ '^[0-9]{8}$' OR p_actor IS NULL OR p_allow IS NULL OR p_version IS NULL THEN
    RETURN 'invalid';
  END IF;
  PERFORM 1 FROM public.profiles WHERE id = p_actor AND role = 'super_admin' AND status = 'active' FOR SHARE;
  IF NOT FOUND THEN RETURN 'forbidden'; END IF;
  targets := ARRAY(SELECT id FROM public.schools WHERE npsn = p_npsn ORDER BY id LIMIT 2 FOR SHARE);
  IF cardinality(targets) <> 1 THEN RETURN 'no_unique_school'; END IF;
  SELECT * INTO license FROM public.scanmeet_school_entitlements WHERE school_id = targets[1] FOR UPDATE;
  IF NOT FOUND THEN RETURN 'no_license'; END IF;
  IF license.updated_at IS DISTINCT FROM p_version THEN RETURN 'stale'; END IF;
  stamp := clock_timestamp();
  IF p_allow THEN
    IF NOT license.enabled OR license.status NOT IN ('trial', 'paid')
      OR license.archived_at IS NOT NULL OR license.valid_until IS NULL OR license.valid_until <= stamp THEN
      RETURN 'ineligible';
    END IF;
    IF license.class_mode_enabled AND license.class_pilot_until IS NULL THEN RETURN 'unchanged'; END IF;
    IF (license.class_mode_enabled AND license.class_pilot_until > stamp) OR EXISTS (
      SELECT 1 FROM public.scanmeet_class_rooms WHERE school_id = targets[1] AND status IN ('active', 'ending')
    ) THEN RETURN 'room_busy'; END IF;
  ELSIF NOT license.class_mode_enabled THEN
    RETURN 'unchanged';
  END IF;

  UPDATE public.scanmeet_school_entitlements
     SET class_mode_enabled = p_allow,
         class_pilot_until = CASE WHEN p_allow THEN NULL WHEN license.class_pilot_until IS NULL THEN NULL ELSE LEAST(license.class_pilot_until, stamp) END,
         updated_at = stamp
   WHERE school_id = targets[1];
  IF NOT p_allow THEN
    UPDATE public.scanmeet_class_rooms SET status = 'ending', media_check_after = stamp
    WHERE school_id = targets[1] AND status = 'active';
    UPDATE public.scanmeet_class_rooms SET status = 'cancelled'
    WHERE school_id = targets[1] AND status = 'scheduled';
  END IF;
  INSERT INTO public.audit_logs (user_id, action, entity_type, entity_id, old_data, new_data, created_at)
    VALUES (p_actor, CASE WHEN p_allow THEN 'ordinary_school_on' ELSE 'ordinary_school_off' END,
      'scanmeet_school_entitlements', targets[1]::text,
      jsonb_build_object('class_mode_enabled', license.class_mode_enabled),
      jsonb_build_object('npsn', p_npsn, 'class_mode_enabled', p_allow), stamp);
  RETURN 'ok';
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_set_ordinary_school_access(text, uuid, boolean, timestamptz)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_set_ordinary_school_access(text, uuid, boolean, timestamptz)
  TO service_role;
