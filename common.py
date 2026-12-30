"""مشترك بين اللوحة والعملاء والطلبات: قاعدة البيانات، الإعدادات، تنظيف النصوص."""
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data.db"
CONFIG_PATH = ROOT / "config.json"

COUNTRIES = ("KW", "US", "GB", "IE", "FR", "NL")
CURRENCIES = {"KWD": 3, "USD": 2}  # العملة وعدد الخانات العشرية
LEAD_STATUSES = ("new", "ready", "sent", "replied", "won", "lost", "blocked", "check")

DEFAULTS = {
    "brand": "",
    "seconds": 10,
    "price_kwd": "",
    "price_usd": "",
    "payment": "PayPal",
    "sample": "",
    "phone": "",
    "address": "",
    "email": "",
    "cities": "KW",
    "daily_limit": 15,
}


class UserError(Exception):
    """خطأ نصه ينعرض للمستخدم."""


class Conflict(UserError):
    """الحالة تغيرت من آخر مرة انعرضت فيها الصفحة."""


# ---------- النصوص والأرقام ----------

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫", "01234567890123456789.")
# علامات تقلب اتجاه النص وتخدع القارئ
_BIDI = set("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def digits(value):
    return str(value).translate(_DIGITS)


def clean(value, limit=200, multiline=False):
    """ينظف أي نص جاي من برا: يشيل رموز التحكم ويقص الطول."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFC", str(value)).replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for ch in text:
        if ch in "\n\t":
            out.append(ch if multiline else " ")
        elif ch not in _BIDI and unicodedata.category(ch) not in ("Cc", "Cs"):
            out.append(ch)
    text = "".join(out)
    if not multiline:
        text = re.sub(r"\s+", " ", text)
    return text.strip()[:limit].strip()


def parse_price(value, currency):
    """يرجع السعر نص عشري موحد، أو "" إذا فاضي."""
    text = digits(clean(value, 40))
    if not text:
        return ""
    places = CURRENCIES[currency]
    # صيغة بسيطة فقط: الفاصلة مرفوضة لأن 1,500 تنقرا بطريقتين
    if not re.fullmatch(r"\d{1,7}(\.\d+)?", text):
        raise UserError("السعر لازم يكون رقم، مثل 15 أو 15.5")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise UserError("السعر لازم يكون رقم")
    if number != number.quantize(Decimal(1).scaleb(-places)):
        raise UserError("السعر فيه خانات عشرية أكثر من اللازم")
    return format_number(number)


def format_number(number):
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


# ---------- قاعدة البيانات ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, cat TEXT, country TEXT, city TEXT,
    website TEXT, phone TEXT, email TEXT, line TEXT, note TEXT,
    score INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN (%s)),
    msgid TEXT, sent_at TEXT, followup_at TEXT, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blocked (
    email TEXT PRIMARY KEY COLLATE NOCASE, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER, email TEXT, kind TEXT NOT NULL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER, name TEXT NOT NULL, contact TEXT,
    price TEXT, currency TEXT NOT NULL DEFAULT 'KWD',
    due_override TEXT, note TEXT, created TEXT NOT NULL,
    material_at TEXT, concept_at TEXT, trailer_at TEXT, trailer_ok_at TEXT,
    paid_at TEXT, full_at TEXT, closed_at TEXT,
    rev1_asked TEXT, rev1_done TEXT, rev2_asked TEXT, rev2_done TEXT
);
""" % ",".join("'%s'" % s for s in LEAD_STATUSES)


def connect(path=None, **options):
    db = sqlite3.connect(str(path or DB_PATH), timeout=10, isolation_level=None, **options)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


@contextmanager
def tx(db):
    """يقفل الكتابة من أول القراءة، عشان ضغطتين مع بعض ما تتداخل."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


# ---------- الإعدادات ----------

def load_config(path=None):
    path = Path(path or CONFIG_PATH)
    config = dict(DEFAULTS)
    if path.exists():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
            config.update({k: stored[k] for k in DEFAULTS if k in stored})
        except (ValueError, TypeError):
            raise UserError("ملف config.json خربان. صلحه أو احذفه وعيد كتابة الإعدادات.")
    return config


def parse_email(value):
    """إيميل واحد صحيح، أو خطأ. الفواصل مرفوضة عشان ما تصير رسالة لأكثر من شخص."""
    text = clean(value, 254).lower()
    if (not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", text)
            or ".." in text or text[0] == "." or ".@" in text):
        raise UserError("الإيميل مو صحيح")
    return text


def parse_cities(text):
    """KW; GB:London; US:Austin  ->  [("KW", ""), ("GB", "London"), ("US", "Austin")]"""
    out = []
    for part in re.split(r"[;؛\n]", text or ""):
        part = clean(part, 100)
        if not part:
            continue
        country, _, city = part.partition(":")
        item = (country.strip().upper(), city.strip())
        if item[0] not in COUNTRIES:
            raise UserError("الدولة %s مو مسموحة. المسموح: %s" % (item[0], ", ".join(COUNTRIES)))
        if item[0] != "KW" and not item[1]:
            raise UserError("اكتب المدينة بعد الدولة، مثل %s:London" % item[0])
        if item not in out:
            out.append(item)
    return out


def _whole(value, low, high, label):
    text = digits(clean(value, 10))
    if not re.fullmatch(r"\d+", text) or not low <= int(text) <= high:
        raise UserError("%s لازم يكون رقم من %d إلى %d" % (label, low, high))
    return int(text)


def validate_config(raw):
    config = {k: clean(raw.get(k, DEFAULTS[k]), 300, multiline=(k in ("address", "cities")))
              for k in DEFAULTS}
    config["seconds"] = _whole(config["seconds"], 3, 120, "المدة")
    config["daily_limit"] = _whole(config["daily_limit"], 1, 50, "الحد اليومي")
    for key, currency in (("price_kwd", "KWD"), ("price_usd", "USD")):
        config[key] = parse_price(config[key], currency)
        if config[key] == "0":
            raise UserError("السعر لازم يكون أكبر من صفر، أو خله فاضي")
    if config["sample"]:
        url = urlsplit(config["sample"])
        if url.scheme not in ("http", "https") or not url.netloc:
            raise UserError("رابط النموذج لازم يبدأ بـ https://")
    if config["email"]:
        config["email"] = parse_email(config["email"])
    config["cities"] = "; ".join(c + (":" + t if t else "") for c, t in parse_cities(config["cities"]))
    return config


def save_config(raw, path=None):
    path = Path(path or CONFIG_PATH)
    config = validate_config(raw)
    fd, temp = tempfile.mkstemp(dir=str(path.parent), prefix=".config-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        os.replace(temp, str(path))
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise
    return config
