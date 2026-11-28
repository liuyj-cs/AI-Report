import base64
import json
import smtplib
import socket
import ssl
import subprocess
import sys
import threading

import pytest

import send_mail
from send_mail import ProxyAuthenticationError, ProxyConfigError, build_message, resolve_smtp_routes, send
from send_state import SendStateError, already_sent, delivery_attempt, load_send_state

_PROXY_ENV_KEYS = (
    "SMTP_TRANSPORT",
    "SMTP_PROXY",
    "ALL_PROXY",
    "all_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
)


class FakeSMTP:
    calls = []
    connects = []
    login_error = None
    result = {}
    quit_error = None

    def __init__(self, *_args, **kwargs):
        proxy_url = kwargs.get("proxy_url")
        self.calls.append(("connect", proxy_url) if proxy_url is not None else "connect")
        if self.connects:
            action = self.connects.pop(0)
            if action:
                raise action

    def login(self, *_args):
        self.calls.append("login")
        if self.login_error:
            raise self.login_error

    def send_message(self, msg, *, from_addr, to_addrs):
        self.calls.append(("send", list(to_addrs), str(msg["Message-ID"])))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result

    def quit(self):
        self.calls.append("quit")
        if self.quit_error:
            raise self.quit_error

    def close(self):
        self.calls.append("close")


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.calls, FakeSMTP.connects = [], []
    FakeSMTP.login_error = FakeSMTP.quit_error = None
    FakeSMTP.result = {}
    for key in _PROXY_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(send_mail, "_load_macos_system_proxy_url", lambda: None)
    monkeypatch.setattr(send_mail.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(send_mail, "ProxySMTP_SSL", FakeSMTP)
    return FakeSMTP


def deliver(path, recipients=None, **kwargs):
    recipients = ["a@example.com", "b@example.com"] if recipients is None else recipients
    with delivery_attempt(path, "daily", "subject", b"<p>hello</p>", "sender@example.com", recipients) as delivery:
        if delivery is None:
            return "skipped_existing"
        msg = build_message("sender@example.com", delivery.recipients, "subject", "<p>hello</p>",
                            message_id=delivery.message_id)
        return send(msg, "sender@example.com", "password", delivery=delivery, **kwargs)


def test_connection_errors_retry_before_submission(tmp_path, smtp):
    smtp.connects = [OSError("network"), OSError("network"), None]
    sleeps = []
    assert deliver(tmp_path, sleep=sleeps.append) == "sent"
    assert sleeps == [5, 20]
    assert smtp.calls.count("connect") == 3
    assert len([call for call in smtp.calls if isinstance(call, tuple) and call[0] == "send"]) == 1
    assert already_sent(tmp_path, "daily")


def test_pre_submission_failure_is_safe_to_retry_later(tmp_path, smtp):
    smtp.connects = [OSError("network")] * 3
    assert deliver(tmp_path, sleep=lambda _: None) == "not_submitted"
    assert not already_sent(tmp_path, "daily")
    assert deliver(tmp_path) == "sent"
    assert len(load_send_state(tmp_path)["deliveries"]["daily"]["attempts"]) == 2


def test_auth_failure_does_not_retry(tmp_path, smtp):
    smtp.login_error = smtplib.SMTPAuthenticationError(535, b"sender@example.com secret")
    assert deliver(tmp_path) == "not_submitted"
    assert smtp.calls.count("connect") == 1
    assert not any(isinstance(call, tuple) and call[0] == "send" for call in smtp.calls)


def test_partial_acceptance_retries_only_refused_with_same_id(tmp_path, smtp):
    smtp.result = {"b@example.com": (550, b"recipient rejected")}
    assert deliver(tmp_path) == "partial"
    assert not already_sent(tmp_path, "daily")
    smtp.result = {}
    assert deliver(tmp_path) == "sent"
    sends = [call for call in smtp.calls if isinstance(call, tuple) and call[0] == "send"]
    assert sends[0][1] == ["a@example.com", "b@example.com"]
    assert sends[1][1] == ["b@example.com"]
    assert sends[0][2] == sends[1][2]
    assert deliver(tmp_path) == "skipped_existing"
    assert len([call for call in smtp.calls if isinstance(call, tuple) and call[0] == "send"]) == 2
    receipt = (tmp_path / "send_state.json").read_text()
    assert "a@example.com" not in receipt
    assert "b@example.com" not in receipt


def test_all_recipients_refused_does_not_retry_in_same_invocation(tmp_path, smtp):
    smtp.result = smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"no"), "b@example.com": (550, b"no")})
    assert deliver(tmp_path) == "not_submitted"
    assert smtp.calls.count("connect") == 1
    assert set(load_send_state(tmp_path)["deliveries"]["daily"]["recipients"].values()) == {"refused"}


