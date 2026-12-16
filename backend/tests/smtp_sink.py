"""A tiny SMTP sink for tests.

The old fixtures used `smtpd` and `asyncore`, both of which Python 3.12 removed: the suite could not even
be collected there. This uses only `socketserver` and speaks just enough SMTP for a delivery
(EHLO/HELO, AUTH, MAIL, RCPT, DATA, RSET, NOOP, QUIT) so the test proves the real client path.
"""
from __future__ import annotations

import socketserver
import threading


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.wfile.write(b"220 localhost ESMTP sink\r\n")
        in_data = False
        buffer: list[bytes] = []
        while True:
            line = self.rfile.readline()
            if not line:
                return
            if in_data:
                if line in (b".\r\n", b".\n"):
                    in_data = False
                    self.server.messages.append(b"".join(buffer))
                    buffer = []
                    self.wfile.write(b"250 2.0.0 OK queued\r\n")
                else:
                    buffer.append(line[1:] if line.startswith(b"..") else line)
                continue
            command = line.decode("utf-8", "replace").strip()
            verb = command.split(" ", 1)[0].upper()
            if verb == "EHLO":
                self.wfile.write(b"250-localhost\r\n250-SIZE 10485760\r\n250 AUTH PLAIN LOGIN XOAUTH2\r\n")
            elif verb in ("HELO", "RSET", "NOOP", "MAIL", "RCPT"):
                self.wfile.write(b"250 2.0.0 OK\r\n")
            elif verb == "AUTH":
                self.wfile.write(b"235 2.7.0 Authentication successful\r\n")
            elif verb == "DATA":
                in_data = True
                self.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
            elif verb == "QUIT":
                self.wfile.write(b"221 2.0.0 Bye\r\n")
                return
            else:
                self.wfile.write(b"250 2.0.0 OK\r\n")


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address):  # noqa: ANN001
        super().__init__(address, _Handler)
        self.messages: list[bytes] = []


class SmtpSink:
    """`with SmtpSink() as sink:` gives `sink.host`, `sink.port` and `sink.messages`."""

    def __init__(self) -> None:
        self.server = _Server(("127.0.0.1", 0))
        self.host, self.port = self.server.socket.getsockname()[:2]
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True)

    @property
    def messages(self) -> list[bytes]:
        return self.server.messages

    def __enter__(self) -> SmtpSink:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:  # noqa: ANN002
        self.server.shutdown()
        self.server.server_close()
