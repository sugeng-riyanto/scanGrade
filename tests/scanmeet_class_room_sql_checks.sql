\set ON_ERROR_STOP on
DO $$
BEGIN
  IF current_database() <> 'scanmeet_class_test' OR inet_server_addr() IS NOT NULL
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
CREATE TRIGGER reserve_exam BEFORE INSERT ON scan_live_sessions FOR EACH ROW EXECUTE FUNCTION scanmeet_reserve_package_session();
DO $$
DECLARE
  school uuid := gen_random_uuid(); other uuid := gen_random_uuid();
  teacher uuid := gen_random_uuid(); admin_id uuid := gen_random_uuid(); cls uuid := gen_random_uuid();
  room_id uuid; room2 uuid; school_room uuid; pilot_room uuid; another_room uuid; used integer;
BEGIN
  INSERT INTO schools VALUES(school),(other);
  INSERT INTO profiles VALUES(teacher,school,'guru','active'),(admin_id,school,'admin_sekolah','active');
  INSERT INTO classes VALUES(cls,school);
  INSERT INTO scanmeet_school_entitlements(school_id,enabled,status,valid_until,session_limit_minutes,participant_limit,session_allowance,concurrent_room_limit,plan_code)
    VALUES(school,true,'paid',now()+interval '5 minutes',120,40,NULL,1,'kelas');
  INSERT INTO scanmeet_class_rooms(school_id,class_id,host_id,created_by,title,scheduled_at)
    VALUES(school,cls,teacher,teacher,'Synthetic class',now()) RETURNING id INTO room_id;
  BEGIN
    PERFORM scanmeet_start_class_room(school,room_id,teacher);
    RAISE EXCEPTION 'expected missing pilot flag';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_license_inactive' THEN RAISE; END IF;
  END;
  UPDATE scanmeet_school_entitlements SET class_mode_enabled=true WHERE school_id=school;
  BEGIN
    PERFORM scanmeet_start_class_room(school,room_id,teacher);
    RAISE EXCEPTION 'expected missing assignment';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_room_unavailable' THEN RAISE; END IF;
  END;
  INSERT INTO teacher_assignments VALUES(teacher,cls,school);
  PERFORM scanmeet_start_class_room(school,room_id,teacher);
  PERFORM scanmeet_start_class_room(school,room_id,teacher);
  ASSERT (SELECT sessions_used=1 FROM scanmeet_school_entitlements WHERE school_id=school);
  ASSERT (SELECT expires_at <= now()+interval '5 minutes' FROM scanmeet_class_rooms WHERE id=room_id);
  ASSERT (SELECT participant_limit=8 FROM scanmeet_class_rooms WHERE id=room_id);
  ASSERT (SELECT participant_limit=40 FROM scanmeet_school_entitlements WHERE school_id=school);
  BEGIN
    INSERT INTO scan_live_sessions(school_id) VALUES (school);
    RAISE EXCEPTION 'expected exam busy';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_school_room_busy' THEN RAISE; END IF;
  END;
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(school,'staff',teacher,teacher,'Synthetic staff',now()) RETURNING id INTO room2;
  UPDATE scanmeet_class_rooms SET status='ending' WHERE id=room_id;
  BEGIN
    PERFORM scanmeet_start_class_room(school,room2,teacher);
    RAISE EXCEPTION 'expected cleanup busy';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_school_room_busy' THEN RAISE; END IF;
  END;
  UPDATE scanmeet_class_rooms SET status='ended' WHERE id=room_id;
  PERFORM scanmeet_start_class_room(school,room2,teacher);
  UPDATE scanmeet_class_rooms SET status='ended' WHERE id=room2;
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(school,'school',teacher,teacher,'Synthetic assembly',now()) RETURNING id INTO school_room;
  BEGIN
    PERFORM scanmeet_start_class_room(school,school_room,teacher);
    RAISE EXCEPTION 'expected missing school delegation';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_room_unavailable' THEN RAISE; END IF;
  END;
  UPDATE scanmeet_class_rooms SET approved_by=admin_id,approved_at=now() WHERE id=school_room;
  INSERT INTO scan_live_sessions(school_id) VALUES (school);
  BEGIN
    PERFORM scanmeet_start_class_room(school,school_room,teacher);
    RAISE EXCEPTION 'expected class busy while exam active';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_school_room_busy' THEN RAISE; END IF;
  END;
  DELETE FROM scan_live_sessions WHERE school_id=school;
  PERFORM scanmeet_start_class_room(school,school_room,teacher);
  UPDATE scanmeet_class_rooms SET status='ended' WHERE id=school_room;
  UPDATE scanmeet_school_entitlements SET valid_until=now()-interval '1 day', class_participant_limit=12
    WHERE school_id=school;
  SELECT sessions_used INTO used FROM scanmeet_school_entitlements WHERE school_id=school;
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(school,'staff',teacher,teacher,'Synthetic pilot',now()) RETURNING id INTO pilot_room;
  BEGIN
    PERFORM scanmeet_start_class_room(school,pilot_room,teacher);
    RAISE EXCEPTION 'expected expired plan without explicit pilot';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_license_inactive' THEN RAISE; END IF;
  END;
  UPDATE scanmeet_school_entitlements SET class_pilot_until=now()+interval '2 hours'
    WHERE school_id=school;
  PERFORM scanmeet_start_class_room(school,pilot_room,teacher);
  PERFORM scanmeet_start_class_room(school,pilot_room,teacher);
  ASSERT (SELECT participant_limit=8 AND expires_at=started_at+interval '45 minutes'
          FROM scanmeet_class_rooms WHERE id=pilot_room);
  ASSERT (SELECT sessions_used=used AND class_pilot_sessions_used=1 AND valid_until<now()
          FROM scanmeet_school_entitlements WHERE school_id=school);
  BEGIN
    INSERT INTO scan_live_sessions(school_id) VALUES (school);
    RAISE EXCEPTION 'ordinary pilot must not unlock an expired exam license';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_license_inactive' THEN RAISE; END IF;
  END;
  UPDATE scanmeet_class_rooms SET status='ended' WHERE id=pilot_room;
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(school,'staff',teacher,teacher,'Synthetic second pilot',now()) RETURNING id INTO another_room;
  BEGIN
    PERFORM scanmeet_start_class_room(school,another_room,teacher);
    RAISE EXCEPTION 'expected one-room pilot allowance exhausted';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_session_allowance_exhausted' THEN RAISE; END IF;
  END;
  ASSERT NOT has_table_privilege('authenticated','scanmeet_class_lobby','SELECT');
  ASSERT NOT has_function_privilege('authenticated','scanmeet_start_class_room(uuid,uuid,uuid)','EXECUTE');
END;
$$;
ROLLBACK;
