#!/usr/bin/env python3
"""Send HTML through a durable per-recipient SMTP ledger."""
from __future__ import annotations

import argparse
import base64
from collections.abc import Mapping, Sequence
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
import json
import os
from pathlib import Path
import smtplib
import socket
import ssl
import subprocess
import sys
import time
from urllib.parse import unquote, urlparse

from dotenv import dotenv_values
from send_state import DeliveryAttempt, SendStateError, delivery_attempt

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
SMTP_TIMEOUT = 20
# Only failures before send_message can be retried or fall back automatically.
RETRY_DELAYS = (5, 20)
_VALID_TRANSPORTS = {"auto", "proxy", "direct"}
_SUPPORTED_PROXY_SCHEMES = {"http", "socks5", "socks5h"}
_GENERIC_PROXY_KEYS = (
    "ALL_PROXY",
    "all_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
)


class ProxyConfigError(ValueError):
    """Fixed-text proxy configuration error; never includes credentials or raw URLs."""


class ProxyAuthenticationError(Exception):
    """Explicit proxy authentication rejection (HTTP 407 or SOCKS5 auth failure)."""


def _split_addrs(raw: str) -> list[str]:
    return list(dict.fromkeys(a.strip() for a in raw.replace(";", ",").split(",") if a.strip()))


def _format_proxy_host(host: str) -> str:
    if ":" in host and not (host.startswith("[") and host.endswith("]")):
        return f"[{host}]"
    return host


