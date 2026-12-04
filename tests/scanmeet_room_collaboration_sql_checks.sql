\set ON_ERROR_STOP on
DO $$
BEGIN
  IF current_database() <> 'scanmeet_class_test' OR inet_server_addr() IS NOT NULL
     OR to_regclass('public.profiles') IS NOT NULL OR to_regclass('public.scanmeet_class_rooms') IS NOT NULL THEN
    RAISE EXCEPTION 'disposable local ScanMeet database required';
  END IF;
END;
$$;
BEGIN;
CREATE ROLE anon;
CREATE ROLE authenticated;
CREATE ROLE service_role;
CREATE TABLE public.profiles (id uuid PRIMARY KEY);
CREATE TABLE public.scanmeet_class_rooms (id uuid PRIMARY KEY, status text, expires_at timestamptz);
GRANT SELECT, UPDATE ON public.scanmeet_class_rooms TO service_role;
\ir ../supabase/migrations/087_scanmeet_room_collaboration.sql
\ir ../supabase/migrations/087_scanmeet_room_collaboration.sql
\ir ../supabase/migrations/088_scanmeet_room_attendance.sql
\ir ../supabase/migrations/088_scanmeet_room_attendance.sql
\ir ../supabase/migrations/089_scanmeet_whiteboard.sql
\ir ../supabase/migrations/089_scanmeet_whiteboard.sql

DO $$
BEGIN
  ASSERT NOT has_table_privilege('anon', 'public.scanmeet_room_activity', 'SELECT');
  ASSERT NOT has_table_privilege('authenticated', 'public.scanmeet_room_activity', 'SELECT');
  ASSERT NOT has_table_privilege('authenticated', 'public.scanmeet_room_activity', 'INSERT');
  ASSERT has_table_privilege('service_role', 'public.scanmeet_room_activity', 'SELECT');
  ASSERT NOT has_table_privilege('authenticated', 'public.scanmeet_room_attendance', 'SELECT');
  ASSERT NOT has_table_privilege('anon', 'public.scanmeet_room_attendance', 'INSERT');
  ASSERT NOT has_table_privilege('authenticated', 'public.scanmeet_whiteboards', 'SELECT');
END;
$$;
INSERT INTO profiles VALUES ('00000000-0000-0000-0000-000000000011');
INSERT INTO scanmeet_class_rooms VALUES
 ('00000000-0000-0000-0000-000000000021','active',clock_timestamp()+interval '5 minutes'),
 ('00000000-0000-0000-0000-000000000022','active',clock_timestamp()-interval '1 minute');
SET LOCAL ROLE service_role;
DO $$
DECLARE
  actor constant uuid := '00000000-0000-0000-0000-000000000011';
  current_room constant uuid := '00000000-0000-0000-0000-000000000021';
  expired_room constant uuid := '00000000-0000-0000-0000-000000000022';
BEGIN
  INSERT INTO scanmeet_room_activity(room_id,author_id,author_name,kind,filename,media_type,size_bytes,content)
    VALUES (current_room,actor,'Synthetic','file','chart.pdf','application/pdf',3,'\x504446');
  ASSERT (SELECT content='\x504446'::bytea FROM scanmeet_room_activity WHERE room_id=current_room);
  BEGIN
    INSERT INTO scanmeet_room_activity(room_id,author_id,author_name,kind,message)
      VALUES (current_room,actor,'Synthetic','message','too soon');
    RAISE EXCEPTION 'expected cooldown';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'scanmeet_room_slow_down' THEN RAISE; END IF;
  END;
  BEGIN
    INSERT INTO scanmeet_room_activity(room_id,author_id,author_name,kind,message)
      VALUES (expired_room,actor,'Synthetic','message','too late');
    RAISE EXCEPTION 'expected closed room';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'scanmeet_room_closed' THEN RAISE; END IF;
  END;
  INSERT INTO scanmeet_room_attendance(room_id,user_id,participant_sid,event_type,event_key,happened_at)
    VALUES (current_room,actor,'PA_synthetic','participant_joined','EV_test',clock_timestamp());
  BEGIN
    INSERT INTO scanmeet_room_attendance(room_id,user_id,participant_sid,event_type,event_key,happened_at)
      VALUES (current_room,actor,'PA_synthetic','participant_joined','EV_test',clock_timestamp());
    RAISE EXCEPTION 'expected duplicate evidence rejection';
  EXCEPTION WHEN unique_violation THEN NULL;
  END;
  INSERT INTO scanmeet_whiteboards(room_id,revision,strokes)
    VALUES (current_room,1,'[{"tool":"text"}]');
  UPDATE scanmeet_whiteboards SET result_strokes=strokes, result_until=clock_timestamp()+interval '30 days'
    WHERE room_id=current_room AND revision=1;
  UPDATE scanmeet_whiteboards SET strokes='[]', revision=2 WHERE room_id=current_room AND revision=1;
  ASSERT (SELECT jsonb_array_length(result_strokes)=1 AND revision=2 FROM scanmeet_whiteboards WHERE room_id=current_room);
  UPDATE scanmeet_class_rooms SET status='ending' WHERE id=current_room;
  BEGIN
    UPDATE scanmeet_whiteboards SET strokes='[]', revision=3 WHERE room_id=current_room AND revision=2;
    RAISE EXCEPTION 'expected update after close to fail';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'scanmeet_board_closed' THEN RAISE; END IF;
  END;
  ASSERT NOT EXISTS (SELECT 1 FROM scanmeet_room_activity WHERE room_id=current_room);
  ASSERT (SELECT count(*)=1 FROM scanmeet_room_attendance WHERE room_id=current_room);
END;
$$;
RESET ROLE;
ROLLBACK;
