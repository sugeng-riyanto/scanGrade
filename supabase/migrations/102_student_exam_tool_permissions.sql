-- NULL preserves historical exam behavior; new builders submit explicit flags.
ALTER TABLE public.exams
    ADD COLUMN IF NOT EXISTS allow_graphing boolean,
    ADD COLUMN IF NOT EXISTS allow_stem_annotation boolean,
    ADD COLUMN IF NOT EXISTS allow_original_ink boolean;

CREATE OR REPLACE FUNCTION public.protect_student_exam_tools()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    IF OLD.is_published IS TRUE OR OLD.status IN ('published','active')
       OR EXISTS (SELECT 1 FROM public.submissions WHERE exam_id = OLD.id) THEN
        RAISE EXCEPTION 'student_exam_tools_locked' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS protect_student_exam_tools ON public.exams;
CREATE TRIGGER protect_student_exam_tools
    BEFORE UPDATE OF allow_graphing, allow_stem_annotation, allow_original_ink ON public.exams
    FOR EACH ROW
    WHEN (OLD.allow_graphing IS DISTINCT FROM NEW.allow_graphing
       OR OLD.allow_stem_annotation IS DISTINCT FROM NEW.allow_stem_annotation
       OR OLD.allow_original_ink IS DISTINCT FROM NEW.allow_original_ink)
    EXECUTE FUNCTION public.protect_student_exam_tools();
