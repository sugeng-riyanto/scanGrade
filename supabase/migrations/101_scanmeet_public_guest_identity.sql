-- Infrastructure only: no routes, delivery, profile role grants, or feature changes.
CREATE TABLE public.scanmeet_public_guest_challenges (
  room_id uuid NOT NULL REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
  email_digest text NOT NULL CHECK (email_digest ~ '^[0-9a-f]{64}$'),
  verification_digest text PRIMARY KEY CHECK (verification_digest ~ '^[0-9a-f]{64}$'),
  issued_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  consumed_at timestamptz,
  CHECK (expires_at > issued_at)
);
CREATE INDEX scanmeet_public_guest_challenges_room_time
  ON public.scanmeet_public_guest_challenges(room_id, issued_at DESC);
CREATE INDEX scanmeet_public_guest_challenges_email_time
  ON public.scanmeet_public_guest_challenges(room_id, email_digest, issued_at DESC);

CREATE TABLE public.scanmeet_public_guest_sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  room_id uuid NOT NULL REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
  session_digest text NOT NULL UNIQUE CHECK (session_digest ~ '^[0-9a-f]{64}$'),
  email_verified_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  CHECK (expires_at > email_verified_at)
);

ALTER TABLE public.scanmeet_public_guest_challenges ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.scanmeet_public_guest_sessions ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_public_guest_challenges,public.scanmeet_public_guest_sessions
  FROM PUBLIC,anon,authenticated,service_role;

-- The application must explicitly allow-list this sponsor and feature before
-- calling the private RPC. The DB additionally denies private and pilot rooms.
CREATE OR REPLACE FUNCTION public.scanmeet_guest_event_available(p_room_id uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $fn$
  SELECT EXISTS (
    SELECT 1 FROM public.scanmeet_class_rooms r
    JOIN public.scanmeet_public_event_access a ON a.room_id=r.id
    JOIN public.schools s ON s.id=r.school_id
    JOIN public.scanmeet_school_entitlements e ON e.school_id=r.school_id
    WHERE r.id=p_room_id AND r.room_kind='seminar' AND r.status IN ('scheduled','active')
      AND s.status='active' AND e.enabled AND e.class_mode_enabled
      AND e.status IN ('trial','paid') AND e.archived_at IS NULL
      AND e.class_pilot_until IS NULL AND e.valid_until>now()
  );
$fn$;

CREATE OR REPLACE FUNCTION public.scanmeet_guest_issue_challenge(
  p_room_id uuid, p_email_digest text, p_verification_digest text, p_adult_self_attested boolean
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $fn$
DECLARE observed timestamptz;
BEGIN
  IF p_adult_self_attested IS DISTINCT FROM true OR
     p_email_digest IS NULL OR p_email_digest !~ '^[0-9a-f]{64}$' OR
     p_verification_digest IS NULL OR p_verification_digest !~ '^[0-9a-f]{64}$' THEN
    RETURN false;
  END IF;
  -- Serialize one room's issue limits so parallel sends do not bypass them.
  PERFORM 1 FROM public.scanmeet_class_rooms WHERE id=p_room_id FOR UPDATE;
  observed := clock_timestamp();
  IF NOT FOUND OR NOT public.scanmeet_guest_event_available(p_room_id) THEN RETURN false; END IF;
  IF (SELECT count(*) FROM public.scanmeet_public_guest_challenges
      WHERE room_id=p_room_id AND issued_at>observed-interval '1 minute') >= 40 OR
     (SELECT count(*) FROM public.scanmeet_public_guest_challenges
      WHERE room_id=p_room_id AND email_digest=p_email_digest AND issued_at>observed-interval '30 minutes') >= 3
  THEN RETURN false; END IF;
  INSERT INTO public.scanmeet_public_guest_challenges
     (room_id,email_digest,verification_digest,issued_at,expires_at)
  VALUES (p_room_id,p_email_digest,p_verification_digest,observed,observed+interval '10 minutes');
  RETURN true;
END;
$fn$;

CREATE OR REPLACE FUNCTION public.scanmeet_guest_redeem_challenge(
  p_room_id uuid, p_verification_digest text, p_session_digest text
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $fn$
DECLARE
  observed timestamptz;
  guest uuid;
BEGIN
  IF p_session_digest IS NULL OR p_session_digest !~ '^[0-9a-f]{64}$' THEN RETURN NULL; END IF;
  PERFORM 1 FROM public.scanmeet_class_rooms WHERE id=p_room_id FOR SHARE;
  observed := clock_timestamp();
  IF NOT FOUND OR NOT public.scanmeet_guest_event_available(p_room_id) THEN RETURN NULL; END IF;
  UPDATE public.scanmeet_public_guest_challenges
     SET consumed_at=observed
     WHERE room_id=p_room_id AND verification_digest=p_verification_digest
       AND consumed_at IS NULL AND expires_at>observed;
  IF NOT FOUND THEN RETURN NULL; END IF;
  INSERT INTO public.scanmeet_public_guest_sessions(room_id,session_digest,email_verified_at,expires_at)
     VALUES (p_room_id,p_session_digest,observed,observed+interval '4 hours') RETURNING id INTO guest;
  RETURN guest;
END;
$fn$;

CREATE OR REPLACE FUNCTION public.scanmeet_guest_read_session(
  p_room_id uuid, p_session_digest text
) RETURNS uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $fn$
  SELECT g.id FROM public.scanmeet_public_guest_sessions g
    WHERE g.room_id=p_room_id AND g.session_digest=p_session_digest
      AND g.revoked_at IS NULL AND g.expires_at>now()
      AND public.scanmeet_guest_event_available(p_room_id);
$fn$;

REVOKE ALL ON FUNCTION public.scanmeet_guest_event_available(uuid) FROM PUBLIC,anon,authenticated,service_role;
REVOKE ALL ON FUNCTION public.scanmeet_guest_issue_challenge(uuid,text,text,boolean) FROM PUBLIC,anon,authenticated;
REVOKE ALL ON FUNCTION public.scanmeet_guest_redeem_challenge(uuid,text,text) FROM PUBLIC,anon,authenticated;
REVOKE ALL ON FUNCTION public.scanmeet_guest_read_session(uuid,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_guest_issue_challenge(uuid,text,text,boolean) TO service_role;
GRANT EXECUTE ON FUNCTION public.scanmeet_guest_redeem_challenge(uuid,text,text) TO service_role;
GRANT EXECUTE ON FUNCTION public.scanmeet_guest_read_session(uuid,text) TO service_role;
