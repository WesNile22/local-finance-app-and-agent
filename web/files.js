"use strict";
// Files in the assistant: import a statement or receipt, export spreadsheets, back up and restore.
// Loaded before app.js; uses its helpers (h, api, get, usd, pct, toast) and dock state at run time.

const FT_LABEL = { xlsx: "XLSX", csv: "CSV", json: "JSON", pdf: "PDF", img: "IMG" };
const ftOf = (name) => {
  const n = (name || "").toLowerCase();
  if (n.endsWith(".xlsx")) return "xlsx";
  if (/\.(csv|tsv|txt)$/.test(n)) return "csv";
  if (n.endsWith(".json")) return "json";
  if (n.endsWith(".pdf")) return "pdf";
  return "img";
};
const ftBadge = (t) => h("span", { class: "ft ft-" + t, "aria-hidden": "true" }, FT_LABEL[t] || "FILE");
const fileSize = (b) => (b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(b / 1e3)) + " KB");
const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const monthName = (m) => { const [y, mo] = m.split("-").map(Number); return MONTH_NAMES[mo - 1] + " " + y; };
const shortDate = (d) => { const [, mo, da] = d.split("-").map(Number); return MONTH_NAMES[mo - 1].slice(0, 3) + " " + da; };
let filesBusy = false;

async function prepareUpload(file) {
  if (!file.type.startsWith("image/")) return file;
  let bmp;
  try { bmp = await createImageBitmap(file); } catch { throw new Error("This browser can't read that image format. Use a JPG or PNG."); }
  const scale = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
  const c = document.createElement("canvas");
  c.width = Math.round(bmp.width * scale); c.height = Math.round(bmp.height * scale);
  c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
  return new Promise((res) => c.toBlob(res, "image/jpeg", 0.85));
}

function activeImport() {
  for (let i = chatState.log.length - 1; i >= 0; i--) {
    const c = chatState.log[i].card;
    if (c && c.type === "import" && c.state === "pending") return c;
  }
  return null;
}
const needsLook = (v) => v.rows.filter((r) => !r.skipped && r.flags.some((f) => f === "unsure" || f === "possible duplicate" || f === "needs a category"));
const refreshScreen = () => { if (refreshable.has(appContext.screen)) show(appContext.screen); };
function contextMonth() {
  const m = /(\d{4}-\d{2})/.exec(appContext.note || "");
  return m ? m[1] : thisMonth();
}

