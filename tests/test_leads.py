import imaplib
import json
import smtplib
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402
import common  # noqa: E402
import leads  # noqa: E402
from common import Conflict, UserError  # noqa: E402
from tests import fakes  # noqa: E402

PASSWORD = "app-password-123"


def setUpModule():
    fakes.no_internet()


def tearDownModule():
    fakes.socket.socket.connect = fakes._connect


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.db = common.connect(self.dir / "data.db")
        self.addCleanup(self.db.close)
        self.db2 = common.connect(self.dir / "data.db", check_same_thread=False)   # يستخدمه خادم SMTP الوهمي
        self.addCleanup(self.db2.close)
        self.smtp, self.imap = fakes.SMTP(self), fakes.IMAP(self)
        self.mailer = leads.Mailer(PASSWORD, lambda: smtplib.SMTP("127.0.0.1", self.smtp.port, timeout=5),
                                   lambda: imaplib.IMAP4("127.0.0.1", self.imap.port, timeout=5))
        self.config = dict(common.DEFAULTS, price_kwd="15", price_usd="49", email="me@gmail.com")
        self.clock, self.waits, self.stop = datetime(2026, 1, 11, 9), [], threading.Event()

    def now(self):
        return self.clock

    def wait(self, seconds):
        self.waits.append(seconds)
        self.clock += timedelta(seconds=seconds)
        return self.stop.is_set()

    def lead(self, name="كافيه", country="KW", ready=True, **raw):
        n = self.db.execute("SELECT count(*) FROM leads").fetchone()[0]
        leads.add(self.db, dict({"name": name if n == 0 else "%s %d" % (name, n), "country": country, "city": "X"}, **raw), self.clock)
        lid = self.db.execute("SELECT max(id) FROM leads").fetchone()[0]
        if ready:
            leads.prepare(self.db, lid, {"email": raw.get("email", "info@c%d.com" % lid), "line": raw.get("line", "سطر خاص رقم %d" % lid)})
        return lid

    def get(self, lid):
        return leads.get(self.db, lid)

    def status(self, lid):
        return self.get(lid)["status"]

    def send(self, kind="first"):
        return leads.send_all(self.db, lambda: self.config, self.mailer, self.stop, kind=kind, now=self.now, wait=self.wait)

    def check(self):
        return leads.check_replies(self.db, self.config, self.mailer, self.now)

    def kinds(self):
        return [r["kind"] for r in self.db.execute("SELECT kind FROM log ORDER BY id")]


class Templates(Base):
    def render(self, country="KW", kind="first", **config):
        return leads.render({"name": "Acme", "line": "سطر", "country": country}, dict(self.config, **config), kind)

    def test_empty_optional_values_leave_no_line(self):
        for country in ("KW", "US"):
            for kind in ("first", "followup"):
                body = self.render(country, kind)[1]
                self.assertNotIn("\n\n", body)
                self.assertNotIn("{", body)
                self.assertNotIn("نموذج", body)
                self.assertNotIn("sample", body)
        self.assertTrue(self.render()[1].endswith("ردوا على هالإيميل.\nأحمد\n%s\n" % leads.STOP_AR))
        self.assertTrue(self.render("GB")[1].endswith("this email.\nAhmad, Kuwait\n%s\n" % leads.STOP_EN))

    def test_filled_values(self):
        extra = dict(brand="B", phone="+965 1", address="Street 1", sample="https://s.example")
        body = self.render("US", **extra)[1]
        self.assertIn("A sample of my work: https://s.example\n", body)
        self.assertIn("Ahmad, Kuwait\nB\n+965 1\nStreet 1\nThis is", body)
        self.assertIn("أحمد\nB\n+965 1\nإذا", self.render(**extra)[1])

    def test_values_are_not_expanded_twice(self):
        subject, body = leads.render({"name": "{phone}", "line": "{brand}", "country": "KW"}, self.config)
        self.assertEqual(subject, "فيديو إعلاني لـ{phone}")
        self.assertIn("\n{brand}\n", body)

    def test_wording(self):
        self.assertIn("مدته 10 ثواني بسعر رمزي 15 دينار.", self.render()[1])
        self.assertIn("مدته 20 ثانية بسعر 5 دنانير.", self.render(kind="followup", seconds=20, price_kwd="5")[1])
        self.assertEqual(self.render("GB")[0], "A 10-second promo video for Acme")
        self.assertIn("10 seconds for US$49.", self.render("GB")[1])
        self.assertIn("10 seconds for $49.", self.render("US")[1])


