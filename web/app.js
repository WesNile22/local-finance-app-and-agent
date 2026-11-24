"use strict";

// ---------- helpers ----------
const $ = (s, r = document) => r.querySelector(s);
const view = $("#view");
let META = null;

// <select>/<option> render as Web Awesome's wa-select/wa-option (same .value, change event and selected attribute).
const WA_TAGS = { select: "wa-select", option: "wa-option" };
function h(tag, attrs, ...kids) {
  if (tag === "option" && (!attrs || attrs.value == null)) attrs = { ...attrs, value: kids.flat(Infinity).join("") };
  if (tag === "select" && attrs && attrs["aria-label"]) attrs = { ...attrs, label: attrs["aria-label"] };
  if (tag === "label") {
    // A <label> around a wa-select forwards its clicks and toggles the menu shut again, so use a div and give the
    // select its own (visually hidden) label instead.
    const sel = kids.flat(Infinity).find((k) => k && k.tagName === "WA-SELECT");
    if (sel) { tag = "div"; sel.setAttribute("label", kids.flat(Infinity).filter((k) => typeof k === "string").join(" ")); }
  }
  const e = document.createElement(WA_TAGS[tag] || tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, "");
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const k of kids.flat(Infinity)) if (k != null && k !== false) e.append(k.nodeType ? k : document.createTextNode(k));
  if (tag === "select") {
    // Like a native select: with nothing chosen, the first option is selected, including after options change.
    const pick = () => {
      const opts = [...e.querySelectorAll("wa-option")];
      if (!opts.length || opts.some((o) => o.value === e.value)) return;
      e.value = (opts.find((o) => o.hasAttribute("selected")) || opts[0]).getAttribute("value");
    };
    pick(); new MutationObserver(pick).observe(e, { childList: true });
  }
  return e;
}
const usd = (n, d = 0) => n == null ? "n/a" : (n < 0 ? "-" : "") + "$" + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const pct = (n, d = 1) => n == null ? "n/a" : (n * 100).toFixed(d) + "%";
const signed = (n, f) => (n > 0 ? "+" : n < 0 ? "-" : "") + f(Math.abs(n));

