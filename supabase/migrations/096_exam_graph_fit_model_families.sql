-- Each additional guided curve is an independent opt-in. Migration 095
-- continues to own linear/quadratic; reuse its first-submission lock function.
ALTER TABLE public.exams
    ADD COLUMN IF NOT EXISTS graph_fit_cubic boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS graph_fit_exponential boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS graph_fit_logarithmic boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS graph_fit_power boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS graph_fit_inverse boolean NOT NULL DEFAULT false;

DROP TRIGGER IF EXISTS protect_exam_graph_fit_extended ON public.exams;
CREATE TRIGGER protect_exam_graph_fit_extended
    BEFORE UPDATE OF graph_fit_cubic, graph_fit_exponential, graph_fit_logarithmic, graph_fit_power, graph_fit_inverse ON public.exams
    FOR EACH ROW
    WHEN (OLD.graph_fit_cubic IS DISTINCT FROM NEW.graph_fit_cubic
          OR OLD.graph_fit_exponential IS DISTINCT FROM NEW.graph_fit_exponential
          OR OLD.graph_fit_logarithmic IS DISTINCT FROM NEW.graph_fit_logarithmic
          OR OLD.graph_fit_power IS DISTINCT FROM NEW.graph_fit_power
          OR OLD.graph_fit_inverse IS DISTINCT FROM NEW.graph_fit_inverse)
    EXECUTE FUNCTION public.protect_exam_graph_fit();
