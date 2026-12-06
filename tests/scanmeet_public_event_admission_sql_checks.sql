-- Run on an empty disposable PostgreSQL/PGlite database, not on a running service.
CREATE ROLE anon;
CREATE ROLE authenticated;
CREATE ROLE service_role;
CREATE TABLE public.schools (id uuid PRIMARY KEY, status text);
CREATE TABLE public.profiles (id uuid PRIMARY KEY, role text, school_id uuid, status text);
CREATE TABLE public.scanmeet_school_entitlements (
  school_id uuid PRIMARY KEY, enabled boolean, class_mode_enabled boolean, status text,
  archived_at timestamptz, class_pilot_until timestamptz, valid_until timestamptz
);
CREATE TABLE public.scanmeet_class_rooms (
  id uuid PRIMARY KEY, school_id uuid, host_id uuid, created_by uuid,
  title text, scheduled_at timestamptz, room_kind text, status text DEFAULT 'scheduled'
);
CREATE TABLE public.scanmeet_class_lobby (
  room_id uuid REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
  user_id uuid REFERENCES public.profiles(id) ON DELETE CASCADE,
  status text DEFAULT 'waiting', requested_at timestamptz, PRIMARY KEY(room_id,user_id)
);
\ir ../supabase/migrations/100_scanmeet_public_event_admission.sql
DO $test$
DECLARE
  school_id uuid := gen_random_uuid();
  host_id uuid := gen_random_uuid();
  guest_id uuid := gen_random_uuid();
  other_id uuid := gen_random_uuid();
  room_id uuid := gen_random_uuid();
  other_room uuid := gen_random_uuid();
  correct text := repeat('a',64);
  incorrect text := repeat('b',64);
BEGIN
  INSERT INTO public.schools VALUES (school_id, 'active');
  INSERT INTO public.profiles VALUES (host_id,'admin_sekolah',school_id,'active'),
     (guest_id,'meeting_guest',NULL,'active'), (other_id,'meeting_guest',NULL,'active');
  INSERT INTO public.scanmeet_school_entitlements VALUES
    (school_id,true,true,'paid',NULL,NULL,clock_timestamp()+interval '1 day');
  ASSERT public.scanmeet_create_public_event(room_id,school_id,guest_id,'Cannot schedule',now(),correct,'meeting-v1') IS NULL;
  ASSERT public.scanmeet_create_public_event(room_id,school_id,host_id,'Synthetic meeting',now(),correct,'meeting-v1')=room_id;
  ASSERT public.scanmeet_create_public_event(other_room,school_id,host_id,'Other synthetic meeting',now(),incorrect,'meeting-v1')=other_room;
  ASSERT NOT has_table_privilege('authenticated','public.scanmeet_public_event_admission','SELECT');
  ASSERT NOT has_table_privilege('anon','public.scanmeet_public_event_access','SELECT');
  ASSERT NOT has_function_privilege('authenticated','public.scanmeet_request_public_event(uuid,uuid,text,text,text,text,text,boolean)','EXECUTE');
  ASSERT has_function_privilege('service_role','public.scanmeet_request_public_event(uuid,uuid,text,text,text,text,text,boolean)','EXECUTE');
  ASSERT public.scanmeet_request_public_event(room_id,guest_id,correct,'Synthetic parent','School','meeting-v1','id',false)='invalid_details';
  ASSERT public.scanmeet_request_public_event(room_id,guest_id,correct,'Synthetic parent','School','old','id',true)='invalid_details';
  ASSERT public.scanmeet_request_public_event(other_room,guest_id,correct,'Synthetic parent','School','meeting-v1','id',true)='invalid_pin';
  FOR i IN 1..5 LOOP
    ASSERT public.scanmeet_request_public_event(room_id,guest_id,incorrect,'Synthetic parent','School','meeting-v1','id',true)='invalid_pin';
  END LOOP;
  ASSERT public.scanmeet_request_public_event(room_id,guest_id,correct,'Synthetic parent','School','meeting-v1','id',true)='rate_limited';
  ASSERT NOT EXISTS (SELECT FROM public.scanmeet_class_lobby);
  ASSERT public.scanmeet_request_public_event(room_id,other_id,correct,'  Synthetic Parent  ',' School ','meeting-v1','en',true)='requested';
  ASSERT EXISTS (SELECT FROM public.scanmeet_public_event_admission a
    WHERE a.user_id=other_id AND a.display_name='Synthetic Parent' AND a.origin='School'
      AND a.terms_lang='en' AND a.terms_version='meeting-v1' AND a.consented_at IS NOT NULL);
  ASSERT (SELECT status FROM public.scanmeet_class_lobby l WHERE l.user_id=other_id)='waiting';
  ASSERT public.scanmeet_request_public_event(room_id,other_id,correct,'New name','Other','meeting-v1','id',true)='already_requested';
  ASSERT EXISTS (SELECT FROM public.scanmeet_public_event_admission a WHERE a.user_id=other_id AND a.terms_lang='en');
END;
$test$;