class Prepare(Base):
    def test_blank_line_rejected(self):
        lid = self.lead(ready=False)
        for line in ("", "  ", "...", "كافيه"):
            with self.assertRaises(UserError):
                leads.prepare(self.db, lid, {"email": "a@b.com", "line": line})
        self.assertEqual(self.status(lid), "new")

    def test_duplicate_line_rejected(self):
        self.lead(line="عجبني شغل كافيه بالقهوة!")
        lid = self.lead(ready=False)
        for line in ("عجبني شغل كافيه بالقهوة", "عَجبني  شغل كافيه 1 بالقهوه."):
            with self.assertRaisesRegex(UserError, "نفس السطر"):
                leads.prepare(self.db, lid, {"email": "z@z.com", "line": line})

    def test_email_checks(self):
        self.lead(email="one@a.com")
        lid = self.lead(ready=False)
        leads._block(self.db, "gone@a.com", None, self.clock)
        for bad in ("", "x", "a@b", "a@b.com, c@d.com", "a@b.com\nBcc: c@d.com", "ONE@a.com", "Gone@A.com"):
            with self.assertRaises(UserError, msg=bad):
                leads.prepare(self.db, lid, {"email": bad, "line": "سطر جديد"})

    def test_country_and_duplicate_company(self):
        self.lead(website="https://www.shop.com")
        for raw in ({"name": "x", "country": "DE"}, {"name": "ثاني", "country": "KW", "website": "http://shop.com/ar"},
                    {"name": "x", "country": "KW", "website": "javascript:alert(1)"}):
            with self.assertRaises(UserError):
                leads.add(self.db, raw, self.clock)

    def test_won_opens_one_order(self):
        lid = self.lead(country="GB", phone="+44 7700 900123")
        with self.assertRaises(Conflict):
            leads.set_status(self.db, lid, "won", self.config, self.clock)
        self.send()
        for action in ("won", "reopen", "won"):
            leads.set_status(self.db, lid, action, self.config, self.clock)
        rows = self.db.execute("SELECT * FROM orders").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["lead_id"], rows[0]["name"], rows[0]["contact"], rows[0]["price"], rows[0]["currency"]),
                         (lid, "كافيه", "+44 7700 900123 / info@c1.com", "49", "USD"))


