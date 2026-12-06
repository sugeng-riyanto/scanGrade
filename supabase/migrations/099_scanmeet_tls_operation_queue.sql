-- Fixed ScanMeet TLS control plane. Deployment and DNS/ACME credentials are not exposed.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scanmeet_tls_operator') THEN
    CREATE ROLE scanmeet_tls_operator NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
  ELSIF EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname = 'scanmeet_tls_operator'
      AND (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
  ) THEN
    RAISE EXCEPTION 'unsafe pre-existing scanmeet_tls_operator role';
  END IF;
  IF pg_has_role('service_role', 'scanmeet_tls_operator', 'MEMBER')
    OR pg_has_role('anon', 'scanmeet_tls_operator', 'MEMBER')
    OR pg_has_role('authenticated', 'scanmeet_tls_operator', 'MEMBER')
    OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = 'scanmeet_tls_operator'::regrole) THEN
    RAISE EXCEPTION 'unsafe scanmeet_tls_operator membership';
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.scanmeet_tls_control (
  singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  heartbeat_at timestamptz,
  operator_ready boolean NOT NULL DEFAULT false
);
INSERT INTO public.scanmeet_tls_control(singleton) VALUES (true) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS public.scanmeet_tls_jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  requested_by uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
  requested_at timestamptz NOT NULL,
  state text NOT NULL CHECK (state IN ('queued', 'running', 'succeeded', 'failed')),
  lease_nonce uuid,
  lease_until timestamptz,
  finished_at timestamptz,
  result text CHECK (result IN ('renewed', 'not_due', 'provider_unavailable', 'renewal_failed',
    'install_failed', 'verification_failed', 'operator_unavailable')),
  CHECK ((state = 'running') = (lease_nonce IS NOT NULL AND lease_until IS NOT NULL)),
  CHECK ((state IN ('succeeded', 'failed')) = (result IS NOT NULL AND finished_at IS NOT NULL)),
  CHECK (state NOT IN ('succeeded', 'failed') OR
    (state = 'succeeded') = (result IN ('renewed','not_due')))
);
CREATE INDEX IF NOT EXISTS scanmeet_tls_jobs_by_date ON public.scanmeet_tls_jobs (requested_at DESC);
-- No possible parallel renewal, even through concurrent calls.
CREATE UNIQUE INDEX IF NOT EXISTS scanmeet_tls_jobs_one_open
  ON public.scanmeet_tls_jobs ((true)) WHERE state IN ('queued', 'running');
ALTER TABLE public.scanmeet_tls_control ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.scanmeet_tls_jobs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.scanmeet_tls_control, public.scanmeet_tls_jobs
  FROM PUBLIC, anon, authenticated, service_role, scanmeet_tls_operator;

CREATE OR REPLACE FUNCTION public.scanmeet_tls_status(p_actor uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  job public.scanmeet_tls_jobs%ROWTYPE;
  control public.scanmeet_tls_control%ROWTYPE;
  observed timestamptz := clock_timestamp();
  current_state text;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM public.profiles WHERE id = p_actor
     AND role = 'super_admin' AND status = 'active') THEN
    RETURN jsonb_build_object('state', 'forbidden');
  END IF;
  SELECT * INTO control FROM public.scanmeet_tls_control WHERE singleton;
  SELECT * INTO job FROM public.scanmeet_tls_jobs ORDER BY requested_at DESC LIMIT 1;
  current_state := COALESCE(job.state, 'idle');
  IF (job.state = 'queued' AND job.requested_at <= observed - interval '15 minutes')
    OR (job.state = 'running' AND job.lease_until <= observed) THEN
    current_state := 'stalled';
  END IF;
  RETURN jsonb_build_object(
    'operator_ready', COALESCE(control.operator_ready AND control.heartbeat_at > observed - interval '90 seconds', false),
    'state', current_state, 'result', job.result,
    'requested_at', job.requested_at, 'finished_at', job.finished_at);
END;
$$;