async function api(method, path, body) {
  const res = await fetch("/api" + path, {
    method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Request failed (" + res.status + ")");
  return data;
}
const get = (p) => api("GET", p);

let toastTimer;
function toast(msg, err) {
  const t = $("#toast");
  t.textContent = msg; t.className = "show" + (err ? " err" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => (t.className = ""), err ? 5000 : 2200);
}
async function run(fn) {
  try { return await fn(); } catch (e) { toast(e.message, true); }
}

// Tooltip on any element: a wa-tooltip anchored by id. Returns [el, tooltip] for h()'s children.
let tipSeq = 0;
function tip(el, text) {
  if (!el.id) el.id = "tip" + ++tipSeq;
  return [el, h("wa-tooltip", { for: el.id }, text)];
}

function dialog(title, fields, onOk, okLabel = "Save") {
  const dlg = $("#dlg"), f = $("#dlgForm"); f.replaceChildren();
  const inputs = {};
  dlg.label = title;
  for (const fld of fields) {
    const input = fld.options
      ? h("select", { "aria-label": fld.label }, fld.options.map((o) => h("option", { value: o, selected: o === fld.value }, o)))
      : h("input", { type: fld.type || "text", value: fld.value ?? "", step: fld.type === "number" ? "any" : null });
    inputs[fld.name] = input;
    f.append(h("div", { class: "field", style: "margin-bottom:10px" }, fld.label, input));
  }
  f.append(h("div", { class: "row", style: "justify-content:flex-end;margin-top:14px" },
    h("button", { class: "btn", type: "button", onclick: () => (dlg.open = false) }, "Cancel"),
    h("button", { class: "btn primary", type: "submit", onclick: async (ev) => {
      ev.preventDefault();
      const vals = Object.fromEntries(Object.entries(inputs).map(([k, v]) => [k, v.value]));
      if (await run(async () => { await onOk(vals); return true; })) dlg.open = false;
    } }, okLabel)));
  dlg.open = true;
}

const today = () => new Date().toISOString().slice(0, 10);
const thisMonth = () => today().slice(0, 7);
const monthRange = (m) => { const [y, mo] = m.split("-").map(Number); const last = new Date(y, mo, 0).getDate(); return [m + "-01", m + "-" + String(last).padStart(2, "0")]; };

// ---------- routing ----------
const screens = { dashboard, spending, scenarios, retirement, setup };
async function show(tab) {
  appContext.screen = tab;
  document.body.dataset.screen = tab;
  if (!(tab === "retirement" && appContext.note.startsWith("last simulation"))) appContext.note = "";
  if (typeof drawDock === "function") drawDock();
  document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  location.hash = tab;
  $("#pageTitle").textContent = PAGE_HEAD[tab][0];
  $("#pageSub").textContent = PAGE_HEAD[tab][1];
  view.replaceChildren(h("p", { class: "muted" }, "Loading…"));
  try { view.replaceChildren(await screens[tab]()); } catch (e) { view.replaceChildren(h("p", { class: "bad" }, e.message)); }
}
const PAGE_HEAD = {
  dashboard: ["Dashboard", "Monthly cash flow, debt-to-income and budget at a glance"],
  spending: ["Spending", "Log what you spend and browse it by month"],
  scenarios: ["Scenarios", "Compare saved what-ifs side by side against Baseline"],
  retirement: ["Retirement", "Monte Carlo projection of your investment balance"],
  setup: ["Setup", "Income, expenses and accounts. Expense amounts double as your budget"],
};
$("#nav").addEventListener("click", (e) => { const b = e.target.closest("button[data-tab]"); if (b) show(b.dataset.tab); });

// ---------- DTI reference points ----------
// General lending rules of thumb, shown for reference only (not advice). "cuts" are where healthy ends and
// high begins; max is the right edge of the bar. 28/36 is the classic guideline, FHA allows up to 31/43, and
// 43% is a common mortgage ceiling. Actual limits vary by lender, program, credit and savings.
const DTI_GUIDES = {
  house_dti: { title: "Housing", sub: "front-end", max: 0.40, cuts: [0.28, 0.31],
    note: "Lenders like housing at 28% of gross income or less; FHA loans stretch to 31%." },
  dti_excl_childcare: { title: "Total debts", sub: "back-end, the lender measure", max: 0.50, cuts: [0.36, 0.43],
    note: "36% or less is comfortable (the 28/36 rule). Many lenders allow up to 43%; above that approval gets hard." },
  dti: { title: "Debts + childcare", sub: "your stricter measure", max: 0.50, cuts: [0.36, 0.43],
    note: "Lenders don't count childcare, so these bands are only a rough guide for your own comfort." },
};
const DTI_LABEL = { ok: "Healthy", watch: "Watch", high: "High" };
const DTI_WORDS = { ok: "Healthy", watch: "Getting tight", high: "Above typical limits" };
function dtiState(key, v) {
  const g = DTI_GUIDES[key];
  if (!g || v == null) return null;
  return v <= g.cuts[0] ? "ok" : v <= g.cuts[1] ? "watch" : "high";
}
function dtiTip(key, v) {
  const g = DTI_GUIDES[key], st = dtiState(key, v);
  return `${DTI_LABEL[st]}: ${pct(v)}. Healthy up to ${pct(g.cuts[0], 0)}, watch up to ${pct(g.cuts[1], 0)}, high above.`;
}
function withStatus(key, v, text) {
  const st = dtiState(key, v);
  return st ? [text, tip(h("span", { class: "sdot " + st, role: "img", tabindex: "0", "aria-label": dtiTip(key, v) }), dtiTip(key, v))] : text;
}
function dtiMeter(key, v) {
  const g = DTI_GUIDES[key], st = dtiState(key, v);
  const at = (x) => Math.max(0, Math.min(1, x / g.max)) * 100;
  const label = `${g.title} ${pct(v)}, ${DTI_LABEL[st].toLowerCase()}. Healthy up to ${pct(g.cuts[0], 0)}, watch up to ${pct(g.cuts[1], 0)}, high above.`;
  return h("div", { class: "meter-wrap", role: "img", "aria-label": label },
    h("div", { class: "meter" },
      h("i", { class: "z-ok", style: "width:" + at(g.cuts[0]) + "%" }),
      h("i", { class: "z-watch", style: "width:" + (at(g.cuts[1]) - at(g.cuts[0])) + "%" }),
      h("i", { class: "z-high", style: "width:" + (100 - at(g.cuts[1])) + "%" })),
    h("div", { class: "fill " + st, style: "width:" + at(v) + "%" }),
    h("div", { class: "marker " + st, style: "left:" + at(v) + "%" }),
    h("div", { class: "ticks" }, g.cuts.map((c) => h("span", { style: "left:" + at(c) + "%" }, pct(c, 0)))));
}
function dtiCard(s) {
  const gross = s.gross_monthly_income;
  const detail = {
    house_dti: s.house_dti == null ? "" : `${usd(Math.round(s.house_dti * gross))} housing of ${usd(gross)} gross`,
    dti_excl_childcare: `${usd(s.minimum_monthly_debt)} minimum debt of ${usd(gross)} gross`,
    dti: `${usd(s.debts_plus_daycare)} debts + childcare of ${usd(gross)} gross`,
  };
  const rows = Object.keys(DTI_GUIDES).map((key) => {
    const g = DTI_GUIDES[key], v = s[key], st = dtiState(key, v);
    if (v == null) return h("div", { class: "dti-row" }, h("div", { class: "top" }, h("span", {}, h("b", {}, g.title)), h("span", { class: "muted" }, "Add income in Setup to see this")));
    return h("div", { class: "dti-row" },
      h("div", { class: "top" },
        h("span", {}, h("b", {}, g.title), h("span", { class: "muted", style: "font-size:13px" }, " · " + g.sub)),
        h("span", { class: "val-line" }, h("span", { class: "val" }, pct(v)), tip(h("span", { class: "status " + st, tabindex: "0" }, DTI_LABEL[st]), DTI_WORDS[st] + ": " + dtiTip(key, v).split(": ").slice(1).join(": ")))),
      dtiMeter(key, v),
      h("div", { class: "muted", style: "font-size:12px" }, detail[key] + " · " + g.note));
  });
  return h("div", { class: "card" }, h("h2", {}, "Debt-to-income"),
    h("p", { class: "muted", style: "font-size:13px;margin:-6px 0 14px" }, "Reference points lenders commonly use. These are general rules of thumb, not advice: approval depends on the lender, loan program, credit and savings."),
    h("div", { class: "dti" }, rows));
}

// ---------- dashboard ----------
function stat(label, value, sub, cls) {
  return h("div", { class: "stat" }, h("div", { class: "label" }, label), h("div", { class: "value " + (cls || "") }, value), sub ? h("div", { class: "sub" }, sub) : null);
}

async function latestEntryMonth() {
  const r = await get("/entries?start=2000-01-01&end=2100-01-01");
  return r.entries.length ? r.entries[0].entry_date.slice(0, 7) : thisMonth();
}

async function dashboard() {
  const s = await get("/summary");
  const wrap = h("div");
  wrap.append(h("div", { class: "grid" },
    stat("Gross income / mo", usd(s.gross_monthly_income), s.net_monthly_income != null ? "Take-home " + usd(s.net_monthly_income) : null),
    stat("Expenses / mo", usd(s.sum), usd(s.sum_minus_childcare) + " without childcare"),
    stat("Surplus / mo", usd(s.monthly_surplus_after_expenses), s.surplus_pct_of_net != null ? pct(s.surplus_pct_of_net) + " of take-home" : null,
      s.monthly_surplus_after_expenses < 0 ? "bad" : "good"),
  ), dtiCard(s));
  const card = h("div", { class: "card" });
  wrap.append(card);
  const month = await latestEntryMonth();
  async function drawBudget(m) {
    appContext.note = "budget month " + m; drawDock();
    const b = await get("/budget?month=" + m);
    const rows = Object.entries(b.by_category).map(([c, r]) => {
      const over = r.actual > r.budget;
      return h("tr", {}, h("td", {}, c, r.frequency && r.frequency !== "monthly" ? tip(h("span", { class: "badge", style: "margin-left:6px", tabindex: "0" }, r.frequency === "semiannual" ? "twice a year" : r.frequency), "Budget is the monthly equivalent of a " + r.frequency + " bill, which is paid in one lump.") : null), h("td", { class: "num" }, usd(r.budget)), h("td", { class: "num" }, usd(r.actual)),
        h("td", {}, h("div", { class: "bar" }, h("i", { class: over ? "over" : "", style: "width:" + Math.min(100, (r.pct_used || 0) * 100) + "%" }))),
        h("td", { class: "num " + (r.remaining < 0 ? "bad" : "") }, usd(r.remaining)));
    });
    card.replaceChildren(
      h("div", { class: "row", style: "justify-content:space-between;align-items:center;margin-bottom:8px" },
        h("h2", { style: "margin:0" }, "Budget vs. actual"),
        h("input", { type: "month", value: m, onchange: (e) => e.target.value && run(() => drawBudget(e.target.value)) })),
      h("div", { class: "scroll" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "Category"), h("th", { class: "num" }, "Budget"), h("th", { class: "num" }, "Actual"), h("th", {}, ""), h("th", { class: "num" }, "Left"))),
        h("tbody", {}, rows,
          h("tr", {}, h("td", {}, h("b", {}, "Total")), h("td", { class: "num" }, h("b", {}, usd(b.total_budget))), h("td", { class: "num" }, h("b", {}, usd(b.total_actual))), h("td", {}),
            h("td", { class: "num " + (b.total_remaining < 0 ? "bad" : "") }, h("b", {}, usd(b.total_remaining))))))),
      h("p", { class: "muted", style: "font-size:13px;margin:10px 0 0" }, "Fixed bills only appear as spending once you log them. Months with no entries show $0 actual."));
  }
  await drawBudget(month);
  return wrap;
}

