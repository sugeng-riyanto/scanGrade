"""Offline contracts for the fixed ScanMeet TLS worker; no deployment required."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import socket
import ssl
import stat
import subprocess
from threading import Thread
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import UUID

import pytest

from deploy import scanmeet_tls_worker as worker


CLAIM = {"job_id": str(UUID(int=1)), "lease_nonce": str(UUID(int=2))}


def test_fixed_rpc_sql_and_lease_shape():
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [(True,), (CLAIM,), (True,)]
    queue = worker.Queue(connection)
    assert connection.autocommit is True
    assert queue.heartbeat(True)
    job = queue.claim()
    assert job == worker.Lease(UUID(CLAIM["job_id"]), UUID(CLAIM["lease_nonce"]))
    assert queue.finish(job, "not_due")
    assert [call.args for call in cursor.execute.call_args_list] == [
        ("SELECT public.scanmeet_tls_heartbeat(%s::boolean)", (True,)),
        ("SELECT public.scanmeet_tls_claim()", ()),
        ("SELECT public.scanmeet_tls_finish(%s::uuid, %s::uuid, %s::text)",
         (CLAIM["job_id"], CLAIM["lease_nonce"], "not_due")),
    ]
    with pytest.raises(ValueError):
        queue.finish(job, "posted_path")


@pytest.mark.parametrize("value", [
    {"job_id": CLAIM["job_id"]}, {**CLAIM, "host": "wrong.example"},
    {**CLAIM, "lease_nonce": "not a UUID"}, {**CLAIM, "job_id": str(UUID(int=0))}, [],
])
def test_malformed_claim_has_no_operator_interface(value):
    with pytest.raises(ValueError):
        worker.Lease.parse(value)


def test_unready_or_unaccepted_heartbeat_never_claims(monkeypatch):
    queue = Mock()
    monkeypatch.setattr(worker, "provider_ready", lambda: False)
    worker.cycle(queue)
    queue.heartbeat.assert_called_once_with(False)
    queue.claim.assert_not_called()
    queue.reset_mock()
    queue.heartbeat.return_value = False
    monkeypatch.setattr(worker, "provider_ready", lambda: True)
    worker.cycle(queue)
    queue.heartbeat.assert_called_once_with(True)
    queue.claim.assert_not_called()


@pytest.mark.parametrize(("helper_result", "verify", "expected"), [
    ("renewed", True, "renewed"), ("not_due", True, "not_due"),
    ("renewed", False, "verification_failed"), ("not_due", False, "verification_failed"),
    ("provider_unavailable", True, "provider_unavailable"),
    ("install_failed", True, "install_failed"), ("renewal_failed", True, "renewal_failed"),
])
def test_result_never_passes_unverified(monkeypatch, helper_result, verify, expected):
    queue = Mock()
    queue.heartbeat.return_value = queue.finish.return_value = True
    job = worker.Lease.parse(CLAIM)
    queue.claim.return_value = job
    monkeypatch.setattr(worker, "provider_ready", lambda: True)
    monkeypatch.setattr(worker, "renew_certificate", lambda: helper_result)
    check = Mock(return_value=verify)
    monkeypatch.setattr(worker, "verify_certificate", check)
    worker.cycle(queue)
    queue.finish.assert_called_once_with(job, expected)
    assert check.call_count == int(helper_result in worker.SUCCESS)


def test_rejected_lease_is_not_logged_as_a_success(monkeypatch, caplog):
    queue = Mock()
    queue.heartbeat.return_value = True
    queue.finish.return_value = False
    queue.claim.return_value = worker.Lease.parse(CLAIM)
    monkeypatch.setattr(worker, "provider_ready", lambda: True)
    monkeypatch.setattr(worker, "renew_certificate", lambda: "renewed")
    monkeypatch.setattr(worker, "verify_certificate", lambda: True)
    worker.cycle(queue)
    assert [record.message for record in caplog.records] == ["lease_completion_rejected"]


def test_helper_never_inherits_secrets_or_job_fields(monkeypatch, caplog):
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", "/systemd/protected")
    monkeypatch.setenv("VENDOR_API_TOKEN", "synthetic-secret")
    launch = Mock(side_effect=[
        SimpleNamespace(returncode=0), SimpleNamespace(returncode=10),
        subprocess.TimeoutExpired(["fixed"], 5),
        OSError("synthetic-sensitive-message"),
    ])
    monkeypatch.setattr(worker.subprocess, "run", launch)
    monkeypatch.setattr(worker, "trusted_helper", lambda: True)
    assert worker.provider_ready()
    assert worker.renew_certificate() == "not_due"
    assert worker.renew_certificate() == "renewal_failed"
    assert worker.renew_certificate() == "operator_unavailable"
    for index, call in enumerate(launch.call_args_list):
        assert call.args == ([str(worker.HELPER_PATH), "probe" if index == 0 else "renew"],)
        assert call.kwargs["shell"] is False
        assert call.kwargs["env"] == {"PATH": "/usr/bin:/bin", "LANG": "C"}
        assert call.kwargs["stdout"] == call.kwargs["stderr"] == subprocess.DEVNULL
    assert not caplog.records
    monkeypatch.setattr(worker, "trusted_helper", lambda: False)
    assert not worker.provider_ready()
    assert launch.call_count == 4
    with pytest.raises(worker.ConfigurationError):
        worker._run_helper("unexpected")


def test_helper_path_must_be_protected_root_owned_executable(monkeypatch):
    chosen = worker.HELPER_PATH
    regular = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o755)
    directory = SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755)
    path_stats = {chosen: regular}
    monkeypatch.setattr(Path, "lstat", lambda path: path_stats.get(path, directory))
    monkeypatch.setattr(os, "access", lambda *args: True)
    assert worker.trusted_helper()
    for uid, mode in ((1, stat.S_IFREG | 0o755), (0, stat.S_IFLNK | 0o755),
                       (0, stat.S_IFREG | 0o775), (0, stat.S_IFREG | 0o4755),
                       (0, stat.S_IFREG | 0o644)):
        path_stats[chosen] = SimpleNamespace(st_uid=uid, st_mode=mode)
        assert not worker.trusted_helper()
    path_stats[chosen] = regular
    path_stats[chosen.parent] = SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o775)
    assert not worker.trusted_helper()


def test_credentials_are_private_dedicated_and_require_ssl_verification(tmp_path):
    pytest.importorskip("psycopg2")
    path = tmp_path / worker.CREDENTIAL_NAME
    base = ("host=db.example.test dbname=synthetic user=" + worker.LOGIN_ROLE
            + " password=fake_only sslmode=verify-full sslrootcert=/etc/synthetic/ca.crt")
    path.write_text(base, encoding="utf-8")
    path.chmod(0o400)
    assert worker.read_dsn(str(tmp_path))["user"] == worker.LOGIN_ROLE
    path.chmod(0o644)
    with pytest.raises(worker.ConfigurationError):
        worker.read_dsn(str(tmp_path))
    for dsn in (base.replace(worker.LOGIN_ROLE, "service_role"),
                base.replace("verify-full", "require"), base + " options='-c role=admin'",
                base + " sslkey=/etc/synthetic/any.private.key", base + " hostaddr=127.0.0.1"):
        path.write_text(dsn, encoding="utf-8")
        path.chmod(0o400)
        with pytest.raises(worker.ConfigurationError) as failure:
            worker.read_dsn(str(tmp_path))
        assert "fake_only" not in str(failure.value)
        path.chmod(0o600)
    path.rename(tmp_path / "original")
    path.symlink_to(tmp_path / "original")
    with pytest.raises(worker.ConfigurationError):
        worker.read_dsn(str(tmp_path))


def test_loopback_local_dns_is_not_accepted_as_public(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("127.0.0.1", 0))])
    with pytest.raises(ValueError):
        worker.resolve_public(worker.CANONICAL_HOST)


def test_every_public_address_must_match_on_both_fixed_ports(monkeypatch):
    monkeypatch.setattr(worker, "resolve_public", lambda hostname: ("203.0.113.1", "203.0.113.2"))
    endpoint = Mock(return_value=b"same synthetic fingerprint")
    monkeypatch.setattr(worker, "endpoint_certificate", endpoint)
    assert worker.all_listeners_match(worker.CANONICAL_HOST, time.monotonic() + 2)
    assert [(call.args[0], call.args[1]) for call in endpoint.call_args_list] == [
        (address, port) for address in ("203.0.113.1", "203.0.113.2") for port in (443, 5349)]
    assert all(call.args[2] == worker.CANONICAL_HOST for call in endpoint.call_args_list)


@pytest.fixture(scope="module")
def synthetic_certs(tmp_path_factory):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("OpenSSL required for the synthetic certificate and chain test")
    folder = tmp_path_factory.mktemp("scanmeet-tls-ephemeral")
    host = worker.CANONICAL_HOST

    def run(*args):
        subprocess.run([openssl, *args], cwd=folder, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)

    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30",
        "-subj", "/CN=Only synthetic Test Root", "-keyout", "ca.key", "-out", "ca.pem",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    (folder / "san").write_text(
        f"subjectAltName=DNS:{host}\nbasicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n", encoding="utf-8")
    for name, serial, days in (("first", "101", "20"), ("second", "102", "20"), ("soon", "103", "2")):
        run("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=" + host,
            "-keyout", name + ".key", "-out", name + ".csr")
        run("x509", "-req", "-in", name + ".csr", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-set_serial", serial, "-days", days, "-out", name + ".pem", "-extfile", "san")
    return folder


@contextmanager
def listener(folder, name):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(folder / (name + ".pem")), str(folder / (name + ".key")))
    received = []
    ctx.set_servername_callback(lambda _socket, sni, _ctx: received.append(sni))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as local:
        local.bind(("127.0.0.1", 0))
        local.listen()
        local.settimeout(5)

        def serve():
            try:
                with local.accept()[0] as peer:
                    peer.settimeout(3)
                    with ctx.wrap_socket(peer, server_side=True):
                        pass
            except OSError:
                pass  # Client rejects the certificate in intentional failure cases.

        thread = Thread(target=serve, daemon=True)
        thread.start()
        yield local.getsockname()[1], received
        thread.join(timeout=6)


def test_real_tls_strict_chain_exact_leaf_and_canonical_sni(synthetic_certs, monkeypatch):
    ctx = worker.strict_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert not ctx.hostname_checks_common_name
    ctx.load_verify_locations(cafile=str(synthetic_certs / "ca.pem"))
    monkeypatch.setattr(worker, "strict_context", lambda: ctx)
    monkeypatch.setattr(worker, "resolve_public", lambda hostname: ("127.0.0.1",))
    for second, expected in (("first", True), ("second", False)):
        with listener(synthetic_certs, "first") as (a, sni_a), listener(synthetic_certs, second) as (b, sni_b):
            monkeypatch.setattr(worker, "PORTS", (a, b))
            assert worker.all_listeners_match(worker.CANONICAL_HOST, time.monotonic() + 5) is expected
            assert sni_a == sni_b == [worker.CANONICAL_HOST]
    with listener(synthetic_certs, "first") as (port, _):
        with pytest.raises(ssl.SSLCertVerificationError):
            worker.endpoint_certificate("127.0.0.1", port, "wrong.example.test", ctx, 2)
    with listener(synthetic_certs, "first") as (port, _):
        untrusted = ssl.create_default_context()
        with pytest.raises(ssl.SSLCertVerificationError):
            worker.endpoint_certificate("127.0.0.1", port, worker.CANONICAL_HOST, untrusted, 2)
    with listener(synthetic_certs, "soon") as (port, _):
        with pytest.raises(ValueError):
            worker.endpoint_certificate("127.0.0.1", port, worker.CANONICAL_HOST, ctx, 2)
