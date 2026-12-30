import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import app  # noqa: E402
import common  # noqa: E402
import orders  # noqa: E402
from common import Conflict, UserError  # noqa: E402

# 2026: الأحد 4 يناير، الأربعاء 7، الخميس 8، الجمعة 9، السبت 10، الأحد 11، الاثنين 12
SUN, MON, TUE, WED, THU, FRI, SAT, SUN2, MON2, TUE2 = (date(2026, 1, d) for d in range(4, 14))


class Deadlines(unittest.TestCase):
    def test_midweek(self):
        self.assertEqual(orders.deadlines(SUN, MON), (TUE, WED))

    def test_around_weekend(self):
        self.assertEqual(orders.deadlines(WED, WED), (THU, SUN2))
        for start in (THU, FRI, SAT):
            self.assertEqual(orders.deadlines(start, start), (SUN2, MON2), start)

    def test_starts_from_later_of_the_two(self):
        self.assertEqual(orders.deadlines(MON, SUN), orders.deadlines(SUN, MON))

    def test_missing_material_has_no_deadline(self):
        self.assertEqual(orders.deadlines(None, SUN), (None, None))
        self.assertEqual(orders.deadlines(SUN, None, override=THU), (None, THU))

    def test_late_payment_moves_deadline_to_payment_day(self):
        self.assertEqual(orders.deadlines(SUN, SUN, paid=THU)[1], THU)
        self.assertEqual(orders.deadlines(SUN, SUN, paid=MON)[1], TUE)

    def test_override(self):
        self.assertEqual(orders.deadlines(SUN, SUN, override=THU)[1], THU)


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.db = common.connect(self.dir / "data.db")
        self.addCleanup(self.db.close)

    def order(self, upto=None, day=SUN, **fields):
        """ينشئ طلب ويوصله للخطوة upto (تصير هي الحالية)."""
        oid = orders.create(self.db, dict({"name": "عميل", "price": "10"}, **fields), day)
        for step in orders.STEPS[:orders.STEPS.index(upto)] if upto else []:
            orders.advance(self.db, oid, step, day)
        return oid

    def view(self, oid, today):
        return orders.view(orders.get(self.db, oid), today)