def _load_macos_system_proxy_url() -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        result = subprocess.run(
            ["scutil", "--proxy"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None

    # Parse only top-level keys inside the root <dictionary> { ... } block so
    # nested __SCOPED__ per-interface overrides cannot clobber the global proxy.
    values: dict[str, str] = {}
    depth = 0
    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if depth == 1 and " : " in line and not line.endswith("{"):
            key, value = line.split(" : ", 1)
            values[key.strip()] = value.strip()
        depth += line.count("{") - line.count("}")

    for enabled_key, host_key, port_key, scheme in (
        ("HTTPSEnable", "HTTPSProxy", "HTTPSPort", "http"),
        ("HTTPEnable", "HTTPProxy", "HTTPPort", "http"),
        ("SOCKSEnable", "SOCKSProxy", "SOCKSPort", "socks5h"),
    ):
        if values.get(enabled_key) == "1" and values.get(host_key) and values.get(port_key):
            return f"{scheme}://{_format_proxy_host(values[host_key])}:{values[port_key]}"
    return None


def _parse_proxy_url(proxy_url: str) -> tuple[str, str, int, str | None, str | None]:
    try:
        parsed = urlparse(proxy_url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ProxyConfigError("invalid SMTP proxy URL") from None
    if scheme not in _SUPPORTED_PROXY_SCHEMES:
        raise ProxyConfigError("unsupported SMTP proxy scheme; expected http, socks5, or socks5h")
    if not host or port is None or not (1 <= port <= 65535):
        raise ProxyConfigError("invalid SMTP proxy URL")
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    if scheme in {"socks5", "socks5h"} and (username is not None or password is not None):
        user_bytes = (username or "").encode("utf-8")
        pass_bytes = (password or "").encode("utf-8")
        if not (1 <= len(user_bytes) <= 255) or not (1 <= len(pass_bytes) <= 255):
            raise ProxyConfigError("invalid SOCKS5 proxy credentials; username and password must be 1-255 bytes")
    return scheme, host, port, username, password


def _lookup_setting(key: str, env: Mapping[str, str], environ: Mapping[str, str]) -> str:
    for source in (environ, env):
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def resolve_smtp_routes(
    env: Mapping[str, str],
    environ: Mapping[str, str] | None = None,
) -> list[tuple[str, str | None]]:
    """Resolve ordered SMTP routes from process env, .env, and macOS system proxy."""
    proc_env = os.environ if environ is None else environ
    transport = (_lookup_setting("SMTP_TRANSPORT", env, proc_env) or "auto").lower()
    if transport not in _VALID_TRANSPORTS:
        raise ProxyConfigError("invalid SMTP_TRANSPORT; expected auto, proxy, or direct")
    if transport == "direct":
        return [("direct", None)]

    proxy_url = _lookup_setting("SMTP_PROXY", env, proc_env) or None
    if proxy_url is None:
        for source in (proc_env, env):
            for key in _GENERIC_PROXY_KEYS:
                value = source.get(key)
                if isinstance(value, str) and value.strip():
                    proxy_url = value.strip()
                    break
            if proxy_url is not None:
                break
    if proxy_url is None:
        proxy_url = _load_macos_system_proxy_url()

    if proxy_url is not None:
        _parse_proxy_url(proxy_url)
    elif transport == "proxy":
        raise ProxyConfigError("SMTP_TRANSPORT=proxy requires SMTP_PROXY, proxy env, or macOS system proxy")

    if transport == "proxy":
        return [("proxy", proxy_url)]
    if proxy_url is not None:
        return [("proxy", proxy_url), ("direct", None)]
    return [("direct", None)]


def _apply_deadline(sock: socket.socket, deadline: float | None) -> None:
    if deadline is None:
        return
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("proxy handshake timed out")
    sock.settimeout(remaining)


def _recv_http_headers(sock: socket.socket, *, deadline: float | None, limit: int = 65536) -> bytes:
    """Read byte-by-byte until CRLFCRLF under a total deadline so payload is never over-read."""
    buf = bytearray()
    while len(buf) < limit:
        _apply_deadline(sock, deadline)
        chunk = sock.recv(1)
        if not chunk:
            break
        buf.extend(chunk)
        if buf.endswith(b"\r\n\r\n"):
            return bytes(buf)
    raise OSError("incomplete HTTP proxy CONNECT response")


def _read_exact(sock: socket.socket, size: int, *, deadline: float | None) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        _apply_deadline(sock, deadline)
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise OSError("SOCKS5 proxy closed connection during handshake")
        buf.extend(chunk)
    return bytes(buf)


def _open_http_proxy_tunnel(
    proxy_host: str,
    proxy_port: int,
    *,
    target_host: str,
    target_port: int,
    timeout: float | None,
    source_address: tuple[str, int] | None,
    username: str | None,
    password: str | None,
) -> socket.socket:
    if any(c in target_host for c in ("\r", "\n", " ", "\t")):
        raise ValueError("invalid SMTP target host")
    deadline = (time.monotonic() + timeout) if timeout is not None else None
    sock = socket.create_connection(
        (proxy_host, proxy_port),
        timeout=timeout,
        source_address=source_address,
    )
    try:
        headers = [
            f"CONNECT {target_host}:{target_port} HTTP/1.1",
            f"Host: {target_host}:{target_port}",
            "Proxy-Connection: Keep-Alive",
        ]
        if username is not None or password is not None:
            raw = f"{username or ''}:{password or ''}".encode("utf-8")
            token = base64.b64encode(raw).decode("ascii")
            headers.append(f"Proxy-Authorization: Basic {token}")
        _apply_deadline(sock, deadline)
        sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
        status_code: int | None = None
        for _ in range(5):
            response = _recv_http_headers(sock, deadline=deadline)
            status_line = response.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
            parts = status_line.split(None, 2)
            if (
                len(parts) < 2
                or not parts[0].startswith("HTTP/")
                or len(parts[1]) != 3
                or not (parts[1].isascii() and parts[1].isdigit())
            ):
                raise OSError("HTTP proxy CONNECT rejected")
            status_code = int(parts[1])
            if 100 <= status_code < 200:
                continue
            break
        if status_code is None or 100 <= status_code < 200:
            raise OSError("HTTP proxy CONNECT rejected")
        if status_code == 407:
            raise ProxyAuthenticationError("HTTP proxy authentication required")
        if not (200 <= status_code < 300):
            raise OSError("HTTP proxy CONNECT rejected")
        sock.settimeout(timeout)
        return sock
    except BaseException:
        sock.close()
        raise


def _open_socks5_tunnel(
    proxy_host: str,
    proxy_port: int,
    *,
    target_host: str,
    target_port: int,
    timeout: float | None,
    source_address: tuple[str, int] | None,
    username: str | None,
    password: str | None,
) -> socket.socket:
    host_bytes = target_host.encode("idna")
    if len(host_bytes) > 255:
        raise ValueError("SMTP target host exceeds SOCKS5 limit")
    has_auth = username is not None or password is not None
    user_bytes = (username or "").encode("utf-8")
    pass_bytes = (password or "").encode("utf-8")

    deadline = (time.monotonic() + timeout) if timeout is not None else None
    sock = socket.create_connection(
        (proxy_host, proxy_port),
        timeout=timeout,
        source_address=source_address,
    )
    try:
        methods = [0x00, 0x02] if has_auth else [0x00]
        _apply_deadline(sock, deadline)
        sock.sendall(bytes([0x05, len(methods), *methods]))
        version, method = _read_exact(sock, 2, deadline=deadline)
        if version != 0x05:
            raise OSError("invalid SOCKS5 greeting response")
        if method == 0xFF:
            raise ProxyAuthenticationError("SOCKS5 proxy rejected authentication methods")
        if method not in methods:
            raise OSError("SOCKS5 proxy selected unsupported authentication method")

        if method == 0x02:
            _apply_deadline(sock, deadline)
            sock.sendall(bytes([0x01, len(user_bytes)]) + user_bytes + bytes([len(pass_bytes)]) + pass_bytes)
            auth_version, auth_status = _read_exact(sock, 2, deadline=deadline)
            if auth_version != 0x01:
                raise OSError("invalid SOCKS5 auth response")
            if auth_status != 0x00:
                raise ProxyAuthenticationError("SOCKS5 proxy authentication failed")

        # Always send domain ATYP=0x03 so DNS resolution happens on the proxy exit.
        _apply_deadline(sock, deadline)
        sock.sendall(
            bytes([0x05, 0x01, 0x00, 0x03, len(host_bytes)])
            + host_bytes
            + target_port.to_bytes(2, "big")
        )
        reply = _read_exact(sock, 4, deadline=deadline)
        if reply[0] != 0x05 or reply[1] != 0x00:
            raise OSError(f"SOCKS5 proxy connect failed with code {reply[1]}")
        atyp = reply[3]
        if atyp == 0x01:
            _read_exact(sock, 4 + 2, deadline=deadline)
        elif atyp == 0x03:
            length = _read_exact(sock, 1, deadline=deadline)[0]
            _read_exact(sock, length + 2, deadline=deadline)
        elif atyp == 0x04:
            _read_exact(sock, 16 + 2, deadline=deadline)
        else:
            raise OSError(f"unsupported SOCKS5 address type {atyp}")
        sock.settimeout(timeout)
        return sock
    except BaseException:
        sock.close()
        raise


def _open_proxy_tunnel(
    proxy_url: str,
    target_host: str,
    target_port: int,
    *,
    timeout: float | None,
    source_address: tuple[str, int] | None,
) -> socket.socket:
    scheme, proxy_host, proxy_port, username, password = _parse_proxy_url(proxy_url)
    if scheme == "http":
        return _open_http_proxy_tunnel(
            proxy_host,
            proxy_port,
            target_host=target_host,
            target_port=target_port,
            timeout=timeout,
            source_address=source_address,
            username=username,
            password=password,
        )
    return _open_socks5_tunnel(
        proxy_host,
        proxy_port,
        target_host=target_host,
        target_port=target_port,
        timeout=timeout,
        source_address=source_address,
        username=username,
        password=password,
    )


class ProxySMTP_SSL(smtplib.SMTP_SSL):
    """SMTP_SSL that connects through an HTTP CONNECT or SOCKS5 proxy tunnel."""

    def __init__(
        self,
        host: str = "",
        port: int = 0,
        local_hostname: str | None = None,
        *,
        timeout: float = socket._GLOBAL_DEFAULT_TIMEOUT,
        source_address: tuple[str, int] | None = None,
        context: ssl.SSLContext | None = None,
        proxy_url: str,
        stage_box: list[str] | None = None,
    ) -> None:
        self._proxy_url = proxy_url
        self._stage_box = stage_box if stage_box is not None else ["connect"]
        super().__init__(
            host=host,
            port=port,
            local_hostname=local_hostname,
            timeout=timeout,
            source_address=source_address,
            context=context,
        )

    def connect(self, host: str = "localhost", port: int = 0, source_address: tuple[str, int] | None = None):
        self._host = host
        return super().connect(host, port, source_address)

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        self._stage_box[0] = "connect"
        raw_socket = _open_proxy_tunnel(
            self._proxy_url,
            host,
            port,
            timeout=timeout,
            source_address=self.source_address,
        )
        self._stage_box[0] = "tls"
        try:
            wrapped = self.context.wrap_socket(raw_socket, server_hostname=self._host)
        except BaseException:
            raw_socket.close()
            raise
        self._stage_box[0] = "banner"
        return wrapped


def _open_smtp(
    host: str,
    port: int,
    *,
    context: ssl.SSLContext,
    timeout: float,
    proxy_url: str | None,
    stage_box: list[str],
):
    if proxy_url is not None:
        return ProxySMTP_SSL(
            host,
            port,
            context=context,
            timeout=timeout,
            proxy_url=proxy_url,
            stage_box=stage_box,
        )
    stage_box[0] = "connect"
    try:
        return smtplib.SMTP_SSL(host, port, context=context, timeout=timeout)
    except ssl.SSLError:
        stage_box[0] = "tls"
        raise
    except smtplib.SMTPException:
        stage_box[0] = "banner"
        raise


def build_message(sender: str, recipients: list[str], subject: str, html_body: str,
                  *, message_id: str | None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr(("AI Report", sender))
    if len(recipients) == 1:
        msg["To"] = recipients[0]
    else:
        msg["To"] = formataddr(("AI Report", sender))
        msg["Bcc"] = ", ".join(recipients)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = message_id or make_msgid(domain="reports.local")
    msg.set_content("This email contains an HTML report. Please use an HTML-capable client.")
    msg.add_alternative(html_body, subtype="html")
    return msg


def _close(smtp) -> None:
    # QUIT is connection cleanup. A failure here cannot undo a confirmed DATA reply.
    try:
        smtp.quit()
    except (smtplib.SMTPException, OSError):
        pass
    finally:
        try:
            smtp.close()
        except (smtplib.SMTPException, OSError):
            pass


def send(msg: EmailMessage, sender: str, password: str, *, delivery: DeliveryAttempt,
         retry_delays: tuple[int, ...] = RETRY_DELAYS, sleep=time.sleep,
         routes: Sequence[tuple[str, str | None]] = (("direct", None),),
         timeout: float = SMTP_TIMEOUT) -> str:
    """Persist the SMTP result before cleanup; return the aggregate delivery state."""
    if not routes:
        raise ValueError("at least one SMTP route is required")

    def finish(status: str, retries: int, error: str | None, codes: dict[str, int], *,
               stage: str | None = None, transport: str | None = None,
               exception_type: str | None = None,
               transport_errors: list[dict[str, str]] | None = None) -> str:
        delivery.record_result({address: status for address in delivery.recipients},
                               retries=retries, error=error, smtp_codes=codes,
                               stage=stage, transport=transport,
                               exception_type=exception_type,
                               transport_errors=transport_errors)
        return delivery.entry["status"]

    for attempt in range(len(retry_delays) + 1):
        smtp = None
        active_transport: str | None = None
        round_errors: list[dict[str, str]] = []
        try:
            for transport, proxy_url in routes:
                stage_box = ["connect"]
                try:
                    smtp = _open_smtp(
                        SMTP_HOST,
                        SMTP_PORT,
                        context=ssl.create_default_context(),
                        timeout=timeout,
                        proxy_url=proxy_url,
                        stage_box=stage_box,
                    )
                    stage_box[0] = "auth"
                    smtp.login(sender, password)
                    active_transport = transport
                    break
                except ProxyAuthenticationError as exc:
                    return finish(
                        "not_submitted",
                        attempt,
                        "proxy_authentication_failed",
                        {},
                        stage=stage_box[0],
                        transport=transport,
                        exception_type=type(exc).__name__,
                        transport_errors=round_errors or None,
                    )
                except smtplib.SMTPAuthenticationError as exc:
                    return finish(
                        "not_submitted",
                        attempt,
                        "authentication_failed",
                        {},
                        stage="auth",
                        transport=transport,
                        exception_type=type(exc).__name__,
                        transport_errors=round_errors or None,
                    )
                except (smtplib.SMTPException, OSError) as exc:
                    if smtp is not None:
                        _close(smtp)
                        smtp = None
                    round_errors.append({
                        "transport": transport,
                        "stage": stage_box[0],
                        "exception_type": type(exc).__name__,
                    })
                    continue

            if smtp is None:
                if attempt == len(retry_delays):
                    last = round_errors[-1]
                    return finish(
                        "not_submitted",
                        attempt,
                        "connection_failed",
                        {},
                        stage=last["stage"],
                        transport=last["transport"],
                        exception_type=last["exception_type"],
                        transport_errors=round_errors,
                    )
                sleep(retry_delays[attempt])
                continue

            # This durable write is deliberately outside the transport exception
            # handler: a disk failure is never a known SMTP rejection.
            delivery.submitting(transport=active_transport)
            try:
                refused = smtp.send_message(msg, from_addr=sender, to_addrs=delivery.recipients)
            except smtplib.SMTPRecipientsRefused as exc:
                codes = {address: value[0] for address, value in exc.recipients.items()
                         if address in delivery.recipients}
                return finish("refused", attempt, "recipients_refused", codes,
                              stage="data", transport=active_transport,
                              exception_type=type(exc).__name__,
                              transport_errors=round_errors or None)
            except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError, smtplib.SMTPNotSupportedError) as exc:
                return finish("not_submitted", attempt, "smtp_rejected", {},
                              stage="data", transport=active_transport,
                              exception_type=type(exc).__name__,
                              transport_errors=round_errors or None)
            except (smtplib.SMTPException, OSError) as exc:
                # The server may have accepted DATA before the connection vanished.
                return finish("unknown", attempt, "submission_result_unknown", {},
                              stage="data", transport=active_transport,
                              exception_type=type(exc).__name__,
                              transport_errors=round_errors or None)
            if not isinstance(refused, dict) or not set(refused) <= set(delivery.recipients):
                return finish("unknown", attempt, "invalid_submission_result", {},
                              stage="data", transport=active_transport,
                              transport_errors=round_errors or None)
            statuses = {address: "refused" if address in refused else "accepted"
                        for address in delivery.recipients}
            delivery.record_result(statuses, retries=attempt,
                                   error="recipients_refused" if refused else None,
                                   smtp_codes={address: value[0] for address, value in refused.items()},
                                   stage="accepted" if not refused else "data",
                                   transport=active_transport,
                                   transport_errors=round_errors or None)
            return delivery.entry["status"]
        finally:
            if smtp is not None:
                _close(smtp)
    raise AssertionError("unreachable")


def _print_result(outcome: str, counts: dict[str, int]) -> None:
    print(json.dumps({"outcome": outcome, "counts": counts}, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description="Send a rendered HTML report via Gmail SMTP.")
    parser.add_argument("html_path", type=Path)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--env", type=Path, default=Path(".env"))
    parser.add_argument("--to", help="Override recipients (comma-separated).")
    parser.add_argument("--state-dir", type=Path, help="Cache directory containing send_state.json.")
    parser.add_argument("--state-key", help="Stable delivery key: daily or weekly.")
    parser.add_argument("--dry-run", action="store_true", help="Build without contacting SMTP or writing send state.")
    args = parser.parse_args()
    if not args.dry_run and (args.state_dir is None or not args.state_key):
        print("--state-dir and --state-key are required for delivery", file=sys.stderr)
        return 1
    if not args.env.exists():
        print("env file not found", file=sys.stderr)
        return 1
    env = {k: v for k, v in dotenv_values(args.env).items() if v is not None}
    sender, password = env.get("GMAIL_USER"), env.get("GMAIL_APP_PASSWORD")
    if not sender or not password:
        print("GMAIL_USER / GMAIL_APP_PASSWORD missing in .env", file=sys.stderr)
        return 1
    recipients = _split_addrs(args.to or env.get("REPORT_RECIPIENTS") or env.get("RECIPIENT_EMAIL") or "")
    if not recipients:
        print("no recipients configured", file=sys.stderr)
        return 1
    try:
        html_bytes = args.html_path.read_bytes()
        html_body = html_bytes.decode("utf-8")
    except (OSError, UnicodeError):
        print("failed to read HTML", file=sys.stderr)
        return 1
    if args.dry_run:
        build_message(sender, recipients, args.subject, html_body, message_id=None)
        _print_result("dry_run", {"recipients": len(recipients)})
        return 0
    try:
        routes = resolve_smtp_routes(env)
    except ProxyConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        with delivery_attempt(args.state_dir, args.state_key, args.subject, html_bytes, sender, recipients) as delivery:
            if delivery is None:
                _print_result("skipped_existing", {})
                return 0
            msg = build_message(sender, delivery.recipients, args.subject, html_body, message_id=delivery.message_id)
            status = send(msg, sender, password, delivery=delivery, routes=routes)
            counts = {value: list(delivery.entry["recipients"].values()).count(value)
                      for value in ("accepted", "refused", "unknown", "not_submitted")}
            _print_result("failed" if status == "not_submitted" else status, counts)
            last_error = delivery.entry["attempts"][-1].get("error")
            if status == "not_submitted" and last_error in {"authentication_failed", "proxy_authentication_failed"}:
                return 2
            return {"sent": 0, "partial": 4, "unknown": 5, "not_submitted": 3}[status]
    except SendStateError as exc:
        # These are our fixed messages, never SMTP exceptions containing addresses.
        print(str(exc), file=sys.stderr)
        _print_result("blocked", {})
        return 5
    except OSError:
        print("delivery state could not be persisted; inspect the existing receipt before retrying", file=sys.stderr)
        _print_result("unknown", {})
        return 5


if __name__ == "__main__":
    sys.exit(main())
