CREATE TABLE IF NOT EXISTS public.answer_key_shares (
    exam_id uuid PRIMARY KEY REFERENCES public.exams(id) ON DELETE CASCADE,
    token text NOT NULL UNIQUE CHECK (token ~ '^[A-Za-z0-9_-]{43}$')
);

ALTER TABLE public.answer_key_shares ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.answer_key_shares FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.answer_key_shares TO service_role;

NOTIFY pgrst, 'reload schema';
