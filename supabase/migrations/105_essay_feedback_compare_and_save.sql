CREATE OR REPLACE FUNCTION public.essay_feedback_compare_and_save(
    p_submission uuid, p_exam uuid, p_expected jsonb, p_change jsonb,
    p_draft boolean, p_status text, p_penalty numeric, p_published boolean
) RETURNS boolean
LANGUAGE sql VOLATILE SECURITY INVOKER SET search_path = '' AS $$
    WITH change AS (
        UPDATE public.submissions AS s
        SET teacher_feedback = p_change -> 'teacher_feedback',
            status = CASE WHEN p_change ? 'status' THEN p_change ->> 'status' ELSE s.status END,
            penalty = CASE WHEN p_change ? 'penalty' THEN (p_change ->> 'penalty')::numeric ELSE s.penalty END,
            final_score = CASE WHEN p_change ? 'final_score' THEN (p_change ->> 'final_score')::numeric ELSE s.final_score END,
            score = CASE WHEN p_change ? 'score' THEN (p_change ->> 'score')::numeric ELSE s.score END
        WHERE s.id = p_submission AND s.exam_id = p_exam
          AND s.teacher_feedback IS NOT DISTINCT FROM p_expected
          AND jsonb_typeof(p_change -> 'teacher_feedback') = 'object'
          AND (p_change - ARRAY['teacher_feedback','status','penalty','final_score','score']) = '{}'::jsonb
          AND CASE WHEN p_draft THEN
              s.status = p_status
              AND s.penalty IS NOT DISTINCT FROM p_penalty
              AND s.is_published IS NOT DISTINCT FROM p_published
              AND s.is_published IS NOT TRUE
              AND NOT (p_change ?| ARRAY['status','penalty'])
            ELSE
              p_change ->> 'status' = 'graded'
              AND NOT (p_change ?| ARRAY['score','final_score'])
            END
        RETURNING s.id
    )
    SELECT EXISTS (SELECT 1 FROM change);
$$;
REVOKE ALL ON FUNCTION public.essay_feedback_compare_and_save(uuid, uuid, jsonb, jsonb, boolean, text, numeric, boolean)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.essay_feedback_compare_and_save(uuid, uuid, jsonb, jsonb, boolean, text, numeric, boolean)
    TO service_role;
NOTIFY pgrst, 'reload schema';