class Sending(Base):
    def test_one_message_per_company_with_gap(self):
        ids = [self.lead() for _ in range(3)]
        self.assertIn("خلصنا", self.send())
        self.assertEqual(self.smtp.envelopes, [["info@c%d.com" % i] for i in ids])
        for m in self.smtp.messages:
            self.assertEqual((m["Cc"], m["Bcc"], len(m["To"].addresses)), (None, None, 1))
        self.assertEqual(self.waits, [60, 60])
        self.assertEqual({self.status(i) for i in ids}, {"sent"})
        self.assertEqual(self.smtp.messages[0]["Message-ID"], self.get(ids[0])["msgid"])
        self.assertIn("سطر خاص رقم 1", self.smtp.messages[0].get_content())

    def test_gap_survives_restart(self):
        self.lead()
        self.send()
        self.lead()
        self.clock += timedelta(seconds=20)
        self.send()
        self.assertEqual(self.waits, [40])

    def test_no_price_no_sending(self):
        kw, gb = self.lead(), self.lead(country="GB")
        self.config.update(price_kwd="", price_usd="")
        self.assertIn("السعر", self.send())
        self.assertEqual(self.smtp.messages, [])
        self.config["price_usd"] = "49"         # الدولار ما يفتح إرسال الكويت
        self.send()
        self.assertEqual((self.status(kw), self.status(gb)), ("ready", "sent"))

    def test_us_needs_address(self):
        lid = self.lead(country="US")
        self.assertIn("عنوانك", self.send())
        self.assertEqual((self.smtp.messages, self.status(lid)), ([], "ready"))
        self.config["address"] = "Block 1, Kuwait"
        self.send()
        self.assertIn("Block 1, Kuwait", self.smtp.messages[0].get_content())

    def test_daily_limit_and_next_day(self):
        self.config["daily_limit"] = 2
        for _ in range(3):
            self.lead()
        self.assertIn("بكرة", self.send())
        self.send()
        self.assertEqual(len(self.smtp.messages), 2)
        self.clock += timedelta(days=1)
        self.send()
        self.assertEqual(len(self.smtp.messages), 3)

    def test_default_limit_is_15(self):
        for _ in range(16):
            self.lead()
        self.send()
        self.assertEqual(len(self.smtp.messages), 15)

    def test_stop_button(self):
        ids = [self.lead(), self.lead()]
        self.smtp.after = self.stop.set
        self.assertIn("وقفنا", self.send())
        self.assertEqual([self.status(i) for i in ids], ["sent", "ready"])

    def test_unready_during_wait_is_respected(self):
        self.lead()
        second = self.lead()
        self.smtp.after = lambda: leads.set_status(self.db2, second, "unready", self.config, self.clock)
        self.send()
        self.assertEqual((len(self.smtp.messages), self.status(second)), (1, "new"))

    def test_unconfirmed_goes_to_check_and_is_never_resent(self):
        first, second = self.lead(), self.lead()
        self.smtp.mode = "drop"
        self.assertIn("ما راح تنعاد", self.send())
        self.assertEqual((self.status(first), self.status(second)), ("check", "ready"))
        self.assertEqual(leads.sent_today(self.db, self.clock), 1)
        self.smtp.mode = "ok"
        self.send()
        self.assertEqual(self.smtp.envelopes, [["info@c1.com"], ["info@c2.com"]])
        self.assertEqual(self.status(first), "check")
        with self.assertRaises(Conflict):
            leads.prepare(self.db, first, {"email": "a@b.com", "line": "شي ثاني"})

    def test_crash_mid_send_leaves_check(self):
        lid = self.lead()
        seen = []
        self.smtp.after = lambda: seen.append(self.db2.execute("SELECT status FROM leads").fetchone()[0])
        self.send()
        self.assertEqual((seen, self.status(lid)), (["check"], "sent"))

    def test_definite_failures_do_not_lose_the_lead(self):
        lid = self.lead()
        for mode in ("rcpt450", "data550"):
            self.smtp.mode = mode
            self.assertIn("رفض", self.send())
            self.assertEqual((self.status(lid), self.get(lid)["sent_at"]), ("ready", None))
        self.smtp.mode = "auth"
        with self.assertRaisesRegex(UserError, "كلمة مرور"):
            self.send()
        self.assertEqual((self.status(lid), leads.sent_today(self.db, self.clock)), ("ready", 0))

    def test_bad_address_returns_to_review(self):
        lid = self.lead()
        self.smtp.mode = "rcpt550"
        self.send()
        self.assertEqual((self.status(lid), self.kinds()), ("new", ["refused"]))

    def test_needs_password_and_it_never_leaks(self):
        self.lead()
        with self.assertRaises(UserError):
            leads.send_all(self.db, lambda: self.config, leads.Mailer(), self.stop, now=self.now, wait=self.wait)
        self.smtp.mode = "auth"
        try:
            self.send()
        except UserError as e:
            self.assertNotIn(PASSWORD, str(e) + repr(self.mailer))
        self.assertNotIn(PASSWORD.encode(), (self.dir / "data.db").read_bytes())