def test_submission_timeout_is_unknown_and_blocks_next_invocation(tmp_path, smtp):
    smtp.result = TimeoutError("DATA reply lost with recipient@example.com")
    assert deliver(tmp_path) == "unknown"
    assert smtp.calls.count("connect") == 1
    with pytest.raises(SendStateError, match="outcome unknown"):
        deliver(tmp_path)
    assert smtp.calls.count("connect") == 1
    assert not already_sent(tmp_path, "daily")


def test_process_interruption_inside_submission_stays_unknown(tmp_path, smtp):
    smtp.result = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        deliver(tmp_path)
    assert load_send_state(tmp_path)["deliveries"]["daily"]["status"] == "unknown"
    with pytest.raises(SendStateError, match="outcome unknown"):
        deliver(tmp_path)


def test_explicit_data_rejection_is_known_not_submitted(tmp_path, smtp):
    smtp.result = smtplib.SMTPDataError(554, b"rejected")
    assert deliver(tmp_path) == "not_submitted"
    assert smtp.calls.count("connect") == 1
    smtp.result = {}
    assert deliver(tmp_path) == "sent"


def test_quit_failure_cannot_change_confirmed_acceptance(tmp_path, smtp):
    smtp.quit_error = TimeoutError("QUIT response lost")
    assert deliver(tmp_path) == "sent"
    assert already_sent(tmp_path, "daily")
    assert deliver(tmp_path) == "skipped_existing"
    assert smtp.calls.count("connect") == 1


def test_receipt_write_failure_after_acceptance_preserves_unknown(tmp_path, smtp, monkeypatch):
    import send_state
    real_write = send_state.atomic_write_json

    def fail_completed(path, payload):
        if payload.get("sent", {}).get("daily"):
            raise OSError("disk full")
        real_write(path, payload)

    monkeypatch.setattr(send_state, "atomic_write_json", fail_completed)
    with pytest.raises(OSError, match="disk full"):
        deliver(tmp_path)
    assert load_send_state(tmp_path)["deliveries"]["daily"]["status"] == "unknown"
    with pytest.raises(SendStateError, match="outcome unknown"):
        deliver(tmp_path)
    assert smtp.calls.count("connect") == 1


def test_pre_submission_write_failure_prevents_network_submission(tmp_path, smtp, monkeypatch):
    import send_state
    real_write = send_state.atomic_write_json

    def fail_unknown(path, payload):
        if payload.get("deliveries", {}).get("daily", {}).get("status") == "unknown":
            raise OSError("disk full")
        real_write(path, payload)

    monkeypatch.setattr(send_state, "atomic_write_json", fail_unknown)
    with pytest.raises(OSError, match="disk full"):
        deliver(tmp_path)
    assert not any(isinstance(call, tuple) and call[0] == "send" for call in smtp.calls)
    assert load_send_state(tmp_path)["deliveries"]["daily"]["status"] == "not_submitted"


def test_message_bcc_and_stable_id():
    msg = build_message("sender@example.com", ["a@example.com", "b@example.com"], "subj", "html",
                        message_id="<stable@reports.local>")
    assert msg["To"] == "AI Report <sender@example.com>"
    assert msg["Bcc"] == "a@example.com, b@example.com"
    assert msg["Message-ID"] == "<stable@reports.local>"
    single = build_message("sender@example.com", ["a@example.com"], "subj", "html", message_id=None)
    assert single["To"] == "a@example.com"
    assert single["Bcc"] is None