// ---------- spending ----------
async function spending() {
  const cats = META.categories.map((c) => c.name);
  const wrap = h("div");
  const listCard = h("div", { class: "card" });
  let month = await latestEntryMonth();

  const fDate = h("input", { type: "date", value: today() });
  const fCat = h("select", {}, cats.map((c) => h("option", {}, c)));
  const fAmt = h("input", { type: "number", step: "0.01", min: "0.01", placeholder: "0.00" });
  const fPrec = h("select", {}, h("option", { value: "exact" }, "Exact"), h("option", { value: "rough" }, "Rough (about)"));
  const fNote = h("input", { type: "text", placeholder: "Note (optional)" });
  const add = () => run(async () => {
    await api("POST", "/entries", { entry_date: fDate.value, category: fCat.value, amount: parseFloat(fAmt.value), precision: fPrec.value, note: fNote.value || null });
    fAmt.value = ""; fNote.value = ""; toast("Saved");
    if (fDate.value.slice(0, 7) !== month) month = fDate.value.slice(0, 7);
    await draw();
  });
  fAmt.addEventListener("keydown", (e) => e.key === "Enter" && add());
  wrap.append(h("div", { class: "card" }, h("h2", {}, "Log spending"),
    h("div", { class: "row" },
      h("label", { class: "field" }, "Date", fDate), h("label", { class: "field" }, "Category", fCat),
      h("label", { class: "field" }, "Amount", fAmt), h("label", { class: "field" }, "Precision", fPrec),
      h("label", { class: "field", style: "flex:1;min-width:160px" }, "Note", fNote),
      h("button", { class: "btn primary", onclick: add }, "Add"))), listCard);

  async function draw() {
    const [s, e] = monthRange(month);
    appContext.note = "spending month " + month; drawDock();
    const r = await get(`/entries?start=${s}&end=${e}`);
    const byCat = {};
    r.entries.forEach((x) => (byCat[x.category] = (byCat[x.category] || 0) + x.amount));
    listCard.replaceChildren(
      h("div", { class: "row", style: "justify-content:space-between;align-items:center;margin-bottom:8px" },
        h("h2", { style: "margin:0" }, "Entries: " + usd(r.total, 2)),
        h("input", { type: "month", value: month, onchange: (ev) => { if (ev.target.value) { month = ev.target.value; run(draw); } } })),
      Object.keys(byCat).length ? h("p", { class: "muted", style: "font-size:13px" }, Object.entries(byCat).map(([c, v]) => c + " " + usd(v)).join("  ·  ")) : null,
      r.entries.length ? h("div", { class: "scroll" }, h("table", {},
        h("thead", {}, h("tr", {}, ["Date", "Category", "Amount", "Note", ""].map((t, i) => h("th", { class: i === 2 ? "num" : "" }, t)))),
        h("tbody", {}, r.entries.map((x) => h("tr", {},
          h("td", {}, x.entry_date), h("td", {}, x.category),
          h("td", { class: "num" }, (x.precision === "rough" ? "~" : "") + usd(x.amount, 2)), h("td", { class: "muted" }, x.note || ""),
          h("td", { class: "num" },
            h("button", { class: "link", onclick: () => editEntry(x) }, "Edit"),
            h("button", { class: "link danger", onclick: () => confirm("Delete this entry?") && run(async () => { await api("DELETE", "/entries/" + x.id); toast("Deleted"); await draw(); }) }, "Delete")))))))
        : h("p", { class: "muted" }, "No entries this month."));
  }
  function editEntry(x) {
    dialog("Edit entry", [
      { name: "entry_date", label: "Date", type: "date", value: x.entry_date },
      { name: "category", label: "Category", options: cats, value: x.category },
      { name: "amount", label: "Amount", type: "number", value: x.amount },
      { name: "precision", label: "Precision", options: ["exact", "rough"], value: x.precision },
      { name: "note", label: "Note", value: x.note || "" },
    ], async (v) => { await api("PUT", "/entries/" + x.id, { ...v, amount: parseFloat(v.amount), note: v.note || null }); toast("Saved"); await draw(); });
  }
  await draw();
  return wrap;
}

// ---------- scenarios ----------
const METRIC_ROWS = [
  ["Gross income", "gross_monthly_income", usd], ["Take-home", "net_monthly_income", usd], ["Total expenses", "sum", usd],
  ["Minimum debt", "minimum_monthly_debt", usd], ["Debts + daycare", "debts_plus_daycare", usd],
  ["DTI", "dti", pct], ["DTI excl. childcare", "dti_excl_childcare", pct], ["House DTI", "house_dti", pct],
  ["Surplus", "monthly_surplus_after_expenses", usd], ["Retirement contrib.", "retirement_contrib_monthly", usd],
];
const RATIOS = new Set(["dti", "dti_excl_childcare", "house_dti"]);

