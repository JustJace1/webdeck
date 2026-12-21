"""WebSocket layer tests: framing, handshake, server/client roundtrip."""

import os
import socket as _socket
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from webdeck import ws                                          # noqa: E402


class TestFraming(unittest.TestCase):
    def roundtrip(self, payload, opcode=ws.OP_TEXT, mask=False):
        frame = ws.encode_frame(payload, opcode, mask=mask)
        a, b = _socket.socketpair()
        try:
            a.sendall(frame)
            return ws.read_frame(b)
        finally:
            a.close()
            b.close()

    def test_short_text(self):
        self.assertEqual(self.roundtrip(b"hello"), (ws.OP_TEXT, b"hello", True))

    def test_medium_payload_16_bit_length(self):
        blob = b"x" * 300
        self.assertEqual(self.roundtrip(blob)[1], blob)

    def test_large_payload_64_bit_length(self):
        blob = b"y" * 70000
        self.assertEqual(self.roundtrip(blob)[1], blob)

    def test_masked_client_frame_is_unmasked(self):
        self.assertEqual(self.roundtrip(b"secret", mask=True)[1], b"secret")

    def test_accept_key_matches_rfc_example(self):
        self.assertEqual(ws.accept_key("dGhlIHNhbXBsZSBub25jZQ=="),
                         "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_oversized_frame_rejected(self):
        a, b = _socket.socketpair()
        try:
            a.sendall(bytes([0x81, 127]) + (9 * 1024 * 1024).to_bytes(8, "big"))
            with self.assertRaises(ws.WSError):
                ws.read_frame(b)
        finally:
            a.close()
            b.close()


class EchoServer:
    """Small harness: WSServer that echoes '<prefix>' + message to every client."""

    def __init__(self, prefix="echo:"):
        self.prefix = prefix
        self.messages = []
        self.closed = threading.Event()
        self._server = ws.WSServer("127.0.0.1", 0, self._on_conn)
        self.port = self._server.address()[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def _on_conn(self, conn):
        threading.Thread(target=conn.serve, args=(self._on_msg, self._on_close),
                         daemon=True).start()

    def _on_msg(self, conn, text):
        self.messages.append(text)
        conn.send_text(self.prefix + text)

    def _on_close(self, conn):
        self.closed.set()

    def client(self):
        c = ws.WSClient(f"ws://127.0.0.1:{self.port}/")
        c.connect()
        return c

    def stop(self):
        self._server.shutdown()
        self._server.server_close()


class TestServerClient(unittest.TestCase):
    def setUp(self):
        self.echo = EchoServer()
        self.addCleanup(self.echo.stop)

    def test_roundtrip_text(self):
        got = []
        c = self.echo.client()
        c.on_message = got.append
        c.send_text("ping")
        deadline = time.time() + 3
        while not got and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.echo.messages, ["ping"])
        self.assertEqual(got, ["echo:ping"])
        c.close()

    def test_json_payload(self):
        got = []
        c = self.echo.client()
        c.on_message = got.append
        c.send_json({"event": "registerPlugin", "uuid": "abc"})
        deadline = time.time() + 3
        while not got and time.time() < deadline:
            time.sleep(0.02)
        self.assertIn('"uuid": "abc"', got[0])

    def test_large_message(self):
        got = []
        c = self.echo.client()
        c.on_message = got.append
        blob = "z" * 200000
        c.send_text(blob)
        deadline = time.time() + 5
        while not got and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(got[0]), len(blob) + len("echo:"))

    def test_fragmented_message_is_joined(self):
        got = []
        c = self.echo.client()
        c.on_message = got.append
        sock = c.conn.sock
        first = ws.encode_frame(b"ab", ws.OP_TEXT, mask=True)
        first = bytes([first[0] & 0x7F]) + first[1:]        # clear FIN
        sock.sendall(first)
        sock.sendall(ws.encode_frame(b"cd", ws.OP_CONT, mask=True))
        deadline = time.time() + 3
        while not got and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.echo.messages, ["abcd"])
        self.assertEqual(got, ["echo:abcd"])

    def test_close_is_detected(self):
        c = self.echo.client()
        c.close()
        self.assertTrue(self.echo.closed.wait(3))


if __name__ == "__main__":
    unittest.main(verbosity=2)
