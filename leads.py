"""العملاء: البحث، التجهيز، الإرسال، الردود، المتابعة."""
import csv
import email
import email.policy
import imaplib
import io
import json
import re
import smtplib
import ssl
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, getaddresses, make_msgid, parsedate_to_datetime
from html.parser import HTMLParser

import orders
from common import COUNTRIES, LEAD_STATUSES, Conflict, UserError, clean, parse_email, tx

INTERVAL = 60           # ثانية بين رسالة ورسالة
FOLLOWUP_DAYS = 5
SEARCH_BATCH = 50       # أكثر عدد ينضاف بكل بحث
USER_AGENT = "promo-video-lead-finder/1.0 (local desktop tool, low volume)"


def stamp(now):
    return now.isoformat(timespec="milliseconds")


def norm(text):
    """توحيد النص للمقارنة: بدون تشكيل ولا همزات ولا علامات."""
    text = unicodedata.normalize("NFKC", text or "").casefold().replace("ـ", "")
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    text = unicodedata.normalize("NFC", text).translate(str.maketrans("ٱىة", "ايه"))
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


# ---------- البحث ----------

# الترتيب هو الأولوية
CATEGORIES = [
    ("gifts", "هدايا وورد", "shop", ("florist", "gift")),
    ("sweets", "حلويات ومخابز", "shop", ("bakery", "confectionery", "pastry", "chocolate")),
    ("ads", "دعاية وإعلان", "office", ("advertising_agency",)),
    ("engineering", "مكاتب هندسية", "office", ("engineer", "architect")),
    ("schools", "مدارس وحضانات", "amenity", ("school", "kindergarten", "childcare")),
    ("cafes", "كافيهات", "amenity", ("cafe",)),
    ("hotels", "فنادق", "tourism", ("hotel",)),
]
CAT_NAMES = {c[0]: c[1] for c in CATEGORIES}
SOCIAL = ("instagram.com", "facebook.com", "twitter.com", "x.com", "tiktok.com", "linktr.ee", "wa.me", "google.com")