async function scenarios() {
  const wrap = h("div", { class: "scn-layout" });
  const tableCard = h("div", { class: "card scn-main" });
  const editorCard = h("div", { class: "card" });
  wrap.append(tableCard, h("aside", { class: "scn-side", "aria-label": "What-if tool" }, editorCard));

  async function drawTable() {
    const { scenarios: list } = await get("/scenario-summaries");
    const base = list[0];
    const head = h("tr", {}, h("th", {}, ""), list.map((s, i) => h("th", { class: "num" }, s.scenario,
      i ? h("button", { class: "link danger", title: "Delete scenario", onclick: () => confirm(`Delete "${s.scenario}"?`) && run(async () => { await api("DELETE", "/scenarios?name=" + encodeURIComponent(s.scenario)); toast("Deleted"); await drawTable(); }) }, "×") : null)));
    const cell = (s, key, fmt, i) => {
      const v = s[key], d = i && v != null && base[key] != null ? v - base[key] : 0;
      const changed = Math.abs(d) > (RATIOS.has(key) ? 0.00005 : 0.005);
      return h("td", { class: "num " + (changed ? "hl" : "") }, RATIOS.has(key) ? withStatus(key, v, fmt(v)) : fmt(v), changed ? h("div", { class: "muted", style: "font-size:11px" }, signed(d, fmt)) : null);
    };
    const metricRows = METRIC_ROWS.map(([label, key, fmt]) => h("tr", {}, h("td", {}, label), list.map((s, i) => cell(s, key, fmt, i))));
    const catRows = Object.keys(base.expenses_by_category).map((c) => h("tr", {}, h("td", { class: "muted" }, c),
      list.map((s, i) => { const v = s.expenses_by_category[c], d = i ? v - base.expenses_by_category[c] : 0;
        return h("td", { class: "num " + (Math.abs(d) > 0.005 ? "hl" : "") }, usd(v), Math.abs(d) > 0.005 ? h("div", { class: "muted", style: "font-size:11px" }, signed(d, usd)) : null); })));
    tableCard.replaceChildren(h("h2", {}, "Scenarios side by side"), h("div", { class: "scroll" }, h("table", { class: "scn-table" }, h("thead", {}, head),
      h("tbody", {}, metricRows, h("tr", {}, h("th", { colspan: list.length + 1 }, "Monthly expenses by category")), catRows))),
      h("p", { class: "muted", style: "font-size:13px;margin:10px 0 0" }, "Highlighted cells differ from Baseline."));
  }

  // what-if editor
  const overrides = [];
  const resultBox = h("div");
  const rowsBox = h("div");
  const baseSel = h("select", {});
  const names = (await get("/scenarios")).scenarios.map((s) => s.name);
  baseSel.append(...names.map((n) => h("option", { value: n }, n)));
  const cats = META.categories.map((c) => c.name);

  function addRow(init) {
    const o = init || { target: "expense", target_name: cats[0], op: "set", value: "" };
    overrides.push(o);
    const nameSel = h("select", {});
    const fill = () => { const opts = o.target === "expense" ? cats : META.earners; nameSel.replaceChildren(...opts.map((n) => h("option", { value: n }, n))); if (!opts.includes(o.target_name)) o.target_name = opts[0]; nameSel.value = o.target_name; };
    const tSel = h("select", { onchange: (e) => { o.target = e.target.value; fill(); } },
      [["expense", "Expense"], ["gross_income", "Gross income"], ["net_income", "Take-home"], ["retirement_contrib", "Retirement contrib."]].map(([v, l]) => h("option", { value: v }, l)));
    nameSel.addEventListener("change", (e) => (o.target_name = e.target.value));
    const opSel = h("select", { onchange: (e) => { o.op = e.target.value; valIn.disabled = o.op === "remove"; } },
      [["set", "set to"], ["delta", "change by"], ["remove", "remove (zero)"]].map(([v, l]) => h("option", { value: v }, l)));
    const valIn = h("input", { type: "number", step: "any", placeholder: "monthly $", oninput: (e) => (o.value = e.target.value === "" ? null : parseFloat(e.target.value)) });
    fill();
    const row = h("div", { class: "chg" }, tSel, nameSel, opSel, valIn,
      h("button", { class: "btn danger rm", type: "button", onclick: () => { overrides.splice(overrides.indexOf(o), 1); row.remove(); } }, "Remove change"));
    rowsBox.append(row);
  }
  const payload = () => overrides.map((o) => ({ target: o.target, target_name: o.target_name, op: o.op, value: o.op === "remove" ? null : o.value }));

  async function calcWhatIf() {
    if (!overrides.length) return toast("Add at least one change", true);
    const r = await api("POST", "/what-if", { overrides: payload(), base_scenario: baseSel.value });
    const m = r.metrics, d = r.change_vs_baseline;
    resultBox.replaceChildren(h("div", { class: "scroll", style: "margin-top:14px" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "What-if result (vs. Baseline)"), h("th", { class: "num" }, "Value"), h("th", { class: "num" }, "Change"))),
      h("tbody", {}, METRIC_ROWS.map(([label, key, fmt]) => h("tr", {}, h("td", {}, label), h("td", { class: "num" }, RATIOS.has(key) ? withStatus(key, m[key], fmt(m[key])) : fmt(m[key])),
        h("td", { class: "num muted" }, d[key] != null && Math.abs(d[key]) > 0.00005 ? signed(d[key], fmt) : "–")))))));
  }
  addRow();
  editorCard.append(h("h2", {}, "What-if tool"),
    h("p", { class: "muted", style: "margin-top:-6px;font-size:13px" }, "Try changes without saving. Save the ones you want to keep as a scenario, and it joins the grid."),
    h("label", { class: "field", style: "margin-bottom:12px" }, "Start from", baseSel), rowsBox,
    h("div", { class: "row", style: "margin-top:4px" },
      h("button", { class: "btn", onclick: () => addRow() }, "+ Add change"),
      h("button", { class: "btn primary", onclick: () => run(calcWhatIf) }, "Calculate"),
      h("button", { class: "btn", onclick: () => {
        if (!overrides.length) return toast("Add at least one change", true);
        dialog("Save as scenario", [{ name: "name", label: "Name" }, { name: "description", label: "Description (optional)" }],
          async (v) => { await api("POST", "/scenarios", { name: v.name, description: v.description, overrides: payload() }); toast("Scenario saved"); await drawTable(); });
      } }, "Save as scenario…")),
    resultBox);
  await drawTable();
  return wrap;
}

