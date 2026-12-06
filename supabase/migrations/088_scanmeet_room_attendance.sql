-- Evidence from the dedicated class media service, not from client buttons.
CREATE TABLE IF NOT EXISTS public.scanmeet_room_attendance (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    room_id uuid NOT NULL REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
    user_id uuid REFERENCES public.profiles(id) ON DELETE CASCADE,
    participant_sid text,
    event_type text NOT NULL,
    event_key text NOT NULL CHECK (char_length(event_key) BETWEEN 1 AND 80),
    happened_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (room_id, event_key),
    CHECK (
      (event_type = 'room_finished' AND user_id IS NULL AND participant_sid IS NULL) OR
      (event_type IN ('participant_joined','participant_left') AND user_id IS NOT NULL
        AND participant_sid IS NOT NULL AND char_length(participant_sid) BETWEEN 1 AND 80)
    )
);
ALTER TABLE public.scanmeet_room_attendance ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_room_attendance FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, DELETE ON public.scanmeet_room_attendance TO service_role;
DROP POLICY IF EXISTS scanmeet_room_attendance_server ON public.scanmeet_room_attendance;
CREATE POLICY scanmeet_room_attendance_server ON public.scanmeet_room_attendance
    FOR ALL TO service_role USING (true) WITH CHECK (true);
CREATE INDEX IF NOT EXISTS scanmeet_room_attendance_order ON public.scanmeet_room_attendance (room_id,happened_at,id);
CREATE INDEX IF NOT EXISTS scanmeet_room_attendance_expiry ON public.scanmeet_room_attendance (received_at);
CREATE INDEX IF NOT EXISTS scanmeet_room_attendance_subject ON public.scanmeet_room_attendance (user_id);
