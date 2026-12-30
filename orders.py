"""الطلبات والمواعيد."""
import re
from datetime import date, timedelta
from decimal import Decimal

from common import (CURRENCIES, Conflict, UserError, clean, digits,
                    format_number, parse_price, tx)

STEPS = ["material", "concept", "trailer", "trailer_ok", "paid", "full", "closed"]
OWNER = {"material": "client", "concept": "client", "trailer": "me",
         "trailer_ok": "client", "paid": "client", "full": "me", "closed": "client"}
# الخطوة اللي ينطلب فيها كل تعديل
REVISION = {"trailer_ok": "rev1", "closed": "rev2"}

WAITING = {
    "material": "ننتظر الصور والشعار والبيانات",
    "concept": "ننتظر اعتماد الفكرة",
    "trailer": "سو التريلر وأرسله",
    "trailer_ok": "ننتظر موافقته على التريلر",
    "paid": "ننتظر الدفع",
    "full": "أرسل الفيديو كامل",
    "closed": "انرسل الفيديو. ننتظر تعديله أو نسكر الطلب",
}
DELIVERABLE = {"trailer": "تريلر", "full": "فيديو كامل", "rev1": "تعديل التريلر", "rev2": "تعديل الفيديو"}
DAYS = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]


# ---------- المواعيد ----------

def add_workdays(d, n):
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() not in (4, 5):   # الجمعة والسبت
            n -= 1
    return d


def deadlines(material, concept, paid=None, override=None):
    """كل القيم date. ترجع (موعد التريلر، موعد الفيديو كامل)."""
    if not (material and concept):
        return None, override
    start = max(material, concept)
    full = add_workdays(start, 2)
    if paid and paid > full:
        full = paid
    return add_workdays(start, 1), override or full


def _date(value):
    return date.fromisoformat(value) if value else None


def order_deadlines(o):
    paid, override = _date(o["paid_at"]), _date(o["due_override"])
    if paid and override and paid > override:
        override = paid     # تأخر الدفع عن الموعد اليدوي: الموعد يوم الدفع
    return deadlines(_date(o["material_at"]), _date(o["concept_at"]), paid, override)


# ---------- حالة الطلب ----------

def current_step(o):
    """أول خطوة ما لها تاريخ، أو None إذا الطلب مكتمل."""
    return next((s for s in STEPS if not o[s + "_at"]), None)


def revision_state(o, step):
    """(اسم التعديل، حالته): none ما انطلب، pending علي، done تسلم."""
    rev = REVISION.get(step)
    if not rev:
        return None, None
    if not o[rev + "_asked"]:
        return rev, "none"
    return rev, "done" if o[rev + "_done"] else "pending"


def whatsapp(contact):
    """رابط واتساب إذا الرقم واضح. بدون مفتاح دولة نقبل الكويتي فقط."""
    for match in re.finditer(r"\+?\d[\d\s\-()]{6,}\d", digits(contact or "")):
        number = re.sub(r"\D", "", match.group())
        if match.group().startswith("+"):
            pass
        elif number.startswith("00"):
            number = number[2:]
        elif len(number) == 8 and number[0] in "4569":
            number = "965" + number
        elif not (len(number) == 11 and number.startswith("965")):
            continue
        if 8 <= len(number) <= 15 and number[0] != "0":
            return "https://wa.me/" + number
    return ""


