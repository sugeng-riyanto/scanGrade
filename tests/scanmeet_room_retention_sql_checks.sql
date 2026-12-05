\set ON_ERROR_STOP on
DO $$
BEGIN
    IF current_database() <> 'scanmeet_retention_test' OR inet_server_addr() IS NOT NULL
       OR to_regclass('public.scanmeet_class_rooms') IS NOT NULL OR to_regclass('public.profiles') IS NOT NULL THEN
        RAISE EXCEPTION 'disposable local ScanMeet database required';
    END IF;
END;
$$;
BEGIN;
CREATE ROLE anon;
CREATE ROLE authenticated;
CREATE ROLE service_role;
CREATE TABLE public.profiles (id uuid PRIMARY KEY, school_id uuid NOT NULL, status text NOT NULL);
CREATE TABLE public.scanmeet_class_rooms (
    id uuid PRIMARY KEY, school_id uuid NOT NULL, status text NOT NULL,
    started_at timestamptz, expires_at timestamptz, ended_at timestamptz
);
GRANT SELECT ON public.profiles TO service_role;
GRANT SELECT, INSERT, UPDATE ON public.scanmeet_class_rooms TO service_role;
\ir ../supabase/migrations/087_scanmeet_room_collaboration.sql
\ir ../supabase/migrations/088_scanmeet_room_attendance.sql
\ir ../supabase/migrations/089_scanmeet_whiteboard.sql
INSERT INTO public.profiles VALUES
 ('10000000-0000-0000-0000-000000000001','90000000-0000-0000-0000-000000000001','active'),
 ('10000000-0000-0000-0000-000000000002','90000000-0000-0000-0000-000000000002','active'),
 ('10000000-0000-0000-0000-000000000003','90000000-0000-0000-0000-000000000001','inactive');
INSERT INTO public.scanmeet_class_rooms(id,school_id,status)
 VALUES ('20000000-0000-0000-0000-000000000001','90000000-0000-0000-0000-000000000001','scheduled');
\ir ../supabase/migrations/090_scanmeet_room_retention.sql
\ir ../supabase/migrations/090_scanmeet_room_retention.sql
DO $$
BEGIN
    ASSERT (SELECT NOT retention_managed FROM public.scanmeet_class_rooms);
    ASSERT NOT has_table_privilege('anon','public.scanmeet_room_retention_notices','SELECT');
    ASSERT NOT has_table_privilege('authenticated','public.scanmeet_room_retention_notices','INSERT');
    ASSERT NOT has_function_privilege('authenticated','public.scanmeet_purge_expired_rooms(integer)','EXECUTE');
    ASSERT has_function_privilege('service_role','public.scanmeet_purge_expired_rooms(integer)','EXECUTE');
END;
$$;

SET LOCAL ROLE service_role;
DO $$
DECLARE
    school constant uuid := '90000000-0000-0000-0000-000000000001';
    actor constant uuid := '10000000-0000-0000-0000-000000000001';
    other constant uuid := '10000000-0000-0000-0000-000000000002';
    inactive constant uuid := '10000000-0000-0000-0000-000000000003';
    legacy constant uuid := '20000000-0000-0000-0000-000000000001';
    due1 constant uuid := '20000000-0000-0000-0000-000000000002';
    due2 constant uuid := '20000000-0000-0000-0000-000000000003';
    notice_room constant uuid := '20000000-0000-0000-0000-000000000004';
    malformed constant uuid := '20000000-0000-0000-0000-000000000005';
    entering constant uuid := '20000000-0000-0000-0000-000000000006';
    clock_at timestamptz := clock_timestamp();
    room uuid;
    deadline_date timestamptz;
