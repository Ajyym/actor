"use strict";
const $ = (s, root = document) => root.querySelector(s);
const CSRF = $("meta[name=csrf]").content;
const STEPS = [["material", "المواد"], ["concept", "الفكرة"], ["trailer", "التريلر"], ["trailer_ok", "الموافقة"],
  ["paid", "الدفع"], ["full", "الفيديو"], ["closed", "الإغلاق"]];
const NEXT = { material: "وصلت المواد", concept: "اعتمد الفكرة", trailer: "أرسلت التريلر", trailer_ok: "وافق على التريلر",
  paid: "وصل الدفع", full: "أرسلت الفيديو", closed: "سكّر الطلب", rev1: "سلّمت التعديل", rev2: "سلّمت التعديل" };
const TABS = [["active", "الشغال", o => !o.done], ["me", "عليك", o => o.owner === "me"],
  ["client", "ننتظر العميل", o => o.owner === "client"], ["done", "مكتمل", o => o.done]];
const EMPTY = { active: "ما فيه طلبات شغالة. أضف أول طلب من زر «طلب جديد».", me: "ما عليك شي الحين.",
  client: "ما ننتظر شي من أي عميل.", done: "ما فيه طلبات مكتملة للحين." };
const DAYS = ["الأحد", "الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت"];
const MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"];
const MONEY = { KWD: "د.ك", USD: "دولار" };

let data = null, tab = "active", day = null, query = "", toastTimer = 0;
const open = new Set();

// كل النصوص تنضاف كنص، مو HTML
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === false || v === null) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat().filter(k => k !== null && k !== undefined && k !== false));
  return el;
}

async function api(path, body) {
  let res;
  try {
    res = await fetch(path, body && { method: "POST", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF } });
  } catch { throw new Error("اللوحة مو شغالة. شغّل python3 app.py وحدّث الصفحة."); }
  const out = await res.json();
  if (!res.ok) throw Object.assign(new Error(out.error), { status: res.status });
  return out;
}

const parts = iso => { const [y, m, d] = iso.split("-").map(Number); return [d, m - 1, new Date(y, m - 1, d).getDay()]; };
const dayName = iso => DAYS[parts(iso)[2]];
const shortDate = iso => `${parts(iso)[0]} ${MONTHS[parts(iso)[1]]}`;
const money = (n, c) => `${n} ${MONEY[c]}`;
const lateText = n => "متأخر " + (n === 1 ? "يوم" : n === 2 ? "يومين" : n % 100 >= 3 && n % 100 <= 10 ? `${n} أيام` : `${n} يوم`);

function toast(text, undo) {
  const box = $("#toast");
  clearTimeout(toastTimer);
  box.replaceChildren(h("span", {}, text),
    undo ? h("button", { type: "button", onclick: () => { box.hidden = true; undo(); } }, "تراجع") : "");
  box.hidden = false;
  toastTimer = setTimeout(() => { box.hidden = true; }, 9000);
}

async function act(order, action, body, message, undo) {
  try {
    data = await api(`/api/orders/${order.id}/${action}`, body);
    draw();
    if (message) toast(message, undo);
  } catch (e) {
    if (e.status === 409) await refresh();
    toast(e.message);
  }
}

async function refresh() {
  try { data = await api("/api/orders"); draw(); } catch (e) { toast(e.message); }
}

