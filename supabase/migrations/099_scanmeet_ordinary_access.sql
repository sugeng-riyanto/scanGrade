-- Additive, no school access is granted by installing this migration.
CREATE OR REPLACE FUNCTION public.scanmeet_set_ordinary_access(p_npsn text, p_actor uuid, p_action text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  targets uuid[];
  license public.scanmeet_school_entitlements%ROWTYPE;
  stamp timestamptz;
  old_data jsonb;
  cancelled integer := 0;
BEGIN
  IF p_npsn IS NULL OR p_npsn !~ '^[0-9]{8}$' OR p_action IS NULL
    OR p_action NOT IN ('grant','revoke') OR p_actor IS NULL THEN RETURN 'invalid'; END IF;
  PERFORM 1 FROM public.profiles WHERE id = p_actor AND role = 'super_admin' AND status = 'active' FOR SHARE;
  IF NOT FOUND THEN RETURN 'forbidden'; END IF;
  targets := ARRAY(SELECT id FROM public.schools WHERE npsn = p_npsn ORDER BY id LIMIT 2 FOR SHARE);
  IF cardinality(targets) <> 1 THEN RETURN 'no_unique_school'; END IF;
  SELECT * INTO license FROM public.scanmeet_school_entitlements WHERE school_id = targets[1] FOR UPDATE;
  IF NOT FOUND THEN RETURN 'no_license'; END IF;
  stamp := clock_timestamp();
  old_data := jsonb_build_object('class_mode_enabled', license.class_mode_enabled,
    'class_pilot_until', license.class_pilot_until);
  IF p_action = 'grant' THEN
    IF NOT license.enabled OR license.status NOT IN ('trial','paid') OR license.archived_at IS NOT NULL
      OR license.valid_until IS NULL OR license.valid_until <= stamp
      OR COALESCE(license.session_limit_minutes,0) < 1 OR COALESCE(license.participant_limit,0) < 2
      OR (license.session_allowance IS NULL AND NOT (license.status = 'paid'
        AND COALESCE(license.plan_code,'') IN ('kelas','sekolah')
        AND COALESCE(license.concurrent_room_limit,0) = 1))
      OR (license.session_allowance IS NOT NULL AND license.sessions_used >= license.session_allowance)
    THEN RETURN 'ineligible'; END IF;
    IF license.class_mode_enabled AND license.class_pilot_until IS NULL THEN RETURN 'unchanged'; END IF;
    IF EXISTS (SELECT 1 FROM public.scanmeet_class_rooms WHERE school_id = targets[1]
      AND status IN ('active','ending')) THEN RETURN 'room_busy'; END IF;
    UPDATE public.scanmeet_school_entitlements
      SET class_mode_enabled = true, class_pilot_until = NULL, updated_at = stamp
      WHERE school_id = targets[1];
  ELSE
    UPDATE public.scanmeet_school_entitlements
      SET class_mode_enabled = false, updated_at = stamp WHERE school_id = targets[1];
    UPDATE public.scanmeet_class_rooms
      SET status = 'ending', media_check_after = stamp WHERE school_id = targets[1] AND status = 'active';
    UPDATE public.scanmeet_class_rooms
      SET status = 'cancelled' WHERE school_id = targets[1] AND status = 'scheduled';
    GET DIAGNOSTICS cancelled = ROW_COUNT;
  END IF;
  INSERT INTO public.audit_logs (user_id, action, entity_type, entity_id, old_data, new_data, created_at)
    VALUES (p_actor, 'ordinary_access_' || p_action, 'scanmeet_school_entitlements', targets[1]::text,
    old_data, jsonb_build_object('npsn', p_npsn, 'class_mode_enabled', p_action = 'grant',
      'scheduled_rooms_cancelled', cancelled), stamp);
  RETURN 'ok';
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_set_ordinary_access(text, uuid, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_set_ordinary_access(text, uuid, text) TO service_role;

-- Serialize schedule inserts with general grants and revokes.
CREATE OR REPLACE FUNCTION public.scanmeet_check_pilot_schedule()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
  license public.scanmeet_school_entitlements%ROWTYPE;
BEGIN
  IF NEW.status = 'scheduled' THEN
    SELECT * INTO license FROM public.scanmeet_school_entitlements
      WHERE school_id = NEW.school_id FOR SHARE;
    IF NOT FOUND OR NOT license.enabled OR NOT license.class_mode_enabled
      OR license.status NOT IN ('trial','paid') OR license.archived_at IS NOT NULL
      OR (license.class_pilot_until IS NOT NULL AND license.class_pilot_until <= clock_timestamp())
      OR (license.class_pilot_until IS NULL AND (license.valid_until IS NULL OR license.valid_until <= clock_timestamp()))
    THEN RAISE EXCEPTION 'scanmeet_pilot_schedule_closed' USING ERRCODE = '23514'; END IF;
  END IF;
  RETURN NEW;
END;
$$;
