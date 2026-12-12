-- Optional exceptions to a pupil taking a subject. No existing roster changes.
CREATE TABLE IF NOT EXISTS public.subject_pupil_exclusions (
    school_id UUID NOT NULL REFERENCES public.schools(id) ON DELETE CASCADE,
    school_year_id UUID NOT NULL REFERENCES public.school_years(id) ON DELETE CASCADE,
    subject_id UUID NOT NULL REFERENCES public.subjects(id) ON DELETE CASCADE,
    class_id UUID NOT NULL REFERENCES public.classes(id) ON DELETE CASCADE,
    student_id UUID NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    set_by UUID REFERENCES public.profiles(id) ON DELETE SET NULL,
    PRIMARY KEY (school_id, school_year_id, subject_id, class_id, student_id)
);

ALTER TABLE public.subject_pupil_exclusions ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.subject_pupil_exclusions FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.subject_pupil_exclusions TO service_role;