class Followup(Base):
    def test_one_followup_after_five_days(self):
        lid = self.lead(country="GB")
        self.send()
        first = self.smtp.messages[0]["Message-ID"]
        self.clock += timedelta(days=4, hours=23)
        self.send("followup")
        self.assertEqual(len(self.smtp.messages), 1)
        self.clock += timedelta(hours=1, minutes=1)
        self.send("followup")
        self.assertEqual(self.smtp.messages[1]["In-Reply-To"], first)
        self.assertEqual(self.smtp.messages[1]["Subject"], "Following up: a promo video for كافيه")
        self.clock += timedelta(days=30)
        self.send("followup")
        self.assertEqual((len(self.smtp.messages), self.status(lid)), (2, "sent"))

    def test_no_followup_after_reply_or_stop(self):
        a, b = self.lead(), self.lead()
        self.send()
        self.imap.add("info@c1.com", "كم السعر؟")
        self.imap.add("info@c2.com", "إيقاف")
        self.check()
        self.assertEqual((self.status(a), self.status(b)), ("replied", "blocked"))
        self.clock += timedelta(days=6)
        self.send("followup")
        self.assertEqual(len(self.smtp.messages), 2)

    def test_unconfirmed_followup_is_not_repeated(self):
        self.lead()
        self.send()
        self.clock += timedelta(days=6)
        self.smtp.mode = "drop"
        self.send("followup")
        self.send("followup")
        self.assertEqual(len(self.smtp.messages), 2)


class Replies(Base):
    def setUp(self):
        super().setUp()
        self.lid = self.lead(country="GB", name="The Coffee Stop")
        self.send()
        self.ours = self.smtp.messages[0].get_content().replace("\r\n", "\n")

    def test_stop_words(self):
        for word in ("إيقاف", "ايقاف", "الغاء", "إلغاء الاشتراك", "لا تراسلني مرة ثانية", "stop", "STOP.", "Please unsubscribe me", "إيـقاف"):
            self.assertTrue(leads.says_stop(word), word)
        for word in ("كم السعر؟", "Yes please", "nonstop service", "وقفنا عند السعر"):
            self.assertFalse(leads.says_stop(word), word)

    def test_quoted_original_is_not_a_stop(self):
        quoted = "\n".join("> " + l for l in self.ours.split("\n"))
        wrapped = self.ours.replace("for you, reply STOP and", "for you, reply\nSTOP and")
        for body in ("Yes!\n\nOn Sun, 11 Jan 2026 at 12:00, Ahmad <me@gmail.com> wrote:\n" + quoted,
                     "Yes!\n\nFrom: Ahmad <me@gmail.com>\nSubject: x for The Coffee Stop\n" + self.ours,
                     "Oui\n\nLe dim. 11 janv. 2026, Ahmad a écrit :\n" + quoted,
                     "Yes\n" + wrapped):
            with self.subTest(body[:40]):
                self.db.execute("UPDATE leads SET status='sent'")
                self.imap.folders["[Gmail]/All Mail"].clear()
                self.imap.add("info@c1.com", body)
                self.assertEqual(self.check(), {"replied": 1, "blocked": 0, "bounced": 0})
                self.assertEqual(self.status(self.lid), "replied")

    def test_stop_written_below_the_quote(self):
        quoted = "\n".join("> " + l for l in self.ours.split("\n"))
        self.imap.add("info@c1.com", "On Sunday Ahmad wrote:\n" + quoted + "\n\nstop")
        self.assertEqual(self.check()["blocked"], 1)

    def test_html_reply(self):
        html = "<div>%s</div><blockquote>" + self.ours + "</blockquote>"
        self.imap.add("info@c1.com", html % "Sounds good", ctype="text/html")
        self.check()
        self.assertEqual(self.status(self.lid), "replied")
        self.imap.add("info@c1.com", html % "unsubscribe", ctype="text/html")
        self.check()
        self.assertEqual(self.status(self.lid), "blocked")

    def test_block_is_permanent_and_covers_other_address(self):
        self.imap.add("Owner <boss@else.org>", "STOP", In_Reply_To=self.get(self.lid)["msgid"])
        self.assertEqual(self.check()["blocked"], 1)
        self.assertEqual(self.check()["blocked"], 0)
        self.assertEqual({r["email"] for r in self.db.execute("SELECT email FROM blocked")}, {"info@c1.com", "boss@else.org"})
        other = self.lead(ready=False)
        with self.assertRaises(UserError):
            leads.prepare(self.db, other, {"email": "BOSS@else.org", "line": "سطر"})

    def test_matching(self):
        self.imap.add("manager@c1.com", "interested")       # نفس الدومين
        self.check()
        self.assertEqual(self.status(self.lid), "replied")

    def test_unrelated_mail_is_not_opened(self):
        self.imap.add("news@shop.example", "click to unsubscribe", subject="Sale")
        self.imap.add("me@gmail.com", "STOP")
        self.imap.add("info@c1.com", "stop", Date="Sat, 10 Jan 2026 12:00:00 +0000")   # قبل رسالتنا
        self.assertEqual(self.check(), {"replied": 0, "blocked": 0, "bounced": 0})
        self.assertEqual(self.imap.bodies_read, 0)

    def test_unsubscribe_header_subject_and_spam_folder(self):
        self.imap.add("info@c1.com", "", subject="STOP", folder="[Gmail]/Spam")
        self.assertEqual(self.check()["blocked"], 1)

    def test_inbox_when_not_gmail_and_mailbox_untouched(self):
        self.imap.gmail = False
        self.imap.add("info@c1.com", "hi", folder="INBOX")
        self.assertEqual(self.check()["replied"], 1)
        self.assertFalse([c for c in self.imap.commands if c.startswith(("SELECT", "UID STORE", "STORE"))])

    def test_auto_reply_and_bounce(self):
        self.imap.add("info@c1.com", "Out of office. unsubscribe", Auto_Submitted="auto-replied")
        self.check()
        self.assertEqual(self.status(self.lid), "sent")
        self.imap.add("mailer-daemon@googlemail.com", "not found", X_Failed_Recipients="info@c1.com")
        self.assertEqual(self.check()["bounced"], 1)
        self.assertEqual(self.status(self.lid), "check")

    def test_reply_does_not_undo_my_decision(self):
        leads.set_status(self.db, self.lid, "won", self.config, self.clock)
        self.imap.add("info@c1.com", "great")
        self.check()
        self.assertEqual(self.status(self.lid), "won")


