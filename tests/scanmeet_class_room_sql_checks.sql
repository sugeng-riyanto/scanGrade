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
ALTER TABLE schools ADD COLUMN npsn text;
CREATE TABLE audit_logs(user_id uuid, action text, entity_type text, entity_id text,
  old_data jsonb, new_data jsonb, created_at timestamptz);
\ir ../supabase/migrations/083_scanmeet_class_media_lifecycle.sql
\ir ../supabase/migrations/098_scanmeet_ordinary_pilot_grants.sql
DO $$
DECLARE
  target uuid := gen_random_uuid(); other uuid := gen_random_uuid();
  host uuid := gen_random_uuid(); other_host uuid := gen_random_uuid(); operator uuid := gen_random_uuid();
  active_room uuid; scheduled_room uuid; other_room uuid; other_schedule uuid;
  future_check timestamptz := clock_timestamp() + interval '25 seconds';
  due_check timestamptz;
BEGIN
  INSERT INTO schools VALUES(target,'12345001'),(other,'12345002');
  INSERT INTO profiles VALUES(host,target,'guru','active'),(other_host,other,'guru','active'),
    (operator,NULL,'super_admin','active');
  INSERT INTO scanmeet_school_entitlements(school_id,enabled,status,valid_until,participant_limit,
    session_limit_minutes,session_allowance,concurrent_room_limit,plan_code)
    VALUES(target,true,'paid',now()+interval '1 day',40,60,NULL,1,'kelas');
  ASSERT scanmeet_set_ordinary_pilot('12345001',operator,'grant')='ok';
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(target,'staff',host,host,'Current pilot',now()) RETURNING id INTO active_room;
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(target,'staff',host,host,'Future schedule',now()) RETURNING id INTO scheduled_room;
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at,status,media_check_after,started_at,expires_at,participant_limit)
    VALUES(other,'staff',other_host,other_host,'Other school',now(),'active',future_check,now(),now()+interval '20 minutes',8)
    RETURNING id INTO other_room;
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(other,'staff',other_host,other_host,'Other school future',now()+interval '1 hour')
    RETURNING id INTO other_schedule;
  PERFORM scanmeet_start_class_room(target,active_room,host);
  UPDATE scanmeet_class_rooms SET media_check_after=future_check WHERE id=active_room;
  ASSERT scanmeet_set_ordinary_pilot('12345001',host,'revoke')='forbidden';
  ASSERT (SELECT status='active' AND media_check_after=future_check FROM scanmeet_class_rooms WHERE id=active_room);
  BEGIN
    ALTER TABLE audit_logs ADD CONSTRAINT synthetic_audit_failure
      CHECK (action <> 'ordinary_pilot_revoke') NOT VALID;
    PERFORM scanmeet_set_ordinary_pilot('12345001',operator,'revoke');
    RAISE EXCEPTION 'expected atomic rollback when audit fails';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  ASSERT (SELECT class_mode_enabled FROM scanmeet_school_entitlements WHERE school_id=target);
  ASSERT (SELECT status='scheduled' FROM scanmeet_class_rooms WHERE id=scheduled_room);
  ASSERT (SELECT status='active' AND media_check_after=future_check FROM scanmeet_class_rooms WHERE id=active_room);
  ASSERT scanmeet_set_ordinary_pilot('12345001',operator,'revoke')='ok';
  SELECT media_check_after INTO due_check FROM scanmeet_class_rooms WHERE id=active_room;
  ASSERT (SELECT status='ending' AND ended_at IS NULL FROM scanmeet_class_rooms WHERE id=active_room);
  ASSERT due_check < future_check AND due_check <= clock_timestamp();
  ASSERT (SELECT status='cancelled' AND ended_at IS NULL FROM scanmeet_class_rooms WHERE id=scheduled_room);
  ASSERT (SELECT status='scheduled' FROM scanmeet_class_rooms WHERE id=other_schedule);
  ASSERT (SELECT status='active' AND media_check_after=future_check FROM scanmeet_class_rooms WHERE id=other_room);
  ASSERT (SELECT NOT class_mode_enabled AND class_pilot_until <= clock_timestamp()
    AND sessions_used=0 AND class_pilot_sessions_used=1 FROM scanmeet_school_entitlements WHERE school_id=target);
  ASSERT (SELECT count(*)=1 FROM audit_logs WHERE action='ordinary_pilot_revoke' AND user_id=operator
    AND new_data->>'scheduled_rooms_cancelled'='1'
    AND new_data->>'schedule_cancellation_reason'='ordinary_pilot_revoked');
  ASSERT scanmeet_set_ordinary_pilot('12345001',operator,'revoke')='unchanged';
  ASSERT (SELECT media_check_after=due_check FROM scanmeet_class_rooms WHERE id=active_room);
  BEGIN
    INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
      VALUES(target,'staff',host,host,'Late schedule after revoke',now());
    RAISE EXCEPTION 'expected late schedule to be refused';
  EXCEPTION WHEN check_violation THEN IF SQLERRM <> 'scanmeet_pilot_schedule_closed' THEN RAISE; END IF;
  END;
  BEGIN
    PERFORM scanmeet_start_class_room(target,scheduled_room,host);
    RAISE EXCEPTION 'expected revoke to stop new starts';
  EXCEPTION WHEN raise_exception THEN IF SQLERRM <> 'scanmeet_license_inactive' THEN RAISE; END IF;
  END;