function draw() {
  const focus = document.activeElement?.dataset?.key;
  $("#headline").textContent = data.headline.text;
  $("#headline-detail").textContent = data.headline.detail;

  $("#week").replaceChildren(...data.week.map((d, i) => h("button", { type: "button", "data-key": "day" + d.date,
    class: d.count ? "has" : "", "aria-pressed": String(day === d.date),
    "aria-label": `${dayName(d.date)} ${shortDate(d.date)}، التسليمات: ${d.count}`,
    onclick: () => { day = day === d.date ? null : d.date; if (day) tab = "active"; draw(); } },
  h("span", {}, i ? dayName(d.date) : "اليوم"), h("b", {}, String(d.count)), h("span", {}, String(parts(d.date)[0])))));

  const total = key => data.totals.length ? data.totals.map(t => h("dd", {}, money(t[key], t.currency))) : [h("dd", {}, "0")];
  $("#totals").replaceChildren(
    h("div", {}, h("dt", {}, `الطلبات الشغالة (${data.active})`), total("active"),
      data.unpriced > 0 && h("dd", {}, h("small", {}, `${data.unpriced} بدون سعر`))),
    h("div", {}, h("dt", {}, "باقي يندفع"), total("unpaid")),
    h("div", {}, h("dt", {}, "اندفع"), total("paid")));

  $("#tabs").replaceChildren(...TABS.map(([id, label, test]) => h("button", { type: "button", "data-key": "tab" + id,
    "aria-pressed": String(tab === id), onclick: () => { tab = id; day = null; draw(); } },
  `${label} ${data.orders.filter(test).length}`)));

  $("#filter-note").hidden = !day;
  if (day) $("#filter-note").replaceChildren(`تسليمات ${dayName(day)} ${shortDate(day)}`,
    h("button", { type: "button", onclick: () => { day = null; draw(); } }, "اعرض الكل"));

  const test = TABS.find(t => t[0] === tab)[2];
  const needle = query.trim().toLowerCase();
  const shown = data.orders.filter(o => test(o) && (!day || o.deliveries.includes(day)) && o.name.toLowerCase().includes(needle));
  $("#list").replaceChildren(...(shown.length ? shown.map(row)
    : [h("li", { class: "empty" }, needle ? "ما لقينا طلب بهالاسم." : day ? "ما فيه تسليمات بهاليوم." : EMPTY[tab])]));
  if (focus) $(`[data-key="${CSS.escape(focus)}"]`)?.focus();
}

function row(o) {
  const pending = o.revision === "pending";
  const action = pending ? (o.step === "closed" ? "rev2" : "rev1") : o.step;
  const index = STEPS.findIndex(s => s[0] === o.step);
  const back = () => act(o, "back", {}, "رجعنا خطوة");
  const next = event => {
    event.currentTarget.disabled = true;
    act(o, "advance", { step: action }, `${o.name}: ${NEXT[action]}`, back).finally(draw);
  };
  const due = o.late_days ? h("div", { class: "due" }, h("span", { class: "badge" }, lateText(o.late_days)), h("small", {}, `كان ${dayName(o.due)} ${shortDate(o.due)}`))
    : o.due ? h("div", { class: "due" }, h("small", {}, "موعد التسليم"), o.due === data.today ? "اليوم" : `${dayName(o.due)} ${shortDate(o.due)}`)
    : o.due_on_payment ? h("div", { class: "due" }, h("small", {}, "موعد التسليم"), "يوم الدفع") : h("div");
  const fact = (label, value, wide) => h("div", { class: wide && "wide" }, h("dt", {}, label), h("dd", {}, value));

  return h("li", { class: "order" + (o.late_days ? " late" : "") },
    h("div", { class: "head" },
      h("div", {}, h("h3", {}, o.name),
        h("p", {}, o.owner && h("span", { class: "who " + o.owner }, o.owner === "me" ? "عليك: " : "على العميل: "), o.waiting)),
      due,
      !o.done && h("button", { type: "button", class: "primary", "data-key": "next" + o.id, onclick: next }, NEXT[action])),
    h("ol", { class: "track", "aria-label": "خطوات الطلب" }, STEPS.map(([id, label], i) => {
      const state = o.done || i < index ? "done" : i === index ? "now " + o.owner : "";
      return h("li", { class: state, "aria-current": i === index && "step" }, label);
    })),
    h("details", { open: open.has(o.id), ontoggle: e => { e.currentTarget.open ? open.add(o.id) : open.delete(o.id); } },
      h("summary", { "data-key": "more" + o.id }, "التفاصيل"),
      h("dl", { class: "facts" },
        fact("السعر", o.price ? money(o.price, o.currency) : "ما تحدد"),
        fact("الدفع", o.paid_at ? `اندفع ${shortDate(o.paid_at)}` : "ما اندفع"),
        fact("تعديل التريلر", revText(o.rev1_asked, o.rev1_done)),
        fact("تعديل الفيديو", revText(o.rev2_asked, o.rev2_done)),
        o.contact && fact("التواصل", h("bdi", {}, o.contact), true),
        o.note && fact("ملاحظات", o.note, true)),
      h("div", { class: "row" },
        o.whatsapp && h("a", { class: "wa", href: o.whatsapp, target: "_blank", rel: "noopener noreferrer" }, "واتساب"),
        o.revision === "none" && h("button", { type: "button", class: "quiet", onclick: () => act(o, "revision", {}, "انسجل التعديل، وموعده اليوم", back) }, "طلب تعديل"),
        h("button", { type: "button", class: "quiet", onclick: () => edit(o) }, "عدّل البيانات"),
        o.step !== "material" && h("button", { type: "button", class: "quiet", onclick: back }, "رجّع خطوة"),
        h("button", { type: "button", class: "quiet danger", onclick: () => act(o, "delete", {}, `انحذف طلب ${o.name}`,
          () => act(o, "restore", {}, "رجع الطلب")) }, "احذف"))));
}