// ---------- import ----------
async function importFromAnywhere(file) {
  if (filesBusy) { toast("Still working on the previous file", true); return; }
  if (dock.mode === "closed") setMode("side", { focus: false });
  chatState.log.push({ role: "user", file: { name: file.name, size: file.size, type: ftOf(file.name) } });
  const msg = { role: "bot", text: `Reading ${file.name}… a local model can take up to a minute.`, working: true };
  chatState.log.push(msg);
  filesBusy = true; drawDock();
  try {
    const body = await prepareUpload(file);
    const res = await fetch("/api/import/parse?filename=" + encodeURIComponent(file.name), { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Import failed (" + res.status + ")");
    if (data.kind === "restore") {
      msg.text = "This is a backup file. Here's what restoring it would change.";
      msg.card = { type: "restore", preview: data, state: "pending" };
    } else {
      chatState.log.forEach((m) => { if (m.card && m.card.type === "import" && m.card.state === "pending") m.card.state = "replaced"; });
      const s = data.summary, look = needsLook(data).length;
      msg.text = `I read ${s.rows} row${s.rows === 1 ? "" : "s"}. ${s.selected} ${s.selected === 1 ? "is" : "are"} ready to import` +
        (look ? `, and ${look} need${look === 1 ? "s" : ""} a look first.` : ".") + " Nothing is saved until you press Import. You can also tell me fixes, like “Costco is groceries”.";
      msg.card = { type: "import", id: data.id, state: "pending", data, showAll: false };
    }
  } catch (e) { msg.text = `I couldn't read ${file.name}: ${e.message}`; }
  msg.working = false; filesBusy = false; saveDock(); drawDock();
}

async function editImport(c, rows, extra = {}) {
  try { c.data = await api("PATCH", `/import/${c.id}`, { rows, ...extra }); }
  catch (e) { toast(e.message, true); if (/expired/.test(e.message)) c.state = "expired"; }
  saveDock(); drawDock();
}

async function refreshActiveImport() {
  const c = activeImport();
  if (!c) return;
  try { c.data = await get(`/import/${c.id}`); } catch (e) { if (/expired/.test(e.message)) c.state = "expired"; }
}

async function commitImport(m) {
  const c = m.card;
  filesBusy = true; drawDock();
  try {
    const r = await api("POST", `/import/${c.id}/commit`);
    c.state = "committed";
    const over = (r.budgets || []).filter((b) => b.actual > b.budget);
    chatState.log.push({ role: "bot",
      text: `Imported ${r.count} entr${r.count === 1 ? "y" : "ies"} (${usd(r.total, 2)})` + (r.months.length ? " into " + r.months.map(monthName).join(" and ") : "") + "." +
        (over.length ? " Over budget now: " + over.map((b) => `${b.category} at ${usd(b.actual)} of ${usd(b.budget)} (${monthName(b.month)})`).join("; ") + "." : ""),
      card: { type: "imported", result: r, state: "done" } });
    refreshScreen();
  } catch (e) { toast(e.message, true); if (/expired/.test(e.message)) c.state = "expired"; }
  filesBusy = false; saveDock(); drawDock();
}

async function discardImport(m) {
  try { await api("DELETE", `/import/${m.card.id}`); } catch {}
  m.card.state = "discarded"; saveDock(); drawDock();
}

async function undoImport(m) {
  const r0 = m.card.result;
  if (!confirm(`Undo this import? This removes the ${r0.count} entries it added (${usd(r0.total, 2)}).`)) return;
  try {
    const r = await api("POST", "/imports/undo", { batch_id: r0.batch_id });
    m.card.state = "undone";
    chatState.log.push({ role: "bot", text: `Undone: removed ${r.removed} entries (${usd(r.total, 2)}). Remembered merchant categories are kept.` });
    refreshScreen();
  } catch (e) { toast(e.message, true); if (/already undone/.test(e.message)) m.card.state = "undone"; }
  saveDock(); drawDock();
}

function importCard(m) {
  const c = m.card, v = c.data, s = v.summary, live = c.state === "pending" && !filesBusy;
  const cats = META.categories.map((x) => x.name);
  const look = needsLook(v);
  const rowEl = (r) => h("div", { class: "irow" + (r.skipped ? " dim" : "") },
    h("input", { type: "checkbox", checked: r.include, disabled: !live || !!r.skipped, "aria-label": "Include " + r.description,
      onchange: (e) => editImport(c, [{ id: r.id, include: e.target.checked }]) }),
    h("span", { class: "idesc" }, h("span", { class: "muted small" }, shortDate(r.date) + " "), r.description),
    h("span", { class: "num" }, usd(r.amount, 2)),
    h("div", { class: "imeta" },
      r.skipped ? null : h("select", { disabled: !live, "aria-label": "Category for " + r.description, onchange: (e) => editImport(c, [{ id: r.id, category: e.target.value }]) },
        h("option", { value: "" }, "choose…"), cats.map((x) => h("option", { value: x, selected: x === r.category }, x))),
      r.flags.map((f) => h("span", { class: "chip " + (f === "possible duplicate" || f === "needs a category" ? "chip-bad" : f === "unsure" ? "chip-warn" : "") }, f))));
  const good = v.rows.filter((r) => !r.skipped && r.include && !look.includes(r));
  const groups = {};
  good.forEach((r) => { const g = groups[r.category] || (groups[r.category] = { n: 0, t: 0 }); g.n++; g.t += r.amount; });
  const all = c.showAll || dock.mode === "full";
  const ended = { committed: "Imported.", discarded: "Discarded. Nothing was saved.", replaced: "Replaced by a newer file. Nothing was saved.",
    expired: "This review expired, probably because the app restarted. Drop the file again." };
  return h("div", { class: "rc" },
    h("div", { class: "rc-h" }, ftBadge(ftOf(v.source)), h("div", {}, h("div", { class: "tt" }, v.source), h("div", { class: "st" }, (v.notes || []).join(" ")))),
    h("div", { class: "rc-chips" },
      h("span", { class: "chip chip-ok" }, `${s.selected} selected`),
      s.skipped ? h("span", { class: "chip" }, `${s.skipped} skipped (payments, refunds)`) : null,
      s.duplicates ? h("span", { class: "chip chip-bad" }, `${s.duplicates} possible duplicate${s.duplicates > 1 ? "s" : ""}`) : null,
      s.unsure ? h("span", { class: "chip chip-warn" }, `${s.unsure} unsure`) : null),
    all ? [h("div", { class: "sec" }, `All rows (${v.rows.length})`), v.rows.map(rowEl)]
      : [look.length ? [h("div", { class: "sec" }, `Needs a look (${look.length})`), look.map(rowEl)] : null,
         h("div", { class: "sec" }, `Looks right (${good.length})`),
         h("div", { class: "sum" },
           Object.entries(groups).sort((a, b) => b[1].t - a[1].t).map(([k, g]) => h("div", { class: "line" }, h("span", {}, k, h("span", { class: "muted small" }, " × " + g.n)), h("span", { class: "num" }, usd(g.t, 2)))),
           h("button", { class: "link", type: "button", onclick: () => { c.showAll = true; drawDock(); } }, "Show all rows"))],
    h("div", { class: "foot" }, c.state === "pending" ? [
      h("button", { class: "btn primary", type: "button", disabled: !live || !s.selected || s.missing_category > 0, onclick: () => commitImport(m) }, `Import ${s.selected} · ${usd(s.selected_total, 2)}`),
      dock.mode !== "full" ? h("button", { class: "btn", type: "button", onclick: () => { c.showAll = true; setMode("full"); drawDock(); } }, "Open full review") : null,
      h("button", { class: "btn", type: "button", disabled: !live, onclick: () => discardImport(m) }, "Discard"),
      h("label", { class: "small muted", style: "margin-left:auto" }, h("input", { type: "checkbox", checked: v.remember, disabled: !live,
        onchange: (e) => editImport(c, [], { remember: e.target.checked }) }), " Remember categories"),
      s.missing_category ? h("div", { class: "small bad", style: "width:100%" }, `${s.missing_category} selected row(s) need a category`) : null]
      : h("span", { class: "small muted" }, ended[c.state] || "")));
}

function importedCard(m) {
  const c = m.card, r = c.result;
  if (c.state === "undone") return h("div", { class: "chips", style: "margin-top:8px" }, h("span", { class: "chip" }, "This import was undone"));
  return h("div", { class: "chips", style: "margin-top:8px" },
    h("button", { class: "chip", type: "button", onclick: () => show("spending") }, "View in Spending"),
    h("button", { class: "chip", type: "button", onclick: () => undoImport(m) }, "Undo this import"),
    r.months && r.months[0] ? h("button", { class: "chip", type: "button", onclick: () => exportPreset("spending", `Export ${monthName(r.months[0])}`, { month: r.months[0] }) }, `Export ${monthName(r.months[0])}`) : null);
}

// ---------- export ----------
const EXPORTS = [
  ["spending", "This month's spending", "Entries and totals by category (Excel)"],
  ["budget", "Budget vs. actual", "This month, one row per category (Excel)"],
  ["scenarios", "Scenario comparison", "Every scenario side by side (Excel)"],
  ["entries", "All entries", "Everything you've logged (CSV)"],
  ["backup", "Full backup", "Everything, restorable later (JSON)"],
];

async function exportPreset(kind, label, params = {}) {
  if (dock.mode === "closed") setMode("side", { focus: false });
  chatState.log.push({ role: "user", text: label });
  const msg = { role: "bot", text: "Making the file…", working: true };
  chatState.log.push(msg); drawDock();
  try {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    msg.exports = [await get(`/export/${kind}/preview` + (q ? "?" + q : ""))];
    msg.text = kind === "backup" ? "Here's a complete backup." : "Here it is. Check the preview, then download.";
  } catch (e) { msg.text = "I couldn't make that file: " + e.message; }
  msg.working = false; saveDock(); drawDock();
}

function fmtCell(v, col, rowLabel) {
  if (typeof v !== "number") return v == null ? "" : String(v);
  if (col === "Used" || /DTI/.test(rowLabel || "")) return pct(v);
  return v.toLocaleString("en-US", { minimumFractionDigits: Number.isInteger(v) ? 0 : 2, maximumFractionDigits: 2 });
}

function exportCard(p) {
  const i = p._sheet || 0, sheet = p.sheets[i];
  const swap = (f) => p.url.replace(/format=[a-z]+/, "format=" + f);
  return h("div", { class: "rc" },
    h("div", { class: "rc-h" }, ftBadge(p.format), h("div", {}, h("div", { class: "tt" }, p.filename), h("div", { class: "st" }, p.summary))),
    h("div", { class: "preview" },
      p.sheets.length > 1 ? h("div", { class: "tabs", role: "tablist", "aria-label": "Sheets" }, p.sheets.map((s, k) =>
        h("button", { type: "button", role: "tab", "aria-selected": String(k === i), class: k === i ? "on" : "", onclick: () => { p._sheet = k; drawDock(); } }, s.name))) : null,
      h("div", { class: "scroll" }, h("table", {},
        h("thead", {}, h("tr", {}, sheet.columns.map((c) => h("th", {}, c)))),
        h("tbody", {}, sheet.rows.map((r) => h("tr", {}, r.map((v, k) => h("td", { class: typeof v === "number" ? "num" : "" }, fmtCell(v, sheet.columns[k], r[0]))))),
          sheet.total_rows > sheet.rows.length ? h("tr", {}, h("td", { colspan: sheet.columns.length, class: "muted" }, `… ${sheet.total_rows - sheet.rows.length} more`)) : null)))),
    h("div", { class: "foot" },
      h("a", { class: "btn primary", href: p.url, download: p.filename }, "Download ." + p.format),
      (p.alt_formats || []).map((f) => h("a", { class: "btn", href: swap(f), download: p.filename.replace(/\.[a-z]+$/, "." + f) }, "Download ." + f))),
    p.kind === "backup" ? h("div", { class: "warnbox" }, "This file holds all of your financial data in plain text. Keep it somewhere private. To restore it later, drop it into the assistant.") : null,
    h("div", { class: "note small muted" }, "Made on this computer and saved by your browser, usually to Downloads. Nothing is uploaded."));
}

// ---------- restore ----------
const RESTORE_ROWS = [["categories", "Categories"], ["earners", "Earners"], ["accounts", "Accounts"], ["scenarios", "Scenarios"], ["entries", "Entries"], ["merchant_rules", "Remembered merchants"]];

function restoreCard(m) {
  const c = m.card, p = c.preview;
  return h("div", { class: "rc" },
    h("div", { class: "rc-h" }, ftBadge("json"), h("div", {}, h("div", { class: "tt" }, p.source), h("div", { class: "st" }, "Backup made " + String(p.created_at || "at an unknown time").replace("T", " ")))),
    h("div", { class: "preview" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, ""), h("th", { class: "num" }, "Now"), h("th", { class: "num" }, "In the backup"))),
      h("tbody", {}, RESTORE_ROWS.map(([k, l]) => h("tr", {}, h("td", {}, l), h("td", { class: "num" }, String(p.current[k])), h("td", { class: "num" }, String(p.backup[k]))))))),
    c.state === "pending" ? h("div", { class: "warnbox" }, "Restoring replaces everything in the app with this backup. A copy of what you have now is saved first, in your private data folder.") : null,
    h("div", { class: "foot" }, c.state === "pending"
      ? [h("button", { class: "btn primary", type: "button", onclick: () => doRestore(m) }, "Restore this backup"),
         h("button", { class: "btn", type: "button", onclick: () => { c.state = "cancelled"; saveDock(); drawDock(); } }, "Cancel")]
      : h("span", { class: "small muted" }, c.state === "done" ? "Restored. Your previous data was saved to " + c.safety : "Cancelled. Nothing changed.")));
}