def cli_files(tmp_path, monkeypatch, extra=(), env_extra=""):
    html = tmp_path / "r.html"
    html.write_text("<p>hello</p>", encoding="utf-8")
    env = tmp_path / "test.env"
    env.write_text("GMAIL_USER=sender@example.com\nGMAIL_APP_PASSWORD=fake-test-secret\n"
                   f"REPORT_RECIPIENTS=a@example.com,b@example.com\n{env_extra}", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["send_mail.py", str(html), "--subject", "subj", "--env", str(env), *extra])


@pytest.mark.parametrize("mode,code,outcome", [("success", 0, "sent"), ("partial", 4, "partial"),
                                             ("unknown", 5, "unknown"), ("auth", 2, "failed")])
def test_cli_structured_outcome_and_no_address_or_secret_output(tmp_path, monkeypatch, capsys, smtp, mode, code, outcome):
    if mode == "partial":
        smtp.result = {"b@example.com": (550, b"b@example.com fake-test-secret")}
    elif mode == "unknown":
        smtp.result = OSError("b@example.com fake-test-secret")
    elif mode == "auth":
        smtp.login_error = smtplib.SMTPAuthenticationError(535, b"sender@example.com fake-test-secret")
    cli_files(tmp_path, monkeypatch, ["--state-dir", str(tmp_path), "--state-key", "daily"])
    assert send_mail.main() == code
    captured = capsys.readouterr()
    assert json.loads(captured.out)["outcome"] == outcome
    assert "@example.com" not in captured.out + captured.err
    assert "fake-test-secret" not in captured.out + captured.err


def test_cli_rejects_missing_ledger_before_connect(tmp_path, monkeypatch, smtp):
    cli_files(tmp_path, monkeypatch)
    assert send_mail.main() == 1
    assert smtp.calls == []


def test_cli_dry_run_has_no_ledger_or_network(tmp_path, monkeypatch, smtp, capsys):
    cli_files(tmp_path, monkeypatch, ["--dry-run"])
    assert send_mail.main() == 0
    assert json.loads(capsys.readouterr().out) == {"outcome": "dry_run", "counts": {"recipients": 2}}
    assert not (tmp_path / "send_state.json").exists()
    assert smtp.calls == []


def test_concurrent_same_delivery_submits_once(tmp_path, smtp):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: deliver(tmp_path), range(2)))
    assert sorted(outcomes) == ["sent", "skipped_existing"]
    assert smtp.calls.count("connect") == 1


def test_resolve_smtp_routes_precedence_and_modes(monkeypatch):
    monkeypatch.setattr(send_mail, "_load_macos_system_proxy_url", lambda: "http://127.0.0.1:7897")

    # Default auto uses macOS system proxy when no env proxy is set, with direct fallback
    assert resolve_smtp_routes({}, {}) == [("proxy", "http://127.0.0.1:7897"), ("direct", None)]

    # Explicit SMTP_PROXY in .env beats generic HTTPS_PROXY in process env
    assert resolve_smtp_routes(
        {"SMTP_PROXY": "socks5h://127.0.0.1:1080"},
        {"HTTPS_PROXY": "http://127.0.0.1:8888"},
    ) == [("proxy", "socks5h://127.0.0.1:1080"), ("direct", None)]

    # Process env SMTP_TRANSPORT=direct overrides .env and ignores proxies
    assert resolve_smtp_routes(
        {"SMTP_TRANSPORT": "proxy", "SMTP_PROXY": "http://127.0.0.1:7897"},
        {"SMTP_TRANSPORT": "direct", "HTTPS_PROXY": "http://127.0.0.1:7897"},
    ) == [("direct", None)]

    # proxy mode returns proxy only (no direct fallback)
    assert resolve_smtp_routes({"SMTP_TRANSPORT": "proxy"}, {}) == [("proxy", "http://127.0.0.1:7897")]

    # proxy mode fails fast when no proxy is configured
    monkeypatch.setattr(send_mail, "_load_macos_system_proxy_url", lambda: None)
    with pytest.raises(ProxyConfigError, match="SMTP_TRANSPORT=proxy"):
        resolve_smtp_routes({"SMTP_TRANSPORT": "proxy"}, {})

    # auto mode without any proxy falls back to direct only
    assert resolve_smtp_routes({}, {}) == [("direct", None)]