class Finder:
    """Nominatim و Overpass: طلب واحد بالمرة، وبينهم ثانية على الأقل، وبدون إعادة محاولة."""

    def __init__(self, nominatim="https://nominatim.openstreetmap.org/search",
                 overpass="https://overpass-api.de/api/interpreter", gap=1.1):
        self.nominatim, self.overpass, self.gap = nominatim, overpass, gap
        self._lock, self._last = threading.Lock(), 0.0

    def _fetch(self, url, data=None):
        with self._lock:
            pause = self._last + self.gap - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            request = urllib.request.Request(url, data, {"User-Agent": USER_AGENT, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=90) as res:
                    return json.loads(res.read(30_000_000))
            except urllib.error.HTTPError as e:
                e.close()
                if e.code in (429, 503, 504):
                    raise UserError("خدمة البحث مشغولة. جرب بعد ربع ساعة.")
                raise UserError("خدمة البحث رفضت الطلب (%d)" % e.code)
            except (OSError, ValueError):
                raise UserError("ما قدرنا نوصل لخدمة البحث. تأكد من الإنترنت.")
            finally:
                self._last = time.monotonic()

    def _area(self, country, city):
        """يرجع (تعريف المنطقة، الفلتر) بلغة Overpass."""
        if not city:
            return 'area["ISO3166-1"="%s"][admin_level=2]->.a;' % country, "(area.a)"
        found = self._fetch(self.nominatim + "?" + urllib.parse.urlencode(
            {"q": city, "countrycodes": country.lower(), "format": "jsonv2", "limit": 5}))
        found = [p for p in found if p.get("category") in ("boundary", "place")]
        if not found:
            raise UserError("ما لقينا مدينة %s" % city)
        for place in found:
            if place.get("osm_type") == "relation":
                return "area(%d)->.a;" % (3600000000 + int(place["osm_id"])), "(area.a)"
        south, north, west, east = (float(x) for x in found[0]["boundingbox"])
        return "", "(%f,%f,%f,%f)" % (south, west, north, east)

    def find(self, country, city):
        if country not in COUNTRIES:
            raise UserError("الدولة مو مسموحة")
        area, where = self._area(country, city)
        parts = "".join('nwr["name"]["%s"~"^(%s)$"]%s;' % (key, "|".join(values), where)
                        for _, _, key, values in CATEGORIES)
        query = "[out:json][timeout:60][maxsize:67108864];%s(%s);out tags 5000;" % (area, parts)
        reply = self._fetch(self.overpass, urllib.parse.urlencode({"data": query}).encode())
        # Overpass يرجع 200 حتى لو انقطع البحث بالنص
        if "error" in str(reply.get("remark", "")):
            raise UserError("البحث كبير على الخدمة. جرب مدينة أصغر.")
        found = [c for c in (company(e.get("tags") or {}, country, city) for e in reply.get("elements", [])) if c]
        return sorted(found, key=lambda c: (-c["score"], c["name"]))


def web_url(value):
    url = clean(value, 300)
    if url and "://" not in url:
        url = "https://" + url
    parts = urllib.parse.urlsplit(url) if url else None
    return url if parts and parts.scheme in ("http", "https") and "." in parts.netloc else ""


def company(tags, country, city):
    """يحول بيانات الخريطة إلى عميل. الإيميل الموجود بالخريطة ينتجاهل عمداً: أنت اللي تكتبه."""
    cat = next((c for c in CATEGORIES if tags.get(c[2]) in c[3]), None)
    name = clean((tags.get("name:ar") if country == "KW" else "") or tags.get("name"), 120)
    if not cat or not name:
        return None
    website = web_url(tags.get("website") or tags.get("contact:website") or tags.get("url"))
    insta = clean(tags.get("contact:instagram"), 200)
    if not website and insta:
        website = web_url(insta if "/" in insta else "instagram.com/" + insta.lstrip("@"))
    phone = clean(tags.get("phone") or tags.get("contact:phone") or tags.get("contact:mobile"), 60)
    score = (len(CATEGORIES) - CATEGORIES.index(cat)) * 3 + (40 if website else 0) + (15 if phone else 0)
    if tags.get("brand:wikidata"):      # فرع سلسلة كبيرة، القرار مو عنده
        score -= 30
    return {"name": name, "cat": cat[0], "country": country, "city": city,
            "website": website, "phone": phone, "score": score}


def _keys(c):
    """علامات تدل إن الشركتين نفس الشي."""
    keys = {("name", norm(c["name"]), c["country"], norm(c["city"]))}
    host = (urllib.parse.urlsplit(c["website"] or "").netloc or "").lower()
    host = host[4:] if host.startswith("www.") else host
    if host and not any(host == s or host.endswith("." + s) for s in SOCIAL):
        keys.add(("site", host))
    phone = re.sub(r"\D", "", (c["phone"] or "").split(";")[0])
    if len(phone) >= 8:
        keys.add(("phone", phone[-8:], c["country"]))
    return keys


def add_found(db, found, now):
    """يضيف الأهم أول بدون تكرار. يرجع عدد الجديد."""
    added = 0
    with tx(db):
        seen = set()
        for row in db.execute("SELECT name, country, city, website, phone FROM leads"):
            seen |= _keys(row)
        for c in found:
            keys = _keys(c)
            if added >= SEARCH_BATCH or keys & seen:
                continue
            seen |= keys
            db.execute("INSERT INTO leads (name, cat, country, city, website, phone, score, created)"
                       " VALUES (?,?,?,?,?,?,?,?)",
                       (c["name"], c["cat"], c["country"], c["city"], c["website"], c["phone"], c["score"], stamp(now)))
            added += 1
    return added


# ---------- نصوص الإيميل ----------

STOP_AR = "إذا ما يناسبكم، ردوا بكلمة «إيقاف» وما أراسلكم مرة ثانية."
STOP_EN = "This is a business offer. If it's not for you, reply STOP and I won't email you again."
SIGN_AR = "أحمد\n{brand}\n{phone}\n" + STOP_AR
SIGN_EN = "Ahmad, Kuwait\n{brand}\n{phone}\n{address}\n" + STOP_EN

TEMPLATES = {
    ("ar", "first"): ("فيديو إعلاني لـ{name}", """السلام عليكم،
{line}
أنا أحمد من الكويت. أسوي فيديوهات إعلانية قصيرة للشركات، وأحب أسوي لكم واحد: مدته {seconds_ar} بسعر رمزي {price_ar}.
يشمل: نسخة طولية للريلز ونسخة عرضية، شعاركم وألوانكم، نصوص متحركة، ومؤثرات صوتية.
طريقة الشغل:
1. ترسلون لي الصور والشعار والبيانات، وتعتمدون الفكرة.
2. يوصلكم تريلر خلال يوم عمل، ولكم عليه تعديل واحد.
3. تدفعون عن طريق {payment}، ويوصلكم الفيديو كامل.
4. لكم تعديل بسيط واحد بعد النسخة النهائية (مثل نص أو لون أو صورة، مو فكرة جديدة)، ويوصلكم بنفس اليوم.
الفيديو كامل يجهز خلال يومين عمل من اعتمادكم واستلامي للصور والبيانات.
نموذج من شغلي: {sample}
إذا يهمكم، ردوا على هالإيميل.
""" + SIGN_AR),
    ("en", "first"): ("A {seconds}-second promo video for {name}", """Hello,
{line}
I'm Ahmad, based in Kuwait. I make short promo videos for businesses, and I'd like to make one for you: {seconds} seconds for {price_en}.
What you get: a vertical and a horizontal version, your logo and colours, animated text and sound effects.
How it works:
1. You send me your photos, logo and details, and approve the idea.
2. You get a trailer within one business day, with one round of changes.
3. You pay by {payment}, and I send the full video.
4. You get one small change after that (such as text, a colour or a photo, not a new concept), delivered the same day.
The full video is ready within 2 business days of your approval and my receiving your material.
A sample of my work: {sample}
Interested? Just reply to this email.
""" + SIGN_EN),
    ("ar", "followup"): ("متابعة: فيديو إعلاني لـ{name}", "السلام عليكم، راسلتكم قبل كم يوم عن فيديو إعلاني مدته {seconds_ar} بسعر {price_ar}. "
                         "إذا يهمكم، يكفي ترد ونبدأ. وهذي آخر رسالة مني بهالموضوع.\n" + SIGN_AR),
    ("en", "followup"): ("Following up: a promo video for {name}", "Hello, I wrote a few days ago about a {seconds}-second promo video for {price_en}. "
                         "If it's of interest, just reply and we can start. This is my last email about it.\n" + SIGN_EN),
}
OPTIONAL = ("sample", "phone", "brand", "address")


def price_ar(price):
    if price in ("1", "2"):
        return {"1": "دينار واحد", "2": "دينارين"}[price]
    return price + (" دنانير" if price.isdigit() and 3 <= int(price) <= 10 else " دينار")


def problem(lead, config):
    """ليش ما نقدر نرسل لهالشركة، أو "" إذا كل شي تمام."""
    if lead["country"] == "KW" and not config["price_kwd"]:
        return "السعر بالدينار فاضي بالإعدادات"
    if lead["country"] != "KW" and not config["price_usd"]:
        return "السعر بالدولار فاضي بالإعدادات"
    if lead["country"] == "US" and not config["address"]:
        return "رسائل أمريكا تحتاج عنوانك البريدي بالإعدادات"
    if not config["payment"]:
        return "طريقة الدفع فاضية بالإعدادات"
    return ""


def render(lead, config, kind="first"):
    """يرجع (العنوان، النص). السطر اللي قيمته الاختيارية فاضية ينحذف كامل."""
    lang = "ar" if lead["country"] == "KW" else "en"
    seconds = int(config["seconds"])
    values = {
        "name": lead["name"], "line": lead["line"] or "", "seconds": str(seconds),
        "seconds_ar": "%d %s" % (seconds, "ثواني" if seconds <= 10 else "ثانية"),
        "price_ar": price_ar(config["price_kwd"]) if config["price_kwd"] else "[السعر]",
        "price_en": ("$" if lead["country"] == "US" else "US$") + (config["price_usd"] or "[price]"),
        **{k: config[k] for k in OPTIONAL + ("payment",)},
    }
    fill = lambda text: re.sub(r"\{(\w+)\}", lambda m: values[m.group(1)], text)
    subject, body = TEMPLATES[lang, kind]
    lines = [fill(line) for line in body.split("\n")
             if not any("{%s}" % k in line and not values[k] for k in OPTIONAL)]
    return fill(subject), "\n".join(lines) + "\n"


def build(lead, config, kind, msgid, now):
    subject, body = render(lead, config, kind)
    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = formataddr(("أحمد" if lead["country"] == "KW" else "Ahmad", config["email"]))
    msg["To"] = lead["email"]
    msg["Subject"] = subject
    msg["Date"] = format_datetime(now.astimezone())
    msg["Message-ID"] = msgid
    msg["List-Unsubscribe"] = "<mailto:%s?subject=STOP>" % config["email"]
    if kind == "followup" and lead["msgid"]:
        msg["In-Reply-To"] = msg["References"] = lead["msgid"]
    msg.set_content(body)
    return msg


# ---------- تجهيز العميل ----------

def get(db, lead_id):
    row = db.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
    if not row:
        raise UserError("العميل مو موجود")
    return row


def add(db, raw, now):
    """إضافة شركة بالإيد."""
    name, country = clean(raw.get("name"), 120), clean(raw.get("country"), 2).upper()
    if not name:
        raise UserError("اكتب اسم الشركة")
    if country not in COUNTRIES:
        raise UserError("الدولة مو مسموحة")
    website = clean(raw.get("website"), 300)
    if website and not web_url(website):
        raise UserError("رابط الموقع مو صحيح")
    cat = clean(raw.get("cat"), 20)
    c = {"name": name, "cat": cat if cat in CAT_NAMES else "", "country": country, "city": clean(raw.get("city"), 80),
         "website": web_url(website), "phone": clean(raw.get("phone"), 60), "score": 100}
    if not add_found(db, [c], now):
        raise UserError("الشركة موجودة من قبل")


def _line_key(lead):
    """السطر بدون اسم الشركة، عشان تبديل الاسم بس ما يعتبر سطر جديد."""
    name = norm(lead["name"])
    return " ".join((" %s " % norm(lead["line"])).replace(" %s " % name, " ").split())


def _is_blocked(db, address):
    return db.execute("SELECT 1 FROM blocked WHERE email=?", (address,)).fetchone() is not None


def prepare(db, lead_id, raw):
    """المراجعة: إيميل وسطر يخص الشركة، وبعدها تصير ready."""
    line, note = clean(raw.get("line"), 400), clean(raw.get("note"), 1000, multiline=True)
    address = parse_email(raw.get("email"))
    with tx(db):
        lead = get(db, lead_id)
        if lead["status"] not in ("new", "ready"):
            raise Conflict("هالعميل مرسلين له من قبل")
        key = _line_key({"name": lead["name"], "line": line})
        if not key:
            raise UserError("اكتب سطر يخص الشركة")
        if _is_blocked(db, address):
            raise UserError("هالإيميل طلب الإيقاف، ما نراسله")
        for other in db.execute("SELECT name, line, email FROM leads WHERE id<>?", (lead_id,)):
            if (other["email"] or "").lower() == address:
                raise UserError("هالإيميل مستخدم لشركة ثانية: %s" % other["name"])
            if other["line"] and (norm(other["line"]) == norm(line) or _line_key(other) == key):
                raise UserError("نفس السطر مكتوب لشركة %s. اكتب سطر يخص هالشركة." % other["name"])
        db.execute("UPDATE leads SET email=?, line=?, note=?, status='ready' WHERE id=?",
                   (address, line, note, lead_id))


# من أي حالة يقدر المستخدم يغير بنفسه، وإلى وين
MANUAL = {
    "unready": (("ready",), "new"),
    "won": (("sent", "replied", "check"), "won"),
    "lost": (("new", "ready", "sent", "replied", "check"), "lost"),
    "confirm": (("check",), "sent"),        # تأكد بنفسه إنها انرسلت
}


def set_status(db, lead_id, action, config, now):
    with tx(db):
        lead = get(db, lead_id)
        if action == "block":
            if lead["email"]:
                _block(db, lead["email"], lead["id"], now)
            db.execute("UPDATE leads SET status='blocked' WHERE id=?", (lead_id,))
            return
        if action == "reopen":
            if lead["status"] not in ("won", "lost"):
                raise Conflict("الحالة تغيرت، حدثنا الصفحة")
            status = "replied" if lead["sent_at"] else "new"
        else:
            allowed, status = MANUAL[action]
            if lead["status"] not in allowed:
                raise Conflict("الحالة تغيرت، حدثنا الصفحة")
        db.execute("UPDATE leads SET status=? WHERE id=?", (status, lead_id))
        if status == "won" and not db.execute("SELECT 1 FROM orders WHERE lead_id=?", (lead_id,)).fetchone():
            kuwait = lead["country"] == "KW"
            orders.create(db, {"name": lead["name"], "currency": "KWD" if kuwait else "USD",
                               "price": config["price_kwd" if kuwait else "price_usd"],
                               "contact": " / ".join(filter(None, (lead["phone"], lead["email"])))},
                          now.date(), lead_id)


def _log(db, lead_id, address, kind, now):
    return db.execute("INSERT INTO log (lead_id, email, kind, at) VALUES (?,?,?,?)",
                      (lead_id, address, kind, stamp(now))).lastrowid


def _block(db, address, lead_id, now):
    """إيقاف نهائي للإيميل ولكل عميل عليه نفس الإيميل."""
    if not _is_blocked(db, address):
        db.execute("INSERT INTO blocked (email, at) VALUES (?,?)", (address, stamp(now)))
        _log(db, lead_id, address, "blocked", now)
    db.execute("UPDATE leads SET status='blocked' WHERE lower(email)=lower(?) AND status<>'won'", (address,))


# ---------- الإرسال ----------

# unsure تنكتب قبل الإرسال، وتتغير بعد التأكيد. لو طفى الجهاز بالنص تبقى unsure وما تنعاد.
COUNTED = ("sent", "followup", "unsure")
ATTEMPTS = COUNTED + ("refused",)


class Mailer:
    """بيانات Gmail. كلمة المرور بالذاكرة فقط."""

    def __init__(self, password="", smtp=None, imap=None):
        self._password = password
        self._smtp = smtp or (lambda: smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30,
                                                       context=ssl.create_default_context()))
        self._imap = imap or (lambda: imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=60,
                                                        ssl_context=ssl.create_default_context()))

    @property
    def ready(self):
        return bool(self._password)

    def _open(self, factory, address):
        if not address:
            raise UserError("اكتب إيميلك بالإعدادات أول")
        if not self.ready:
            raise UserError("كلمة مرور التطبيق ناقصة. وقف اللوحة وشغلها من جديد واكتبها.")
        try:
            connection = factory()
        except (OSError, smtplib.SMTPException, imaplib.IMAP4.error):
            raise UserError("ما قدرنا نوصل لخادم الإيميل. تأكد من الإنترنت.") from None
        try:
            connection.login(address, self._password)
        except (OSError, smtplib.SMTPException, imaplib.IMAP4.error) as e:
            _close(connection)
            if isinstance(e, (smtplib.SMTPAuthenticationError, imaplib.IMAP4.error)) and not isinstance(e, imaplib.IMAP4.abort):
                raise UserError("الإيميل أو كلمة مرور التطبيق غلط") from None
            raise UserError("انقطع الاتصال بخادم الإيميل وقت الدخول") from None
        return connection

    def smtp(self, address):
        return self._open(self._smtp, address)

    def imap(self, address):
        return self._open(self._imap, address)


