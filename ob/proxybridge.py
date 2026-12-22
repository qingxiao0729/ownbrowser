"""本地代理桥接：给 Chrome 一个不带认证的本地代理，由它替上游代理完成认证。

支持两类上游代理：
  1) http / https：本地暴露 HTTP 代理，转发 CONNECT / 明文 HTTP 并附加 Proxy-Authorization: Basic
  2) socks5 / socks5h：本地暴露无认证 SOCKS5（RFC 1928），连接上游后完成 RFC 1929 账密认证再原样转发 CONNECT（保留域名 ATYP 防止本地 DNS 泄漏）
"""

from __future__ import annotations

import base64
import socket
import threading
from urllib.parse import unquote, urlparse


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("连接提前关闭")
        buf += chunk
    return buf


class ProxyBridge:
    def __init__(self, upstream_url: str, host: str = "127.0.0.1", port: int = 0, timeout: float = 20.0):
        u = urlparse(upstream_url)
        scheme = (u.scheme or "").lower()
        if scheme not in ("http", "https", "socks5", "socks5h"):
            raise ValueError(f"桥接不支持该上游代理协议: {u.scheme!r}")
        if not u.hostname or not u.port:
            raise ValueError("上游代理地址/端口无效")
        self.scheme = scheme
        self.is_socks5 = scheme in ("socks5", "socks5h")
        self.upstream_host = u.hostname
        self.upstream_port = int(u.port)
        self.username = unquote(u.username) if u.username else ""
        self.password = unquote(u.password) if u.password else ""
        self.auth_header: str | None = None
        if not self.is_socks5 and (self.username or self.password):
            raw = f"{self.username}:{self.password}".encode("utf-8")
            self.auth_header = "Basic " + base64.b64encode(raw).decode("ascii")
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ---------- 生命周期 ----------
    def start(self) -> "ProxyBridge":
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(64)
        self.port = srv.getsockname()[1]
        srv.settimeout(1.0)
        self._sock = srv
        self._thread = threading.Thread(target=self._accept_loop, name="ob-proxy-bridge", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
        self._sock = None

    @property
    def local_url(self) -> str:
        proto = "socks5" if self.is_socks5 else "http"
        return f"{proto}://{self.host}:{self.port}"

    # ---------- 接受连接 ----------
    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                client, _addr = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            target = self._handle_socks5 if self.is_socks5 else self._handle_http
            threading.Thread(target=target, args=(client,), daemon=True).start()

    # ---------- HTTP 上游 ----------
    def _handle_http(self, client: socket.socket) -> None:
        upstream = None
        try:
            client.settimeout(self.timeout)
            data = b""
            while b"\r\n\r\n" not in data and len(data) < 65536:
                chunk = client.recv(4096)
                if not chunk:
                    return
                data += chunk
            if not data:
                return
            head, _, rest = data.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            if not lines:
                return
            parts = lines[0].split(" ")
            if len(parts) < 3:
                return
            method, target = parts[0], parts[1]

            upstream = socket.create_connection((self.upstream_host, self.upstream_port), timeout=self.timeout)

            if method.upper() == "CONNECT":
                out = [f"CONNECT {target} HTTP/1.1", f"Host: {target}"]
                if self.auth_header:
                    out.append(f"Proxy-Authorization: {self.auth_header}")
                upstream.sendall(("\r\n".join(out) + "\r\n\r\n").encode("latin-1"))

                up_resp = b""
                while b"\r\n\r\n" not in up_resp and len(up_resp) < 65536:
                    chunk = upstream.recv(4096)
                    if not chunk:
                        break
                    up_resp += chunk
                if b" 200 " not in up_resp.split(b"\r\n", 1)[0]:
                    client.sendall(up_resp)
                    return
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
                self._relay(client, upstream)
            else:
                if self.auth_header and not any(l.lower().startswith("proxy-authorization:") for l in lines[1:]):
                    lines.insert(1, f"Proxy-Authorization: {self.auth_header}")
                out_head = "\r\n".join(lines) + "\r\n\r\n"
                upstream.sendall(out_head.encode("latin-1") + rest)
                self._relay(client, upstream)
        except Exception:
            pass
        finally:
            self._close_pair(client, upstream)

    # ---------- SOCKS5 上游（RFC 1928 + RFC 1929） ----------
    @staticmethod
    def _read_socks5_addr(sock: socket.socket) -> tuple[int, bytes]:
        atyp = _recv_exact(sock, 1)[0]
        if atyp == 0x01:
            addr_raw = _recv_exact(sock, 4)
        elif atyp == 0x03:
            alen = _recv_exact(sock, 1)[0]
            addr_raw = bytes([alen]) + _recv_exact(sock, alen)
        elif atyp == 0x04:
            addr_raw = _recv_exact(sock, 16)
        else:
            raise ValueError(f"不支持的 SOCKS5 ATYP: {atyp}")
        port_raw = _recv_exact(sock, 2)
        return atyp, addr_raw + port_raw

    def _handle_socks5(self, client: socket.socket) -> None:
        upstream = None
        try:
            client.settimeout(self.timeout)
            # 1) 本地握手：接受客户端，回复无需认证 (0x00)
            hdr = _recv_exact(client, 2)
            if hdr[0] != 0x05:
                return
            _recv_exact(client, hdr[1])
            client.sendall(b"\x05\x00")

            # 2) 读取客户端请求（仅转发 CONNECT，ATYP 原样保留以防 DNS 泄漏）
            req_hdr = _recv_exact(client, 3)
            if req_hdr[0] != 0x05 or req_hdr[1] != 0x01:
                client.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            atyp, addr_and_port = self._read_socks5_addr(client)

            # 3) 连接上游 SOCKS5 并完成 RFC 1929 用户名/密码认证
            upstream = socket.create_connection((self.upstream_host, self.upstream_port), timeout=self.timeout)
            upstream.settimeout(self.timeout)
            use_auth = bool(self.username or self.password)
            if use_auth:
                upstream.sendall(b"\x05\x01\x02")
            else:
                upstream.sendall(b"\x05\x01\x00")
            sel = _recv_exact(upstream, 2)
            if sel[0] != 0x05:
                client.sendall(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            if sel[1] == 0x02:
                ub = self.username.encode("utf-8")[:255]
                pb = self.password.encode("utf-8")[:255]
                upstream.sendall(bytes([0x01, len(ub)]) + ub + bytes([len(pb)]) + pb)
                auth_resp = _recv_exact(upstream, 2)
                if len(auth_resp) < 2 or auth_resp[1] != 0x00:
                    client.sendall(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
                    return
            elif sel[1] != 0x00:
                client.sendall(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
                return

            # 4) 原样转发 CONNECT 给上游
            upstream.sendall(bytes([0x05, 0x01, 0x00, atyp]) + addr_and_port)
            up_hdr = _recv_exact(upstream, 3)
            up_atyp, up_rest = self._read_socks5_addr(upstream)
            client.sendall(up_hdr + bytes([up_atyp]) + up_rest)
            if up_hdr[0] != 0x05 or up_hdr[1] != 0x00:
                return

            self._relay(client, upstream)
        except Exception:
            pass
        finally:
            self._close_pair(client, upstream)

    @staticmethod
    def _close_pair(client: socket.socket | None, upstream: socket.socket | None) -> None:
        for s in (client, upstream):
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass

    @staticmethod
    def _relay(a: socket.socket, b: socket.socket, timeout: float = 300.0) -> None:
        a.settimeout(timeout)
        b.settimeout(timeout)

        def pump(src: socket.socket, dst: socket.socket) -> None:
            try:
                while True:
                    data = src.recv(65536)
                    if not data:
                        break
                    dst.sendall(data)
            except Exception:
                pass
            finally:
                try:
                    if dst.fileno() >= 0:
                        dst.shutdown(socket.SHUT_WR)
                except Exception:
                    pass

        t1 = threading.Thread(target=pump, args=(a, b), daemon=True)
        t1.start()
        pump(b, a)
        t1.join(timeout=5)
