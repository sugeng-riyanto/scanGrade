CREATE TABLE IF NOT EXISTS public.scanmeet_public_event_school_grants (
    school_id uuid PRIMARY KEY REFERENCES public.schools(id) ON DELETE CASCADE,
    allowed_by uuid NOT NULL REFERENCES public.profiles(id),
    allowed_until timestamptz NOT NULL,
    revoked_at timestamptz
);
CREATE TABLE IF NOT EXISTS public.scanmeet_public_event_pages (
    room_id uuid PRIMARY KEY REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
    school_id uuid NOT NULL REFERENCES public.schools(id) ON DELETE CASCADE,
    published_by uuid NOT NULL REFERENCES public.profiles(id),
    public_token text NOT NULL UNIQUE CHECK (public_token ~ '^[0-9a-f]{64}$'),
    public_title text NOT NULL CHECK (length(btrim(public_title)) BETWEEN 1 AND 120),
    revoked_at timestamptz
);
ALTER TABLE public.scanmeet_public_event_school_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.scanmeet_public_event_pages ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_public_event_school_grants, public.scanmeet_public_event_pages FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.scanmeet_public_event_school_grants, public.scanmeet_public_event_pages TO service_role;

CREATE OR REPLACE FUNCTION public.scanmeet_set_public_event_school(p_npsn text, p_actor uuid, p_allow boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE school uuid; total bigint; stamp timestamptz := clock_timestamp();
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.profiles WHERE id=p_actor AND role='super_admin' AND status='active')
        OR p_npsn !~ '^[0-9]{8}$' OR p_allow IS NULL THEN RETURN false; END IF;
    SELECT count(*), (array_agg(id))[1] INTO total,school FROM public.schools WHERE npsn=p_npsn;
    IF total <> 1 THEN RETURN false; END IF;
    IF p_allow THEN
        INSERT INTO public.scanmeet_public_event_school_grants AS grant_row
            (school_id, allowed_by, allowed_until, revoked_at)
        VALUES (school,p_actor,stamp+interval '14 days',NULL)
        ON CONFLICT (school_id) DO UPDATE SET allowed_by=EXCLUDED.allowed_by,
            allowed_until=EXCLUDED.allowed_until, revoked_at=NULL;
    ELSE
        UPDATE public.scanmeet_public_event_school_grants SET revoked_at=stamp WHERE school_id=school;
        UPDATE public.scanmeet_public_event_pages SET revoked_at=stamp WHERE school_id=school AND revoked_at IS NULL;
    END IF;
    INSERT INTO public.audit_logs(user_id,action,entity_type,entity_id,new_data,created_at)
    VALUES (p_actor,CASE WHEN p_allow THEN 'scanmeet_public_events_granted' ELSE 'scanmeet_public_events_revoked' END,
            'school',school::text,jsonb_build_object('allowed',p_allow),stamp);
    RETURN true;
END $$;

CREATE OR REPLACE FUNCTION public.scanmeet_publish_public_event(
    p_room uuid, p_actor uuid, p_token text, p_title text)
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE school uuid; stamp timestamptz := clock_timestamp();
BEGIN
    -- Acquire the same school-grant lock as revoke before touching a page.
    SELECT r.school_id INTO school FROM public.scanmeet_class_rooms r
    WHERE r.id=p_room AND r.host_id=p_actor AND r.room_kind='school' AND r.status='scheduled';
    IF school IS NULL OR p_token IS NULL OR p_token !~ '^[0-9a-f]{64}$'
       OR p_title IS NULL OR length(btrim(p_title)) NOT BETWEEN 1 AND 120 THEN RETURN false; END IF;
    PERFORM 1 FROM public.scanmeet_public_event_school_grants
      WHERE school_id=school AND revoked_at IS NULL AND allowed_until>stamp FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM 1 FROM public.scanmeet_class_rooms r JOIN public.profiles a ON a.id=p_actor
      WHERE r.id=p_room AND r.school_id=school AND r.host_id=p_actor AND r.room_kind='school' AND r.status='scheduled'
        AND a.school_id=school AND a.status='active' AND a.role IN ('admin_sekolah','guru','principal','vice_principal')
      FOR UPDATE OF r;
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO public.scanmeet_public_event_pages(room_id,school_id,published_by,public_token,public_title)
      VALUES(p_room,school,p_actor,p_token,btrim(p_title))
      ON CONFLICT(room_id) DO UPDATE SET public_token=EXCLUDED.public_token,
        public_title=EXCLUDED.public_title,published_by=EXCLUDED.published_by,revoked_at=NULL;
    INSERT INTO public.audit_logs(user_id,action,entity_type,entity_id,created_at)
      VALUES(p_actor,'scanmeet_public_event_page_published','scanmeet_class_room',p_room::text,stamp);
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION public.scanmeet_set_public_event_school(text,uuid,boolean),
    public.scanmeet_publish_public_event(uuid,uuid,text,text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.scanmeet_set_public_event_school(text,uuid,boolean),
    public.scanmeet_publish_public_event(uuid,uuid,text,text) TO service_role;
NOTIFY pgrst, 'reload schema';