def view(o, today):
    """كل اللي تحتاجه اللوحة عن الطلب."""
    step = current_step(o)
    rev, rev_state = revision_state(o, step)
    trailer_due, full_due = order_deadlines(o)
    pending = rev_state == "pending"
    out = dict(o)
    out.update(step=step, done=step is None, revision=rev_state, late_days=0, due=None,
               due_on_payment=False, task="", whatsapp=whatsapp(o["contact"]))
    deliveries = []

    if step is None:
        out.update(owner=None, waiting="الطلب مكتمل")
    elif pending:
        due = _date(o[rev + "_asked"])
        out.update(owner="me", waiting="سلّم " + DELIVERABLE[rev], task=DELIVERABLE[rev])
        deliveries.append(due)
        if rev == "rev1" and full_due:
            deliveries.append(full_due)
    else:
        out.update(owner=OWNER[step], waiting=WAITING[step], task=DELIVERABLE.get(step, ""))
        if step == "trailer_ok" and rev_state == "done":
            out["waiting"] = "سلّمت التعديل. ننتظر موافقته على التريلر"
        if step == "closed" and rev_state == "done":
            out["waiting"] = "سلّمت التعديل. سكّر الطلب"
        due = trailer_due if step == "trailer" else None if step == "closed" else full_due
        if step == "trailer":
            deliveries.append(trailer_due)
        if step != "closed" and full_due:
            deliveries.append(full_due)
        if step in ("trailer_ok", "paid") and due and due < today:
            due, deliveries = None, []
            out["due_on_payment"] = True

    if step is not None and due:
        out["due"] = due.isoformat()
        if out["owner"] == "me" and due < today:
            out["late_days"] = (today - due).days
    out["deliveries"] = sorted({d.isoformat() for d in deliveries})
    return out


# ---------- ملخص الصفحة ----------

def count(n, one, two, few):
    """2 -> طلبين، 5 -> 5 طلبات، 12 -> 12 طلب."""
    if n == 1:
        return one + " واحد"
    if n == 2:
        return two
    return "%d %s" % (n, few if 3 <= n % 100 <= 10 else one)


def headline(views, today):
    mine = [v for v in views if v["owner"] == "me" and v["due"]]
    late = [v for v in mine if v["late_days"]]
    now = [v for v in mine if v["due"] == today.isoformat()]
    text = ("عليك اليوم " + count(len(now), "تسليم", "تسليمين", "تسليمات")) if now else "ما عليك تسليم اليوم"
    if late:
        text += "، ومتأخر عليك " + count(len(late), "طلب", "طلبين", "طلبات")
    todo = late + now
    detail = "، ".join("%s لـ%s" % (v["task"], v["name"]) for v in todo[:3])
    if len(todo) > 3:
        detail += "، وغيرها"
    if not todo:
        coming = sorted((v["due"], v["task"], v["name"]) for v in mine)
        if coming:
            detail = "أقرب تسليم %s: %s لـ%s" % (DAYS[date.fromisoformat(coming[0][0]).weekday()],
                                                 coming[0][1], coming[0][2])
    return {"text": text, "detail": detail, "late": len(late), "today": len(now)}


def totals(rows):
    """مجاميع كل عملة بروحها."""
    out = {}
    for o in rows:
        if not o["price"]:
            continue
        t = out.setdefault(o["currency"], {"active": Decimal(0), "unpaid": Decimal(0), "paid": Decimal(0)})
        price = Decimal(o["price"])
        if not o["closed_at"]:
            t["active"] += price
        t["paid" if o["paid_at"] else "unpaid"] += price
    return [dict(currency=c, **{k: format_number(v) for k, v in out[c].items()})
            for c in CURRENCIES if c in out]


def dashboard(db, today):
    rows = db.execute("SELECT * FROM orders").fetchall()
    views = [view(o, today) for o in rows]
    # المتأخر أول (الأقدم قبل)، بعدها الأقرب موعد، بعدها اللي ما له موعد، وآخر شي المكتمل
    views.sort(key=lambda v: (v["done"], -v["late_days"], v["due"] or "9999", v["owner"] != "me", v["id"]))
    week = []
    for i in range(7):
        day = today + timedelta(days=i)
        week.append({"date": day.isoformat(), "off": day.weekday() in (4, 5),
                     "count": sum(day.isoformat() in v["deliveries"] for v in views)})
    return {"today": today.isoformat(), "headline": headline(views, today), "week": week,
            "totals": totals(rows), "active": sum(not v["done"] for v in views),
            "unpriced": sum(not v["done"] and not v["price"] for v in views), "orders": views}