def _close(connection):
    try:
        connection.quit() if isinstance(connection, smtplib.SMTP) else connection.logout()
    except (OSError, smtplib.SMTPException, imaplib.IMAP4.error):
        pass


def sent_today(db, now):
    return db.execute("SELECT count(*) FROM log WHERE kind IN (%s) AND substr(at,1,10)=?" % ",".join("?" * len(COUNTED)),
                      (*COUNTED, now.date().isoformat())).fetchone()[0]


def pause_left(db, now):
    """كم ثانية باقي على الفاصل من آخر محاولة، حتى لو اللوحة انطفت وانفتحت."""
    last = db.execute("SELECT max(at) FROM log WHERE kind IN (%s)" % ",".join("?" * len(ATTEMPTS)), ATTEMPTS).fetchone()[0]
    if not last:
        return 0
    return min(INTERVAL, max(0, INTERVAL - (now - datetime.fromisoformat(last)).total_seconds()))


def queue(db, kind, now):
    if kind == "first":
        return db.execute("SELECT * FROM leads WHERE status='ready' ORDER BY score DESC, id").fetchall()
    return db.execute("SELECT * FROM leads WHERE status='sent' AND followup_at IS NULL AND sent_at<=? ORDER BY sent_at",
                      (stamp(now - timedelta(days=FOLLOWUP_DAYS)),)).fetchall()


