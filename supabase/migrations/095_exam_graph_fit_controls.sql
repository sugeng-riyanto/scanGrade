-- Guided data fits are opt-in per paper; old exams keep both switched off.
ALTER TABLE public.exams
    ADD COLUMN IF NOT EXISTS graph_fit_linear boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS graph_fit_quadratic boolean NOT NULL DEFAULT false;

-- The lock_exam_for_submission trigger from migration 079 takes a SHARE
-- lock on the paper, serializing first submission creation with this update.
CREATE OR REPLACE FUNCTION public.protect_exam_graph_fit()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.submissions WHERE exam_id = OLD.id) THEN
        RAISE EXCEPTION 'exam_graph_fit_locked' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS protect_exam_graph_fit ON public.exams;
CREATE TRIGGER protect_exam_graph_fit
    BEFORE UPDATE OF graph_fit_linear, graph_fit_quadratic ON public.exams
    FOR EACH ROW
    WHEN (OLD.graph_fit_linear IS DISTINCT FROM NEW.graph_fit_linear
          OR OLD.graph_fit_quadratic IS DISTINCT FROM NEW.graph_fit_quadratic)
    EXECUTE FUNCTION public.protect_exam_graph_fit();
