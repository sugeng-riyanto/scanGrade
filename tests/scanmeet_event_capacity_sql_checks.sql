\set ON_ERROR_STOP on
DO $$
BEGIN
  IF current_database() <> 'scanmeet_event_capacity_test' OR inet_server_addr() IS NOT NULL
     OR to_regclass('public.profiles') IS NOT NULL OR to_regclass('public.schools') IS NOT NULL THEN
    RAISE EXCEPTION 'disposable local ScanMeet database required';
  END IF;
END;
$$;
BEGIN;
CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role;
CREATE TABLE schools(id uuid primary key);
CREATE TABLE profiles(id uuid primary key, school_id uuid, role text, status text);
CREATE TABLE classes(id uuid primary key, school_id uuid);
CREATE TABLE teacher_assignments(teacher_id uuid, class_id uuid, school_id uuid);
CREATE TABLE scan_live_sessions(school_id uuid, status text DEFAULT 'active', expires_at timestamptz, created_at timestamptz, participant_limit integer);
CREATE TABLE scanmeet_school_entitlements(school_id uuid primary key, enabled bool, status text, archived_at timestamptz, valid_until timestamptz, session_limit_minutes int, participant_limit int, session_allowance int, sessions_used int default 0, concurrent_room_limit int, plan_code text, updated_at timestamptz);
\ir ../supabase/migrations/082_scanmeet_class_rooms.sql
\ir ../supabase/migrations/091_scanmeet_school_event_capacity.sql
\ir ../supabase/migrations/091_scanmeet_school_event_capacity.sql
DO $$
DECLARE
  school_id_fixture uuid := gen_random_uuid();
  host_fixture uuid := gen_random_uuid();
  room_fixture uuid;
  extra_fixture uuid := gen_random_uuid();
BEGIN
  INSERT INTO schools VALUES (school_id_fixture);
  INSERT INTO profiles VALUES (host_fixture, school_id_fixture, 'admin_sekolah', 'active');
  INSERT INTO scanmeet_school_entitlements(school_id,enabled,status,valid_until,session_limit_minutes,
      participant_limit,session_allowance,concurrent_room_limit,plan_code,class_mode_enabled,class_event_limit)
    VALUES(school_id_fixture,true,'paid',now()+interval '1 day',60,40,5,2,'sekolah',true,200);
  INSERT INTO scanmeet_class_rooms(school_id,host_id,created_by,room_kind,title,scheduled_at,requested_event_capacity)
    VALUES(school_id_fixture,host_fixture,host_fixture,'school','Synthetic large event',now(),300)
    RETURNING id INTO room_fixture;
  BEGIN
    PERFORM scanmeet_start_class_room(school_id_fixture,room_fixture,host_fixture);
    RAISE EXCEPTION 'expected capacity rejection';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'scanmeet_event_capacity_unavailable' THEN RAISE; END IF;
  END;
  UPDATE scanmeet_school_entitlements SET class_event_limit=300 WHERE school_id=school_id_fixture;
  PERFORM scanmeet_start_class_room(school_id_fixture,room_fixture,host_fixture);
  ASSERT (SELECT participant_limit=300 FROM scanmeet_class_rooms WHERE id=room_fixture);
  INSERT INTO profiles
    SELECT gen_random_uuid(),school_id_fixture,'murid','active' FROM generate_series(1,299);
  INSERT INTO scanmeet_class_lobby(room_id,user_id,status)
    SELECT room_fixture,id,'admitted' FROM profiles WHERE id<>host_fixture;
  INSERT INTO profiles VALUES (extra_fixture,school_id_fixture,'murid','active');
  INSERT INTO scanmeet_class_lobby(room_id,user_id,status) VALUES (room_fixture,extra_fixture,'waiting');
  BEGIN
    UPDATE scanmeet_class_lobby SET status='admitted' WHERE room_id=room_fixture AND user_id=extra_fixture;
    RAISE EXCEPTION 'expected full room';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'scanmeet_event_room_full' THEN RAISE; END IF;
  END;
  ASSERT (SELECT count(*)=299 FROM scanmeet_class_lobby WHERE room_id=room_fixture AND status='admitted');
  ASSERT (SELECT status='waiting' FROM scanmeet_class_lobby WHERE room_id=room_fixture AND user_id=extra_fixture);
END $$;
ROLLBACK;