class Stop(Exception):
    """يوقف دفعة الإرسال مع سبب واضح."""


def _send_one(db, lead_id, kind, config, mailer, now):
    smtp = mailer.smtp(config["email"])     # أي مشكلة هني قبل ما نلمس العميل
    try:
        with tx(db):
            lead = get(db, lead_id)
            if lead["id"] not in [r["id"] for r in queue(db, kind, now())]:
                return
            if _is_blocked(db, lead["email"]):
                db.execute("UPDATE leads SET status='blocked' WHERE id=?", (lead_id,))
                return
            if sent_today(db, now()) >= config["daily_limit"]:
                return
            msgid = make_msgid(domain=config["email"].split("@")[1])
            message = build(lead, config, kind, msgid, now())
            log_id = _log(db, lead_id, lead["email"], "unsure", now())
            if kind == "first":
                db.execute("UPDATE leads SET status='check', msgid=?, sent_at=? WHERE id=?", (msgid, stamp(now()), lead_id))
            else:
                db.execute("UPDATE leads SET status='check', followup_at=? WHERE id=?", (stamp(now()), lead_id))

        def finish(log_kind, status, unsend=False):
            with tx(db):
                db.execute("UPDATE log SET kind=?, at=? WHERE id=?", (log_kind, stamp(now()), log_id))
                db.execute("UPDATE leads SET status=? WHERE id=? AND status='check'", (status, lead_id))
                if unsend and kind == "first":
                    db.execute("UPDATE leads SET msgid=NULL, sent_at=NULL WHERE id=?", (lead_id,))
                elif unsend and status == "sent":
                    db.execute("UPDATE leads SET followup_at=NULL WHERE id=?", (lead_id,))

        before = "ready" if kind == "first" else "sent"
        try:
            smtp.send_message(message, config["email"], [lead["email"]])
        except smtplib.SMTPRecipientsRefused as e:
            code = next(iter(e.recipients.values()))[0]
            if code < 500:
                finish("failed", before, unsend=True)
                raise Stop("الخادم رفض مؤقتاً (%d). جرب بعدين." % code)
            finish("refused", "new" if kind == "first" else "check", unsend=True)   # الإيميل غلط
        except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as e:
            finish("failed", before, unsend=True)
            raise Stop("الخادم رفض الإرسال (%d). ما انرسلت الرسالة." % e.smtp_code)
        except (OSError, smtplib.SMTPException):
            # انقطع بالنص: يمكن وصلت ويمكن لا. تبقى check وما تنعاد.
            raise Stop("انقطع الاتصال وقت الإرسال لـ%s. حطيناها «تأكد منها» وما راح تنعاد." % lead["name"])
        else:
            finish("sent" if kind == "first" else "followup", "sent")
    finally:
        _close(smtp)


