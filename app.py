#!/usr/bin/env python3
"""لوحة طلبات الفيديو. تشتغل على هالجهاز فقط: python3 app.py"""
import argparse
import getpass
import hmac
import json
import re
import secrets
import sys
import traceback
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import common
import leads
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

    def __init__(self, port, db_path=None, config_path=None, now=datetime.now, mailer=None, finder=None):
        self.db_path, self.config_path, self.now = db_path, config_path, now
        self.mailer, self.finder = mailer or leads.Mailer(), finder or leads.Finder()
        self.jobs = leads.Jobs()
        self.csrf = secrets.token_urlsafe(32)
        self.trash = {}     # آخر المحذوفات، للتراجع
        super().__init__((HOST, port), Handler)
        self.hosts = {"%s:%d" % (h, self.server_port) for h in (HOST, "localhost")}


    def config(self):
        return common.load_config(self.config_path)

    def db(self):
        return closing(common.connect(self.db_path))

    # ---------- شغل الخلفية ----------

    def search(self, raw):
        places = common.parse_cities(raw)
        if len(places) != 1:
            raise UserError("اختر مدينة وحدة")

        def work(report):
            report("نبحث بـ%s. ياخذ لين دقيقة." % raw)
            found = self.finder.find(*places[0])
            with self.db() as db:
                added = leads.add_found(db, found, self.now())
            return "لقينا %s، وضفنا %d جديدة." % (orders.count(len(found), "شركة", "شركتين", "شركات").replace("واحد", "وحدة"), added)
        self.jobs.start("search", work)

    def send_ready(self):
        config = self.config()
        with self.db() as db:
            ready = leads.queue(db, "first", self.now())
        if not ready:
            raise UserError("ما فيه رسائل جاهزة")
        problems = {leads.problem(l, config) for l in ready}
        if "" not in problems:
            raise UserError("ما نقدر نرسل: " + "، ".join(sorted(problems)))

        def work(report):
            with self.db() as db:
                return leads.send_all(db, self.config, self.mailer, self.jobs.stop, report, now=self.now)
        self.jobs.start("send", work)

    def check_replies(self):
        def work(report):
            report("نفحص الردود")
            with self.db() as db:
                r = leads.check_replies(db, self.config(), self.mailer, self.now)
            if not any(r.values()):
                return "ما فيه ردود جديدة."
            return "ردود جديدة: %d. طلبوا الإيقاف: %d. ما وصلت: %d." % (r["replied"], r["blocked"], r["bounced"])
        self.jobs.start("replies", work)


class Handler(BaseHTTPRequestHandler):
    server_version = "dashboard"
    sys_version = ""
    timeout = 30

    def log_message(self, *args):
        pass

    def send(self, status, body, ctype="application/json; charset=utf-8", cache="no-store", extra=()):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        for key, value in (("Content-Type", ctype), ("Content-Length", str(len(body))),
                           ("Cache-Control", cache), ("Content-Security-Policy", CSP),
                           ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), *extra):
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
            return self.send(200, self.server.config())
        if path == "/api/leads":
            return self.send_leads()
        if path == "/api/leads.csv":
            with self.server.db() as db:
                return self.send(200, leads.to_csv(db), "text/csv; charset=utf-8",
                                 extra=[("Content-Disposition", 'attachment; filename="leads.csv"')])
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
        match = re.fullmatch(r"/api/(orders|leads)(?:/(\d{1,12}))?(?:/([a-z]+))?", self.path)
        if not match:
            return self.send(404, {"error": "مو موجود"})
        table, order_id, action = match.group(1), int(match.group(2) or 0), match.group(3)
        with self.server.db() as db:
            known = (self.post_order if table == "orders" else self.post_lead)(db, order_id, action, data)
        if known is False:
            self.send(404, {"error": "مو موجود"})
        elif known is None:
            self.send_dashboard() if table == "orders" else self.send_leads()

    # ترجع False إذا العملية مو معروفة، وTrue إذا الرد انرسل

    def post_order(self, db, order_id, action, data):
        today = self.server.now().date()
        if not order_id and action is None:
            orders.create(db, data, today)
        elif not order_id:
            return False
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
        else:
            return False

    def post_lead(self, db, lead_id, action, data):
        server = self.server
        if not lead_id:
            if action is None:
                leads.add(db, data, server.now())
            elif action == "search":
                server.search(common.clean(data.get("city"), 100))
            elif action == "send":
                server.send_ready()
            elif action == "stop":
                server.jobs.stop.set()
            elif action == "replies":
                server.check_replies()
            else:
                return False
        elif action == "prepare":
            leads.prepare(db, lead_id, data)
        elif action == "preview":
            lead = dict(leads.get(db, lead_id))
            if lead["status"] in ("new", "ready"):
                lead["line"] = common.clean(data.get("line"), 400)
            subject, body = leads.render(lead, server.config())
            self.send(200, {"subject": subject, "body": body, "problem": leads.problem(lead, server.config())})
            return True
        elif action in leads.MANUAL or action in ("block", "reopen"):
            leads.set_status(db, lead_id, action, server.config(), server.now())
        else:
            return False

    def send_dashboard(self):
        with self.server.db() as db:
            self.send(200, orders.dashboard(db, self.server.now().date()))

    def send_leads(self):
        server = self.server
        with server.db() as db:
            out = leads.overview(db, server.config(), server.mailer, server.now())
        self.send(200, dict(out, jobs=server.jobs.state, categories=leads.CAT_NAMES))


def ask_password():
    """كلمة مرور التطبيق تنكتب هني وتبقى بالذاكرة لين تسكر اللوحة."""
    address = common.load_config()["email"]
    if not address:
        print("للإرسال: اكتب إيميلك بصفحة الإعدادات، وبعدها شغّل اللوحة من جديد.")
        return ""
    if not sys.stdin.isatty():
        return ""
    return "".join(getpass.getpass("كلمة مرور التطبيق لـ%s (Enter للتخطي): " % address).split())


def main():
    parser = argparse.ArgumentParser(description="لوحة طلبات الفيديو")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        server = Server(args.port, mailer=leads.Mailer(ask_password()))
    except UserError as e:
        sys.exit(str(e))
    except OSError:
        sys.exit("المنفذ %d مشغول. جرب: python3 app.py --port %d" % (args.port, args.port + 1))
    print("اللوحة شغالة: http://%s:%d  (للإيقاف: Ctrl+C)" % (HOST, args.port))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nانتهى التشغيل.")
    finally:
        server.jobs.close()
        server.server_close()


if __name__ == "__main__":
    main()