class Flow(Base):
    def test_schema_matches_spec(self):
        cols = lambda t: [r["name"] for r in self.db.execute("PRAGMA table_info(%s)" % t)]
        self.assertEqual(cols("leads"), "id name cat country city website phone email line note score status msgid sent_at followup_at created".split())
        self.assertEqual(cols("blocked"), ["email", "at"])
        self.assertEqual(cols("log"), ["id", "lead_id", "email", "kind", "at"])
        self.assertEqual(cols("orders"), "id lead_id name contact price currency due_override note created material_at concept_at trailer_at trailer_ok_at paid_at full_at closed_at rev1_asked rev1_done rev2_asked rev2_done".split())
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO leads (name, status, created) VALUES ('x', 'bogus', '2026')")

    def test_full_path_and_owner(self):
        oid = self.order()
        for step in orders.STEPS:
            v = self.view(oid, SUN)
            self.assertEqual((v["step"], v["owner"]), (step, orders.OWNER[step]))
            orders.advance(self.db, oid, step, SUN)
        self.assertTrue(self.view(oid, SUN)["done"])
        with self.assertRaises(UserError):
            orders.advance(self.db, oid, None, SUN)

    def test_double_click_does_not_skip_a_step(self):
        oid = self.order()
        orders.advance(self.db, oid, "material", SUN)
        with self.assertRaises(Conflict):
            orders.advance(self.db, oid, "material", SUN)
        self.assertEqual(self.view(oid, SUN)["step"], "concept")

    def test_full_video_cannot_be_recorded_before_payment(self):
        oid = self.order("paid")
        with self.assertRaises(Conflict):
            orders.advance(self.db, oid, "full", SUN)
        self.assertIsNone(orders.get(self.db, oid)["full_at"])

    def test_payment_needs_price(self):
        oid = self.order("paid", price="")
        with self.assertRaises(UserError):
            orders.advance(self.db, oid, "paid", SUN)

    def test_one_revision_per_stage(self):
        for stage, rev in (("trailer_ok", "rev1"), ("closed", "rev2")):
            oid = self.order(stage)
            orders.ask_revision(self.db, oid, WED)
            v = self.view(oid, WED)
            self.assertEqual((v["owner"], v["due"], v["late_days"]), ("me", WED.isoformat(), 0))
            self.assertEqual(self.view(oid, THU)["late_days"], 1)
            with self.assertRaises(UserError):
                orders.ask_revision(self.db, oid, WED)
            with self.assertRaises(Conflict):       # ما ينفع يتخطى التعديل
                orders.advance(self.db, oid, stage, WED)
            orders.advance(self.db, oid, rev, WED)
            self.assertEqual(self.view(oid, WED)["owner"], "client")
            with self.assertRaises(UserError):
                orders.ask_revision(self.db, oid, WED)

    def test_no_revision_in_other_stages(self):
        for stage in ("material", "concept", "trailer", "paid", "full"):
            with self.assertRaises(UserError):
                orders.ask_revision(self.db, self.order(stage), SUN)

    def test_unpaid_order_is_not_late_and_moves_to_payment_day(self):
        oid = self.order("paid")            # موعده الثلاثاء
        v = self.view(oid, THU)
        self.assertEqual((v["late_days"], v["due"], v["due_on_payment"]), (0, None, True))
        orders.advance(self.db, oid, "paid", THU)
        self.assertEqual(self.view(oid, THU)["due"], THU.isoformat())
        self.assertEqual(self.view(oid, FRI)["late_days"], 1)

    def test_late_payment_beats_manual_date(self):
        oid = self.order("paid", due_override=TUE.isoformat())
        orders.advance(self.db, oid, "paid", THU)
        self.assertEqual(self.view(oid, THU)["due"], THU.isoformat())

    def test_step_back_undoes_last_event_in_order(self):
        oid = self.order("trailer_ok")
        orders.ask_revision(self.db, oid, SUN)
        orders.advance(self.db, oid, "rev1", SUN)
        for column in ("rev1_done", "rev1_asked", "trailer_at", "concept_at", "material_at"):
            self.assertTrue(orders.get(self.db, oid)[column])
            orders.step_back(self.db, oid)
            self.assertIsNone(orders.get(self.db, oid)[column])
        with self.assertRaises(UserError):
            orders.step_back(self.db, oid)

    def test_step_back_reopens_closed(self):
        oid = self.order("closed")
        orders.advance(self.db, oid, "closed", SUN)
        orders.step_back(self.db, oid)
        self.assertEqual(self.view(oid, SUN)["step"], "closed")

    def test_delete_restore_and_id_never_reused(self):
        oid = self.order("paid", note="مهم")
        before = dict(orders.get(self.db, oid))
        row = orders.delete(self.db, oid)
        self.assertNotEqual(self.order(), oid)
        orders.restore(self.db, row)
        self.assertEqual(dict(orders.get(self.db, oid)), before)


class Summary(Base):
    def test_late_first_week_and_headline(self):
        late = self.order("trailer", SUN, name="متأخر")         # تريلر الاثنين
        today = self.order("trailer", MON, name="اليوم")        # تريلر الثلاثاء، فيديو الأربعاء
        waiting = self.order(name="ينتظر")
        d = orders.dashboard(self.db, TUE)
        self.assertEqual([o["id"] for o in d["orders"]], [late, today, waiting])
        self.assertEqual((d["headline"]["late"], d["headline"]["today"]), (1, 1))
        self.assertEqual(d["headline"]["text"], "عليك اليوم تسليم واحد، ومتأخر عليك طلب واحد")
        self.assertEqual([w["count"] for w in d["week"]], [2, 1, 0, 0, 0, 0, 0])
        self.assertEqual([w["off"] for w in d["week"]], [False, False, False, True, True, False, False])

    def test_empty(self):
        d = orders.dashboard(self.db, SUN)
        self.assertEqual((d["headline"]["text"], d["totals"], d["orders"]), ("ما عليك تسليم اليوم", [], []))

    def test_totals_per_currency(self):
        self.order(price="10.5")
        self.order("full", price="0.25")
        self.order("full", price="40", currency="USD")
        self.order(price="")
        oid = self.order("closed", price="7")
        orders.advance(self.db, oid, "closed", SUN)
        d = orders.dashboard(self.db, SUN)
        self.assertEqual(d["totals"], [
            {"currency": "KWD", "active": "10.75", "unpaid": "10.5", "paid": "7.25"},
            {"currency": "USD", "active": "40", "unpaid": "0", "paid": "40"}])
        self.assertEqual((d["active"], d["unpriced"]), (4, 1))

    def test_arabic_counts(self):
        words = [orders.count(n, "طلب", "طلبين", "طلبات") for n in (1, 2, 5, 11)]
        self.assertEqual(words, ["طلب واحد", "طلبين", "5 طلبات", "11 طلب"])


