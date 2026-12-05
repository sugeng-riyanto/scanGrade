-- Private temporary ScanMeet collaboration. No public/client read paths.
CREATE TABLE IF NOT EXISTS public.scanmeet_room_activity (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    room_id uuid NOT NULL REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
    author_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    author_name text NOT NULL CHECK (char_length(author_name) BETWEEN 1 AND 120),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind text NOT NULL,
    message text,
    filename text,
    media_type text,
    content bytea,
    size_bytes integer,
    CONSTRAINT scanmeet_room_activity_shape CHECK (
      (kind = 'message' AND message IS NOT NULL AND char_length(message) BETWEEN 1 AND 1200
        AND filename IS NULL AND media_type IS NULL AND content IS NULL AND size_bytes IS NULL)
      OR
      (kind = 'file' AND message IS NULL AND filename IS NOT NULL AND char_length(filename) BETWEEN 1 AND 120
        AND media_type IS NOT NULL AND media_type IN ('application/pdf', 'image/png', 'image/jpeg')
        AND content IS NOT NULL AND size_bytes IS NOT NULL
        AND size_bytes BETWEEN 1 AND 4194304 AND size_bytes = octet_length(content))
    )
);
ALTER TABLE public.scanmeet_room_activity ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_room_activity FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, DELETE ON public.scanmeet_room_activity TO service_role;
DROP POLICY IF EXISTS scanmeet_room_activity_service ON public.scanmeet_room_activity;
CREATE POLICY scanmeet_room_activity_service ON public.scanmeet_room_activity
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE INDEX IF NOT EXISTS scanmeet_room_activity_feed
    ON public.scanmeet_room_activity(room_id, kind, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS scanmeet_room_activity_author_recent
    ON public.scanmeet_room_activity(room_id, author_id, created_at DESC);
CREATE INDEX IF NOT EXISTS scanmeet_room_activity_author_id
    ON public.scanmeet_room_activity(author_id);

CREATE OR REPLACE FUNCTION public.scanmeet_room_activity_limit() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE live_status text; end_time timestamptz; n integer;
BEGIN
    -- Lock the room before checking limits. Ending it cannot race an insert.
    SELECT r.status, r.expires_at INTO live_status, end_time
      FROM public.scanmeet_class_rooms AS r WHERE r.id = NEW.room_id FOR UPDATE;
    IF live_status IS DISTINCT FROM 'active' OR end_time IS NULL OR end_time <= clock_timestamp() THEN
        RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'scanmeet_room_closed';
    END IF;
    SELECT count(*) INTO n FROM public.scanmeet_room_activity AS a
      WHERE a.room_id = NEW.room_id AND a.kind = NEW.kind;
    IF n >= (CASE WHEN NEW.kind = 'file' THEN 8 ELSE 250 END) THEN
        RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'scanmeet_room_limit';
    END IF;
    IF EXISTS (SELECT 1 FROM public.scanmeet_room_activity AS a
        WHERE a.room_id = NEW.room_id AND a.author_id = NEW.author_id
        AND a.created_at > clock_timestamp() - interval '1 second') THEN
        RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'scanmeet_room_slow_down';
    END IF;
    NEW.created_at := clock_timestamp();
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_room_activity_limit() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_room_activity_limit() TO service_role;
DROP TRIGGER IF EXISTS scanmeet_room_activity_limit ON public.scanmeet_room_activity;
CREATE TRIGGER scanmeet_room_activity_limit BEFORE INSERT ON public.scanmeet_room_activity
FOR EACH ROW EXECUTE FUNCTION public.scanmeet_room_activity_limit();

CREATE OR REPLACE FUNCTION public.scanmeet_room_activity_clear() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
BEGIN
    IF OLD.status = 'active' AND NEW.status <> 'active' THEN
        DELETE FROM public.scanmeet_room_activity WHERE room_id = NEW.id;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_room_activity_clear() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_room_activity_clear() TO service_role;
DROP TRIGGER IF EXISTS scanmeet_room_activity_clear ON public.scanmeet_class_rooms;
CREATE TRIGGER scanmeet_room_activity_clear AFTER UPDATE OF status ON public.scanmeet_class_rooms
FOR EACH ROW EXECUTE FUNCTION public.scanmeet_room_activity_clear();
