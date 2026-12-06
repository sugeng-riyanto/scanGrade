"""Fixed-purpose unattended ScanMeet certificate operator; no web request input."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import ipaddress
import logging
import os
from pathlib import Path
import re
import signal
import socket
import ssl
import stat
import subprocess
import time
from threading import Event
from uuid import UUID

CANONICAL_HOST = "scanmeet-media.scangrade.web.id"
PORTS = (443, 5349)
HELPER_PATH = Path("/usr/local/libexec/scanmeet-tls-helper")
LOGIN_ROLE = "scanmeet_tls_worker_login"
CREDENTIAL_NAME = "pg_conninfo"
MIN_REMAINING_SECONDS = 7 * 86400
POLL_SECONDS = 15
PROBE_TIMEOUT = 8
RENEW_TIMEOUT = 160  # Must fit alongside verification and DB work in the 10 min lease.
VERIFY_TIMEOUT = 45
MAX_ADDRESSES = 8
MAX_DSN = 4096

HEARTBEAT_SQL = "SELECT public.scanmeet_tls_heartbeat(%s::boolean)"
CLAIM_SQL = "SELECT public.scanmeet_tls_claim()"
FINISH_SQL = "SELECT public.scanmeet_tls_finish(%s::uuid, %s::uuid, %s::text)"
HELPER_RESULTS = {0: "renewed", 10: "not_due", 20: "provider_unavailable",
                  21: "renewal_failed", 22: "install_failed"}
RESULTS = frozenset(HELPER_RESULTS.values()) | {"verification_failed", "operator_unavailable"}
SUCCESS = frozenset({"renewed", "not_due"})
# Deliberately exclude service, hostaddr, options, sslkey, passfile, etc.
DSN_KEYS = {"host", "port", "dbname", "user", "password", "sslmode", "sslrootcert"}
DB_NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,62}\Z")
DNS_NAME = re.compile(r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
                      r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\Z")
LOG = logging.getLogger("scanmeet_tls")


class ConfigurationError(RuntimeError):
    """Invalid local deployment config; never includes raw credential input."""


def read_dsn(credential_dir: str) -> dict:
    """Read only the systemd-delivered credential; never place it in env/argv/logs."""
    if not credential_dir or not Path(credential_dir).is_absolute():
        raise ConfigurationError
    try:
        from psycopg2.extensions import parse_dsn

        fd = os.open(Path(credential_dir) / CREDENTIAL_NAME,
                     os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_uid not in {0, os.geteuid()}
                    or st.st_mode & 0o077):
                raise ConfigurationError
            with os.fdopen(fd, "rb", closefd=False) as source:
                raw = source.read(MAX_DSN + 1)
        finally:
            os.close(fd)
        if not raw or len(raw) > MAX_DSN or b"\0" in raw:
            raise ConfigurationError
        dsn = parse_dsn(raw.decode("utf-8"))
        port = int(dsn.get("port", "5432"))
        if (not dsn.keys() <= DSN_KEYS or dsn.get("user") != LOGIN_ROLE
                or dsn.get("sslmode") != "verify-full" or not dsn.get("password")
                or not DNS_NAME.fullmatch(dsn.get("host", "")) or len(dsn["host"]) > 253
                or not DB_NAME.fullmatch(dsn.get("dbname", "")) or not 1 <= port <= 65535
                or not Path(dsn.get("sslrootcert", "")).is_absolute()):
            raise ConfigurationError
        return dsn
    except Exception:
        raise ConfigurationError from None


def connect(dsn: dict):
    import psycopg2

    return psycopg2.connect(**dsn, connect_timeout=5, application_name="scanmeet-tls-worker",
                            options="-c statement_timeout=5000")


@dataclass(frozen=True)
class Lease:
    job_id: UUID
    nonce: UUID

    @classmethod
    def parse(cls, value: dict) -> Lease:
        if (not isinstance(value, dict) or set(value) != {"job_id", "lease_nonce"}
                or any(not isinstance(item, str) or len(item) != 36 for item in value.values())):
            raise ValueError
        job_id, nonce = UUID(value["job_id"]), UUID(value["lease_nonce"])
        if not job_id.int or not nonce.int:
            raise ValueError
        return cls(job_id, nonce)


class Queue:
    def __init__(self, connection):
        self.connection = connection
        # The lease must be committed before the potentially slow local operation.
        self.connection.autocommit = True

    def _call(self, sql: str, args=()):
        with self.connection.cursor() as cursor:
            cursor.execute(sql, args)
            value = cursor.fetchone()
        if not isinstance(value, tuple) or len(value) != 1:
            raise ValueError
        return value[0]

    def heartbeat(self, ready: bool) -> bool:
        return self._call(HEARTBEAT_SQL, (ready,)) is True

    def claim(self) -> Lease | None:
        value = self._call(CLAIM_SQL)
        return None if value is None else Lease.parse(value)

    def finish(self, lease: Lease, result: str) -> bool:
        if result not in RESULTS:
            raise ValueError
        return self._call(FINISH_SQL, (str(lease.job_id), str(lease.nonce), result)) is True


def trusted_helper(path: Path = HELPER_PATH) -> bool:
    if not path.is_absolute():
        return False
    try:
        for candidate in (*path.parents, path):
            st = candidate.lstat()
            if st.st_uid != 0 or st.st_mode & 0o022:
                return False
            if candidate != path and not stat.S_ISDIR(st.st_mode):
                return False
            if candidate == path and (not stat.S_ISREG(st.st_mode)
                    or st.st_mode & (stat.S_ISUID | stat.S_ISGID)
                    or not st.st_mode & stat.S_IXUSR):
                return False
        return os.access(path, os.X_OK)
    except OSError:
        return False


def _run_helper(verb: str) -> int:
    """One root-owned non-setuid adapter, two fixed verbs, zero job-supplied args."""
    if verb not in {"probe", "renew"} or not trusted_helper():
        raise ConfigurationError
    return subprocess.run(
        [str(HELPER_PATH), verb],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        shell=False, cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C"},
        timeout=PROBE_TIMEOUT if verb == "probe" else RENEW_TIMEOUT,
        check=False,
    ).returncode


def provider_ready() -> bool:
    try:
        return _run_helper("probe") == 0
    except (OSError, subprocess.SubprocessError, ConfigurationError):
        return False


def renew_certificate() -> str:
    try:
        return HELPER_RESULTS.get(_run_helper("renew"), "renewal_failed")
    except (OSError, ConfigurationError):
        return "operator_unavailable"
    except subprocess.SubprocessError:
        return "renewal_failed"


def resolve_public(hostname: str) -> tuple[str, ...]:
    addresses = sorted({item[4][0] for item in
                        socket.getaddrinfo(hostname + '.', None, type=socket.SOCK_STREAM)})
    if not 1 <= len(addresses) <= MAX_ADDRESSES:
        raise ValueError
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
            # A hosts-file/loopback proof is not public certificate evidence.
            raise ValueError
    return tuple(addresses)


def strict_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context(purpose=ssl.Purpose.SERVER_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    ctx.hostname_checks_common_name = False  # Require a canonical DNS SAN.
    ctx.verify_flags |= ssl.VERIFY_X509_STRICT
    return ctx


def endpoint_certificate(address: str, port: int, hostname: str, ctx: ssl.SSLContext,
                         timeout: float) -> bytes:
    with socket.create_connection((address, port), timeout=timeout) as conn:
        conn.settimeout(timeout)
        with ctx.wrap_socket(conn, server_hostname=hostname) as session:
            metadata = session.getpeercert()
            encoded = session.getpeercert(binary_form=True)
            if (not encoded or not isinstance(metadata, dict) or not metadata.get("notAfter")
                    or ssl.cert_time_to_seconds(metadata["notAfter"]) - time.time() < MIN_REMAINING_SECONDS):
                raise ValueError
            return hashlib.sha256(encoded).digest()


def all_listeners_match(hostname: str, deadline: float) -> bool:
    """Compare exact leaf DER digests on both ports at every resolved address."""
    ctx = strict_context()
    addresses = resolve_public(hostname)
    expected = None
    for address in addresses:
        for port in PORTS:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            digest = endpoint_certificate(address, port, hostname, ctx, min(4, remaining))
            if expected is not None and digest != expected:
                return False
            expected = digest
    return expected is not None


def verify_certificate() -> bool:
    deadline = time.monotonic() + VERIFY_TIMEOUT
    for delay in (0, 2, 5):
        if time.monotonic() + delay >= deadline:
            break
        if delay:
            time.sleep(delay)
        try:
            if all_listeners_match(CANONICAL_HOST, deadline):
                return True
        except (OSError, ValueError, TimeoutError):
            pass
    return False


def cycle(queue: Queue) -> None:
    ready = provider_ready()
    if not queue.heartbeat(ready) or not ready:
        return
    lease = queue.claim()
    if lease is None:
        return
    try:
        result = renew_certificate()
        if result in SUCCESS and not verify_certificate():
            result = "verification_failed"
    except Exception:
        # Return only stable/generic results; never emit helper/OS/libpq text.
        result = "operator_unavailable"
    if not queue.finish(lease, result):
        LOG.warning("lease_completion_rejected")
        return
    LOG.info("lease_completed_%s", result)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="scanmeet-tls-worker: %(message)s")
    try:
        # A service setting must not override certificate trust, credentials or
        # role via implicit libpq environment parameters.
        if any(key.startswith("PG") for key in os.environ):
            raise ConfigurationError
        if os.geteuid() == 0:
            raise ConfigurationError
        dsn = read_dsn(os.environ.get("CREDENTIALS_DIRECTORY", ""))
    except ConfigurationError:
        LOG.error("operator_configuration_invalid")
        return 78

    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        conn = None
        try:
            conn = connect(dsn)
            queue = Queue(conn)
            cycle(queue)
        except Exception:
            LOG.warning("operator_queue_unavailable")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        stop.wait(POLL_SECONDS)
    # Planned stop: try to withdraw readiness immediately. If unreachable, the
    # bounded heartbeat freshness window is the final guard.
    conn = None
    try:
        conn = connect(dsn)
        Queue(conn).heartbeat(False)
    except Exception:
        LOG.warning("operator_shutdown_heartbeat_unavailable")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