const revText = (asked, done) => done ? `تسلم ${shortDate(done)}` : asked ? `انطلب ${shortDate(asked)}` : "ما انطلب";

// ---------- إضافة وتعديل ----------
const editor = $("#editor"), editForm = $("form", editor);
let editing = null;

async function edit(order) {
  let config;
  try { config = order ? null : await api("/api/settings"); } catch (e) { return toast(e.message); }
  editing = order;
  editForm.reset();
  $("#editor-title").textContent = order ? "عدّل الطلب" : "طلب جديد";
  $(".error", editForm).textContent = "";
  const f = editForm.elements;
  if (order) for (const k of ["name", "contact", "price", "currency", "due_override", "note"]) f[k].value = order[k] ?? "";
  else {
    const fill = () => { f.price.value = config[f.currency.value === "KWD" ? "price_kwd" : "price_usd"]; };
    fill();
    f.currency.onchange = fill;
  }
  if (order) f.currency.onchange = null;
  editor.showModal();
}
editForm.addEventListener("submit", async e => {
  e.preventDefault();
  const button = $(".primary", editForm);
  button.disabled = true;
  try {
    data = await api(editing ? `/api/orders/${editing.id}/edit` : "/api/orders", Object.fromEntries(new FormData(editForm)));
    editor.close();
    draw();
    toast(editing ? "انحفظ التعديل" : "انضاف الطلب");
  } catch (err) { $(".error", editForm).textContent = err.message; }
  button.disabled = false;
});
$("[data-close]").onclick = () => editor.close();
$("#new").onclick = () => edit(null);
$("#search").oninput = e => { query = e.target.value; draw(); };

// ---------- الإعدادات ----------
const settings = $("#settings");
function fillSettings(config) {
  for (const [k, v] of Object.entries(config)) settings.elements[k].value = v;
  $("#price-warning").hidden = Boolean(config.price_kwd && config.price_usd);
  const missing = [!config.price_kwd && "للكويت", !config.price_usd && "لبرا الكويت"].filter(Boolean).join(" ولا ");
  $("#price-warning").textContent = `السعر ناقص. ما راح تنرسل رسائل ${missing} لين تكتبه.`;
}
settings.addEventListener("submit", async e => {
  e.preventDefault();
  const error = $(".error", settings);
  error.textContent = "";
  try {
    fillSettings(await api("/api/settings", Object.fromEntries(new FormData(settings))));
    toast("انحفظت الإعدادات");
  } catch (err) { error.textContent = err.message; }
});

// ---------- التنقل والمظهر ----------
async function route() {
  const page = location.hash === "#settings" ? "settings" : "orders";
  for (const id of ["orders", "settings"]) {
    $(`#${id}-page`).hidden = id !== page;
    const link = $(`nav a[href="#${id}"]`);
    id === page ? link.setAttribute("aria-current", "page") : link.removeAttribute("aria-current");
  }
  if (page === "orders") return refresh();
  try { fillSettings(await api("/api/settings")); } catch (e) { toast(e.message); }
}
const isDark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";
function paintTheme() { $("#theme").textContent = isDark() ? "فاتح" : "غامق"; }
if (localStorage.theme) document.documentElement.dataset.theme = localStorage.theme;
$("#theme").onclick = () => { localStorage.theme = document.documentElement.dataset.theme = isDark() ? "light" : "dark"; paintTheme(); };
paintTheme();
addEventListener("hashchange", route);
// إذا رجعت للصفحة ثاني يوم، المواعيد تتحدث
document.addEventListener("visibilitychange", () => { if (!document.hidden && !$("#orders-page").hidden && !editor.open) refresh(); });
route();
