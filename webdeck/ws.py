"""Minimal RFC 6455 WebSocket server and client, stdlib only.

Why hand-rolled: the whole point of this project is `git clone && python3 -m
webdeck` with no pip install. The subset implemented is what the Stream Deck
plugin protocol needs: text frames, fragmentation, ping/pong, close.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import socketserver
import ssl
import struct
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA

MAX_FRAME = 8 * 1024 * 1024


class WSError(Exception):
    pass


# ---------------------------------------------------------------------------
# framing
# ---------------------------------------------------------------------------

def encode_frame(payload: bytes, opcode: int = OP_TEXT, mask: bool = False,
                fin: bool = True) -> bytes:
    header = bytearray()
    header.append((0x80 if fin else 0) | opcode)
    length = len(payload)
    mask_bit = 0x80 if mask else 0
    if length < 126:
        header.append(mask_bit | length)
    elif length < (1 << 16):
        header.append(mask_bit | 126)
        header += struct.pack("!H", length)
    else:
        header.append(mask_bit | 127)
        header += struct.pack("!Q", length)
    if not mask:
        return bytes(header) + payload
    key = os.urandom(4)
    masked = bytearray(payload)
    for i in range(len(masked)):
        masked[i] ^= key[i & 3]
    return bytes(header) + key + bytes(masked)


def read_exact(sock, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise WSError("connection closed while reading")
        buf += chunk
    return bytes(buf)


def read_frame(sock):
    """Returns (opcode, payload, fin). Handles masking and 16/64-bit lengths."""
    b1, b2 = read_exact(sock, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", read_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", read_exact(sock, 8))[0]
    if length > MAX_FRAME:
        raise WSError(f"frame too large: {length}")
    key = read_exact(sock, 4) if masked else None
    payload = read_exact(sock, length) if length else b""
    if key:
        payload = bytes(payload[i] ^ key[i & 3] for i in range(len(payload)))
    return opcode, payload, fin


def accept_key(client_key: str) -> str:
    return base64.b64encode(hashlib.sha1((client_key + GUID).encode()).digest()).decode()


# ---------------------------------------------------------------------------
# connection wrapper
# ---------------------------------------------------------------------------

class Connection:
    """One open WebSocket peer. Thread-safe send()."""

    def __init__(self, sock, server_side: bool = True, addr=None, pending: bytes = b"",
                 meta=None):
        self.sock = sock
        self.server_side = server_side
        self.addr = addr
        # bytes that arrived in the same packet as the HTTP handshake and must
        # be parsed as frames before reading the socket again
        self._pending = pending
        self._send_lock = threading.Lock()
        self.closed = False
        self.meta = dict(meta or {})   # free-form: who is on the other end

    def send_text(self, text: str) -> None:
        self.send_bytes(text.encode("utf-8"), OP_TEXT)

    def send_json(self, obj) -> None:
        self.send_text(json.dumps(obj))

    def send_bytes(self, payload: bytes, opcode: int = OP_BINARY) -> None:
        if self.closed:
            return
        frame = encode_frame(payload, opcode, mask=not self.server_side)
        with self._send_lock:
            try:
                self.sock.sendall(frame)
            except OSError:
                self.closed = True
                raise

    def ping(self, data: bytes = b"") -> None:
        self.send_bytes(data, OP_PING)

    def close(self, code: int = 1000) -> None:
        if self.closed:
            return
        try:
            self.send_bytes(struct.pack("!H", code), OP_CLOSE)
        except Exception:
            pass
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def _reader(self):
        parent = self

        class _Reader:
            def recv(self, n):
                if parent._pending:
                    out, parent._pending = parent._pending[:n], parent._pending[n:]
                    return out
                return parent.sock.recv(n)

        return _Reader()

    # -- receive loop ----------------------------------------------------
    def serve(self, on_message, on_close=None) -> None:
        """Read frames until the peer goes away. Calls on_message(conn, text)."""
        reader = self._reader()
        buf = bytearray()
        buf_opcode = None
        try:
            while not self.closed:
                opcode, payload, fin = read_frame(reader)
                if opcode == OP_PING:
                    self.send_bytes(payload, OP_PONG)
                    continue
                if opcode == OP_PONG:
                    continue
                if opcode == OP_CLOSE:
                    break
                if opcode == OP_TEXT:
                    if fin:
                        on_message(self, payload.decode("utf-8", "replace"))
                        continue
                    buf_opcode = OP_TEXT
                    buf = bytearray(payload)
                    continue
                # continuation
                buf += payload
                if fin:
                    if buf_opcode == OP_TEXT:
                        on_message(self, buf.decode("utf-8", "replace"))
                    buf = bytearray()
                    buf_opcode = None
        except (WSError, OSError, ConnectionError):
            pass
        finally:
            self.closed = True
            if on_close:
                try:
                    on_close(self)
                except Exception:
                    pass
            try:
                self.sock.close()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# server
# ---------------------------------------------------------------------------

class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        srv = self.server
        try:
            self.request.settimeout(5)
            raw = b""
            while b"\r\n\r\n" not in raw:
                chunk = self.request.recv(4096)
                if not chunk:
                    return
                raw += chunk
                if len(raw) > 65536:
                    return
            head, _, _rest = raw.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if not srv.path_filter(lines[0] if lines else ""):
                self.request.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                return

            key = headers.get("sec-websocket-key")
            if not key:
                self.request.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                return

            self.request.settimeout(None)
            response = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept_key(key)}\r\n\r\n"
            )
            self.request.sendall(response.encode())

            request_line = lines[0] if lines else ""
            path = request_line.split(" ")[1] if " " in request_line else "/"
            conn = Connection(self.request, server_side=True,
                              addr=self.client_address, pending=_rest,
                              meta={"path": path, "headers": headers,
                                    "request_line": request_line})
            srv.on_connection(conn)
        except (OSError, WSError):
            return


class WSServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, host, port, on_connection, path_filter=None):
        self.on_connection = on_connection
        self.path_filter = path_filter or (lambda first_line: True)
        super().__init__((host, port), _Handler)

    def address(self):
        return self.server_address

    def shutdown_request(self, request):
        """The Connection object owns the socket and closes it itself.

        Without this, socketserver closes the socket as soon as the handler
        returns, which kills long-lived WebSocket connections.
        """
        pass


# ---------------------------------------------------------------------------
# client (used for OBS websocket)
# ---------------------------------------------------------------------------

class WSClient:
    def __init__(self, url: str, timeout: float = 5.0):
        self.url = url
        self.timeout = timeout
        self.conn: Connection | None = None
        self._buf: list[str] = []
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self.on_message = None
        self.on_close = None

    def connect(self) -> None:
        from urllib.parse import urlparse
        u = urlparse(self.url)
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "wss" else 80)
        path = u.path or "/"
        sock = socket.create_connection((host, port), timeout=self.timeout)
        if u.scheme == "wss":
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(sock, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode())
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = sock.recv(4096)
            if not chunk:
                raise WSError("handshake failed")
            raw += chunk
        head = raw.split(b"\r\n\r\n")[0].decode("latin-1")
        if "101" not in head.split("\r\n")[0]:
            raise WSError(f"handshake refused: {head.splitlines()[0]}")
        sock.settimeout(None)
        _, _, trailing = raw.partition(b"\r\n\r\n")
        self.conn = Connection(sock, server_side=False, pending=trailing)
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        assert self.conn
        self.conn.serve(self._dispatch, self._closed)

    def _dispatch(self, conn, text):
        if self.on_message:
            try:
                self.on_message(text)
            except Exception:
                pass

    def _closed(self, conn):
        if self.on_close:
            try:
                self.on_close()
            except Exception:
                pass

    def send_json(self, obj):
        if not self.conn:
            raise WSError("not connected")
        self.conn.send_json(obj)

    def send_text(self, text):
        if not self.conn:
            raise WSError("not connected")
        self.conn.send_text(text)

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None
