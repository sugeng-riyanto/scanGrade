"""Web-side adapter for the fixed, privileged-by-separation ScanMeet TLS queue."""
from app.services.live_policy import setting
from app.utils.exam_window import parse_dt

STATES = {"idle", "queued", "running", "succeeded", "failed", "stalled"}
SUCCESS = {"renewed", "not_due"}
ERRORS = {"provider_unavailable", "renewal_failed", "install_failed", "verification_failed", "operator_unavailable"}
REQUEST_RESULTS = {"queued", "busy", "cooldown", "operator_unavailable", "forbidden"}


def enabled(config):
    return setting(config, "SCANMEET_TLS_ADMIN_ENABLED").lower() in {"true", "yes", "on", "1"}


def status(connect, actor_id):
    try:
        data = connect().rpc("scanmeet_tls_status", {"p_actor": actor_id}).execute().data
        if not isinstance(data, dict):
            return {"state": "unavailable"}
        state = data.get("state")
        if state == "forbidden":
            return {"state": "forbidden"}
        if state not in STATES or type(data.get("operator_ready")) is not bool:
            return {"state": "unavailable"}
        result = data.get("result")
        if ((state == "succeeded" and result not in SUCCESS) or (state == "failed" and result not in ERRORS)
                or (state not in {"failed", "succeeded"} and result is not None)):
            return {"state": "unavailable"}
        requested = parse_dt(data.get("requested_at"))
        terminal = parse_dt(data.get("finished_at"))
        if (state != "idle" and not requested) or (state in {"failed", "succeeded"} and not terminal):
            return {"state": "unavailable"}
        return {"state": state, "operator_ready": data["operator_ready"], "result": result,
                "requested_at": requested, "finished_at": terminal}
    except Exception:
        # Do not send database diagnostics or messages from the privileged helper to the browser.
        return {"state": "unavailable"}


def request_renewal(connect, actor_id):
    try:
        result = connect().rpc("scanmeet_tls_request", {"p_actor": actor_id}).execute().data
        return result if isinstance(result, str) and result in REQUEST_RESULTS else "unavailable"
    except Exception:
        return "unavailable"