def send_all(db, load_config, mailer, stop, report=lambda text: None, kind="first", now=datetime.now, wait=None):
    """يرسل الدفعة وحدة وحدة. يرجع نص النتيجة. wait(ثواني) ترجع True إذا انضغط إيقاف."""
    wait = wait or stop.wait
    start = sent_today(db, now())
    tried = set()

    def summary(reason=""):
        done = sent_today(db, now()) - start
        return ("انرسلت %s. " % orders.count(done, "رسالة", "رسالتين", "رسائل").replace("واحد", "وحدة") if done > 0 else "") + reason

    while True:
        if stop.is_set():
            return summary("وقفنا الإرسال.")
        config = load_config()
        waiting = [l for l in queue(db, kind, now()) if l["id"] not in tried]
        fine = [l for l in waiting if not problem(l, config)]
        if not fine:
            reasons = sorted({problem(l, config) for l in waiting})
            if reasons:
                return summary("ما انرسل لـ%d: %s." % (len(waiting), "، ".join(reasons)))
            return summary("خلصنا.")
        if sent_today(db, now()) >= config["daily_limit"]:
            return summary("وصلنا حد اليوم. الباقي (%d) يكمل بكرة." % len(fine))
        pause = pause_left(db, now())
        if pause > 0:
            report("ننتظر دقيقة بين الرسائل. الباقي %d." % len(fine))
            if wait(pause):
                return summary("وقفنا الإرسال.")
            continue        # نقرا كل شي من جديد بعد الانتظار
        lead = fine[0]
        tried.add(lead["id"])
        report("نرسل لـ%s" % lead["name"])
        try:
            _send_one(db, lead["id"], kind, config, mailer, now)
        except Stop as e:
            return summary(str(e))


