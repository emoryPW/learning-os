"""A fake local listener that squats on a port, for the identity-check tests (LO-RT-2). Plain helper: no tests here.

It speaks raw sockets (not http.server) so that it records EVERY byte a client sends, whatever the method, and can
answer with things a real HTTP server never would. One connection = one recorded request; every reply closes the
connection, so a client cannot get a second request in on the same socket.
"""

from __future__ import annotations

import socket
import threading

JSON_HEAD = (
    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n"
)

MODES = ("no_proof", "null_proof", "wrong_proof", "echo_challenge", "garbage", "html", "error", "silent")


class Squatter:
    def __init__(self, mode: str) -> None:
        assert mode in MODES, mode
        self.mode = mode
        self.requests: list[bytes] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._held: list[socket.socket] = []
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port: int = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def __enter__(self) -> Squatter:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        for held in self._held:
            held.close()
        self._sock.close()

    # ------------------------------------------------------------------ what it saw

    @property
    def text(self) -> str:
        """Everything received, decoded for substring checks."""
        return b"\n".join(self.requests).decode("latin-1")

    def request_lines(self) -> list[str]:
        return [r.split(b"\r\n", 1)[0].decode("latin-1") for r in self.requests]

    def header_names(self) -> set[str]:
        names: set[str] = set()
        for raw in self.requests:
            head = raw.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")[1:]
            names.update(line.split(":", 1)[0].strip().lower() for line in head if ":" in line)
        return names

    def challenge(self) -> str:
        """The `challenge` query value of the single recorded GET."""
        (line,) = self.request_lines()
        target = line.split(" ")[1]
        return target.split("challenge=", 1)[1].split("&", 1)[0]

    # ------------------------------------------------------------------ server side

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _read_request(self, conn: socket.socket) -> bytes:
        conn.settimeout(1.0)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    return data
                data += chunk
            head, _, body = data.partition(b"\r\n\r\n")
            length = 0
            for line in head.split(b"\r\n")[1:]:
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1].strip() or 0)
            while len(body) < length:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
                body += chunk
        except OSError:
            pass
        return data

    def _body_for(self, raw: bytes) -> bytes | None:
        line = raw.split(b"\r\n", 1)[0].decode("latin-1")
        target = line.split(" ")[1] if line.count(" ") >= 2 else ""
        challenge = target.split("challenge=", 1)[1].split("&", 1)[0] if "challenge=" in target else ""
        if self.mode == "no_proof":
            return b'{"status":"ok","version":"0.1.0"}'
        if self.mode == "null_proof":
            return b'{"status":"ok","version":"0.1.0","proof":null}'
        if self.mode == "wrong_proof":
            return b'{"status":"ok","version":"0.1.0","proof":"' + b"A" * 43 + b'"}'
        if self.mode == "echo_challenge":
            return (
                b'{"status":"ok","version":"0.1.0","proof":"' + challenge.encode("ascii", "replace") + b'"}'
            )
        return None

    def _serve(self, conn: socket.socket) -> None:
        raw = self._read_request(conn)
        if raw:
            with self._lock:
                self.requests.append(raw)
        try:
            if self.mode == "silent":
                self._held.append(conn)  # accepted, read, never answered: the client's timeout has to end it
                return
            if self.mode == "garbage":
                conn.sendall(b"\x00\x01this is not http\r\n")
            elif self.mode == "html":
                body = b"<html><body>hello</body></html>"
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: %d\r\n\r\n"
                    % len(body)
                    + body
                )
            elif self.mode == "error":
                body = b"boom"
                conn.sendall(
                    b"HTTP/1.1 500 Internal Server Error\r\nConnection: close\r\nContent-Length: %d\r\n\r\n"
                    % len(body)
                    + body
                )
            else:
                body = self._body_for(raw) or b"{}"
                conn.sendall(JSON_HEAD % len(body) + body)
        except OSError:
            pass
        finally:
            if self.mode != "silent":
                conn.close()
