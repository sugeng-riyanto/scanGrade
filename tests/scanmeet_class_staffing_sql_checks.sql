\set ON_ERROR_STOP on
DO $$
BEGIN
    IF current_database() <> 'scanmeet_staffing_test' OR inet_server_addr() IS NOT NULL
       OR to_regclass('public.profiles') IS NOT NULL OR to_regclass('public.scanmeet_class_rooms') IS NOT NULL THEN
        RAISE EXCEPTION 'disposable local ScanMeet database required';
    END IF;
END;
$$;
BEGIN;
CREATE ROLE anon;
CREATE ROLE authenticated;
CREATE ROLE service_role;
CREATE TABLE public.profiles (id uuid PRIMARY KEY, school_id uuid NOT NULL, role text NOT NULL, status text NOT NULL);
CREATE TABLE public.scanmeet_class_rooms (id uuid PRIMARY KEY, school_id uuid NOT NULL, host_id uuid NOT NULL,
                                        status text NOT NULL, room_kind text NOT NULL);
CREATE TABLE public.scanmeet_class_lobby (room_id uuid NOT NULL, user_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'waiting', invited_at timestamptz, cohost_granted_at timestamptz,
    cohost_granted_by uuid, PRIMARY KEY(room_id, user_id));
GRANT SELECT ON public.profiles,public.scanmeet_class_rooms TO service_role;
GRANT UPDATE ON public.scanmeet_class_rooms TO service_role;
GRANT SELECT,INSERT,UPDATE ON public.scanmeet_class_lobby TO service_role;
\ir ../supabase/migrations/084_scanmeet_class_cohosts.sql
DO $$
BEGIN
    ASSERT NOT has_function_privilege('anon','public.scanmeet_set_class_cohost(uuid,uuid,uuid,uuid,boolean)','EXECUTE');
    ASSERT NOT has_function_privilege('authenticated','public.scanmeet_set_class_cohost(uuid,uuid,uuid,uuid,boolean)','EXECUTE');
    ASSERT has_function_privilege('service_role','public.scanmeet_set_class_cohost(uuid,uuid,uuid,uuid,boolean)','EXECUTE');
END;
$$;
INSERT INTO public.profiles VALUES
 ('10000000-0000-0000-0000-000000000001','80000000-0000-0000-0000-000000000001','guru','active'),
 ('10000000-0000-0000-0000-000000000002','80000000-0000-0000-0000-000000000001','admin_sekolah','active'),
 ('10000000-0000-0000-0000-000000000003','80000000-0000-0000-0000-000000000001','principal','active'),
 ('10000000-0000-0000-0000-000000000004','80000000-0000-0000-0000-000000000002','guru','active'),
 ('10000000-0000-0000-0000-000000000005','80000000-0000-0000-0000-000000000001','murid','active'),
 ('10000000-0000-0000-0000-000000000006','80000000-0000-0000-0000-000000000001','guru','inactive');
INSERT INTO public.scanmeet_class_rooms VALUES
 ('20000000-0000-0000-0000-000000000001','80000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000001','scheduled','class'),
 ('20000000-0000-0000-0000-000000000002','80000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000001','scheduled','seminar');
SET LOCAL ROLE service_role;
DO $$
DECLARE
    school CONSTANT uuid := '80000000-0000-0000-0000-000000000001';
    wrong_school CONSTANT uuid := '80000000-0000-0000-0000-000000000002';
    owner CONSTANT uuid := '10000000-0000-0000-0000-000000000001';
    first_staff CONSTANT uuid := '10000000-0000-0000-0000-000000000002';
    second_staff CONSTANT uuid := '10000000-0000-0000-0000-000000000003';
    outsider CONSTANT uuid := '10000000-0000-0000-0000-000000000004';
    pupil CONSTANT uuid := '10000000-0000-0000-0000-000000000005';
    inactive_staff CONSTANT uuid := '10000000-0000-0000-0000-000000000006';
    room CONSTANT uuid := '20000000-0000-0000-0000-000000000001';
    seminar CONSTANT uuid := '20000000-0000-0000-0000-000000000002';
    original_invitation timestamptz;
BEGIN
    ASSERT NOT public.scanmeet_set_class_cohost(school, room, owner, owner, true);
    ASSERT NOT public.scanmeet_set_class_cohost(wrong_school, room, owner, first_staff, true);
    ASSERT NOT public.scanmeet_set_class_cohost(school, room, owner, outsider, true);
    ASSERT NOT public.scanmeet_set_class_cohost(school, room, owner, pupil, true);
    ASSERT NOT public.scanmeet_set_class_cohost(school, room, owner, inactive_staff, true);
    ASSERT NOT public.scanmeet_set_class_cohost(school, room, owner, second_staff, NULL);
    ASSERT NOT public.scanmeet_set_class_cohost(school, seminar, owner, first_staff, true);
    ASSERT NOT EXISTS (SELECT 1 FROM public.scanmeet_class_lobby);
    ASSERT public.scanmeet_set_class_cohost(school, room, owner, first_staff, true);
    ASSERT public.scanmeet_set_class_cohost(school, room, owner, second_staff, true);
    ASSERT (SELECT count(*)=2 FROM public.scanmeet_class_lobby
              WHERE room_id=room AND status='waiting' AND cohost_granted_by=owner AND invited_at IS NOT NULL);
    ASSERT NOT public.scanmeet_set_class_cohost(school, room, first_staff, second_staff, false);
    SELECT invited_at INTO original_invitation FROM public.scanmeet_class_lobby
     WHERE room_id=room AND user_id=first_staff;
    ASSERT public.scanmeet_set_class_cohost(school, room, owner, first_staff, false);
    ASSERT NOT public.scanmeet_set_class_cohost(school, room, owner, first_staff, false);
    ASSERT (SELECT invited_at=original_invitation AND status='waiting' AND cohost_granted_at IS NULL
                AND cohost_granted_by IS NULL
          FROM public.scanmeet_class_lobby WHERE room_id=room AND user_id=first_staff);
    UPDATE public.scanmeet_class_rooms SET status='active' WHERE id=room;
    ASSERT NOT public.scanmeet_set_class_cohost(school, room, owner, first_staff, true);
    ASSERT NOT public.scanmeet_set_class_cohost(school, room, owner, second_staff, false);
    ASSERT (SELECT cohost_granted_by=owner FROM public.scanmeet_class_lobby WHERE room_id=room AND user_id=second_staff);
    ASSERT (SELECT host_id=owner FROM public.scanmeet_class_rooms WHERE id=room);
END;
$$;
RESET ROLE;
ROLLBACK;