class Search(Base):
    def setUp(self):
        super().setUp()
        self.osm = fakes.OSM(self)
        self.finder = leads.Finder(self.osm.url, self.osm.url, gap=0)

    def test_rank_dedupe_and_no_harvesting(self):
        self.osm.places = [{"category": "boundary", "osm_type": "relation", "osm_id": 5}]
        self.osm.elements = [
            {"name": "Plain Cafe", "amenity": "cafe"},
            {"name": "Rose", "shop": "florist", "website": "rose.example", "phone": "+44 20 7946 0001", "email": "x@rose.example"},
            {"name": "ROSE", "shop": "florist"},
            {"name": "Rose Two", "shop": "gift", "website": "https://www.rose.example/b"},
            {"name": "Big Chain", "amenity": "cafe", "website": "https://chain.example", "brand:wikidata": "Q1"},
            {"name": "Bank", "amenity": "bank"},
            {"name": "Bad Link", "tourism": "hotel", "website": "javascript:alert(1)"}]
        found = self.finder.find("GB", "London")
        self.assertEqual(leads.add_found(self.db, found, self.clock), 4)
        self.assertEqual(leads.add_found(self.db, found, self.clock), 0)
        rows = self.db.execute("SELECT * FROM leads ORDER BY score DESC, id").fetchall()
        self.assertEqual([r["name"] for r in rows], ["Rose", "Big Chain", "Plain Cafe", "Bad Link"])
        self.assertEqual({r["email"] for r in rows}, {None})
        self.assertEqual((rows[0]["website"], rows[3]["website"]), ("https://rose.example", ""))
        self.assertEqual(self.osm.queries[0]["countrycodes"], "gb")
        self.assertIn("area(3600000005)", self.osm.queries[1])
        self.assertEqual(set(self.osm.agents), {leads.USER_AGENT})

    def test_kuwait_uses_country_area_and_arabic_name(self):
        self.osm.elements = [{"name": "Noon", "name:ar": "نون", "amenity": "cafe"}]
        self.assertEqual(self.finder.find("KW", "")[0]["name"], "نون")
        self.assertIn('"ISO3166-1"="KW"', self.osm.queries[0])

    def test_errors_and_no_retry(self):
        with self.assertRaises(UserError):
            self.finder.find("DE", "Berlin")
        with self.assertRaisesRegex(UserError, "ما لقينا"):
            self.finder.find("GB", "Nowhere")
        self.osm.extra = {"remark": "runtime error: Query timed out"}
        with self.assertRaisesRegex(UserError, "أصغر"):
            self.finder.find("KW", "")
        self.osm.queries.clear()
        self.osm.status = 429
        with self.assertRaisesRegex(UserError, "مشغولة"):
            self.finder.find("KW", "")
        self.assertEqual(len(self.osm.queries), 1)

    def test_minimum_gap(self):
        self.finder.gap = .3
        start = time.monotonic()
        self.finder.find("KW", "")
        self.finder.find("KW", "")
        self.assertGreaterEqual(time.monotonic() - start, .3)