def test_resolve_smtp_routes_rejects_bad_config_without_leaking_secrets(monkeypatch):
    monkeypatch.setattr(send_mail, "_load_macos_system_proxy_url", lambda: None)
    with pytest.raises(ProxyConfigError) as exc_info:
        resolve_smtp_routes({"SMTP_TRANSPORT": "secret-bad-mode"}, {})
    assert "secret-bad-mode" not in str(exc_info.value)

    with pytest.raises(ProxyConfigError) as exc_info2:
        resolve_smtp_routes({"SMTP_PROXY": "ftp://proxy-user:proxy-secret@127.0.0.1:7897"}, {})
    assert "proxy-user" not in str(exc_info2.value)
    assert "proxy-secret" not in str(exc_info2.value)

    # https:// proxy scheme is rejected explicitly (no broken TLS-over-TLS wrap)
    with pytest.raises(ProxyConfigError, match="unsupported SMTP proxy scheme"):
        resolve_smtp_routes({"SMTP_PROXY": "https://127.0.0.1:7897"}, {})

    # SOCKS5 RFC 1929 requires both username and password to be 1-255 bytes when credentials are provided
    with pytest.raises(ProxyConfigError, match="SOCKS5 proxy credentials"):
        resolve_smtp_routes({"SMTP_PROXY": "socks5h://onlyuser@127.0.0.1:7897"}, {})
    with pytest.raises(ProxyConfigError, match="SOCKS5 proxy credentials"):
        resolve_smtp_routes({"SMTP_PROXY": f"socks5h://{'u' * 256}:pass@127.0.0.1:7897"}, {})


def test_load_macos_system_proxy_parses_scutil_output(monkeypatch):
    monkeypatch.setattr(send_mail.sys, "platform", "darwin")
    sample = (
        "<dictionary> {\n"
        "  HTTPSEnable : 1\n"
        "  HTTPSPort : 7897\n"
        "  HTTPSProxy : 127.0.0.1\n"
        "  __SCOPED__ : <dictionary> {\n"
        "    en0 : <dictionary> {\n"
        "      HTTPSEnable : 1\n"
        "      HTTPSPort : 9999\n"
        "      HTTPSProxy : 10.99.99.99\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    monkeypatch.setattr(
        send_mail.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(["scutil", "--proxy"], 0, stdout=sample, stderr=""),
    )
    assert send_mail._load_macos_system_proxy_url() == "http://127.0.0.1:7897"

    socks_only = (
        "<dictionary> {\n"
        "  SOCKSEnable : 1\n"
        "  SOCKSPort : 7897\n"
        "  SOCKSProxy : ::1\n"
        "}\n"
    )
    monkeypatch.setattr(
        send_mail.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(["scutil", "--proxy"], 0, stdout=socks_only, stderr=""),
    )
    assert send_mail._load_macos_system_proxy_url() == "socks5h://[::1]:7897"


def test_auto_proxy_falls_back_to_direct_before_submission(tmp_path, smtp):
    smtp.connects = [smtplib.SMTPServerDisconnected("proxy closed before 220"), None]
    sleeps = []
    routes = [("proxy", "http://127.0.0.1:7897"), ("direct", None)]
    assert deliver(tmp_path, routes=routes, sleep=sleeps.append) == "sent"
    # Immediate fallback within the same round without sleeping
    assert sleeps == []
    assert smtp.calls[0] == ("connect", "http://127.0.0.1:7897")
    assert smtp.calls[1] == "connect"
    attempt = load_send_state(tmp_path)["deliveries"]["daily"]["attempts"][-1]
    assert attempt["transport"] == "direct"
    assert attempt["stage"] == "accepted"
    assert attempt["transport_errors"] == [
        {"transport": "proxy", "stage": "connect", "exception_type": "SMTPServerDisconnected"}
    ]