END;
$$;
\ir ../supabase/migrations/099_scanmeet_ordinary_access.sql
DO $$
DECLARE
  a uuid := gen_random_uuid(); b uuid := gen_random_uuid();
  ha uuid := gen_random_uuid(); hb uuid := gen_random_uuid(); sa uuid := gen_random_uuid();
  ra uuid; rb uuid; pending uuid;
BEGIN
  INSERT INTO schools VALUES(a,'12345991'),(b,'12345992');
  INSERT INTO profiles VALUES(ha,a,'guru','active'),(hb,b,'guru','active'),(sa,NULL,'super_admin','active');
  INSERT INTO scanmeet_school_entitlements(school_id,enabled,status,valid_until,participant_limit,
    session_limit_minutes,session_allowance,concurrent_room_limit,plan_code)
    VALUES(a,true,'paid',now()+interval '1 day',40,60,NULL,1,'kelas'),
          (b,true,'paid',now()+interval '1 day',40,60,NULL,1,'kelas');
  ASSERT NOT has_function_privilege('authenticated','public.scanmeet_set_ordinary_access(text,uuid,text)','execute');
  ASSERT has_function_privilege('service_role','public.scanmeet_set_ordinary_access(text,uuid,text)','execute');
  ASSERT scanmeet_set_ordinary_access('12345991',ha,'grant')='forbidden';
  ASSERT scanmeet_set_ordinary_access('12345991',sa,'grant')='ok';
  ASSERT (SELECT class_mode_enabled FROM scanmeet_school_entitlements WHERE school_id=a);
  ASSERT (SELECT NOT class_mode_enabled FROM scanmeet_school_entitlements WHERE school_id=b);
  BEGIN
    INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
      VALUES(b,'staff',hb,hb,'Denied school',now());
    RAISE EXCEPTION 'disabled school insert accepted';
  EXCEPTION WHEN check_violation THEN IF SQLERRM <> 'scanmeet_pilot_schedule_closed' THEN RAISE; END IF;
  END;
  ASSERT scanmeet_set_ordinary_access('12345992',sa,'grant')='ok';
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(a,'staff',ha,ha,'School A',now()) RETURNING id INTO ra;
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(b,'staff',hb,hb,'School B',now()) RETURNING id INTO rb;
  INSERT INTO scanmeet_class_rooms(school_id,room_kind,host_id,created_by,title,scheduled_at)
    VALUES(a,'staff',ha,ha,'School A future',now()+interval '1 hour') RETURNING id INTO pending;
  PERFORM scanmeet_start_class_room(a,ra,ha);
  PERFORM scanmeet_start_class_room(b,rb,hb);
  BEGIN
    ALTER TABLE audit_logs ADD CONSTRAINT synthetic_general_audit_failure CHECK (action <> 'ordinary_access_revoke') NOT VALID;
    PERFORM scanmeet_set_ordinary_access('12345991',sa,'revoke');
    RAISE EXCEPTION 'expected rollback';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  ASSERT (SELECT status='active' FROM scanmeet_class_rooms WHERE id=ra);
  ASSERT scanmeet_set_ordinary_access('12345991',sa,'revoke')='ok';
  ASSERT (SELECT NOT class_mode_enabled FROM scanmeet_school_entitlements WHERE school_id=a);
  ASSERT (SELECT class_mode_enabled FROM scanmeet_school_entitlements WHERE school_id=b);
  ASSERT (SELECT status='ending' FROM scanmeet_class_rooms WHERE id=ra);
  ASSERT (SELECT status='cancelled' FROM scanmeet_class_rooms WHERE id=pending);
  ASSERT (SELECT status='active' FROM scanmeet_class_rooms WHERE id=rb);
  ASSERT (SELECT count(*)=1 FROM audit_logs WHERE action='ordinary_access_revoke' AND user_id=sa AND new_data->>'npsn'='12345991');
  ASSERT scanmeet_set_ordinary_access('00000000',sa,'grant')='no_unique_school';
END;
$$;
ROLLBACK;
