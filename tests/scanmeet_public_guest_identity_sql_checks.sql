-- Use only a fresh disposable database. Reuse exact sponsor/room admission fixtures.
\ir scanmeet_public_event_admission_sql_checks.sql
\ir ../supabase/migrations/101_scanmeet_public_guest_identity.sql
DO $test$
DECLARE
  sponsor uuid := gen_random_uuid();
  organizer uuid := gen_random_uuid();
  meeting uuid := gen_random_uuid();
  private_room uuid := gen_random_uuid();
  alternate uuid := gen_random_uuid();
  email text := repeat('e',64);
  challenge text := repeat('c',64);
  credential text := repeat('d',64);
  guest uuid;
BEGIN
  INSERT INTO public.schools VALUES (sponsor,'active');
  INSERT INTO public.profiles VALUES (organizer,'admin_sekolah',sponsor,'active');
  INSERT INTO public.scanmeet_school_entitlements VALUES
     (sponsor,true,true,'paid',NULL,NULL,clock_timestamp()+interval '1 day');
  ASSERT public.scanmeet_create_public_event(meeting,sponsor,organizer,'Synthetic parent event',now(),repeat('a',64),'meeting-v1')=meeting;
  ASSERT public.scanmeet_create_public_event(alternate,sponsor,organizer,'Other event',now(),repeat('b',64),'meeting-v1')=alternate;
  INSERT INTO public.scanmeet_class_rooms (id,school_id,host_id,created_by,title,scheduled_at,room_kind)
     VALUES (private_room,sponsor,organizer,organizer,'Synthetic private',now(),'school');
  ASSERT NOT has_table_privilege('authenticated','public.scanmeet_public_guest_sessions','SELECT');
  ASSERT NOT has_function_privilege('authenticated','public.scanmeet_guest_redeem_challenge(uuid,text,text)','EXECUTE');
  ASSERT has_function_privilege('service_role','public.scanmeet_guest_redeem_challenge(uuid,text,text)','EXECUTE');
  ASSERT NOT public.scanmeet_guest_issue_challenge(meeting,email,challenge,false);
  ASSERT NOT public.scanmeet_guest_issue_challenge(private_room,email,challenge,true);
  ASSERT public.scanmeet_guest_issue_challenge(meeting,email,challenge,true);
  ASSERT public.scanmeet_guest_issue_challenge(meeting,email,repeat('1',64),true);
  ASSERT public.scanmeet_guest_issue_challenge(meeting,email,repeat('2',64),true);
  ASSERT NOT public.scanmeet_guest_issue_challenge(meeting,email,repeat('3',64),true);
  ASSERT public.scanmeet_guest_redeem_challenge(alternate,challenge,credential) IS NULL;
  ASSERT public.scanmeet_guest_redeem_challenge(meeting,repeat('f',64),credential) IS NULL;
  guest := public.scanmeet_guest_redeem_challenge(meeting,challenge,credential);
  ASSERT guest IS NOT NULL;
  ASSERT NOT EXISTS (SELECT 1 FROM public.profiles WHERE id=guest);
  ASSERT public.scanmeet_guest_redeem_challenge(meeting,challenge,repeat('0',64)) IS NULL;
  ASSERT public.scanmeet_guest_read_session(meeting,credential)=guest;
  ASSERT public.scanmeet_guest_read_session(alternate,credential) IS NULL;
  UPDATE public.scanmeet_public_guest_challenges
  SET issued_at=clock_timestamp()-interval '15 minutes', expires_at=clock_timestamp()-interval '5 minutes'
  WHERE verification_digest=repeat('2',64);
  ASSERT public.scanmeet_guest_redeem_challenge(meeting,repeat('2',64),repeat('0',64)) IS NULL;
  UPDATE public.scanmeet_class_rooms SET status='ending' WHERE id=meeting;
  ASSERT public.scanmeet_guest_read_session(meeting,credential) IS NULL;
  ASSERT public.scanmeet_guest_redeem_challenge(meeting,repeat('1',64),repeat('0',64)) IS NULL;
END;
$test$;