def test_auto_proxy_all_routes_fail_records_sanitized_transport_errors(tmp_path, smtp):
    smtp.connects = [ConnectionRefusedError("proxy down"), TimeoutError("direct timed out")] * 3
    sleeps = []
    routes = [("proxy", "http://user:topsecret@127.0.0.1:7897"), ("direct", None)]
    assert deliver(tmp_path, routes=routes, sleep=sleeps.append) == "not_submitted"
    assert sleeps == [5, 20]
    raw_state = (tmp_path / "send_state.json").read_text(encoding="utf-8")
    assert "topsecret" not in raw_state
    assert "127.0.0.1" not in raw_state
    attempt = json.loads(raw_state)["deliveries"]["daily"]["attempts"][-1]
    assert attempt["error"] == "connection_failed"
    assert attempt["transport"] == "direct"
    assert attempt["stage"] == "connect"
    assert attempt["exception_type"] == "TimeoutError"
    assert attempt["transport_errors"] == [
        {"transport": "proxy", "stage": "connect", "exception_type": "ConnectionRefusedError"},
        {"transport": "direct", "stage": "connect", "exception_type": "TimeoutError"},
    ]


def test_data_timeout_on_proxy_never_falls_back_to_direct(tmp_path, smtp):
    smtp.result = TimeoutError("DATA reply lost")
    routes = [("proxy", "http://127.0.0.1:7897"), ("direct", None)]
    assert deliver(tmp_path, routes=routes) == "unknown"
    connects = [c for c in smtp.calls if c == "connect" or (isinstance(c, tuple) and c[0] == "connect")]
    assert connects == [("connect", "http://127.0.0.1:7897")]
    attempt = load_send_state(tmp_path)["deliveries"]["daily"]["attempts"][-1]
    assert attempt["stage"] == "data"
    assert attempt["transport"] == "proxy"
    assert attempt["exception_type"] == "TimeoutError"


def test_auth_failure_on_proxy_never_falls_back_to_direct(tmp_path, smtp):
    smtp.login_error = smtplib.SMTPAuthenticationError(535, b"bad credentials")
    routes = [("proxy", "http://127.0.0.1:7897"), ("direct", None)]
    assert deliver(tmp_path, routes=routes) == "not_submitted"
    connects = [c for c in smtp.calls if c == "connect" or (isinstance(c, tuple) and c[0] == "connect")]
    assert connects == [("connect", "http://127.0.0.1:7897")]
    attempt = load_send_state(tmp_path)["deliveries"]["daily"]["attempts"][-1]
    assert attempt["error"] == "authentication_failed"
    assert attempt["stage"] == "auth"
    assert attempt["transport"] == "proxy"


def test_cli_rejects_bad_proxy_config_before_touching_ledger(tmp_path, monkeypatch, capsys, smtp):
    cli_files(
        tmp_path,
        monkeypatch,
        ["--state-dir", str(tmp_path), "--state-key", "daily"],
        env_extra="SMTP_PROXY=http://u:my-proxy-secret@:notaport\n",
    )
    assert send_mail.main() == 1
    captured = capsys.readouterr()
    assert "my-proxy-secret" not in captured.out + captured.err
    assert not (tmp_path / "send_state.json").exists()
    assert smtp.calls == []


def test_http_connect_tunnel_wire_protocol_and_no_overread():
    received = {}

    def server_fn(srv: socket.socket):
        conn, _ = srv.accept()
        with conn:
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(4096)
            received["req"] = req.decode("ascii")
            # Send 200 headers plus immediate tunnel payload in one write to verify zero over-read
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\nPAYLOAD")

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    t = threading.Thread(target=server_fn, args=(srv,), daemon=True)
    t.start()
    try:
        sock = send_mail._open_proxy_tunnel(
            f"http://alice:p%40ss@127.0.0.1:{port}",
            "smtp.gmail.com",
            465,
            timeout=3,
            source_address=None,
        )
        try:
            assert sock.recv(7) == b"PAYLOAD"
        finally:
            sock.close()
    finally:
        t.join(timeout=2)
        srv.close()

    expected_auth = base64.b64encode(b"alice:p@ss").decode("ascii")
    assert received["req"].startswith("CONNECT smtp.gmail.com:465 HTTP/1.1\r\n")
    assert f"Proxy-Authorization: Basic {expected_auth}\r\n" in received["req"]


