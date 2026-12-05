-- Named per-room attendance grants. No public links or school-wide entitlement.
CREATE TABLE IF NOT EXISTS public.scanmeet_attendance_shares (
    room_id uuid NOT NULL REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
    school_id uuid NOT NULL REFERENCES public.schools(id) ON DELETE CASCADE,
    admin_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    granted_by uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
    granted_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (room_id, admin_id),
    CHECK (expires_at > granted_at AND expires_at <= granted_at + interval '720 hours')
);
ALTER TABLE public.scanmeet_attendance_shares ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_attendance_shares FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.scanmeet_attendance_shares TO service_role;
DROP POLICY IF EXISTS scanmeet_attendance_shares_server ON public.scanmeet_attendance_shares;
CREATE POLICY scanmeet_attendance_shares_server ON public.scanmeet_attendance_shares
    FOR SELECT TO service_role USING (true);
CREATE INDEX IF NOT EXISTS scanmeet_attendance_share_admin
    ON public.scanmeet_attendance_shares (admin_id, school_id, expires_at DESC);
CREATE INDEX IF NOT EXISTS scanmeet_attendance_share_expiry
    ON public.scanmeet_attendance_shares (expires_at);

CREATE OR REPLACE FUNCTION public.scanmeet_set_attendance_share(
    p_room_id uuid, p_actor_id uuid, p_admin_id uuid, p_allow boolean
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    meeting public.scanmeet_class_rooms%ROWTYPE;
    actor_role text;
    ends timestamptz;
    observed timestamptz;
BEGIN
    IF p_room_id IS NULL OR p_actor_id IS NULL OR p_admin_id IS NULL OR p_allow IS NULL THEN
        RETURN false;
    END IF;
    -- Serialize room mutations, including termination and grant-cap checks.
    SELECT * INTO meeting FROM public.scanmeet_class_rooms WHERE id = p_room_id FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    observed := clock_timestamp();
    ends := meeting.started_at + interval '720 hours';
    IF meeting.school_id IS NULL OR meeting.started_at IS NULL OR meeting.started_at > observed
       OR ends <= observed OR meeting.status NOT IN ('active', 'ending', 'ended')
       OR meeting.room_kind NOT IN ('class', 'staff', 'school') OR meeting.retention_purged_at IS NOT NULL THEN
        RETURN false;
    END IF;
    SELECT role INTO actor_role FROM public.profiles
    WHERE id = p_actor_id AND school_id = meeting.school_id AND status = 'active' FOR SHARE;
    IF NOT FOUND OR actor_role NOT IN ('guru', 'admin_sekolah', 'principal', 'vice_principal') THEN
        RETURN false;
    END IF;
    IF meeting.host_id = p_actor_id THEN
        IF meeting.room_kind = 'class' AND (meeting.class_id IS NULL OR (
            actor_role <> 'admin_sekolah' AND (actor_role <> 'guru' OR NOT EXISTS (
                SELECT 1 FROM public.teacher_assignments
                WHERE teacher_id = p_actor_id AND class_id = meeting.class_id AND school_id = meeting.school_id
            )))) THEN
            RETURN false;
        END IF;
        IF meeting.room_kind = 'school' AND actor_role <> 'admin_sekolah' AND NOT EXISTS (
            SELECT 1 FROM public.profiles
            WHERE id = meeting.approved_by AND school_id = meeting.school_id
              AND role = 'admin_sekolah' AND status = 'active'
        ) THEN
            RETURN false;
        END IF;
    ELSE
        -- Lock the live co-host grant/state, not the cached caller claim.
        PERFORM 1 FROM public.scanmeet_class_lobby
        WHERE room_id = p_room_id AND user_id = p_actor_id AND status = 'admitted'
          AND invited_at IS NOT NULL AND cohost_granted_at IS NOT NULL
        FOR SHARE;
        IF NOT FOUND THEN RETURN false; END IF;
    END IF;

    IF NOT p_allow THEN
        -- A target changing roles/schools must not prevent the host revoking it.
        DELETE FROM public.scanmeet_attendance_shares WHERE room_id = p_room_id AND admin_id = p_admin_id;
        RETURN true;
    END IF;

    IF p_admin_id = p_actor_id THEN RETURN false; END IF;
    PERFORM 1 FROM public.profiles
    WHERE id = p_admin_id AND school_id = meeting.school_id
      AND role = 'admin_sekolah' AND status = 'active' FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;

    IF EXISTS (SELECT 1 FROM public.scanmeet_attendance_shares WHERE room_id = p_room_id AND admin_id = p_admin_id) THEN
        RETURN true;
    END IF;
    IF (SELECT count(*) FROM public.scanmeet_attendance_shares WHERE room_id = p_room_id) >= 32 THEN
        RAISE EXCEPTION 'scanmeet_attendance_share_limit' USING ERRCODE = '23514';
    END IF;
    INSERT INTO public.scanmeet_attendance_shares (room_id, school_id, admin_id, granted_by, granted_at, expires_at)
    VALUES (p_room_id, meeting.school_id, p_admin_id, p_actor_id, observed, ends);
    RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_set_attendance_share(uuid, uuid, uuid, boolean) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_set_attendance_share(uuid, uuid, uuid, boolean) TO service_role;

CREATE OR REPLACE FUNCTION public.scanmeet_prune_attendance_shares(p_limit integer DEFAULT 250)
RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    WITH stale AS (
        SELECT share.room_id, share.admin_id
        FROM public.scanmeet_attendance_shares share
        JOIN public.scanmeet_class_rooms room ON room.id = share.room_id
        WHERE share.expires_at <= clock_timestamp() OR room.retention_purged_at IS NOT NULL
        ORDER BY share.expires_at, share.room_id, share.admin_id
        LIMIT greatest(1, least(500, coalesce(p_limit, 250))) FOR UPDATE OF share SKIP LOCKED
    ), removed AS (
        DELETE FROM public.scanmeet_attendance_shares share
        USING stale
        WHERE share.room_id = stale.room_id AND share.admin_id = stale.admin_id
        RETURNING 1
    )
    SELECT count(*)::integer FROM removed;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_prune_attendance_shares(integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_prune_attendance_shares(integer) TO service_role;
