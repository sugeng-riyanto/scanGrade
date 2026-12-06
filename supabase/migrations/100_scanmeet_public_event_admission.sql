-- Public-event admission only. No token issuance, guest provisioning, or flag changes.
CREATE TABLE IF NOT EXISTS public.scanmeet_public_event_access (
  room_id uuid PRIMARY KEY REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
  pin_digest text NOT NULL CHECK (pin_digest ~ '^[0-9a-f]{64}$'),
  terms_version text NOT NULL CHECK (terms_version ~ '^[a-z0-9-]{1,32}$')
);

CREATE TABLE IF NOT EXISTS public.scanmeet_public_event_admission (
  room_id uuid NOT NULL,
  user_id uuid NOT NULL,
  display_name text NOT NULL CHECK (char_length(btrim(display_name)) BETWEEN 1 AND 80),
  origin text NOT NULL CHECK (char_length(btrim(origin)) BETWEEN 1 AND 80),
  terms_version text NOT NULL,
  terms_lang text NOT NULL CHECK (terms_lang IN ('id', 'en')),
  consented_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (room_id, user_id),
  FOREIGN KEY (room_id, user_id) REFERENCES public.scanmeet_class_lobby(room_id, user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public.scanmeet_public_event_pin_attempts (
  room_id uuid NOT NULL REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  window_started timestamptz NOT NULL,
  failures integer NOT NULL DEFAULT 0 CHECK (failures BETWEEN 0 AND 5),
  PRIMARY KEY (room_id, user_id)
);

ALTER TABLE public.scanmeet_public_event_access ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.scanmeet_public_event_admission ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.scanmeet_public_event_pin_attempts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_public_event_access, public.scanmeet_public_event_admission,
  public.scanmeet_public_event_pin_attempts FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.scanmeet_public_event_access, public.scanmeet_public_event_admission TO service_role;

CREATE OR REPLACE FUNCTION public.scanmeet_create_public_event(
  p_room_id uuid, p_school_id uuid, p_host_id uuid, p_title text, p_scheduled_at timestamptz,
  p_pin_digest text, p_terms_version text
) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM public.profiles
    WHERE id = p_host_id AND status = 'active'
      AND (role = 'super_admin' OR (role = 'admin_sekolah' AND school_id = p_school_id))
  ) OR NOT EXISTS (
    SELECT 1 FROM public.schools s
    JOIN public.scanmeet_school_entitlements e ON e.school_id = s.id
    WHERE s.id = p_school_id AND s.status = 'active' AND e.enabled AND e.class_mode_enabled
      AND e.status IN ('trial', 'paid') AND e.archived_at IS NULL
      AND e.class_pilot_until IS NULL AND e.valid_until > clock_timestamp()
  ) OR p_scheduled_at IS NULL OR p_scheduled_at < clock_timestamp() - interval '1 minute'
      OR p_scheduled_at > clock_timestamp() + interval '180 days' THEN
    RETURN NULL;
  END IF;
  INSERT INTO public.scanmeet_class_rooms (id, school_id, host_id, created_by, room_kind, title, scheduled_at)
  VALUES (p_room_id, p_school_id, p_host_id, p_host_id, 'seminar', p_title, p_scheduled_at);
  INSERT INTO public.scanmeet_public_event_access (room_id, pin_digest, terms_version)
  VALUES (p_room_id, p_pin_digest, p_terms_version);
  RETURN p_room_id;
END;
$fn$;

CREATE OR REPLACE FUNCTION public.scanmeet_request_public_event(
  p_room_id uuid, p_user_id uuid, p_pin_digest text, p_display_name text, p_origin text,
  p_terms_version text, p_terms_lang text, p_accepted boolean
) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE
  clock_now timestamptz := clock_timestamp();
  access_row public.scanmeet_public_event_access%ROWTYPE;
  attempts public.scanmeet_public_event_pin_attempts%ROWTYPE;
  lobby_status text;
BEGIN
  PERFORM 1 FROM public.scanmeet_class_rooms r
  JOIN public.schools s ON s.id = r.school_id
  JOIN public.scanmeet_school_entitlements e ON e.school_id = r.school_id
  WHERE r.id = p_room_id AND r.room_kind = 'seminar' AND r.status IN ('scheduled','active')
    AND r.host_id <> p_user_id AND s.status = 'active' AND e.enabled AND e.class_mode_enabled
    AND e.status IN ('trial', 'paid') AND e.archived_at IS NULL
    AND e.class_pilot_until IS NULL AND e.valid_until > clock_now
  FOR SHARE OF r;
  IF NOT FOUND OR NOT EXISTS (
    SELECT 1 FROM public.profiles p WHERE p.id = p_user_id AND p.status = 'active'
      AND p.role IN ('meeting_guest','guru','murid','admin_sekolah','super_admin','principal','vice_principal')
  ) THEN RETURN 'unavailable'; END IF;
  SELECT * INTO access_row FROM public.scanmeet_public_event_access WHERE room_id = p_room_id;
  IF NOT FOUND THEN RETURN 'unavailable'; END IF;
  IF p_accepted IS DISTINCT FROM TRUE OR p_terms_version IS DISTINCT FROM access_row.terms_version
    OR p_terms_lang IS NULL OR p_terms_lang NOT IN ('id','en')
    OR p_display_name IS NULL OR char_length(btrim(p_display_name)) NOT BETWEEN 1 AND 80
    OR p_origin IS NULL OR char_length(btrim(p_origin)) NOT BETWEEN 1 AND 80
    OR p_display_name ~ '[[:cntrl:]]' OR p_origin ~ '[[:cntrl:]]' THEN
    RETURN 'invalid_details';
  END IF;
  INSERT INTO public.scanmeet_public_event_pin_attempts(room_id,user_id,window_started)
    VALUES (p_room_id,p_user_id,clock_now) ON CONFLICT DO NOTHING;
  SELECT * INTO attempts FROM public.scanmeet_public_event_pin_attempts
    WHERE room_id=p_room_id AND user_id=p_user_id FOR UPDATE;
  IF EXISTS (SELECT 1 FROM public.scanmeet_public_event_admission
             WHERE room_id=p_room_id AND user_id=p_user_id AND terms_version=access_row.terms_version) THEN
    RETURN 'already_requested';
  END IF;
  IF attempts.window_started <= clock_now - interval '15 minutes' THEN
    UPDATE public.scanmeet_public_event_pin_attempts SET window_started=clock_now, failures=0
      WHERE room_id=p_room_id AND user_id=p_user_id;
    attempts.failures := 0;
  END IF;
  IF attempts.failures >= 5 THEN RETURN 'rate_limited'; END IF;
  IF p_pin_digest IS DISTINCT FROM access_row.pin_digest THEN
    UPDATE public.scanmeet_public_event_pin_attempts SET failures=failures+1
      WHERE room_id=p_room_id AND user_id=p_user_id;
    RETURN 'invalid_pin';
  END IF;
  INSERT INTO public.scanmeet_class_lobby(room_id,user_id,requested_at)
    VALUES (p_room_id,p_user_id,clock_now) ON CONFLICT DO NOTHING;
  SELECT status INTO lobby_status FROM public.scanmeet_class_lobby
    WHERE room_id=p_room_id AND user_id=p_user_id FOR UPDATE;
  IF lobby_status IS DISTINCT FROM 'waiting' THEN RETURN 'unavailable'; END IF;
  UPDATE public.scanmeet_class_lobby SET requested_at=COALESCE(requested_at,clock_now)
    WHERE room_id=p_room_id AND user_id=p_user_id AND status='waiting';
  INSERT INTO public.scanmeet_public_event_admission
    (room_id,user_id,display_name,origin,terms_version,terms_lang,consented_at)
    VALUES (p_room_id,p_user_id,btrim(p_display_name),btrim(p_origin),access_row.terms_version,p_terms_lang,clock_now)
    ON CONFLICT (room_id,user_id) DO UPDATE SET
       display_name=excluded.display_name, origin=excluded.origin, terms_version=excluded.terms_version,
       terms_lang=excluded.terms_lang, consented_at=excluded.consented_at;
  RETURN 'requested';
END;
$fn$;

REVOKE ALL ON FUNCTION public.scanmeet_create_public_event(uuid,uuid,uuid,text,timestamptz,text,text)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.scanmeet_request_public_event(uuid,uuid,text,text,text,text,text,boolean)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_create_public_event(uuid,uuid,uuid,text,timestamptz,text,text) TO service_role;
GRANT EXECUTE ON FUNCTION public.scanmeet_request_public_event(uuid,uuid,text,text,text,text,text,boolean) TO service_role;