def test_http_connect_tunnel_rejects_non_200():
    def server_fn(srv: socket.socket):
        conn, _ = srv.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    t = threading.Thread(target=server_fn, args=(srv,), daemon=True)
    t.start()
    try:
        with pytest.raises(OSError, match="CONNECT rejected"):
            send_mail._open_proxy_tunnel(
                f"http://127.0.0.1:{port}",
                "smtp.gmail.com",
                465,
                timeout=3,
                source_address=None,
            )
    finally:
        t.join(timeout=2)
        srv.close()


def test_socks5_tunnel_wire_protocol_uses_remote_domain_resolution():
    captured = {}

    def server_fn(srv: socket.socket):
        conn, _ = srv.accept()
        with conn:
            greeting = conn.recv(16)
            captured["greeting"] = greeting
            conn.sendall(b"\x05\x02")
            auth = conn.recv(64)
            captured["auth"] = auth
            conn.sendall(b"\x01\x00")
            req = conn.recv(128)
            captured["req"] = req
            # Reply succeeded with IPv4 bound address 0.0.0.0:0 + immediate tunnel payload
            conn.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00OK!")

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    t = threading.Thread(target=server_fn, args=(srv,), daemon=True)
    t.start()
    try:
        sock = send_mail._open_proxy_tunnel(
            f"socks5h://u:p%21@127.0.0.1:{port}",
            "smtp.gmail.com",
            465,
            timeout=3,
            source_address=None,
        )
        try:
            assert sock.recv(3) == b"OK!"
        finally:
            sock.close()
    finally:
        t.join(timeout=2)
        srv.close()

    assert captured["greeting"] == b"\x05\x02\x00\x02"
    assert captured["auth"] == b"\x01\x01u\x02p!"
    host = b"smtp.gmail.com"
    assert captured["req"] == bytes([0x05, 0x01, 0x00, 0x03, len(host)]) + host + (465).to_bytes(2, "big")


def test_proxy_smtp_ssl_tracks_tls_stage_and_closes_raw_socket_on_wrap_error(monkeypatch):
    closed = {"flag": False}

    class DummyRawSocket:
        def close(self):
            closed["flag"] = True

    class FailingContext:
        def wrap_socket(self, _sock, *, server_hostname):
            assert server_hostname == "smtp.gmail.com"
            raise ssl.SSLError("tls failed")

    monkeypatch.setattr(send_mail, "_open_proxy_tunnel", lambda *_a, **_kw: DummyRawSocket())
    stage_box = ["connect"]
    with pytest.raises(ssl.SSLError):
        send_mail.ProxySMTP_SSL(
            "smtp.gmail.com",
            465,
            timeout=5,
            context=FailingContext(),
            proxy_url="http://127.0.0.1:7897",
            stage_box=stage_box,
        )
    assert stage_box == ["tls"]
    assert closed["flag"] is True


def test_proxy_auth_rejection_never_falls_back_or_retries(tmp_path, monkeypatch, capsys, smtp):
    smtp.connects = [ProxyAuthenticationError("HTTP proxy authentication required")]
    cli_files(
        tmp_path,
        monkeypatch,
        ["--state-dir", str(tmp_path), "--state-key", "daily"],
        env_extra="SMTP_PROXY=http://127.0.0.1:7897\n",
    )
    assert send_mail.main() == 2
    assert json.loads(capsys.readouterr().out)["outcome"] == "failed"
    connects = [c for c in smtp.calls if c == "connect" or (isinstance(c, tuple) and c[0] == "connect")]
    assert connects == [("connect", "http://127.0.0.1:7897")]
    attempt = load_send_state(tmp_path)["deliveries"]["daily"]["attempts"][-1]
    assert attempt["error"] == "proxy_authentication_failed"
    assert attempt["transport"] == "proxy"
    assert attempt["exception_type"] == "ProxyAuthenticationError"


