CREATE TABLE IF NOT EXISTS public.school_navigation_visibility (
    school_id uuid PRIMARY KEY REFERENCES public.schools(id) ON DELETE CASCADE,
    settings jsonb NOT NULL DEFAULT '{}'::jsonb
);

ALTER TABLE public.school_navigation_visibility ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.school_navigation_visibility FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.school_navigation_visibility TO service_role;

NOTIFY pgrst, 'reload schema';