// ---------- retirement ----------
function fanChart(data, ytr) {
  const W = 820, H = 340, L = 64, R = 16, T = 14, B = 30;
  const maxY = Math.max(...data.map((d) => d.p90)) || 1, maxX = data.length - 1;
  const x = (i) => L + (i / maxX) * (W - L - R), y = (v) => T + (1 - v / maxY) * (H - T - B);
  const NS = "http://www.w3.org/2000/svg";
  const el = (t, a, txt) => { const e = document.createElementNS(NS, t); for (const [k, v] of Object.entries(a || {})) e.setAttribute(k, v); if (txt != null) e.textContent = txt; return e; };
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img", "aria-label": "Projected balance percentiles" });
  const step = maxY / 4;
  for (let i = 0; i <= 4; i++) {
    const v = step * i;
    svg.append(el("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: "axis" }), el("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, v >= 1e6 ? "$" + (v / 1e6).toFixed(1) + "M" : "$" + Math.round(v / 1e3) + "k"));
  }
  const tickEvery = maxX > 40 ? 10 : 5;
  for (let i = 0; i <= maxX; i += tickEvery) svg.append(el("text", { x: x(i), y: H - 8, "text-anchor": "middle" }, "yr " + i));
  const pts = (k) => data.map((d, i) => `${x(i)},${y(d[k])}`);
  svg.append(el("polygon", { points: [...pts("p90"), ...pts("p10").reverse()].join(" "), fill: "var(--band)" }));
  svg.append(el("polyline", { points: pts("p90").join(" "), fill: "none", stroke: "var(--accent)", "stroke-width": 1, "stroke-dasharray": "4 3" }));
  svg.append(el("polyline", { points: pts("p10").join(" "), fill: "none", stroke: "var(--accent)", "stroke-width": 1, "stroke-dasharray": "4 3" }));
  svg.append(el("polyline", { points: pts("p50").join(" "), fill: "none", stroke: "var(--accent)", "stroke-width": 2.5 }));
  if (ytr > 0) svg.append(el("line", { x1: x(ytr), x2: x(ytr), y1: T, y2: H - B, stroke: "var(--muted)", "stroke-dasharray": "3 3" }), el("text", { x: x(ytr) + 6, y: T + 10 }, "retire"));
  return svg;
}

async function retirement() {
  const names = (await get("/scenarios")).scenarios.map((s) => s.name);
  const inp = (v, o = {}) => h("input", { type: "number", step: "any", value: v, ...o });
  const f = { ytr: inp(20, { min: 0, max: 60 }), ry: inp(30, { min: 1, max: 60 }), spend: inp(90000, { step: 1000 }),
    ret: inp(5, { step: 0.5 }), vol: inp(15, { step: 0.5 }), extra: inp(0, { step: 100 }), sc: h("select", {}, names.map((n) => h("option", { value: n }, n))) };
  const out = h("div");
  const go = () => run(async () => {
    const r = await api("POST", "/monte-carlo", {
      years_to_retirement: parseInt(f.ytr.value), retirement_years: parseInt(f.ry.value), annual_spending: parseFloat(f.spend.value),
      scenario: f.sc.value === "Baseline" ? null : f.sc.value, expected_real_return: parseFloat(f.ret.value) / 100,
      volatility: parseFloat(f.vol.value) / 100, extra_monthly_contribution: parseFloat(f.extra.value) || 0 });
    const p = r.success_probability, i = r.inputs;
    appContext.note = `last simulation: ${i.years_to_retirement} years to retirement, ${i.retirement_years} years in retirement, $${i.annual_spending}/yr spending, scenario ${r.scenario}, ${(i.expected_real_return * 100).toFixed(1)}% real return, ${(i.volatility * 100).toFixed(1)}% volatility`; drawDock();
    out.replaceChildren(
      h("div", { class: "grid" },
        stat("Chance the money lasts", pct(p, 0), r.inputs.n_sims.toLocaleString() + " simulations", p >= 0.85 ? "good" : p < 0.7 ? "bad" : ""),
        stat("Starting balance", usd(i.starting_balance), "Excludes cash accounts"),
        stat("Saving per month", usd(i.monthly_contribution), "Both earners' contributions + extra"),
        stat("Median at retirement", usd(r.balance_at_retirement.p50), usd(r.balance_at_retirement.p10) + " to " + usd(r.balance_at_retirement.p90))),
      h("div", { class: "card" }, h("h2", {}, "Projected balance, today's dollars"), fanChart(r.yearly, i.years_to_retirement),
        h("p", { class: "muted", style: "font-size:13px;margin:6px 0 0" }, "Solid line is the median outcome. The shaded band spans the 10th to 90th percentile. " + r.notes)));
  });
  const fld = (l, el) => h("label", { class: "field" }, l, el);
  const wrap = h("div", {}, h("div", { class: "card" }, h("h2", {}, "Retirement simulation"),
    h("div", { class: "row" }, fld("Years until retirement", f.ytr), fld("Years in retirement", f.ry), fld("Annual spending (today's $)", f.spend), fld("Scenario", f.sc)),
    h("div", { class: "row", style: "margin-top:10px" }, fld("Expected real return %", f.ret), fld("Volatility %", f.vol), fld("Extra saving / month", f.extra),
      h("button", { class: "btn primary", onclick: go }, "Run simulation"))), out);
  await go();
  return wrap;
}

