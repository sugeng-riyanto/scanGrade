-- Anonymous links contain only an immutable aggregate bucket until expiry/revocation.
CREATE TABLE IF NOT EXISTS public.scanmeet_attendance_public_links (
    room_id uuid PRIMARY KEY REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
    token_digest text UNIQUE NOT NULL CHECK (token_digest ~ '^[0-9a-f]{64}$'),
    count_floor integer NOT NULL CHECK (count_floor BETWEEN 5 AND 4000 AND count_floor % 5 = 0),
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    CHECK (expires_at > created_at AND expires_at <= created_at + interval '168 hours')
);
ALTER TABLE public.scanmeet_attendance_public_links ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_attendance_public_links FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT (room_id, expires_at) ON public.scanmeet_attendance_public_links TO service_role;
CREATE POLICY scanmeet_attendance_public_link_metadata ON public.scanmeet_attendance_public_links
  FOR SELECT TO service_role USING (true);
CREATE INDEX scanmeet_attendance_public_links_expiry ON public.scanmeet_attendance_public_links (expires_at);

CREATE OR REPLACE FUNCTION public.scanmeet_set_attendance_public_link(
    p_room_id uuid, p_actor_id uuid, p_digest text
) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    meeting public.scanmeet_class_rooms%ROWTYPE;
    actor_role text;
    ends timestamptz;
    observed timestamptz;
    total integer;
BEGIN
    IF p_room_id IS NULL OR p_actor_id IS NULL OR (p_digest IS NOT NULL AND p_digest !~ '^[0-9a-f]{64}$') THEN
        RETURN 'denied';
    END IF;
    -- Serialize room mutations, including termination and grant-cap checks.
    SELECT * INTO meeting FROM public.scanmeet_class_rooms WHERE id = p_room_id FOR UPDATE;
    IF NOT FOUND THEN RETURN 'denied'; END IF;
    observed := clock_timestamp();
    ends := meeting.started_at + interval '720 hours';
    IF meeting.school_id IS NULL OR meeting.started_at IS NULL OR meeting.started_at > observed
       OR ends <= observed OR (meeting.status <> 'ended' OR meeting.ended_at IS NULL OR meeting.ended_at > observed)
       OR meeting.room_kind NOT IN ('class', 'staff', 'school') OR meeting.retention_purged_at IS NOT NULL THEN
        RETURN 'denied';
    END IF;
    SELECT role INTO actor_role FROM public.profiles
    WHERE id = p_actor_id AND school_id = meeting.school_id AND status = 'active' FOR SHARE;
    IF NOT FOUND OR actor_role NOT IN ('guru', 'admin_sekolah', 'principal', 'vice_principal') THEN
        RETURN 'denied';
    END IF;
    IF meeting.host_id = p_actor_id THEN
        IF meeting.room_kind = 'class' AND (meeting.class_id IS NULL OR (
            actor_role <> 'admin_sekolah' AND (actor_role <> 'guru' OR NOT EXISTS (
                SELECT 1 FROM public.teacher_assignments
                WHERE teacher_id = p_actor_id AND class_id = meeting.class_id AND school_id = meeting.school_id
            )))) THEN
            RETURN 'denied';
        END IF;
        IF meeting.room_kind = 'school' AND actor_role <> 'admin_sekolah' AND NOT EXISTS (
            SELECT 1 FROM public.profiles
            WHERE id = meeting.approved_by AND school_id = meeting.school_id
              AND role = 'admin_sekolah' AND status = 'active'
        ) THEN
            RETURN 'denied';
        END IF;
    ELSE
        -- Lock the live co-host grant/state, not the cached caller claim.
        PERFORM 1 FROM public.scanmeet_class_lobby
        WHERE room_id = p_room_id AND user_id = p_actor_id AND status = 'admitted'
          AND invited_at IS NOT NULL AND cohost_granted_at IS NOT NULL
        FOR SHARE;
        IF NOT FOUND THEN RETURN 'denied'; END IF;
    END IF;

    IF p_digest IS NULL THEN
        DELETE FROM public.scanmeet_attendance_public_links WHERE room_id = p_room_id;
        RETURN 'ok';
    END IF;
    -- Count each unique connected participant once, never the lobby or the roster.
    SELECT count(DISTINCT user_id) INTO total FROM public.scanmeet_room_attendance
    WHERE room_id = p_room_id AND event_type = 'participant_joined' AND happened_at <= meeting.ended_at;
    IF total < 5 THEN RETURN 'too_few'; END IF;
    IF total > 4000 THEN RETURN 'denied'; END IF;
    INSERT INTO public.scanmeet_attendance_public_links (room_id, token_digest, count_floor, created_at, expires_at)
    VALUES (p_room_id, p_digest, (total / 5) * 5, observed, least(ends, observed + interval '168 hours'))
    ON CONFLICT (room_id) DO UPDATE SET token_digest = EXCLUDED.token_digest, count_floor = EXCLUDED.count_floor,
        created_at = EXCLUDED.created_at, expires_at = EXCLUDED.expires_at;
    RETURN 'ok';
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_set_attendance_public_link(uuid, uuid, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_set_attendance_public_link(uuid, uuid, text) TO service_role;

CREATE OR REPLACE FUNCTION public.scanmeet_get_attendance_public_link(p_digest text) RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    SELECT share.count_floor
    FROM public.scanmeet_attendance_public_links share
    JOIN public.scanmeet_class_rooms room ON room.id = share.room_id
    WHERE share.token_digest = p_digest AND share.expires_at > statement_timestamp()
      AND room.status = 'ended' AND room.ended_at <= statement_timestamp()
      AND room.started_at <= statement_timestamp()
      AND room.started_at + interval '720 hours' > statement_timestamp()
      AND room.retention_purged_at IS NULL;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_get_attendance_public_link(text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_get_attendance_public_link(text) TO service_role;

CREATE OR REPLACE FUNCTION public.scanmeet_prune_attendance_public_links(p_limit integer DEFAULT 250)
RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    WITH stale AS (
        SELECT share.room_id FROM public.scanmeet_attendance_public_links share
        JOIN public.scanmeet_class_rooms room ON room.id = share.room_id
        WHERE share.expires_at <= statement_timestamp() OR room.retention_purged_at IS NOT NULL
        ORDER BY share.expires_at, share.room_id
        LIMIT greatest(1, least(500, coalesce(p_limit, 250))) FOR UPDATE OF share SKIP LOCKED
    ), removed AS (
        DELETE FROM public.scanmeet_attendance_public_links share USING stale
        WHERE share.room_id = stale.room_id RETURNING 1
    )
    SELECT count(*)::integer FROM removed;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_prune_attendance_public_links(integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_prune_attendance_public_links(integer) TO service_role;