BEGIN
    BEGIN
        UPDATE public.scanmeet_class_rooms SET retention_managed=true WHERE id=legacy;
        RAISE EXCEPTION 'retroactive enrollment permitted';
    EXCEPTION WHEN check_violation THEN
        ASSERT SQLERRM='scanmeet_retention_enroll_only_on_create';
    END;
    BEGIN
        INSERT INTO public.scanmeet_class_rooms(id,school_id,status,retention_managed) VALUES (due1,school,'ended',true);
        RAISE EXCEPTION 'retrospective insert permitted';
    EXCEPTION WHEN check_violation THEN
        ASSERT SQLERRM='scanmeet_retention_enroll_only_on_create';
    END;
    INSERT INTO public.scanmeet_class_rooms(id,school_id,status,retention_managed)
    SELECT room_id,school,'scheduled',true FROM unnest(ARRAY[due1,due2,notice_room,malformed,entering]) r(room_id);
    UPDATE public.scanmeet_class_rooms SET status='active',started_at=clock_at-interval '40 days',
           expires_at=clock_at+interval '5 minutes';
    FOREACH room IN ARRAY ARRAY[legacy,due1,due2,notice_room,malformed,entering] LOOP
        INSERT INTO public.scanmeet_room_activity(room_id,author_id,author_name,kind,message)
             VALUES(room,actor,'Synthetic','message','synthetic content');
        INSERT INTO public.scanmeet_room_attendance(room_id,user_id,participant_sid,event_type,event_key,happened_at)
             VALUES(room,actor,'PA_synthetic','participant_joined','EV_'||room::text,clock_at);
        INSERT INTO public.scanmeet_whiteboards(room_id,revision,strokes) VALUES(room,1,'[]');
    END LOOP;
    UPDATE public.scanmeet_class_rooms SET status='ending' WHERE id IN (legacy,due1,due2,notice_room,malformed);
    ASSERT NOT EXISTS (SELECT 1 FROM public.scanmeet_room_activity WHERE room_id=legacy);
    ASSERT (SELECT count(*)=5 FROM public.scanmeet_room_activity);
    UPDATE public.scanmeet_class_rooms SET status='ended', ended_at=clock_at-interval '34 days' WHERE id=legacy;
    UPDATE public.scanmeet_class_rooms SET status='ended',
        ended_at=CASE id WHEN due1 THEN clock_at - interval '33 days' WHEN due2 THEN clock_at - interval '32 days'
                         WHEN notice_room THEN clock_at - interval '732 hours' ELSE NULL END
      WHERE id IN (due1,due2,notice_room,malformed);
    BEGIN
        UPDATE public.scanmeet_class_rooms SET ended_at=clock_at WHERE id=due1;
        RAISE EXCEPTION 'end time was silently replaced';
    EXCEPTION WHEN check_violation THEN
        ASSERT SQLERRM='scanmeet_retention_end_immutable';
    END;
    SELECT ended_at+interval '744 hours' INTO deadline_date FROM public.scanmeet_class_rooms WHERE id=notice_room;
    BEGIN
        INSERT INTO public.scanmeet_room_retention_notices(room_id,user_id,deadline_at) VALUES(notice_room,other,deadline_date);
        RAISE EXCEPTION 'cross-school recipient accepted';
    EXCEPTION WHEN check_violation THEN
        ASSERT SQLERRM='scanmeet_retention_notice_unavailable';
    END;
    BEGIN
        INSERT INTO public.scanmeet_room_retention_notices(room_id,user_id,deadline_at) VALUES(notice_room,inactive,deadline_date);
        RAISE EXCEPTION 'inactive recipient accepted';
    EXCEPTION WHEN check_violation THEN
        ASSERT SQLERRM='scanmeet_retention_notice_unavailable';
    END;
    BEGIN
        INSERT INTO public.scanmeet_room_retention_notices(room_id,user_id,deadline_at) VALUES(notice_room,actor,deadline_date+interval '1 second');
        RAISE EXCEPTION 'wrong deadline accepted';
    EXCEPTION WHEN check_violation THEN
        ASSERT SQLERRM='scanmeet_retention_notice_unavailable';
    END;
    BEGIN
        INSERT INTO public.scanmeet_room_retention_notices(room_id,user_id,deadline_at)
        SELECT r.id,actor,r.ended_at+interval '744 hours' FROM public.scanmeet_class_rooms r WHERE r.id=due1;
        RAISE EXCEPTION 'late notice accepted';
    EXCEPTION WHEN check_violation THEN
        ASSERT SQLERRM='scanmeet_retention_notice_unavailable';
    END;
    INSERT INTO public.scanmeet_room_retention_notices(room_id,user_id,deadline_at)
    VALUES (notice_room,actor,deadline_date) ON CONFLICT DO NOTHING;
    INSERT INTO public.scanmeet_room_retention_notices(room_id,user_id,deadline_at)
    VALUES (notice_room,actor,deadline_date) ON CONFLICT DO NOTHING;
    ASSERT (SELECT count(*)=1 FROM public.scanmeet_room_retention_notices WHERE room_id=notice_room);
    UPDATE public.scanmeet_room_retention_notices SET delivered_at=clock_timestamp() WHERE room_id=notice_room;
    ASSERT (SELECT delivered_at IS NOT NULL FROM public.scanmeet_room_retention_notices WHERE room_id=notice_room);
    BEGIN
        PERFORM public.scanmeet_purge_expired_rooms(0);
        RAISE EXCEPTION 'invalid purge batch accepted';
    EXCEPTION WHEN invalid_parameter_value THEN
        ASSERT SQLERRM='scanmeet_retention_invalid_batch';
    END;