// ---------- chat dock ----------
const SCREEN_NAMES = { dashboard: "Dashboard", spending: "Spending", scenarios: "Scenarios", retirement: "Retirement", setup: "Setup" };
const SUGGEST = {
  dashboard: ["What's our DTI and monthly surplus?", "How are we doing against budget?", "What if childcare dropped to $900 a month?"],
  spending: ["About $60 at Costco yesterday on groceries", "What did we spend on groceries last month?", "Which categories are over budget?"],
  scenarios: ["Compare baseline to Both switch", "If both of us switch jobs, what's our surplus?", "What if my wife's gross went to $8,800?"],
  retirement: ["Run this with a 4% return", "What if we save $500 more a month?", "Same question under the Both switch scenario"],
  setup: ["What's our minimum monthly debt?", "What does DTI excluding childcare mean here?"],
};
const appContext = { screen: "dashboard", note: "" };
const chatState = { sid: null, log: [], busy: false };
const dock = { mode: "closed", status: null };
const dockEl = $("#dock"), fab = $("#fab");
let dockUI = null;

function loadDock() {
  try { const s = JSON.parse(sessionStorage.getItem("chat") || "null"); if (s) { chatState.sid = s.sid; chatState.log = s.log || []; } } catch {}
  try { const m = localStorage.getItem("dockMode"); if (["closed", "side", "full"].includes(m)) dock.mode = m; } catch {}
}
function saveDock() {
  try { sessionStorage.setItem("chat", JSON.stringify({ sid: chatState.sid, log: chatState.log.slice(-40) })); localStorage.setItem("dockMode", dock.mode); } catch {}
}
const icon = (d) => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"); s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("fill", "none"); s.setAttribute("stroke", "currentColor"); s.setAttribute("stroke-width", "2"); s.setAttribute("stroke-linecap", "round"); s.setAttribute("stroke-linejoin", "round"); s.setAttribute("aria-hidden", "true"); const p = document.createElementNS("http://www.w3.org/2000/svg", "path"); p.setAttribute("d", d); s.append(p); return s; };
const pendingOpen = () => chatState.log.some((m) => m.pending && !m.pending.state);

function setMode(mode, { focus = true } = {}) {
  const was = dock.mode;
  dock.mode = mode;
  document.body.classList.toggle("dock-side", mode === "side");
  document.body.classList.toggle("dock-full", mode === "full");
  fab.setAttribute("aria-expanded", String(mode !== "closed"));
  if (mode === "closed") dockEl.setAttribute("inert", ""); else dockEl.removeAttribute("inert");
  dockUI.expand.title = mode === "full" ? "Shrink to side panel" : "Expand to full page";
  dockUI.expand.setAttribute("aria-label", dockUI.expand.title);
  dockUI.expandIcon.replaceChildren(icon(mode === "full" ? "M4 14h6v6M20 10h-6V4M14 10l7-7M3 21l7-7" : "M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"));
  saveDock();
  if (mode !== "closed" && was === "closed") { refreshModelStatus(); drawDock(); setTimeout(() => focus && dockUI.input.focus(), 230); }
  if (mode === "closed" && was !== "closed" && focus) fab.focus({ preventScroll: true });
}

async function refreshModelStatus() {
  try { dock.status = await get("/chat/status"); } catch { dock.status = null; }
  drawDock();
}

function contextString() {
  const imp = activeImport();
  return `viewing the ${SCREEN_NAMES[appContext.screen] || appContext.screen} screen` + (appContext.note ? "; " + appContext.note : "") +
    (imp ? `; reviewing an import of ${imp.data.source} that is not saved yet` : "");
}

function renderText(text) {
  const lines = text.replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").split("\n");
  return lines.flatMap((line, idx) => {
    const bullet = /^\s*[*-]\s+/.test(line);
    const parts = line.replace(/^\s*[*-]\s+/, "").split(/(\*\*[^*]+\*\*)/).map((p) => (/^\*\*[^*]+\*\*$/.test(p) ? h("b", {}, p.slice(2, -2)) : p));
    return [bullet ? "• " : null, ...parts, idx < lines.length - 1 ? "\n" : null];
  });
}

function buildDock() {
  const input = h("input", { type: "text", placeholder: "Ask, drop a file, or say “export October”…", autocomplete: "off", "aria-label": "Message" });
  const files = buildFileControls();
  const sendBtn = h("button", { class: "btn primary", type: "submit" }, "Send");
  const expandIcon = h("span", { style: "display:grid" }, icon("M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"));
  const expand = h("button", { class: "icon", type: "button", onclick: () => setMode(dock.mode === "full" ? "side" : "full") }, expandIcon);
  const status = h("span", { class: "t" });
  dockUI = { input, sendBtn, expand, expandIcon, status, msgs: h("div", { class: "dock-msgs", "aria-live": "polite" }), ctx: h("div", { class: "dock-ctx" }) };
  dockEl.append(
    h("div", { class: "dock-head" }, status,
      h("button", { class: "icon", type: "button", title: "New chat", "aria-label": "New chat", onclick: newChat }, icon("M12 5v14M5 12h14")),
      expand,
      h("button", { class: "icon", type: "button", title: "Close (Esc)", "aria-label": "Close assistant", onclick: () => setMode("closed") }, icon("M6 6l12 12M18 6L6 18"))),
    dockUI.ctx, dockUI.msgs,
    files.quick,
    h("form", { class: "dock-form", onsubmit: (e) => { e.preventDefault(); sendMsg(input.value); } }, files.attach, input, sendBtn),
    h("div", { class: "dock-hint" }, "Numbers and files come from the app's own code. Nothing is saved until you press Save or Import. ", h("kbd", {}, "Esc"), " closes · ", h("kbd", {}, "/"), " opens"));
  dockUI.menu = files.menu;
  fab.addEventListener("click", () => setMode("side"));
  document.addEventListener("keydown", (e) => {
    const typing = /INPUT|TEXTAREA|SELECT|WA-SELECT|WA-DIALOG/.test(document.activeElement.tagName) || document.activeElement.isContentEditable;
    if (e.key === "/" && !typing && dock.mode === "closed" && !e.metaKey && !e.ctrlKey && !$("#dlg").open) { e.preventDefault(); setMode("side"); }
    else if (e.key === "Escape" && dockUI.menu && !dockUI.menu.hidden) dockUI.menu.hidden = true;
    else if (e.key === "Escape" && dock.mode !== "closed" && !$("#dlg").open) setMode(dock.mode === "full" ? "side" : "closed");
  });
}

