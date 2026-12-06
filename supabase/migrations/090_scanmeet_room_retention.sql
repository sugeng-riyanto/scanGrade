-- Future opt-in, ordinary ScanMeet only. No room is enrolled by this migration.
ALTER TABLE public.scanmeet_class_rooms
    ADD COLUMN IF NOT EXISTS retention_managed boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS retention_purged_at timestamptz;

CREATE OR REPLACE FUNCTION public.scanmeet_guard_room_retention() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.retention_purged_at IS NOT NULL OR (NEW.retention_managed AND
           (NEW.status <> 'scheduled' OR NEW.started_at IS NOT NULL OR NEW.ended_at IS NOT NULL)) THEN
            RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'scanmeet_retention_enroll_only_on_create';
        END IF;
    ELSE
        IF NEW.retention_managed IS DISTINCT FROM OLD.retention_managed THEN
            RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'scanmeet_retention_enroll_only_on_create';
        END IF;
        IF OLD.retention_managed AND OLD.status = 'ended' AND
           (NEW.status <> 'ended' OR NEW.started_at IS DISTINCT FROM OLD.started_at OR
            NEW.ended_at IS DISTINCT FROM OLD.ended_at) THEN
            RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'scanmeet_retention_end_immutable';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_guard_room_retention() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_guard_room_retention() TO service_role;
DROP TRIGGER IF EXISTS scanmeet_guard_room_retention ON public.scanmeet_class_rooms;
CREATE TRIGGER scanmeet_guard_room_retention
    BEFORE INSERT OR UPDATE OF retention_managed, retention_purged_at, status, started_at, ended_at
    ON public.scanmeet_class_rooms FOR EACH ROW EXECUTE FUNCTION public.scanmeet_guard_room_retention();

-- Preserve the previous immediate cleanup rule for unmanaged rooms.
CREATE OR REPLACE FUNCTION public.scanmeet_room_activity_clear() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
BEGIN
    IF OLD.status = 'active' AND NEW.status <> 'active' AND NOT OLD.retention_managed THEN
        DELETE FROM public.scanmeet_room_activity WHERE room_id = NEW.id;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_room_activity_clear() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_room_activity_clear() TO service_role;

CREATE TABLE IF NOT EXISTS public.scanmeet_room_retention_notices (
    room_id uuid NOT NULL REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    deadline_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    delivered_at timestamptz,
    PRIMARY KEY (room_id, user_id, deadline_at),
    CHECK (delivered_at IS NULL OR (delivered_at >= created_at AND delivered_at < deadline_at))
);
ALTER TABLE public.scanmeet_room_retention_notices ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_room_retention_notices FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT, DELETE ON public.scanmeet_room_retention_notices TO service_role;
GRANT UPDATE (delivered_at) ON public.scanmeet_room_retention_notices TO service_role;
DROP POLICY IF EXISTS scanmeet_room_retention_notices_service ON public.scanmeet_room_retention_notices;
CREATE POLICY scanmeet_room_retention_notices_service ON public.scanmeet_room_retention_notices
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE INDEX IF NOT EXISTS scanmeet_room_retention_notices_pending
    ON public.scanmeet_room_retention_notices(deadline_at, room_id, user_id) WHERE delivered_at IS NULL;

-- Validate the end time at the DB edge, but application policy must still
-- determine whether this person is allowed to download anything from the room.
CREATE OR REPLACE FUNCTION public.scanmeet_check_retention_notice() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    r public.scanmeet_class_rooms%ROWTYPE;
    observed timestamptz := clock_timestamp();
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT * INTO r FROM public.scanmeet_class_rooms AS room WHERE room.id = NEW.room_id FOR UPDATE;
    ELSE
        -- UPDATE already locks the outbox row; avoid lock inversion with purge.
        SELECT * INTO r FROM public.scanmeet_class_rooms AS room WHERE room.id = NEW.room_id;
    END IF;
    IF NOT FOUND OR NOT r.retention_managed OR r.status <> 'ended' OR r.retention_purged_at IS NOT NULL
       OR r.started_at IS NULL OR r.ended_at IS NULL OR r.ended_at < r.started_at
       OR NEW.deadline_at IS DISTINCT FROM r.ended_at + interval '744 hours'
       OR observed < r.ended_at + interval '720 hours' OR observed >= NEW.deadline_at
       OR NOT EXISTS (
           SELECT 1 FROM public.profiles AS p
            WHERE p.id = NEW.user_id AND p.school_id = r.school_id AND p.status = 'active'
       ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'scanmeet_retention_notice_unavailable';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.delivered_at IS NOT NULL THEN
            RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'scanmeet_retention_notice_unavailable';
        END IF;
        NEW.created_at := observed;
    ELSIF NEW.room_id IS DISTINCT FROM OLD.room_id OR NEW.user_id IS DISTINCT FROM OLD.user_id
       OR NEW.deadline_at IS DISTINCT FROM OLD.deadline_at OR NEW.created_at IS DISTINCT FROM OLD.created_at
       OR (OLD.delivered_at IS NOT NULL AND NEW.delivered_at IS DISTINCT FROM OLD.delivered_at) THEN
        RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'scanmeet_retention_notice_unavailable';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_check_retention_notice() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_check_retention_notice() TO service_role;
DROP TRIGGER IF EXISTS scanmeet_check_retention_notice ON public.scanmeet_room_retention_notices;
CREATE TRIGGER scanmeet_check_retention_notice BEFORE INSERT OR UPDATE
    ON public.scanmeet_room_retention_notices FOR EACH ROW EXECUTE FUNCTION public.scanmeet_check_retention_notice();

CREATE INDEX IF NOT EXISTS scanmeet_retention_due
    ON public.scanmeet_class_rooms(ended_at, id)
    WHERE retention_managed AND status = 'ended' AND retention_purged_at IS NULL;

-- Bounded, room-local cleanup. The caller cannot choose a cutoff or exclude a
-- data class; one transaction either purges all managed copies or none.
CREATE OR REPLACE FUNCTION public.scanmeet_purge_expired_rooms(p_limit integer DEFAULT 25)
RETURNS integer LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    cutoff timestamptz := clock_timestamp();
    batch uuid;
    purged integer := 0;
BEGIN
    IF p_limit IS NULL OR p_limit < 1 OR p_limit > 100 THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'scanmeet_retention_invalid_batch';
    END IF;
    FOR batch IN
        SELECT r.id FROM public.scanmeet_class_rooms AS r
         WHERE r.retention_managed AND r.status = 'ended' AND r.retention_purged_at IS NULL
           AND r.started_at IS NOT NULL AND r.ended_at >= r.started_at
           AND r.ended_at <= cutoff - interval '744 hours'
         ORDER BY r.ended_at, r.id LIMIT p_limit FOR UPDATE SKIP LOCKED
    LOOP
        DELETE FROM public.scanmeet_room_activity WHERE room_id = batch;
        DELETE FROM public.scanmeet_room_attendance WHERE room_id = batch;
        DELETE FROM public.scanmeet_whiteboards WHERE room_id = batch;
        DELETE FROM public.scanmeet_room_retention_notices WHERE room_id = batch;
        UPDATE public.scanmeet_class_rooms SET retention_purged_at = cutoff WHERE id = batch;
        purged := purged + 1;
    END LOOP;
    RETURN purged;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_purge_expired_rooms(integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_purge_expired_rooms(integer) TO service_role;
NOTIFY pgrst, 'reload schema';
