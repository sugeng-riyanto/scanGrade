-- One bounded, private whiteboard and one explicitly shared result per room.
CREATE TABLE IF NOT EXISTS public.scanmeet_whiteboards (
    room_id uuid PRIMARY KEY REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
    revision integer NOT NULL CHECK (revision >= 1),
    strokes jsonb NOT NULL CHECK (jsonb_typeof(strokes) = 'array' AND jsonb_array_length(strokes) <= 180
                                 AND octet_length(strokes::text) <= 500000),
    result_strokes jsonb CHECK (result_strokes IS NULL OR
        (jsonb_typeof(result_strokes) = 'array' AND jsonb_array_length(result_strokes) <= 180
         AND octet_length(result_strokes::text) <= 500000)),
    result_until timestamptz,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((result_strokes IS NULL) = (result_until IS NULL))
);
ALTER TABLE public.scanmeet_whiteboards ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_whiteboards FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.scanmeet_whiteboards TO service_role;
DROP POLICY IF EXISTS scanmeet_whiteboards_server ON public.scanmeet_whiteboards;
CREATE POLICY scanmeet_whiteboards_server ON public.scanmeet_whiteboards
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE INDEX IF NOT EXISTS scanmeet_whiteboards_expiry ON public.scanmeet_whiteboards (updated_at);

-- Writes serialize against close/expiry on the same parent room.
CREATE OR REPLACE FUNCTION public.scanmeet_whiteboard_open() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE s text; e timestamptz;
BEGIN
    SELECT status, expires_at INTO s,e FROM public.scanmeet_class_rooms
      WHERE id = NEW.room_id FOR UPDATE;
    IF s IS DISTINCT FROM 'active' OR e IS NULL OR e <= clock_timestamp() THEN
        RAISE EXCEPTION USING ERRCODE='P0001', MESSAGE='scanmeet_board_closed';
    END IF;
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_whiteboard_open() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_whiteboard_open() TO service_role;
DROP TRIGGER IF EXISTS scanmeet_whiteboard_open ON public.scanmeet_whiteboards;
CREATE TRIGGER scanmeet_whiteboard_open BEFORE INSERT OR UPDATE ON public.scanmeet_whiteboards
FOR EACH ROW EXECUTE FUNCTION public.scanmeet_whiteboard_open();