CREATE OR REPLACE FUNCTION public.scanmeet_tls_request(p_actor uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  job public.scanmeet_tls_jobs%ROWTYPE;
  control public.scanmeet_tls_control%ROWTYPE;
  observed timestamptz;
  created_id uuid;
BEGIN
  PERFORM 1 FROM public.profiles WHERE id = p_actor AND role = 'super_admin' AND status = 'active' FOR SHARE;
  IF NOT FOUND THEN RETURN 'forbidden'; END IF;
  SELECT * INTO control FROM public.scanmeet_tls_control WHERE singleton FOR UPDATE;
  observed := clock_timestamp();
  IF NOT FOUND OR NOT control.operator_ready OR control.heartbeat_at IS NULL
    OR control.heartbeat_at <= observed - interval '90 seconds' THEN
    RETURN 'operator_unavailable';
  END IF;
  SELECT * INTO job FROM public.scanmeet_tls_jobs ORDER BY requested_at DESC LIMIT 1 FOR UPDATE;
  IF (job.state = 'queued' AND job.requested_at > observed - interval '15 minutes')
    OR (job.state = 'running' AND job.lease_until > observed) THEN
    RETURN 'busy';
  END IF;
  IF job.requested_at > observed - interval '10 minutes' THEN RETURN 'cooldown'; END IF;
  IF job.state IN ('queued', 'running') THEN
    UPDATE public.scanmeet_tls_jobs SET state='failed', result='operator_unavailable',
      finished_at=observed, lease_nonce=NULL, lease_until=NULL WHERE id=job.id;
  END IF;
  INSERT INTO public.scanmeet_tls_jobs (requested_by, requested_at, state)
    VALUES (p_actor, observed, 'queued') RETURNING id INTO created_id;
  INSERT INTO public.audit_logs (user_id,action,entity_type,entity_id,new_data,created_at)
    VALUES (p_actor,'scanmeet_tls_requested','scanmeet_tls_job',created_id::text,
      jsonb_build_object('operation','renew_scanmeet_tls'),observed);
  RETURN 'queued';
END;
$$;

CREATE OR REPLACE FUNCTION public.scanmeet_tls_heartbeat(p_ready boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
  IF p_ready IS NULL THEN RETURN false; END IF;
  UPDATE public.scanmeet_tls_control SET heartbeat_at=clock_timestamp(), operator_ready=p_ready WHERE singleton;
  RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION public.scanmeet_tls_claim() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  control public.scanmeet_tls_control%ROWTYPE;
  observed timestamptz;
  job public.scanmeet_tls_jobs%ROWTYPE;
  nonce uuid;
BEGIN
  SELECT * INTO control FROM public.scanmeet_tls_control WHERE singleton FOR UPDATE;
  observed := clock_timestamp();
  IF NOT FOUND OR NOT control.operator_ready OR control.heartbeat_at IS NULL
    OR control.heartbeat_at <= observed - interval '90 seconds' THEN
    RETURN NULL;
  END IF;
  SELECT * INTO job FROM public.scanmeet_tls_jobs
    WHERE state='queued' AND requested_at > observed - interval '15 minutes' FOR UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF NOT EXISTS (SELECT 1 FROM public.profiles WHERE id=job.requested_by
      AND role='super_admin' AND status='active') THEN RETURN NULL; END IF;
  nonce := gen_random_uuid();
  UPDATE public.scanmeet_tls_jobs SET state='running', lease_nonce=nonce, lease_until=observed+interval '10 minutes'
    WHERE id=job.id;
  RETURN jsonb_build_object('job_id',job.id,'lease_nonce',nonce);
END;
$$;

CREATE OR REPLACE FUNCTION public.scanmeet_tls_finish(p_job_id uuid,p_lease_nonce uuid,p_result text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  job public.scanmeet_tls_jobs%ROWTYPE;
  observed timestamptz;
BEGIN
  IF p_result IS NULL OR p_result NOT IN ('renewed','not_due','provider_unavailable','renewal_failed',
      'install_failed','verification_failed','operator_unavailable') THEN RETURN false; END IF;
  SELECT * INTO job FROM public.scanmeet_tls_jobs WHERE id=p_job_id AND state='running'
    AND lease_nonce=p_lease_nonce FOR UPDATE;
  observed := clock_timestamp();
  IF NOT FOUND OR job.lease_until <= observed THEN RETURN false; END IF;
  UPDATE public.scanmeet_tls_jobs SET state=CASE WHEN p_result IN ('renewed','not_due') THEN 'succeeded' ELSE 'failed' END,
      finished_at=observed, result=p_result, lease_nonce=NULL, lease_until=NULL WHERE id=job.id;
  INSERT INTO public.audit_logs (user_id,action,entity_type,entity_id,new_data,created_at)
    VALUES (job.requested_by,'scanmeet_tls_operator_receipt','scanmeet_tls_job',job.id::text,
      jsonb_build_object('operation','renew_scanmeet_tls','result',p_result),observed);
  RETURN true;
END;
$$;

REVOKE ALL ON FUNCTION public.scanmeet_tls_status(uuid), public.scanmeet_tls_request(uuid)
  FROM PUBLIC, anon, authenticated, service_role, scanmeet_tls_operator;
GRANT EXECUTE ON FUNCTION public.scanmeet_tls_status(uuid), public.scanmeet_tls_request(uuid) TO service_role;
REVOKE ALL ON FUNCTION public.scanmeet_tls_heartbeat(boolean), public.scanmeet_tls_claim(),
  public.scanmeet_tls_finish(uuid,uuid,text) FROM PUBLIC, anon, authenticated, service_role, scanmeet_tls_operator;
GRANT EXECUTE ON FUNCTION public.scanmeet_tls_heartbeat(boolean), public.scanmeet_tls_claim(),
  public.scanmeet_tls_finish(uuid,uuid,text) TO scanmeet_tls_operator;