def test_http_connect_407_and_2xx_and_total_deadline():
    import time

    def run_fake_proxy(handler):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        t = threading.Thread(target=handler, args=(srv,), daemon=True)
        t.start()
        return srv, port, t

    # 1. HTTP 407 raises ProxyAuthenticationError
    def h407(srv):
        conn, _ = srv.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")

    srv, port, t = run_fake_proxy(h407)
    try:
        with pytest.raises(ProxyAuthenticationError):
            send_mail._open_proxy_tunnel(f"http://127.0.0.1:{port}", "smtp.gmail.com", 465, timeout=3, source_address=None)
    finally:
        t.join(timeout=2)
        srv.close()

    # 2. HTTP 1xx interim followed by 201 (RFC 9110) succeeds; non-ASCII status raises OSError not ValueError
    def h201(srv):
        conn, _ = srv.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 103 Early Hints\r\n\r\nHTTP/1.1 201 Created\r\n\r\nGO")

    srv, port, t = run_fake_proxy(h201)
    try:
        sock = send_mail._open_proxy_tunnel(f"http://127.0.0.1:{port}", "smtp.gmail.com", 465, timeout=3, source_address=None)
        try:
            assert sock.recv(2) == b"GO"
        finally:
            sock.close()
    finally:
        t.join(timeout=2)
        srv.close()

    def hnonascii(srv):
        conn, _ = srv.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 \xb200 Weird\r\n\r\n")

    srv, port, t = run_fake_proxy(hnonascii)
    try:
        with pytest.raises(OSError, match="CONNECT rejected"):
            send_mail._open_proxy_tunnel(f"http://127.0.0.1:{port}", "smtp.gmail.com", 465, timeout=3, source_address=None)
    finally:
        t.join(timeout=2)
        srv.close()

    # 3. Slow drip 1 byte every 50ms must respect total 0.15s handshake deadline
    def hslow(srv):
        conn, _ = srv.accept()
        with conn:
            conn.recv(4096)
            for b in b"HTTP/1.1 200 Connection established\r\n\r\n":
                try:
                    conn.sendall(bytes([b]))
                except OSError:
                    break
                time.sleep(0.05)

    srv, port, t = run_fake_proxy(hslow)
    t0 = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            send_mail._open_proxy_tunnel(f"http://127.0.0.1:{port}", "smtp.gmail.com", 465, timeout=0.15, source_address=None)
        assert time.monotonic() - t0 < 0.8
    finally:
        t.join(timeout=2)
        srv.close()


def test_socks5_auth_failure_raises_proxy_authentication_error():
    def run_auth_reply(reply_bytes: bytes):
        def server_fn(srv):
            conn, _ = srv.accept()
            with conn:
                conn.recv(16)
                conn.sendall(b"\x05\x02")
                conn.recv(64)
                conn.sendall(reply_bytes)

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        t = threading.Thread(target=server_fn, args=(srv,), daemon=True)
        t.start()
        return srv, port, t

    srv, port, t = run_auth_reply(b"\x01\x01")
    try:
        with pytest.raises(ProxyAuthenticationError):
            send_mail._open_proxy_tunnel(
                f"socks5h://u:p@127.0.0.1:{port}",
                "smtp.gmail.com",
                465,
                timeout=3,
                source_address=None,
            )
    finally:
        t.join(timeout=2)
        srv.close()

    # Invalid RFC 1929 auth version is a protocol OSError, not explicit credential rejection
    srv, port, t = run_auth_reply(b"\x02\x00")
    try:
        with pytest.raises(OSError, match="invalid SOCKS5 auth response"):
            send_mail._open_proxy_tunnel(
                f"socks5h://u:p@127.0.0.1:{port}",
                "smtp.gmail.com",
                465,
                timeout=3,
                source_address=None,
            )
    finally:
        t.join(timeout=2)
        srv.close()


def test_dry_run_skips_proxy_resolution_and_system_proxy_probe(tmp_path, monkeypatch, capsys, smtp):
    def fail_scutil():
        raise AssertionError("scutil should not be called in dry-run")

    monkeypatch.setattr(send_mail, "_load_macos_system_proxy_url", fail_scutil)
    cli_files(tmp_path, monkeypatch, ["--dry-run"], env_extra="SMTP_PROXY=invalid://bad\n")
    assert send_mail.main() == 0
    assert json.loads(capsys.readouterr().out) == {"outcome": "dry_run", "counts": {"recipients": 2}}
