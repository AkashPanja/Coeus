"""Failure emails, against a stand-in mail server on this machine."""
import socketserver
import threading

import pytest

from coeus import notify
from coeus import settings_store as ss


class FakeSMTP(socketserver.StreamRequestHandler):
    def handle(self):
        def say(line):
            self.wfile.write(line.encode() + b"\r\n")
        say("220 test")
        while line := self.rfile.readline().decode().strip():
            verb = line.split()[0].upper()
            if verb == "EHLO":
                say("250 test")
            elif verb == "DATA":
                say("354 go on")
                body = b""
                while not body.endswith(b"\r\n.\r\n"):
                    body += self.rfile.readline()
                self.server.mails.append(body.decode())
                say("250 ok")
            elif verb == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")


@pytest.fixture
def server():
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeSMTP) as srv:
        srv.mails = []
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        yield srv
        srv.shutdown()


def configure(db, port):
    for k, v in {"host": "127.0.0.1", "port": port, "security": "none", "to": "owner@example.test",
                 "from": "coeus@example.test"}.items():
        ss.set_(db, f"mail.{k}", v)
    db.commit()


def test_one_mail_per_problem_until_solved(db, settings, server):
    assert notify.problem(settings, "x", "Upload failed", "why") is False  # not set up: no crash
    configure(db, server.server_address[1])
    assert notify.problem(settings, "x", "Upload failed", "why") is True
    assert notify.problem(settings, "x", "Upload failed", "why") is False
    assert notify.problem(settings, "y", "Another", "why") is True
    notify.solved("x")
    assert notify.problem(settings, "x", "Upload failed", "why") is True
    assert len(server.mails) == 3
    assert "Subject: Coeus: Upload failed" in server.mails[0]
    assert "To: owner@example.test" in server.mails[0]


def test_unreachable_mail_server_never_breaks_the_backup(db, settings):
    configure(db, 1)
    assert notify.problem(settings, "x", "Upload failed", "why") is False