function newChat() {
  if (chatState.sid) api("DELETE", "/chat/" + chatState.sid).catch(() => {});
  chatState.sid = null; chatState.log = []; saveDock(); drawDock(); dockUI.input.focus();
}

function drawDock() {
  if (!dockUI) return;
  const st = dock.status, busy = chatState.busy;
  const ready = !st || (st.reachable && st.loaded);
  dockUI.status.replaceChildren(h("span", { class: "dot" + (st && st.reachable && st.loaded ? " ok" : "") }), st ? (st.reachable && st.loaded ? "Assistant" : "Assistant (model offline)") : "Assistant");
  dockUI.status.title = st ? (!st.reachable ? "No model server at " + st.base_url + ". Start LM Studio's server." : !st.loaded ? st.model + " isn't listed by the server. Download or load it in LM Studio." : st.model) : "";
  const note = appContext.note.length > 46 ? appContext.note.slice(0, 46) + "…" : appContext.note;
  dockUI.ctx.replaceChildren("Looking at: ", h("b", {}, SCREEN_NAMES[appContext.screen] || appContext.screen), note ? " · " : "", note ? h("span", { title: appContext.note }, note) : "", META && META.demo ? " · demo data" : "");
  const box = dockUI.msgs;
  box.replaceChildren();
  if (!chatState.log.length) {
    box.append(h("div", { class: "msg bot" }, "Everything runs on a model on this computer. Ask a question, log spending, or try:",
      h("div", { class: "chips", style: "margin-top:8px" }, (SUGGEST[appContext.screen] || []).map((t) => h("button", { class: "chip", type: "button", onclick: () => sendMsg(t) }, t)))));
    if (st && !(st.reachable && st.loaded)) box.append(h("div", { class: "msg bot bad" }, !st.reachable ? "I can't find the local model server at " + st.base_url + ". Start LM Studio's server and load " + st.model + "." : st.model + " isn't loaded in LM Studio yet."));
  }
  chatState.log.forEach((m) => {
    if (m.role === "user") return box.append(h("div", { class: "msg user" }, m.file
      ? h("span", { class: "file" }, ftBadge(m.file.type), h("span", {}, h("b", {}, m.file.name), h("br"), fileSize(m.file.size)))
      : m.text));
    const wide = (m.charts || []).length || (m.exports || []).length || (m.card && m.card.type !== "imported");
    const bubble = h("div", { class: "msg bot" + (wide ? " has-chart" : "") + (m.working ? " working" : "") }, m.text ? renderText(m.text) : (m.pending ? "I'd like to make this change:" : ""));
    if (m.card) bubble.append(({ import: importCard, restore: restoreCard, imported: importedCard })[m.card.type](m));
    (m.exports || []).forEach((p) => bubble.append(exportCard(p)));
    (m.charts || []).forEach((c) => bubble.append(h("div", { class: "chart", style: "margin-top:8px" },
      h("div", { class: "muted", style: "font-size:13px" }, "Chance the money lasts: " + pct(c.success_probability, 0) + " · starting " + usd(c.inputs.starting_balance)),
      fanChart(c.yearly, c.inputs.years_to_retirement))));
    if (m.pending) {
      const p = m.pending;
      bubble.append(h("div", { class: "pending" }, h("div", {}, h("b", {}, p.description)),
        p.state ? h("div", { class: "muted", style: "margin-top:4px" }, p.state === "saved" ? "Approved" : "Cancelled")
          : h("div", { class: "row", style: "margin-top:8px" },
              h("button", { class: "btn primary", type: "button", disabled: busy, onclick: () => resolveMsg(m, true) }, "Save"),
              h("button", { class: "btn", type: "button", disabled: busy, onclick: () => resolveMsg(m, false) }, "Cancel"))));
    }
    if ((m.tools || []).length) bubble.append(h("div", { class: "chips" }, m.tools.map((t) => h("span", { class: "chip", title: JSON.stringify(t.args) }, (t.error ? "⚠ " : "") + t.tool))));
    box.append(bubble);
  });
  if (busy) box.append(h("div", { class: "msg bot muted" }, "Thinking… (a local model can take 20-60 seconds)"));
  box.scrollTop = box.scrollHeight;
  requestAnimationFrame(() => { box.scrollTop = box.scrollHeight; });
  dockUI.sendBtn.disabled = dockUI.input.disabled = busy || !ready;
  document.body.classList.toggle("dock-pending", pendingOpen());
  fab.setAttribute("aria-label", pendingOpen() ? "Open assistant (a change is waiting for your approval)" : "Open assistant");
}

const refreshable = new Set(["dashboard", "spending", "scenarios", "setup"]);
async function chatTurn(path, body) {
  chatState.busy = true; drawDock();
  let saved = false;
  try {
    const r = await api("POST", path, { session_id: chatState.sid, ...body });
    chatState.sid = r.session_id;
    chatState.log.push({ role: "bot", text: r.answer, pending: r.pending, tools: r.tools, charts: r.charts, exports: r.exports });
    if (r.import_updated) await refreshActiveImport();
    (r.undone || []).forEach((u) => chatState.log.forEach((m) => { if (m.card && m.card.type === "imported" && m.card.result.batch_id === u.batch_id) m.card.state = "undone"; }));
    saved = (r.tools || []).some((t) => ["add_entry", "create_scenario", "undo_import"].includes(t.tool) && !t.error);
  } catch (e) { toast(e.message, true); }
  chatState.busy = false; saveDock(); drawDock();
  if (dock.mode !== "closed") dockUI.input.focus();
  if (saved && refreshable.has(appContext.screen)) show(appContext.screen);
}
function sendMsg(text) {
  text = (text || "").trim();
  if (!text || chatState.busy || pendingOpen()) return;
  dockUI.input.value = ""; chatState.log.push({ role: "user", text });
  return chatTurn("/chat", { message: text, context: contextString() });
}
function resolveMsg(m, approve) { m.pending.state = approve ? "saved" : "cancelled"; return chatTurn("/chat/confirm", { approve }); }