END;
$$;
RESET ROLE;
-- Seed an older notice that would have been queued during its window.
-- This bypass is solely in this disposable fixture and rolled back with it.
ALTER TABLE public.scanmeet_room_retention_notices DISABLE TRIGGER scanmeet_check_retention_notice;
INSERT INTO public.scanmeet_room_retention_notices(room_id,user_id,deadline_at,created_at)
SELECT id,'10000000-0000-0000-0000-000000000001',ended_at+interval '744 hours',ended_at+interval '720 hours'
  FROM public.scanmeet_class_rooms WHERE id='20000000-0000-0000-0000-000000000002';
ALTER TABLE public.scanmeet_room_retention_notices ENABLE TRIGGER scanmeet_check_retention_notice;
SET LOCAL ROLE service_role;
DO $$
DECLARE
    due1 constant uuid := '20000000-0000-0000-0000-000000000002';
    due2 constant uuid := '20000000-0000-0000-0000-000000000003';
    notice_room constant uuid := '20000000-0000-0000-0000-000000000004';
    malformed constant uuid := '20000000-0000-0000-0000-000000000005';
    entering constant uuid := '20000000-0000-0000-0000-000000000006';
BEGIN
    ASSERT public.scanmeet_purge_expired_rooms(1)=1;
    ASSERT NOT EXISTS (SELECT 1 FROM public.scanmeet_room_activity WHERE room_id=due1);
    ASSERT NOT EXISTS (SELECT 1 FROM public.scanmeet_room_attendance WHERE room_id=due1);
    ASSERT NOT EXISTS (SELECT 1 FROM public.scanmeet_whiteboards WHERE room_id=due1);
    ASSERT NOT EXISTS (SELECT 1 FROM public.scanmeet_room_retention_notices WHERE room_id=due1);
    ASSERT (SELECT retention_purged_at IS NOT NULL FROM public.scanmeet_class_rooms WHERE id=due1);
    ASSERT EXISTS (SELECT 1 FROM public.scanmeet_room_activity WHERE room_id=due2);
    ASSERT public.scanmeet_purge_expired_rooms(1)=1;
    ASSERT public.scanmeet_purge_expired_rooms(1)=0;
    ASSERT (SELECT count(*)=3 FROM public.scanmeet_room_activity WHERE room_id IN (notice_room,malformed,entering));
    ASSERT (SELECT count(*)=1 FROM public.scanmeet_room_retention_notices WHERE room_id=notice_room);
    ASSERT (SELECT count(*)=1 FROM public.scanmeet_room_attendance WHERE room_id='20000000-0000-0000-0000-000000000001');
    ASSERT (SELECT count(*)=1 FROM public.scanmeet_whiteboards WHERE room_id='20000000-0000-0000-0000-000000000001');
END;
$$;
RESET ROLE;
ROLLBACK;
