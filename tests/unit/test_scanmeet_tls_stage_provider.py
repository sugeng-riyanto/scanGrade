"""Synthetic Certbot acquisition and real local TLS verification; no ACME network."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
from threading import Event, Thread
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("fcntl")
pytest.importorskip("pwd")

from deploy import scanmeet_tls_stage_provider as stage
from tests.unit.test_scanmeet_tls_worker import synthetic_certs  # noqa: F401


@pytest.fixture
def project(tmp_path, synthetic_certs, monkeypatch):
    root = tmp_path / "stage"
    root.mkdir(mode=0o700)
    for path in ("releases", "staging-account", "webroot/.well-known/acme-challenge"):
        (root / path).mkdir(parents=True, mode=0o700)
    for name, data in [("isolated-staging-approved", stage.MAGIC),
                       ("staging-account/id", b"1" * 32 + b"\n"),
                       *((f"staging-account/{f}", b"synthetic only") for f in stage.ACCOUNT_FILES),
                       ("staging-ca.pem", (synthetic_certs / "ca.pem").read_bytes())]:
        stage.write_new(root / name, data)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            token = self.path.rsplit("/", 1)[-1]
            path = root / "webroot/.well-known/acme-challenge" / token
            if (self.headers.get("Host") == stage.HOST
                    and self.path == "/.well-known/acme-challenge/" + token
                    and re.fullmatch(r"[a-zA-Z0-9_-]+", token) and path.is_file()):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(path.read_bytes())
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *_):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http_thread = Thread(target=http.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    http_thread.start()
    monkeypatch.setattr(stage, "CHALLENGE_PORT", http.server_address[1])
    state = SimpleNamespace(calls=[], certificate="second", key="second",
                            fail_once=False, permanent_failure=False, served=[None, None])
    sockets = []
    threads = []
    stopping = Event()

    def serve(listener, i):
        while not stopping.is_set():
            try:
                peer, _ = listener.accept()
                with peer:
                    peer.settimeout(1)
                    paths = state.served[i]
                    if paths:
                        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                        ctx.load_cert_chain(*map(str, paths))
                        with ctx.wrap_socket(peer, server_side=True):
                            pass
            except OSError:
                continue

    for index in range(2):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(0.1)
        sockets.append(listener)
        thread = Thread(target=serve, args=(listener, index), daemon=True)
        thread.start()
        threads.append(thread)
    monkeypatch.setattr(stage, "STAGE_PORTS", tuple(sock.getsockname()[1] for sock in sockets))

    def run(args, budget, maximum):
        assert 0 < budget.remaining(maximum) <= maximum
        state.calls.append(args)
        if args[0] == str(stage.LISTENERS):
            _, verb = args
            if verb == "probe":
                return 0
            if verb == "quiesce":
                for sock in sockets:
                    sock.close()
                return 0
            assert verb == "reload"
            current = root / os.readlink(root / "current")
            state.served[:] = [(current / "fullchain.pem", current / "privkey.pem")] * 2
            if state.fail_once or state.permanent_failure:
                state.fail_once = False
                state.served[1] = (synthetic_certs / "first.pem", synthetic_certs / "first.key")
                if state.permanent_failure:
                    return 1
            return 0
        assert args[:2] == [str(stage.CERTBOT), "certonly"]
        assert args[args.index("--server") + 1] == stage.ACME
        assert args[args.index("-d") + 1] == stage.HOST
        assert args[args.index("--webroot-path") + 1] == str(root / "webroot")
        assert "--no-directory-hooks" in args and all("hook" not in part for part in args if part != "--no-directory-hooks")
        config = Path(args[args.index("--config-dir") + 1])
        assert config.parent.parent == root
        assert list(config.iterdir()) == [config / "accounts"]
        assert Path(args[args.index("--config") + 1]).read_bytes() == b""
        for name in stage.ACCOUNT_FILES:
            assert (config / stage.ACCOUNT / ("1" * 32) / name).read_bytes() == b"synthetic only"
        for location in (config / "archive", config / "archive" / stage.HOST,
                         config / "live", config / "live" / stage.HOST):
            location.mkdir(mode=0o700)
        for tag, file in (("fullchain", state.certificate + ".pem"), ("privkey", state.key + ".key")):
            dest = config / "archive" / stage.HOST / (tag + "1.pem")
            stage.write_new(dest, (synthetic_certs / file).read_bytes())
            (config / "live" / stage.HOST / (tag + ".pem")).symlink_to(dest)
        return 0

    operator = stage.Stage(root, uid=os.geteuid(), runner=run, validate_executable=lambda _: None)
    try:
        yield operator, state, synthetic_certs
    finally:
        stopping.set()
        http.shutdown()
        http.server_close()
        http_thread.join(timeout=2)
        for sock in sockets:
            sock.close()
        for thread in threads:
            thread.join(timeout=2)


def test_acquire_publish_and_verify_same_leaf_on_both_stage_ports(project):
    operator, fake, _ = project
    assert operator.request(b"probe", stage.Budget(5)) == stage.OK
    assert len(fake.calls) == 1
    assert operator.request(b"renew", stage.Budget(20)) == stage.OK
    generation = operator.root / operator.active_generation()
    assert not operator.pending.exists()
    assert generation.is_dir()
    assert not list(operator.root.glob("acme-attempt-*"))
    assert generation.joinpath("privkey.pem").stat().st_mode & 0o077 == 0
    operator.verify_listeners(operator.validate_release(generation), stage.Budget(4))


@pytest.mark.parametrize(("certificate", "key"), [("soon", "soon"), ("second", "first")])
def test_reject_near_expiry_or_wrong_key_before_publication(project, certificate, key):
    operator, fake, _ = project
    fake.certificate, fake.key = certificate, key
    assert operator.request(b"renew", stage.Budget(20)) == stage.ACQUIRE_FAILED
    assert operator.active_generation() is None
    assert not operator.pending.exists()
    assert not any(call == [str(stage.LISTENERS), "reload"] for call in fake.calls)


def test_expired_chain_rejected(project):
    operator, fake, certs = project
    # A leaf expiring right now was never valid by the time the test handshakes.
    subprocess.run(["openssl", "x509", "-req", "-in", "second.csr", "-CA", "ca.pem",
                    "-CAkey", "ca.key", "-set_serial", "200", "-days", "0", "-out", "expired.pem",
                    "-extfile", "san"], cwd=certs, check=True, timeout=8,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fake.certificate = "expired"
    assert operator.request(b"renew", stage.Budget(20)) == stage.ACQUIRE_FAILED
    assert operator.active_generation() is None


def test_untrusted_issuer_not_published(project):
    operator, _, certs = project
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30",
                    "-subj", "/CN=Unrelated synthetic root", "-keyout", "unrelated.key",
                    "-out", "unrelated.pem", "-addext", "basicConstraints=critical,CA:TRUE"],
                   cwd=certs, check=True, timeout=8, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    operator.ca.write_bytes((certs / "unrelated.pem").read_bytes())
    assert operator.request(b"renew", stage.Budget(20)) == stage.ACQUIRE_FAILED
    assert operator.active_generation() is None


def test_kernel_peer_identity_not_supplied_in_request():
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with a, b:
        assert stage.peer_is(a, os.geteuid())
        assert not stage.peer_is(a, os.geteuid() + 1)


def test_wrong_served_leaf_rolls_back_to_verified_previous_generation(project):
    operator, fake, _ = project
    assert operator.request(b"renew", stage.Budget(20)) == stage.OK
    old = operator.active_generation()
    fake.fail_once = True
    assert operator.request(b"renew", stage.Budget(20)) == stage.INSTALL_FAILED
    assert operator.active_generation() == old
    assert not operator.pending.exists()
    operator.verify_listeners(operator.validate_release(operator.root / old), stage.Budget(4))


def test_failed_rollback_holds_future_actions(project):
    operator, fake, _ = project
    assert operator.request(b"renew", stage.Budget(20)) == stage.OK
    fake.permanent_failure = True
    assert operator.request(b"renew", stage.Budget(20)) == stage.INSTALL_FAILED
    assert operator.pending.exists()
    assert operator.request(b"probe", stage.Budget(5)) == stage.UNAVAILABLE
    assert operator.request(b"renew", stage.Budget(5)) == stage.UNAVAILABLE


def test_no_marker_or_unsafe_account_no_job(project):
    operator, fake, _ = project
    assert operator.request(b"renew;malicious", stage.Budget(5)) == stage.UNAVAILABLE
    marker = operator.root / "isolated-staging-approved"
    marker.unlink()
    assert operator.request(b"probe", stage.Budget(5)) == stage.UNAVAILABLE
    stage.write_new(marker, stage.MAGIC)
    (operator.account / "private_key.json").chmod(0o644)
    assert operator.request(b"probe", stage.Budget(5)) == stage.UNAVAILABLE
    assert not fake.calls


def test_deployed_privileged_and_worker_entrypoints_use_fixed_python():
    repo = Path(__file__).resolve().parents[2]
    module = repo / "deploy" / "scanmeet_tls_stage_provider.py"
    template = repo / "deploy" / "systemd" / "scanmeet-tls-stage-provider.service.example"
    launcher = repo / "deploy" / "scanmeet_tls_stage_launcher.sh"
    fixed = "/usr/bin/python3 -I -B /usr/local/libexec/scanmeet-tls-stage-provider.py"
    assert not module.read_text(encoding="utf-8").startswith("#!")
    assert f"ExecStart={fixed} serve" in template.read_text(encoding="utf-8").splitlines()
    source = launcher.read_text(encoding="utf-8")
    assert source.splitlines()[0] == "#!/bin/sh"
    assert re.findall(r"exec ([^;]+) ;;", source) == [fixed + " probe", fixed + " renew"]

    shell = shutil.which("sh")
    if shell is not None:
        for args in ([], ["serve"], ["renew", "extra"], ["probe; unexpected"]):
            result = subprocess.run([shell, str(launcher), *args], timeout=3, capture_output=True)
            assert result.returncode == stage.UNAVAILABLE
            assert not result.stdout and not result.stderr


def test_process_timeout_kills_group_without_late_writes(tmp_path):
    assert stage.run_command([sys.executable, "-c", "raise SystemExit(10)"], stage.Budget(2), 1) == 10
    artifact = tmp_path / "should-not-exist"
    grandchild = "import time,pathlib;time.sleep(.7);pathlib.Path(" + repr(str(artifact)) + ").touch()"
    parent = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(grandchild) + "]);time.sleep(5)"
    with pytest.raises(stage.Refused):
        stage.run_command([sys.executable, "-c", parent], stage.Budget(.2), 1)
    time.sleep(.8)
    assert not artifact.exists()
    assert stage.SERVER_TIMEOUT[b"probe"] + 1 < stage.CLIENT_TIMEOUT[b"probe"] < 8
    assert stage.SERVER_TIMEOUT[b"renew"] + stage.ROLLBACK_TIMEOUT + 2 < stage.CLIENT_TIMEOUT[b"renew"] < 160