async function doRestore(m) {
  if (!confirm("Replace all data in the app with this backup? A safety copy of your current data is saved first.")) return;
  try {
    const r = await api("POST", `/restore/${m.card.preview.restore_id}`);
    m.card.state = "done"; m.card.safety = r.safety_copy;
    chatState.log.push({ role: "bot", text: `Restored ${r.counts.entries} entries, ${r.counts.categories} categories and ${r.counts.scenarios} scenarios.` });
    META = await get("/meta");
    refreshScreen();
  } catch (e) { toast(e.message, true); if (/expired/.test(e.message)) m.card.state = "cancelled"; }
  saveDock(); drawDock();
}

// ---------- assistant composer: attach button and export menu ----------
function buildFileControls() {
  const fileIn = h("input", { type: "file", accept: ".csv,.tsv,.txt,.xlsx,.pdf,.json,.png,.jpg,.jpeg,.webp,image/*", style: "display:none", "aria-hidden": "true", tabindex: "-1" });
  fileIn.addEventListener("change", () => { if (fileIn.files[0]) importFromAnywhere(fileIn.files[0]); fileIn.value = ""; });
  const menu = h("div", { class: "xmenu", role: "menu", hidden: true },
    EXPORTS.map(([kind, label, sub]) => h("button", { type: "button", role: "menuitem", onclick: () => {
      menu.hidden = true;
      exportPreset(kind, `Export: ${label.toLowerCase()}`, kind === "spending" || kind === "budget" ? { month: contextMonth() } : {});
    } }, ftBadge(kind === "backup" ? "json" : kind === "entries" ? "csv" : "xlsx"), h("span", {}, label, h("small", {}, sub)))));
  const exportBtn = h("button", { class: "chip", type: "button", "aria-haspopup": "menu", onclick: (e) => { e.stopPropagation(); menu.hidden = !menu.hidden; } }, "Export…");
  document.addEventListener("click", (e) => { if (!menu.hidden && !menu.contains(e.target)) menu.hidden = true; });
  const attach = h("button", { class: "icon", type: "button", title: "Attach a statement, receipt or backup", "aria-label": "Attach a statement, receipt or backup", onclick: () => fileIn.click() },
    icon("M21.4 11.1l-9.2 9.2a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5"));
  const quick = h("div", { class: "dock-quick" },
    h("button", { class: "chip", type: "button", onclick: () => fileIn.click() }, "Import a file…"), exportBtn, menu, fileIn);
  return { attach, quick, menu };
}

// ---------- drag and drop anywhere ----------
let dragDepth = 0;
const draggingFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
window.addEventListener("dragenter", (e) => { if (!draggingFiles(e)) return; e.preventDefault(); dragDepth++; document.body.classList.add("dragging-file"); });
window.addEventListener("dragover", (e) => { if (draggingFiles(e)) e.preventDefault(); });
window.addEventListener("dragleave", (e) => { if (!draggingFiles(e)) return; dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) document.body.classList.remove("dragging-file"); });
window.addEventListener("drop", (e) => {
  if (!draggingFiles(e)) return;
  e.preventDefault(); dragDepth = 0; document.body.classList.remove("dragging-file");
  if (e.dataTransfer.files[0]) importFromAnywhere(e.dataTransfer.files[0]);
});
