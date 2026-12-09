-- Scope ordinary-only pilot enrollment without editing Exam Live or billing.
CREATE OR REPLACE FUNCTION public.scanmeet_start_class_room(p_school_id uuid, p_room_id uuid, p_host_id uuid)
RETURNS SETOF public.scanmeet_class_rooms
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
  license public.scanmeet_school_entitlements%ROWTYPE;
  candidate public.scanmeet_class_rooms%ROWTYPE;
  observed_at timestamptz;
  room_expires timestamptz;
  room_cap integer;
  room_limit integer;
  pilot_only boolean;
BEGIN
  SELECT * INTO license FROM public.scanmeet_school_entitlements
    WHERE school_id = p_school_id FOR UPDATE;
  observed_at := clock_timestamp();
  IF NOT FOUND OR NOT license.enabled OR NOT license.class_mode_enabled
    OR license.status NOT IN ('trial','paid') OR license.archived_at IS NOT NULL THEN
      RAISE EXCEPTION 'scanmeet_license_inactive';
  END IF;
  -- An explicitly bounded pilot never inherits paid limits or falls back
  -- to a paid ordinary room after the pilot expires.
  pilot_only := license.class_pilot_until IS NOT NULL
    OR license.valid_until IS NULL OR license.valid_until <= observed_at;
  IF pilot_only THEN
    IF license.class_pilot_until IS NULL OR license.class_pilot_until <= observed_at THEN
      RAISE EXCEPTION 'scanmeet_license_inactive';
    END IF;
    room_expires := LEAST(license.class_pilot_until, observed_at + interval '45 minutes');
    room_cap := LEAST(8, license.class_participant_limit);
    room_limit := 1;
  ELSIF license.session_limit_minutes IS NULL OR license.session_limit_minutes < 1
    OR license.participant_limit IS NULL OR license.participant_limit < 2
    OR (license.session_allowance IS NULL AND NOT (
      license.status = 'paid' AND license.plan_code IN ('kelas','sekolah')
      AND COALESCE(license.concurrent_room_limit,0) = 1)) THEN
      RAISE EXCEPTION 'scanmeet_license_inactive';
  ELSE
    room_expires := LEAST(license.valid_until, observed_at + make_interval(mins => license.session_limit_minutes));
    room_cap := LEAST(license.class_participant_limit,license.participant_limit);
    room_limit := COALESCE(license.concurrent_room_limit,1);
  END IF;
  SELECT * INTO candidate FROM public.scanmeet_class_rooms
    WHERE id = p_room_id AND school_id = p_school_id AND host_id = p_host_id FOR UPDATE;
  IF NOT FOUND OR NOT EXISTS (
    SELECT 1 FROM public.profiles p
      WHERE p.id = candidate.host_id AND p.school_id = p_school_id AND p.status = 'active'
      AND CASE candidate.room_kind
        WHEN 'class' THEN EXISTS (
          SELECT 1 FROM public.classes c WHERE c.id = candidate.class_id AND c.school_id = p_school_id
          AND (p.role = 'admin_sekolah' OR (
            p.role = 'guru' AND EXISTS (
              SELECT 1 FROM public.teacher_assignments t
                WHERE t.teacher_id = p.id AND t.school_id = p_school_id AND t.class_id = c.id
            )
          ))
        )
        WHEN 'staff' THEN p.role IN ('guru','admin_sekolah','principal','vice_principal')
        WHEN 'school' THEN p.role = 'admin_sekolah' OR (
          p.role IN ('guru','principal','vice_principal')
          AND EXISTS (SELECT 1 FROM public.profiles a WHERE a.id = candidate.approved_by
            AND a.school_id = p_school_id AND a.status = 'active' AND a.role = 'admin_sekolah')
        )
        ELSE false -- Student and seminar activation await independent release gates.
      END
  ) THEN
      RAISE EXCEPTION 'scanmeet_room_unavailable';
  END IF;
  IF candidate.status = 'active' AND candidate.expires_at > observed_at THEN
    RETURN NEXT candidate;
    RETURN;
  END IF;
  IF candidate.status <> 'scheduled' OR candidate.scheduled_at > observed_at + interval '15 minutes' THEN
    RAISE EXCEPTION 'scanmeet_room_unavailable';
  END IF;
  IF (pilot_only AND license.class_pilot_sessions_used >= 1) OR (
    NOT pilot_only AND license.session_allowance IS NOT NULL AND license.sessions_used >= license.session_allowance
  ) THEN
    RAISE EXCEPTION 'scanmeet_session_allowance_exhausted';
  END IF;
  IF (
    (SELECT count(*) FROM public.scan_live_sessions WHERE school_id = p_school_id AND status = 'active'
      AND (expires_at IS NULL OR expires_at > observed_at))
    +
    (SELECT count(*) FROM public.scanmeet_class_rooms WHERE school_id = p_school_id
      AND status IN ('active','ending'))
  ) >= room_limit THEN
    RAISE EXCEPTION 'scanmeet_school_room_busy';
  END IF;
  IF pilot_only THEN
    UPDATE public.scanmeet_school_entitlements
      SET class_pilot_sessions_used = class_pilot_sessions_used + 1 WHERE school_id = p_school_id;
  ELSE
    UPDATE public.scanmeet_school_entitlements
      SET sessions_used = sessions_used + 1, updated_at = clock_timestamp() WHERE school_id = p_school_id;
  END IF;
  RETURN QUERY UPDATE public.scanmeet_class_rooms
    SET status = 'active', started_at = observed_at,
        expires_at = room_expires, participant_limit = room_cap
    WHERE id = candidate.id RETURNING *;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_start_class_room(uuid,uuid,uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_start_class_room(uuid,uuid,uuid) TO service_role;

CREATE OR REPLACE FUNCTION public.scanmeet_set_ordinary_pilot(p_npsn text, p_actor uuid, p_action text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  targets uuid[];
  license public.scanmeet_school_entitlements%ROWTYPE;
  expires timestamptz;
  old_data jsonb;
  stamp timestamptz;
  scheduled_cancelled integer := 0;
BEGIN
  IF p_npsn IS NULL OR p_npsn !~ '^[0-9]{8}$' OR p_action IS NULL OR p_action NOT IN ('grant', 'revoke')
    OR p_actor IS NULL THEN
    RETURN 'invalid';
  END IF;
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
    IF NOT license.enabled OR license.status NOT IN ('trial', 'paid') OR license.archived_at IS NOT NULL THEN
      RETURN 'ineligible';
    END IF;
    IF license.class_mode_enabled AND license.class_pilot_until IS NULL THEN RETURN 'already_ordinary'; END IF;
    IF license.class_pilot_sessions_used >= 1 THEN RETURN 'used'; END IF;
    IF license.class_mode_enabled AND license.class_pilot_until > stamp THEN RETURN 'unchanged'; END IF;
    IF EXISTS (SELECT 1 FROM public.scanmeet_class_rooms
      WHERE school_id = targets[1] AND status IN ('active', 'ending')) THEN RETURN 'room_busy'; END IF;
    expires := stamp + interval '24 hours';
  ELSE
    IF license.class_pilot_until IS NULL THEN RETURN 'not_pilot'; END IF;
    IF NOT license.class_mode_enabled THEN RETURN 'unchanged'; END IF;
    -- Keep the pilot marker. Even a later change to the paid plan cannot
    -- distinguish revocation from an ordinary entitlement by removing it.
    expires := LEAST(license.class_pilot_until, stamp);
  END IF;
  UPDATE public.scanmeet_school_entitlements
    SET class_mode_enabled = (p_action = 'grant'), class_pilot_until = expires
    WHERE school_id = targets[1];
  IF p_action = 'revoke' THEN
    -- Do not wait for the next periodic health check. The same transaction
    -- that disables admission queues active ordinary media for the worker.
    -- The entitlement lock also serializes this with room start.
    UPDATE public.scanmeet_class_rooms
      SET status = 'ending', media_check_after = stamp
      WHERE school_id = targets[1] AND status = 'active';
    UPDATE public.scanmeet_class_rooms
      SET status = 'cancelled'
      WHERE school_id = targets[1] AND status = 'scheduled';
    GET DIAGNOSTICS scheduled_cancelled = ROW_COUNT;
  END IF;
  -- Atomic audit: an audit failure also rolls back the authorization change.
  INSERT INTO public.audit_logs (user_id, action, entity_type, entity_id, old_data, new_data, created_at)
    VALUES (p_actor, 'ordinary_pilot_' || p_action, 'scanmeet_school_entitlements', targets[1]::text,
      old_data, jsonb_build_object('npsn', p_npsn, 'class_mode_enabled', p_action = 'grant',
        'class_pilot_until', expires) || CASE WHEN p_action = 'revoke' THEN
          jsonb_build_object('scheduled_rooms_cancelled', scheduled_cancelled,
            'schedule_cancellation_reason', 'ordinary_pilot_revoked')
          ELSE '{}'::jsonb END, stamp);
  RETURN 'ok';
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_set_ordinary_pilot(text, uuid, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_set_ordinary_pilot(text, uuid, text) TO service_role;

-- Share the entitlement lock with the revoke transaction. If a schedule insert
-- already passed the web check, it must either commit before revoke can cancel
-- it, or see the revoked/expired pilot and refuse the insert.
CREATE OR REPLACE FUNCTION public.scanmeet_check_pilot_schedule()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
  license public.scanmeet_school_entitlements%ROWTYPE;
BEGIN
  IF NEW.status = 'scheduled' THEN
    SELECT * INTO license FROM public.scanmeet_school_entitlements
      WHERE school_id = NEW.school_id FOR SHARE;
    IF FOUND AND license.class_pilot_until IS NOT NULL AND
        (NOT license.class_mode_enabled OR license.class_pilot_until <= clock_timestamp()) THEN
      RAISE EXCEPTION 'scanmeet_pilot_schedule_closed' USING ERRCODE = '23514';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_check_pilot_schedule() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_check_pilot_schedule() TO service_role;
DROP TRIGGER IF EXISTS scanmeet_check_pilot_schedule ON public.scanmeet_class_rooms;
CREATE TRIGGER scanmeet_check_pilot_schedule BEFORE INSERT ON public.scanmeet_class_rooms
  FOR EACH ROW EXECUTE FUNCTION public.scanmeet_check_pilot_schedule();
