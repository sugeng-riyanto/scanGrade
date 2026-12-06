-- Readiness from a successful provider observation, not from a retry timestamp.
-- Old rooms must be observed by the dedicated worker before new tickets resume.
ALTER TABLE public.scanmeet_class_rooms
  ADD COLUMN IF NOT EXISTS media_health_at timestamptz;
NOTIFY pgrst, 'reload schema';