# ---------- العمليات ----------

def get(db, order_id):
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        raise UserError("الطلب مو موجود")
    return row


def _fields(raw):
    name = clean(raw.get("name"), 120)
    if not name:
        raise UserError("اكتب اسم العميل")
    currency = clean(raw.get("currency") or "KWD", 3).upper()
    if currency not in CURRENCIES:
        raise UserError("العملة لازم تكون KWD أو USD")
    due = clean(raw.get("due_override"), 10)
    if due:
        try:
            due = date.fromisoformat(due).isoformat()
        except ValueError:
            raise UserError("موعد التسليم مو صحيح")
    return {"name": name, "contact": clean(raw.get("contact"), 200),
            "price": parse_price(raw.get("price"), currency) or None, "currency": currency,
            "due_override": due or None, "note": clean(raw.get("note"), 2000, multiline=True)}


def create(db, raw, today, lead_id=None):
    f = _fields(raw)
    return db.execute(
        "INSERT INTO orders (lead_id, created, name, contact, price, currency, due_override, note)"
        " VALUES (?,?,?,?,?,?,?,?)", (lead_id, today.isoformat(), *f.values())).lastrowid


def edit(db, order_id, raw):
    f = _fields(raw)
    with tx(db):
        o = get(db, order_id)
        if o["paid_at"] and f["price"] is None:
            raise UserError("الطلب مدفوع، ما يصير بدون سعر")
        db.execute("UPDATE orders SET %s WHERE id=?" % ", ".join(k + "=?" for k in f),
                   (*f.values(), order_id))


def _set(db, order_id, column, value):
    # اسم العمود من قوائم ثابتة بالكود فقط
    db.execute("UPDATE orders SET %s=? WHERE id=?" % column, (value, order_id))


def advance(db, order_id, expected, today):
    """يسجل الخطوة الجاية. expected هي اللي شافها المستخدم، عشان ضغطتين ما تنط خطوتين."""
    with tx(db):
        o = get(db, order_id)
        step = current_step(o)
        rev, state = revision_state(o, step)
        action = rev if state == "pending" else step
        if action is None:
            raise UserError("الطلب مكتمل")
        if action != expected:
            raise Conflict("الطلب تغير، حدثنا الصفحة")
        if step == "paid" and not o["price"]:
            raise UserError("اكتب سعر الطلب قبل ما تسجل الدفع")
        _set(db, order_id, rev + "_done" if state == "pending" else step + "_at", today.isoformat())


def ask_revision(db, order_id, today):
    with tx(db):
        o = get(db, order_id)
        rev, state = revision_state(o, current_step(o))
        if rev is None:
            raise UserError("التعديل ينطلب بعد إرسال التريلر أو بعد إرسال الفيديو كامل")
        if state != "none":
            raise UserError("استخدم العميل تعديله الوحيد بهالمرحلة")
        _set(db, order_id, rev + "_asked", today.isoformat())


def step_back(db, order_id):
    """يرجع آخر شي تسجل على الطلب."""
    with tx(db):
        o = get(db, order_id)
        step = current_step(o)
        rev, state = revision_state(o, step)
        if state in ("pending", "done"):
            column = rev + ("_asked" if state == "pending" else "_done")
        else:
            index = STEPS.index(step) if step else len(STEPS)
            if index == 0:
                raise UserError("الطلب بأول خطوة")
            column = STEPS[index - 1] + "_at"
        _set(db, order_id, column, None)


def delete(db, order_id):
    """يحذف الطلب ويرجع بياناته عشان التراجع. ملفات orders/<id> تبقى مكانها."""
    with tx(db):
        row = dict(get(db, order_id))
        db.execute("DELETE FROM orders WHERE id=?", (order_id,))
    return row


def restore(db, row):
    db.execute("INSERT INTO orders (%s) VALUES (%s)" % (", ".join(row), ",".join("?" * len(row))),
               tuple(row.values()))