# ---------- الردود ----------

FREE_MAIL = {"gmail.com", "googlemail.com", "hotmail.com", "outlook.com", "live.com", "yahoo.com", "icloud.com",
             "me.com", "msn.com", "aol.com", "proton.me", "protonmail.com", "orange.fr", "free.fr", "wanadoo.fr",
             "laposte.net", "sfr.fr", "ziggo.nl", "kpnmail.nl", "btinternet.com", "eircom.net", "hotmail.co.uk",
             "yahoo.co.uk", "hotmail.fr", "yahoo.fr"}
HEADERS = ("FROM SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES AUTO-SUBMITTED "
           "X-AUTOREPLY PRECEDENCE CONTENT-TYPE X-FAILED-RECIPIENTS")
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def says_stop(text):
    text = norm(text)
    return any(w in text for w in ("ايقاف", "الغاء", "لا تراسل")) or bool(re.search(r"\b(stop|unsubscribe\w*)\b", text))


class _Text(HTMLParser):
    SKIP = ("style", "script", "head", "blockquote")

    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag in self.SKIP
        if tag in ("br", "p", "div", "tr", "li"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def _part_text(part):
    payload = part.get_payload(decode=True) or b""
    try:
        return payload.decode(part.get_content_charset() or "utf-8", "replace")
    except LookupError:
        return payload.decode("utf-8", "replace")


def reply_text(msg, lead_name=""):
    """كلام العميل نفسه فقط. رسالتنا المقتبسة فيها STOP وإيقاف، فلازم تنشال."""
    parts = {}
    for part in msg.walk():
        if part.get_content_type() in ("text/plain", "text/html") and part.get_content_disposition() != "attachment":
            parts.setdefault(part.get_content_type(), _part_text(part))
    text = parts.get("text/plain", "")
    if not text.strip() and "text/html" in parts:
        parser = _Text()
        parser.feed(parts["text/html"])
        text = "".join(parser.out)
    text = text.replace("\r\n", "\n").replace("\u00a0", " ").replace("’", "'")
    # سطر الإيقاف حقنا، حتى لو برنامج الإيميل كسره على سطرين
    for ours in (STOP_AR, STOP_EN):
        text = re.sub(r"[\s>*]+".join(re.escape(w) for w in ours.split()), " ", text)
    outlook = re.search(r"^\s*(-{2,}\s*(Original|Forwarded) .*|_{10,}|\*?(From|Sent|De|Van|من)\s*:\*?\s.+)$", text, re.M | re.I)
    if outlook:
        text = text[:outlook.start()]
    header = re.search(r"^[^\n>]*(\n[^\n>]+)?\b(wrote|كتب|a écrit|schreef)\b[^\n]*:\s*$", text, re.M | re.I)
    if header:
        quoted = re.search(r"^\s*>", text[header.end():], re.M)
        # مع علامات > ممكن يكون الرد تحت الاقتباس، فما نقص اللي بعده
        text = text[:header.start()] + ("\n" + text[header.end():] if quoted else "")
    text = "\n".join(line for line in text.split("\n") if not line.lstrip().startswith(">"))
    return text.replace(lead_name, " ") if lead_name else text


def _folders(imap):
    """كل البريد مع السبام، عشان ما يفوتنا رد مؤرشف. وإذا ما لقيناهم، الوارد."""
    found = {}
    for raw in imap.list()[1] or []:
        match = re.match(rb'\((.*?)\) (?:"[^"]*"|NIL) (.+)$', raw) if isinstance(raw, bytes) else None
        for flag in (b"\\All", b"\\Junk"):
            if match and flag in match.group(1).split():
                found[flag] = match.group(2).decode("ascii", "replace")
    return [found.get(b"\\All", "INBOX")] + ([found[b"\\Junk"]] if b"\\Junk" in found else [])


def _fetch(imap, uids, what):
    """يرجع {uid: bytes}"""
    kind, data = imap.uid("FETCH", ",".join(uids), "(UID %s)" % what)
    if kind != "OK":
        raise UserError("خادم الإيميل ما رد على الفحص")
    out = {}
    for i, item in enumerate(data):
        if isinstance(item, tuple):
            after = data[i + 1] if i + 1 < len(data) and isinstance(data[i + 1], bytes) else b""
            uid = re.search(rb"UID (\d+)", item[0]) or re.search(rb"UID (\d+)", after)
            if uid:
                out[uid.group(1).decode()] = item[1]
    return out


def _parse(raw):
    return email.message_from_bytes(raw, policy=email.policy.compat32)


def _header(msg, name):
    try:
        return str(email.header.make_header(email.header.decode_header(str(msg.get(name, "")))))
    except (ValueError, LookupError, UnicodeError):
        return str(msg.get(name, ""))


def _match(msg, sender, sent):
    """العميل صاحب الرد: برقم الرسالة، أو بالإيميل، أو بنفس الدومين."""
    refs = " ".join(str(msg.get(h, "")) for h in ("In-Reply-To", "References"))
    for lead in sent:
        if lead["msgid"] and lead["msgid"] in refs:
            return lead
    try:
        at = parsedate_to_datetime(str(msg.get("Date", "")))
        at = at.astimezone().replace(tzinfo=None) if at.tzinfo else at
    except (TypeError, ValueError, OverflowError):
        at = None
    domain = sender.rpartition("@")[2]
    later = [l for l in sent if at is None or at >= datetime.fromisoformat(l["sent_at"]) - timedelta(minutes=2)]
    return (next((l for l in later if l["email"] == sender), None)
            or next((l for l in later if domain and domain not in FREE_MAIL and l["email"].endswith("@" + domain)), None))


def check_replies(db, config, mailer, now=datetime.now):
    """يقرا الردود بدون ما يغير شي بالبريد. تكراره ما يأثر."""
    sent = db.execute("SELECT * FROM leads WHERE sent_at IS NOT NULL AND email<>'' ORDER BY sent_at DESC").fetchall()
    result = {"replied": 0, "blocked": 0, "bounced": 0}
    if not sent:
        return result
    since = max(datetime.fromisoformat(sent[-1]["sent_at"]), now() - timedelta(days=90)) - timedelta(days=1)
    criteria = "SINCE %d-%s-%d" % (since.day, MONTHS[since.month - 1], since.year)
    imap = mailer.imap(config["email"])
    try:
        for folder in _folders(imap):
            if imap.select(folder, readonly=True)[0] != "OK":
                raise UserError("ما قدرنا نفتح البريد")
            kind, data = imap.uid("SEARCH", criteria)
            if kind != "OK":
                raise UserError("خادم الإيميل ما رد على الفحص")
            uids = (data[0] or b"").decode().split()
            for i in range(0, len(uids), 200):
                headers = _fetch(imap, uids[i:i + 200], "BODY.PEEK[HEADER.FIELDS (%s)]" % HEADERS)
                for uid, raw in headers.items():
                    _one_reply(db, imap, uid, _parse(raw), sent, config, now, result)
    except (OSError, imaplib.IMAP4.error):
        raise UserError("انقطع الاتصال وقت فحص الردود. جرب مرة ثانية.") from None
    finally:
        _close(imap)
    return result


def _one_reply(db, imap, uid, head, sent, config, now, result):
    sender = next((a.lower() for _, a in getaddresses([str(head.get("From", ""))]) if "@" in a), "")
    if not sender or sender == config["email"]:
        return
    failed = str(head.get("X-Failed-Recipients", "")).lower()
    bounce = sender.split("@")[0] in ("mailer-daemon", "postmaster") or "multipart/report" in str(head.get("Content-Type", "")).lower()
    if bounce:
        lead = next((l for l in sent if l["email"] in failed), None) or _match(head, "", sent)
        if lead:
            with tx(db):
                if db.execute("UPDATE leads SET status='check' WHERE id=? AND status='sent'", (lead["id"],)).rowcount:
                    _log(db, lead["id"], lead["email"], "bounce", now())
                    result["bounced"] += 1
        return
    if (str(head.get("Auto-Submitted", "no")).lower().split(";")[0].strip() != "no" or head.get("X-Autoreply")
            or str(head.get("Precedence", "")).lower() == "auto_reply"):
        return      # رد آلي، مو من شخص
    lead = _match(head, sender, sent)
    subject = _header(head, "Subject").strip()
    bare = norm(subject) in ("stop", "unsubscribe", "ايقاف", "الغاء")
    if not lead and not bare:
        return      # بريد شخصي أو نشرات، ما نفتحه
    stop = bare
    if lead and not stop:
        body = _fetch(imap, [uid], "BODY.PEEK[]<0.500000>").get(uid, b"")
        stop = says_stop(reply_text(_parse(body), lead["name"]))
    with tx(db):
        if stop:
            for address in {sender, lead["email"] if lead else sender}:
                if not _is_blocked(db, address):
                    result["blocked"] += 1 if address == (lead["email"] if lead else sender) else 0
                _block(db, address, lead["id"] if lead else None, now())
        elif db.execute("UPDATE leads SET status='replied' WHERE id=? AND status IN ('sent','check')", (lead["id"],)).rowcount:
            _log(db, lead["id"], sender, "reply", now())
            result["replied"] += 1


# ---------- العرض والتصدير ----------

def overview(db, config, mailer, now):
    leads = [dict(r, cat_name=CAT_NAMES.get(r["cat"], ""),
                  problem=problem(r, config) if r["status"] == "ready" else "")
             for r in db.execute("SELECT * FROM leads ORDER BY score DESC, id")]
    counts = {s: sum(l["status"] == s for l in leads) for s in LEAD_STATUSES}
    return {"leads": leads, "counts": counts, "sent_today": sent_today(db, now), "limit": config["daily_limit"],
            "connected": bool(mailer.ready and config["email"]), "cities": config["cities"].split("; ")}


def to_csv(db):
    out = io.StringIO()
    writer = csv.writer(out)
    columns = "id name cat country city website phone email line note score status sent_at followup_at created".split()
    writer.writerow(columns)

    def safe(value):
        # خلية تبدأ بهالرموز ينفذها Excel كمعادلة. رقم التلفون بـ + مستثنى.
        text = "" if value is None else str(value)
        return "'" + text if text[:1] in "=+-@\t\r" and text and not re.fullmatch(r"\+[\d\s()-]+", text) else text
    for row in db.execute("SELECT * FROM leads ORDER BY id"):
        writer.writerow([safe(row[c]) for c in columns])
    return ("\ufeff" + out.getvalue()).encode("utf-8")


class Jobs:
    """شغل بالخلفية: بحث، إرسال، ردود. وحدة من كل نوع بالمرة."""

    def __init__(self):
        self._lock, self._threads = threading.Lock(), {}
        self.state, self.stop = {}, threading.Event()

    def start(self, name, work):
        """work(report) ترجع نص النتيجة."""
        with self._lock:
            if self.running(name):
                raise UserError("هالشي شغال الحين")
            if name == "send":
                self.stop.clear()
            self.state[name] = {"running": True, "text": "", "error": False}

            def report(text):
                self.state[name] = {"running": True, "text": text, "error": False}

            def run():
                try:
                    done = {"running": False, "text": work(report), "error": False}
                except UserError as e:
                    done = {"running": False, "text": str(e), "error": True}
                except Exception:
                    done = {"running": False, "text": "صار خطأ. التفاصيل بشاشة التشغيل.", "error": True}
                    self.state[name] = done
                    raise
                self.state[name] = done
            self._threads[name] = threading.Thread(target=run, name=name, daemon=True)
            self._threads[name].start()

    def running(self, name):
        return self.state.get(name, {}).get("running", False)

    def close(self):
        """يعطي الرسالة اللي قاعدة تنرسل فرصة تخلص."""
        self.stop.set()
        thread = self._threads.get("send")
        if thread:
            thread.join(35)