class Web(Base):
    def setUp(self):
        super().setUp()
        self.osm = fakes.OSM(self)
        common.save_config(self.config, self.dir / "config.json")
        self.server = app.Server(0, self.dir / "data.db", self.dir / "config.json", self.now, self.mailer,
                                 leads.Finder(self.osm.url, self.osm.url, gap=0))
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.jobs.close)

    def call(self, method, path, body=None, token=None):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request(method, "/api/leads" + path, json.dumps(body or {}) if method == "POST" else None,
                     {"Content-Type": "application/json", "X-CSRF-Token": self.server.csrf if token is None else token})
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        return res.status, json.loads(raw) if "json" in res.getheader("Content-Type") else raw.decode("utf-8-sig")

    def finish(self, job):
        for _ in range(300):
            if not self.server.jobs.running(job):
                return self.server.jobs.state[job]["text"]
            time.sleep(.01)
        self.fail("الشغل ما خلص")

    def test_whole_path(self):
        self.osm.elements = [{"name": "نون", "amenity": "cafe", "phone": "99887766"}]
        self.call("POST", "/search", {"city": "KW"})
        self.assertIn("وضفنا 1", self.finish("search"))
        lid = self.call("GET", "")[1]["leads"][0]["id"]
        self.assertEqual(self.call("POST", "/send")[0], 400)
        self.assertIn("سطر حلو", self.call("POST", "/%d/preview" % lid, {"line": "سطر حلو"})[1]["body"])
        self.assertEqual(self.call("POST", "/%d/prepare" % lid, {"line": "سطر حلو", "email": "a@noon.com"})[0], 200)
        self.assertEqual(self.call("POST", "/send", token="bad")[0], 403)
        self.assertEqual(self.call("POST", "/send")[0], 200)
        self.assertIn("رسالة وحدة", self.finish("send"))
        self.imap.add("a@noon.com", "ممتاز")
        self.call("POST", "/replies")
        self.assertIn("ردود جديدة: 1", self.finish("replies"))
        self.call("POST", "/%d/won" % lid)
        self.assertEqual(self.db.execute("SELECT contact FROM orders").fetchone()[0], "99887766 / a@noon.com")
        self.assertEqual(self.call("POST", "/%d/bogus" % lid)[0], 404)

    def test_send_refused_without_price(self):
        self.lead()
        common.save_config(dict(self.config, price_kwd=""), self.dir / "config.json")
        status, out = self.call("POST", "/send")
        self.assertEqual((status, self.smtp.messages), (400, []))
        self.assertIn("السعر", out["error"])

    def test_csv(self):
        self.lead(name='=HYPERLINK("x")', phone="+965 99887766")
        text = self.call("GET", ".csv")[1]
        self.assertIn("'=HYPERLINK", text)
        self.assertIn(",+965 99887766,", text)


if __name__ == "__main__":
    unittest.main()
