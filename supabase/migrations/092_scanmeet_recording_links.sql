-- Post-meeting link only; no file upload, media bytes or Google credentials.
BEGIN;
CREATE TABLE public.scanmeet_recording_links (
  room_id uuid PRIMARY KEY REFERENCES public.scanmeet_class_rooms(id) ON DELETE CASCADE,
  drive_url text NOT NULL CHECK (drive_url ~ '^https://drive[.]google[.]com/(file/d/[A-Za-z0-9_-]{10,128}/view|drive/folders/[A-Za-z0-9_-]{10,128})([?]resourcekey=[A-Za-z0-9_-]{1,128})?$' AND length(drive_url) <= 512),
  visibility text NOT NULL CHECK (visibility IN ('private','public')),
  public_id uuid UNIQUE,
  revision uuid NOT NULL,
  created_by uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((visibility = 'public') = (public_id IS NOT NULL))
);
ALTER TABLE public.scanmeet_recording_links ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_recording_links FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.scanmeet_recording_links TO service_role;
COMMIT;