class Inputs(Base):
    def test_whatsapp(self):
        for contact, link in {
            "99887766": "96599887766", "٩٩٨٨ ٧٧٦٦": "96599887766", "+965 9988-7766": "96599887766",
            "0044 7700 900123": "447700900123", "+1 (512) 555-0100": "15125550100",
            "a@b.com / 55001122": "96555001122", "07700 900123": "", "a@b.com": "", "": "",
        }.items():
            self.assertEqual(orders.whatsapp(contact), link and "https://wa.me/" + link, contact)

    def test_price(self):
        self.assertEqual([common.parse_price(p, "KWD") for p in ("", "١٥٫٥", "15.500", "20")], ["", "15.5", "15.5", "20"])
        for bad in ("abc", "-5", "1,500", "nan", "1e5", "1.2345"):
            with self.assertRaises(UserError, msg=bad):
                common.parse_price(bad, "KWD")
        with self.assertRaises(UserError):
            common.parse_price("1.234", "USD")

    def test_clean(self):
        self.assertEqual(common.clean(" a\x00\u202eb\r\nc ", 50), "ab c")
        self.assertEqual(common.clean("سطر\nثاني", 50, multiline=True), "سطر\nثاني")

    def test_order_validation(self):
        for bad in ({"name": " "}, {"currency": "EUR"}, {"due_override": "2026-13-01"}):
            with self.assertRaises(UserError):
                self.order(**bad)

    def test_config(self):
        path = self.dir / "config.json"
        config = common.load_config(path)
        self.assertEqual((config["brand"], config["price_kwd"], config["price_usd"], config["seconds"]), ("", "", "", 10))
        saved = common.save_config(dict(config, price_kwd="١٢", cities="kw; gb:London; KW", password="secret"), path)
        self.assertEqual((saved["price_kwd"], saved["cities"]), ("12", "KW; GB:London"))
        self.assertNotIn("secret", path.read_text())
        self.assertEqual(common.load_config(path), saved)
        for bad in ({"cities": "DE:Berlin"}, {"cities": "US"}, {"sample": "javascript:alert(1)"},
                    {"daily_limit": "0"}, {"seconds": "x"}, {"price_usd": "0"}):
            with self.assertRaises(UserError, msg=bad):
                common.save_config(dict(config, **bad), path)
        self.assertEqual(common.load_config(path), saved)


class Web(Base):
    def setUp(self):
        super().setUp()
        self.server = app.Server(0, self.dir / "data.db", self.dir / "config.json", lambda: datetime(2026, 1, 4, 12))
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None, **headers):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        h = {"Content-Type": "application/json", "X-CSRF-Token": self.server.csrf}
        h.update({k.replace("_", "-"): v for k, v in headers.items()})
        conn.request(method, path, None if body is None else json.dumps(body), h)
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        return res.status, json.loads(raw) if "json" in res.getheader("Content-Type") else raw.decode("utf-8", "replace")

    def test_local_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_csrf_origin_and_host(self):
        body = {"name": "x"}
        for headers in ({"X_CSRF_Token": ""}, {"X_CSRF_Token": "wrong"}, {"Origin": "https://evil.example"},
                        {"Host": "evil.example"}):
            self.assertEqual(self.call("POST", "/api/orders", body, **headers)[0], 403, headers)
        self.assertEqual(self.call("GET", "/", Host="evil.example")[0], 403)
        self.assertEqual(self.call("POST", "/api/orders", body, Content_Type="text/plain")[0], 415)
        self.assertEqual(self.call("GET", "/api/orders")[1]["orders"], [])

    def test_order_round_trip(self):
        status, d = self.call("POST", "/api/orders", {"name": "<img src=x onerror=alert(1)>"})
        self.assertEqual(status, 200)
        oid = d["orders"][0]["id"]
        url = "/api/orders/%d/" % oid
        self.assertEqual(self.call("POST", url + "advance", {"step": "material"})[1]["orders"][0]["step"], "concept")
        self.assertEqual(self.call("POST", url + "advance", {"step": "material"})[0], 409)
        self.assertEqual(self.call("POST", url + "delete", {})[1]["orders"], [])
        self.assertEqual(self.call("POST", url + "restore", {})[1]["orders"][0]["step"], "concept")
        self.assertEqual(self.call("POST", url + "restore", {})[0], 400)

    def test_files_outside_web_are_not_served(self):
        for path in ("/web/../app.py", "/web/index.html", "/config.json", "/data.db", "/web/fonts/../../app.js"):
            self.assertEqual(self.call("GET", path)[0], 404, path)
        self.assertEqual(self.call("GET", "/web/app.js")[0], 200)
        self.assertIn(self.server.csrf, self.call("GET", "/")[1])


if __name__ == "__main__":
    unittest.main()
