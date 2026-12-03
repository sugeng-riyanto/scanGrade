-- Assign or revoke multiple co-hosts before start, serialized with the existing
-- start transaction. No changes to provider permissions in an active call.
CREATE OR REPLACE FUNCTION public.scanmeet_set_class_cohost(
  p_school_id uuid,p_room_id uuid,p_host_id uuid,p_user_id uuid,p_enabled boolean)
RETURNS boolean LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
  target public.scanmeet_class_rooms%ROWTYPE;
  observed_at timestamptz;
BEGIN
  SELECT * INTO target FROM public.scanmeet_class_rooms
    WHERE id=p_room_id AND school_id=p_school_id AND host_id=p_host_id FOR UPDATE;
  IF NOT FOUND OR target.status <> 'scheduled'
      OR target.room_kind NOT IN ('staff','class','school') OR p_user_id=p_host_id
      OR p_enabled IS NULL THEN
    RETURN false;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM public.profiles p
                 WHERE p.id=p_host_id AND p.school_id=p_school_id AND p.status='active'
                   AND p.role IN ('guru','admin_sekolah','principal','vice_principal')) THEN
    RETURN false;
  END IF;
  observed_at := clock_timestamp();
  IF p_enabled THEN
    IF NOT EXISTS (SELECT 1 FROM public.profiles p
                   WHERE p.id=p_user_id AND p.school_id=p_school_id AND p.status='active'
                     AND p.role IN ('guru','admin_sekolah','principal','vice_principal')) THEN
      RETURN false;
    END IF;
    INSERT INTO public.scanmeet_class_lobby (room_id,user_id,invited_at,cohost_granted_at,cohost_granted_by)
      VALUES (p_room_id,p_user_id,observed_at,observed_at,p_host_id)
    ON CONFLICT (room_id,user_id) DO UPDATE SET
      invited_at=COALESCE(scanmeet_class_lobby.invited_at,excluded.invited_at),
      cohost_granted_at=excluded.cohost_granted_at,cohost_granted_by=excluded.cohost_granted_by;
  ELSE
    UPDATE public.scanmeet_class_lobby SET cohost_granted_at=NULL,cohost_granted_by=NULL
      WHERE room_id=p_room_id AND user_id=p_user_id AND cohost_granted_at IS NOT NULL;
    IF NOT FOUND THEN
      RETURN false;
    END IF;
  END IF;
  RETURN true;
END;
$$;
REVOKE ALL ON FUNCTION public.scanmeet_set_class_cohost(uuid,uuid,uuid,uuid,boolean) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_set_class_cohost(uuid,uuid,uuid,uuid,boolean) TO service_role;
NOTIFY pgrst, 'reload schema';