// ---------- setup ----------
async function setup() {
  const s = await get("/setup");
  const wrap = h("div");
  const PER = { monthly: 1, quarterly: 3, semiannual: 6, yearly: 12 };
  const FREQ_LABEL = { monthly: "Monthly", quarterly: "Quarterly", semiannual: "Twice a year", yearly: "Yearly" };
  const catIn = s.categories.map((c) => {
    const x = { c, amt: h("input", { type: "number", step: "any", min: 0, value: c.amount }),
      freq: h("select", { "aria-label": c.name + " frequency" }, Object.entries(FREQ_LABEL).map(([v, l]) => h("option", { value: v, selected: v === c.frequency }, l))),
      per: h("td", { class: "num muted" }),
      pay: h("input", { type: "month", value: c.payoff_month || "" }) };
    const upd = () => { x.per.textContent = x.freq.value === "monthly" ? "" : "= " + usd((parseFloat(x.amt.value) || 0) / PER[x.freq.value], 2) + "/mo"; };
    x.amt.addEventListener("input", upd); x.freq.addEventListener("change", upd); upd();
    return x;
  });
  const earnIn = s.earners.map((e) => ({
    e, g: h("input", { type: "number", step: "any", min: 0, value: e.gross_monthly }),
    n: h("input", { type: "number", step: "any", min: 0, value: e.net_monthly ?? "" }),
    r: h("input", { type: "number", step: "any", min: 0, value: e.retirement_contrib_monthly }) }));
  const save = () => run(async () => {
    await api("PUT", "/setup", {
      categories: catIn.map((x) => ({ name: x.c.name, amount: parseFloat(x.amt.value) || 0, frequency: x.freq.value, payoff_month: x.pay.value || null })),
      earners: earnIn.map((x) => ({ label: x.e.label, gross_monthly: parseFloat(x.g.value) || 0, net_monthly: x.n.value === "" ? null : parseFloat(x.n.value), retirement_contrib_monthly: parseFloat(x.r.value) || 0 })) });
    toast("Saved");
  });
  wrap.append(h("div", { class: "card" }, h("h2", {}, "Income (monthly)"), h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, ["Earner", "Gross", "Take-home", "Retirement contrib. (incl. match)"].map((t) => h("th", {}, t)))),
    h("tbody", {}, earnIn.map((x) => h("tr", {}, h("td", {}, x.e.label), h("td", {}, x.g), h("td", {}, x.n), h("td", {}, x.r))))))),
    h("div", { class: "card" }, h("h2", {}, "Expenses (these double as your budget)"), h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, ["Category", "Type", "Amount", "How often", "", "Payoff month (optional)"].map((t) => h("th", {}, t)))),
      h("tbody", {}, catIn.map((x) => h("tr", {}, h("td", {}, x.c.name), h("td", { class: "muted" }, x.c.kind.replace("housing_debt", "housing").replace("_", " ") + (x.c.is_min_debt && !["debt", "housing_debt"].includes(x.c.kind) ? " · counts as debt" : "") + (x.c.is_housing && x.c.kind !== "housing_debt" ? " · housing" : "")), h("td", {}, x.amt), h("td", {}, x.freq), x.per, h("td", {}, x.pay)))))),
      h("p", { class: "muted", style: "font-size:13px;margin:10px 0 0" }, "Yearly and twice-a-year bills are spread across months, so every ratio, scenario and budget uses the monthly equivalent. If your mortgage payment already includes insurance and property tax (escrow), don't list them again."),
      h("div", { class: "row", style: "margin-top:12px" }, h("button", { class: "btn primary", onclick: save }, "Save income and expenses"))));

  const accCard = h("div", { class: "card" });
  const types = ["retirement", "taxable", "hsa", "cash", "other"];
  const accDialog = (a) => dialog(a ? "Edit account" : "Add account", [
    { name: "name", label: "Name", value: a?.name }, { name: "account_type", label: "Type", options: types, value: a?.type || "retirement" },
    { name: "balance", label: "Balance", type: "number", value: a?.balance }, { name: "as_of", label: "As of", type: "date", value: a?.as_of || today() },
  ], async (v) => { await api(a ? "PUT" : "POST", "/accounts" + (a ? "/" + a.id : ""), { ...v, balance: parseFloat(v.balance) }); toast("Saved"); await show("setup"); });
  accCard.append(h("h2", {}, "Investment accounts"), h("p", { class: "muted", style: "margin-top:-6px" }, "Used by the retirement simulation. Cash accounts are excluded."),
    h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Account", "Type", "Balance", "As of", ""].map((t, i) => h("th", { class: i === 2 ? "num" : "" }, t)))),
      h("tbody", {}, s.accounts.map((a) => h("tr", {}, h("td", {}, a.name), h("td", { class: "muted" }, a.type), h("td", { class: "num" }, usd(a.balance)), h("td", { class: "muted" }, a.as_of),
        h("td", { class: "num" }, h("button", { class: "link", onclick: () => accDialog(a) }, "Edit"),
          h("button", { class: "link danger", onclick: () => confirm(`Delete ${a.name}?`) && run(async () => { await api("DELETE", "/accounts/" + a.id); await show("setup"); }) }, "Delete"))))))),
    h("div", { style: "margin-top:12px" }, h("button", { class: "btn", onclick: () => accDialog(null) }, "+ Add account")));
  wrap.append(accCard);
  return wrap;
}

// ---------- boot ----------
(async function boot() {
  try {
    await Promise.all(["wa-select", "wa-option", "wa-dialog", "wa-tooltip"].map((t) => customElements.whenDefined(t)));
    META = await get("/meta");
  } catch (e) { view.textContent = "Can't reach the server: " + e.message; return; }
  const b = $("#banner");
  if (META.demo) {
    b.hidden = false;
    b.append("You're looking at ", h("b", {}, "demo data"), " (a fake household). ",
      h("button", { class: "link", onclick: () => confirm("Create your own empty database? It is stored outside the project folder, in your own data directory.") && run(async () => { await api("POST", "/start-fresh"); location.hash = "setup"; location.reload(); }) }, "Start with my own data"),
      " · ",
      h("button", { class: "link", onclick: () => confirm("Reset demo data to its original state?") && run(async () => { await api("POST", "/reset-demo"); location.reload(); }) }, "Reset demo"));
  }
  loadDock(); buildDock(); setMode(dock.mode, { focus: false }); drawDock(); if (dock.mode !== "closed") refreshModelStatus();
  const first = location.hash.slice(1);
  if (first === "chat") setMode("full");
  show(screens[first] ? first : "dashboard");
})();
