-- Private media reconciliation metadata. This does not enable ScanMeet.
ALTER TABLE public.scanmeet_class_rooms
  ADD COLUMN IF NOT EXISTS media_ready_at timestamptz,
  ADD COLUMN IF NOT EXISTS media_check_after timestamptz NOT NULL DEFAULT now();

CREATE INDEX IF NOT EXISTS scanmeet_class_media_work
  ON public.scanmeet_class_rooms (media_check_after,id)
  WHERE status IN ('active','ending');

NOTIFY pgrst, 'reload schema';
