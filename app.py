#!/usr/bin/env python3
"""لوحة طلبات الفيديو. تشتغل على هالجهاز فقط: python3 app.py"""
import argparse
import hmac
import json
import re
import secrets
import sys
import traceback
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import common
import orders
from common import Conflict, UserError

HOST = "127.0.0.1"
WEB = Path(__file__).resolve().parent / "web"
TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2"}
MAX_BODY = 64 * 1024
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, db_path=None, config_path=None, today=date.today):
        self.db_path, self.config_path, self.today = db_path, config_path, today
        self.csrf = secrets.token_urlsafe(32)
        self.trash = {}     # آخر المحذوفات، للتراجع
        super().__init__((HOST, port), Handler)
        self.hosts = {"%s:%d" % (h, self.server_port) for h in (HOST, "localhost")}


class Handler(BaseHTTPRequestHandler):
    server_version = "dashboard"
    sys_version = ""
    timeout = 30

    def log_message(self, *args):
        pass

    def send(self, status, body, ctype="application/json; charset=utf-8", cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        for key, value in (("Content-Type", ctype), ("Content-Length", str(len(body))),
                           ("Cache-Control", cache), ("Content-Security-Policy", CSP),
                           ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")):
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def run(self, action):
        # فحص Host يمنع موقع خارجي من الوصول للوحة عن طريق DNS rebinding
        if self.headers.get("Host") not in self.server.hosts:
            return self.send(403, {"error": "مرفوض"})
        try:
            action()
        except Conflict as e:
            self.send(409, {"error": str(e)})
        except UserError as e:
            self.send(400, {"error": str(e)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            self.send(500, {"error": "صار خطأ. التفاصيل بشاشة التشغيل."})

    def do_GET(self):
        self.run(self.get)

    def do_POST(self):
        self.run(self.post)

    def get(self):
        path = self.path.split("?")[0]
        if path == "/":
            page = (WEB / "index.html").read_text(encoding="utf-8").replace("__CSRF__", self.server.csrf)
            return self.send(200, page.encode(), "text/html; charset=utf-8")
        if path == "/api/orders":
            return self.send_dashboard()
        if path == "/api/settings":
            return self.send(200, common.load_config(self.server.config_path))
        match = re.fullmatch(r"/web/((?:fonts/)?[a-z0-9-]+(\.css|\.js|\.woff2))", path)
        if match and (WEB / match.group(1)).is_file():
            cache = "max-age=86400" if match.group(2) == ".woff2" else "no-cache"
            return self.send(200, (WEB / match.group(1)).read_bytes(), TYPES[match.group(2)], cache)
        self.send(404, {"error": "مو موجود"})

    def body(self):
        origin = self.headers.get("Origin")
        token = self.headers.get("X-CSRF-Token", "")
        if ((origin and origin not in {"http://" + h for h in self.server.hosts})
                or not hmac.compare_digest(token.encode(), self.server.csrf.encode())):
            return self.reject(403, "انتهت الجلسة. حدّث الصفحة.")
        if self.headers.get_content_type() != "application/json":
            return self.reject(415, "نوع الطلب غلط")
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY:
            return self.reject(413, "النص طويل")
        try:
            data = json.loads(self.rfile.read(int(length)) or b"{}")
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return self.reject(400, "بيانات غلط")
        return data

    def reject(self, status, message):
        self.close_connection = True
        self.send(status, {"error": message})

    def post(self):
        data = self.body()
        if data is None:
            return
        if self.path == "/api/settings":
            return self.send(200, common.save_config(data, self.server.config_path))
        match = re.fullmatch(r"/api/orders(?:/(\d{1,12})/(edit|advance|revision|back|delete|restore))?", self.path)
        if not match:
            return self.send(404, {"error": "مو موجود"})
        order_id, action = int(match.group(1) or 0), match.group(2)
        today = self.server.today()
        db = common.connect(self.server.db_path)
        try:
            if action is None:
                orders.create(db, data, today)
            elif action == "edit":
                orders.edit(db, order_id, data)
            elif action == "advance":
                orders.advance(db, order_id, data.get("step"), today)
            elif action == "revision":
                orders.ask_revision(db, order_id, today)
            elif action == "back":
                orders.step_back(db, order_id)
            elif action == "delete":
                self.server.trash[order_id] = orders.delete(db, order_id)
            elif action == "restore":
                row = self.server.trash.pop(order_id, None)
                if row is None:
                    raise UserError("ما نقدر نرجع هالطلب")
                orders.restore(db, row)
        finally:
            db.close()
        self.send_dashboard()

    def send_dashboard(self):
        db = common.connect(self.server.db_path)
        try:
            self.send(200, orders.dashboard(db, self.server.today()))
        finally:
            db.close()


def main():
    parser = argparse.ArgumentParser(description="لوحة طلبات الفيديو")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        server = Server(args.port)
    except OSError:
        sys.exit("المنفذ %d مشغول. جرب: python3 app.py --port %d" % (args.port, args.port + 1))
    print("اللوحة شغالة: http://%s:%d  (للإيقاف: Ctrl+C)" % (HOST, args.port))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nانتهى التشغيل.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
