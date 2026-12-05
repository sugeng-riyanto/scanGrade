-- Standalone class meeting state. Installing the schema grants no school access.
ALTER TABLE public.scanmeet_school_entitlements
  ADD COLUMN IF NOT EXISTS class_mode_enabled boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS class_participant_limit integer NOT NULL DEFAULT 8
    CHECK (class_participant_limit BETWEEN 2 AND 40),
  ADD COLUMN IF NOT EXISTS class_pilot_until timestamptz,
  ADD COLUMN IF NOT EXISTS class_pilot_sessions_used integer NOT NULL DEFAULT 0
    CHECK (class_pilot_sessions_used BETWEEN 0 AND 1);

CREATE TABLE IF NOT EXISTS public.scanmeet_class_rooms (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  school_id uuid NOT NULL REFERENCES public.schools(id),
  class_id uuid REFERENCES public.classes(id),
  room_kind text NOT NULL DEFAULT 'class'
    CHECK (room_kind IN ('class','staff','school','student','seminar')),
  approved_by uuid REFERENCES public.profiles(id),
  approved_at timestamptz,
  host_id uuid NOT NULL REFERENCES public.profiles(id),
  created_by uuid NOT NULL REFERENCES public.profiles(id),
  title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 120),
  scheduled_at timestamptz NOT NULL,
  status text NOT NULL DEFAULT 'scheduled'
    CHECK (status IN ('scheduled','active','ending','ended','cancelled')),
  started_at timestamptz,
  expires_at timestamptz,
  participant_limit integer CHECK (participant_limit BETWEEN 2 AND 40),
  ended_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((room_kind = 'class') = (class_id IS NOT NULL)),
  CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
  CHECK (status NOT IN ('active','ending') OR
    (started_at IS NOT NULL AND expires_at > started_at AND participant_limit IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS scanmeet_class_rooms_schedule
  ON public.scanmeet_class_rooms (school_id,class_id,scheduled_at);
CREATE INDEX IF NOT EXISTS scanmeet_class_rooms_live
  ON public.scanmeet_class_rooms (school_id,expires_at) WHERE status IN ('active','ending');

CREATE TABLE IF NOT EXISTS public.scanmeet_class_lobby (
  room_id uuid NOT NULL REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  invited_at timestamptz,
  requested_at timestamptz,
  status text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting','admitted','denied')),
  decided_at timestamptz,
  decided_by uuid REFERENCES public.profiles(id),
  cohost_granted_at timestamptz,
  cohost_granted_by uuid REFERENCES public.profiles(id),
  CHECK ((cohost_granted_at IS NULL) = (cohost_granted_by IS NULL)),
  CHECK (cohost_granted_at IS NULL OR invited_at IS NOT NULL),
  PRIMARY KEY (room_id,user_id)
);
CREATE INDEX IF NOT EXISTS scanmeet_class_lobby_user ON public.scanmeet_class_lobby(user_id,room_id);

ALTER TABLE public.scanmeet_class_rooms ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.scanmeet_class_lobby ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_class_rooms, public.scanmeet_class_lobby FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.scanmeet_class_rooms, public.scanmeet_class_lobby TO service_role;

-- Reserve a room and allowance in the same transaction as the state change.
-- The exam reservation trigger takes the same school-row lock.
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
  pilot_only := license.valid_until IS NULL OR license.valid_until <= observed_at;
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

-- Preserve the existing exam terms, but account for standalone rooms when
-- an entitlement limits classroom concurrency. Both paths serialize on the license.
CREATE OR REPLACE FUNCTION public.scanmeet_reserve_package_session()
RETURNS trigger LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
  license public.scanmeet_school_entitlements%ROWTYPE;
  observed_at timestamptz;
BEGIN
  SELECT * INTO license FROM public.scanmeet_school_entitlements
    WHERE school_id = NEW.school_id FOR UPDATE;
  observed_at := clock_timestamp();
  IF license.plan_code IS NOT NULL THEN
    IF NOT license.enabled OR license.status NOT IN ('trial','paid')
       OR license.archived_at IS NOT NULL OR license.valid_until IS NULL
       OR license.valid_until <= observed_at THEN
      RAISE EXCEPTION 'scanmeet_license_inactive';
    END IF;
    IF license.session_limit_minutes IS NULL OR license.participant_limit IS NULL
       OR (license.session_allowance IS NULL AND NOT (
         license.status = 'paid' AND license.plan_code IN ('kelas','sekolah')
         AND COALESCE(license.concurrent_room_limit,0) = 1)) THEN
      RAISE EXCEPTION 'scanmeet_package_incomplete';
    END IF;
    IF license.session_allowance IS NOT NULL
       AND license.sessions_used >= license.session_allowance THEN
      RAISE EXCEPTION 'scanmeet_session_allowance_exhausted';
    END IF;
    IF license.concurrent_room_limit IS NOT NULL AND (
      (SELECT count(*) FROM public.scan_live_sessions WHERE school_id = NEW.school_id AND status = 'active'
        AND (expires_at IS NULL OR expires_at > observed_at))
      +
      (SELECT count(*) FROM public.scanmeet_class_rooms WHERE school_id = NEW.school_id
        AND status IN ('active','ending'))
    ) >= license.concurrent_room_limit THEN
      RAISE EXCEPTION 'scanmeet_school_room_busy';
    END IF;
    NEW.created_at := observed_at;
    NEW.expires_at := LEAST(license.valid_until,
      observed_at + make_interval(mins => license.session_limit_minutes));
    NEW.participant_limit := license.participant_limit;
    UPDATE public.scanmeet_school_entitlements
      SET sessions_used = sessions_used + 1, updated_at = clock_timestamp()
      WHERE school_id = NEW.school_id;
  END IF;
  RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_reserve_package_session() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_reserve_package_session() TO service_role;
NOTIFY pgrst, 'reload schema';
