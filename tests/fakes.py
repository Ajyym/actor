"""خوادم وهمية على 127.0.0.1. أي اتصال لبرا الجهاز يفشل."""
import json
import re
import socket
import socketserver
import threading
import urllib.parse
from email import message_from_bytes, policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_connect = socket.socket.connect


def _local_only(sock, address):
    if sock.family != socket.AF_UNIX and address[0] not in ("127.0.0.1", "localhost"):
        raise AssertionError("الاختبار حاول يتصل برا: %r" % (address,))
    return _connect(sock, address)


def no_internet():
    socket.socket.connect = _local_only


class _TCP(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True


class Fake:
    def __init__(self, test, handler):
        self.server = _TCP(("127.0.0.1", 0), handler)
        self.server.fake = self
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)


class SMTP(Fake):
    """mode: ok, auth, rcpt550, rcpt450, data550, drop (يستلم ويقطع قبل ما يأكد)"""

    def __init__(self, test):
        self.mode, self.messages, self.envelopes, self.after = "ok", [], [], None
        super().__init__(test, _SMTPHandler)


class _SMTPHandler(socketserver.StreamRequestHandler):
    def say(self, text):
        self.wfile.write(text.encode() + b"\r\n")

    def handle(self):
        fake, rcpt = self.server.fake, []
        self.say("220 fake")
        for raw in self.rfile:
            line = raw.decode("utf-8", "replace").strip()
            verb = line.split(" ")[0].upper()
            if verb == "EHLO":
                self.say("250-fake\r\n250 AUTH PLAIN")
            elif verb == "AUTH":
                self.say("535 bad" if fake.mode == "auth" else "235 ok")
            elif verb == "RCPT" and fake.mode.startswith("rcpt"):
                self.say(fake.mode[4:] + " no")
            elif verb == "RCPT":
                rcpt.append(re.search("<(.*)>", line).group(1))
                self.say("250 ok")
            elif verb == "DATA":
                self.say("354 go")
                body = b""
                while not body.endswith(b"\r\n.\r\n"):
                    body += self.rfile.readline()
                if fake.mode == "data550":
                    self.say("550 rejected")
                    continue
                fake.messages.append(message_from_bytes(body[:-3], policy=policy.default))
                fake.envelopes.append(rcpt)
                if fake.after:
                    fake.after()
                if fake.mode == "drop":
                    return
                self.say("250 queued")
            elif verb == "QUIT":
                self.say("221 bye")
                return
            else:
                self.say("250 ok")


class IMAP(Fake):
    def __init__(self, test):
        self.folders = {"INBOX": [], "[Gmail]/All Mail": [], "[Gmail]/Spam": []}
        self.commands, self.gmail, self.bodies_read = [], True, 0
        super().__init__(test, _IMAPHandler)

    def add(self, sender, body="", subject="Re: hi", folder="[Gmail]/All Mail", ctype="text/plain", **headers):
        head = {"From": sender, "Subject": subject, "Date": "Sun, 11 Jan 2026 12:00:00 +0000",
                "Content-Type": ctype + "; charset=utf-8", "Content-Transfer-Encoding": "8bit"}
        head.update({k.replace("_", "-"): v for k, v in headers.items()})
        raw = "".join("%s: %s\r\n" % kv for kv in head.items()) + "\r\n" + body.replace("\n", "\r\n")
        self.folders[folder].append(raw.encode())


class _IMAPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        fake, box = self.server.fake, []
        say = lambda text: self.wfile.write((text if isinstance(text, bytes) else text.encode()) + b"\r\n")
        say("* OK fake")
        for raw in self.rfile:
            tag, _, rest = raw.decode().strip().partition(" ")
            verb = rest.split(" ")[0].upper()
            fake.commands.append(rest if verb != "LOGIN" else "LOGIN")
            if verb == "CAPABILITY":
                say("* CAPABILITY IMAP4REV1")
            elif verb == "LIST":
                say('* LIST (\\HasNoChildren) "/" "INBOX"')
                if fake.gmail:
                    say('* LIST (\\All \\HasNoChildren) "/" "[Gmail]/All Mail"')
                    say('* LIST (\\HasNoChildren \\Junk) "/" "[Gmail]/Spam"')
            elif verb in ("EXAMINE", "SELECT"):
                box = fake.folders[rest.split(" ", 1)[1].strip('"')]
                say("* %d EXISTS" % len(box))
            elif rest.upper().startswith("UID SEARCH"):
                say("* SEARCH " + " ".join(str(i + 1) for i in range(len(box))))
            elif rest.upper().startswith("UID FETCH"):
                headers = "HEADER.FIELDS" in rest
                for uid in rest.split(" ")[2].split(","):
                    data = box[int(uid) - 1]
                    data = data.split(b"\r\n\r\n")[0] + b"\r\n\r\n" if headers else data
                    fake.bodies_read += not headers
                    say(b"* %s FETCH (UID %s BODY[] {%d}\r\n" % (uid.encode(), uid.encode(), len(data)) + data + b")")
            elif verb == "LOGOUT":
                say("* BYE")
            say(tag + " OK done")
            if verb == "LOGOUT":
                return


class OSM:
    def __init__(self, test):
        fake = self
        self.places, self.elements, self.status, self.extra = [], [], 200, {}
        self.queries, self.agents = [], []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, data):
                fake.agents.append(self.headers["User-Agent"])
                body = json.dumps(data).encode()
                self.send_response(fake.status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                fake.queries.append(dict(urllib.parse.parse_qsl(self.path.split("?")[1])))
                self.reply(fake.places)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                fake.queries.append(urllib.parse.parse_qs(body)["data"][0])
                self.reply(dict({"elements": [{"tags": t} for t in fake.elements]}, **fake.extra))
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d/" % server.server_port
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        test.addCleanup(server.server_close)
        test.addCleanup(server.shutdown)
