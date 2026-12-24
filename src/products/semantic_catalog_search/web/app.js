import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";

const api = (path, ...rest) => call("/semantic-catalog-search" + path, ...rest);
const POLL_MS = 1500, MEANING_TRIES = 8;
const MODES = { keyword: "Plain keywords", rules: "Rules, no meaning", hybrid: "Full search" };
let last = "", ignored = new Set(), exact = false, turn = 0, timer = 0;

const pause = (ms) => new Promise((done) => setTimeout(done, ms));

// Search
async function readWithClaude(query) {
  let reading = await api("/readings", "POST", { query });
  while (reading.status === "working") { await pause(POLL_MS); reading = await api(`/readings/${reading.id}`); }
  if (reading.error) throw new Error(reading.error);
}
async function search() {
  const query = $("q").value.trim(), mine = ++turn;
  if (!query) return "";
  if (query !== last) { ignored = new Set(); exact = false; last = query; }
  let ai = $("ai").checked, problem = "";
  if (ai) {
    say("Claude is reading your search…");
    try { await readWithClaude(query); } catch (e) { ai = false; problem = `${e.message} These results are without Claude.`; }
  }
  await show(query, ai, true, mine, 0);
  return problem;
}
// Meaning arrives a moment after a new search, so ask again without counting the search twice.
async function show(query, ai, record, mine, tries) {
  const params = new URLSearchParams({ q: query, exact, ai, record });
  for (const name of ignored) params.append("ignore", name);
  const found = await api(`/search?${params}`);
  if (mine !== turn) return;
  render(found, query);
  if (found.meaning === "pending" && tries < MEANING_TRIES) setTimeout(() => { if (mine === turn) show(query, ai, false, mine, tries + 1).catch((e) => say(e.message, true)); }, POLL_MS);
}
const again = (button) => busy(button, "Searching…", search);
const chipText = (name, value) => ({
  price_max: () => `up to ${value}`, price_min: () => `from ${value}`, rating_min: () => `${value} stars or more`, in_stock: () => "in stock",
  color: () => value.join(" or "), brand: () => value.join(" or "), exclude: () => `without ${value.join(", ")}`,
}[name]());

function render(found, query) {
  const about = [el("p", { className: "soft", textContent: found.total ? `${found.total} ${found.total === 1 ? "product" : "products"}` : "No product matches. Remove a filter or try other words." })];
  if (found.notice) about.push(el("p", { className: "note", textContent: found.notice }));
  const fixes = Object.entries(found.corrections);
  if (fixes.length) about.push(el("p", {}, `Searched for ${fixes.map(([, b]) => `“${b}”`).join(", ")} in place of ${fixes.map(([a]) => `“${a}”`).join(", ")}. `, action("Search my spelling", (e) => { exact = true; again(e.target); }, "link")));
  if (found.relaxed.length) about.push(el("p", { className: "note", textContent: `Nothing matched with your ${found.relaxed.join(" and ")} filter, so it was left out.` }));
  if (found.dropped.length) about.push(el("p", { className: "soft", textContent: `Ignored from Claude: ${found.dropped.join("; ")}.` }));
  const chips = Object.entries(found.filters).filter(([, v]) => v !== null && v !== false && v.length !== 0).map(([name, value]) => {
    const chip = action(`${chipText(name, value)} ✕`, (e) => { ignored.add(name); again(e.target); });
    chip.setAttribute("aria-label", `Remove filter: ${chipText(name, value)}`);
    return chip;
  });
  if (chips.length) about.push(el("div", { className: "chips" }, ...chips));
  $("about").replaceChildren(...about);
  $("results").replaceChildren(...found.results.map((r) => row(r, found.labels[r.product.id], query)));
}
function row({ product: p, matched, concepts, similarity }, grade, query) {
  const words = new Set(matched.map((w) => w.toLowerCase()));
  const facts = [p.brand, p.color, p.rating === null ? "" : `${p.rating} stars`, p.stock === 0 ? "out of stock" : ""].filter(Boolean).join(", ");
  const why = [matched.length ? `matches ${matched.join(", ")}` : "", ...concepts, similarity === null ? "" : `close in meaning (${similarity.toFixed(2)})`].filter(Boolean).join("; ");
  const buttons = [[2, "Right"], [0, "Wrong"]].map(([value, text]) => {
    const b = action(text, () => busy(b, "Saving…", async () => {
      const off = b.getAttribute("aria-pressed") === "true";
      await api("/labels", "PUT", { query, product_id: p.id, grade: off ? null : value });
      for (const x of buttons) x.setAttribute("aria-pressed", x === b && !off);
    }));
    b.setAttribute("aria-label", `${text} result: ${p.title}`);
    b.setAttribute("aria-pressed", value ? grade > 0 : grade === 0);
    return b;
  });
  return el("li", {}, el("h2", {}, ...highlight(p.title, words)), el("div", { className: "price", textContent: p.price === null ? "" : Number(p.price).toLocaleString(undefined, { minimumFractionDigits: 2 }) }),
    el("div", {}, el("p", {}, ...highlight(p.description, words)), el("small", { textContent: facts }), why && el("p", {}, el("small", { textContent: `Why: ${why}` }))),
    el("div", { className: "judge" }, ...buttons));
}
const highlight = (text, words) => text.split(/([\p{L}\p{N}]+)/u).map((part) => (words.has(part.toLowerCase()) ? el("mark", { textContent: part }) : part));

// Quality
function table(node, heads, rows, empty) {
  if (!rows.length) return $(node).replaceChildren(el("p", { textContent: empty }));
  const cell = (tag) => (textContent, i) => el(tag, { textContent, className: i ? "num" : "" });
  $(node).replaceChildren(el("table", {}, el("thead", {}, el("tr", {}, ...heads.map(cell("th")))), el("tbody", {}, ...rows.map((r) => el("tr", {}, ...r.map(cell("td")))))));
}
async function loadQuality() {
  const q = await api("/quality"), r = q.report, working = r?.status === "working";
  const modes = Object.keys(MODES).filter((mode) => r?.summary[mode]);
  $("measure").disabled = working || !q.labelled_searches;
  $("report-info").textContent = working ? "Measuring. This can take a minute." : `${q.labelled_searches} labelled ${q.labelled_searches === 1 ? "search" : "searches"}${r ? `, last report ${new Date(r.updated_at).toLocaleString()}` : ""}`;
  $("report-notice").textContent = r?.error ?? r?.notice ?? "";
  $("report-notice").hidden = !$("report-notice").textContent;
  table("summary", [`Average of ${r?.queries ?? 0} searches`, "nDCG@10", "MRR", "Recall@10", "No results"], modes.map((mode) => [mode, r.summary[mode]]).map(([mode, s]) => [MODES[mode], s.ndcg.toFixed(3), s.mrr.toFixed(3), s.recall.toFixed(3), `${Math.round(s.zero * 100)}%`]), q.labelled_searches ? "No report yet." : "No labels yet. Search for something and mark the results.");
  table("searches", ["Search", "Times", "Results"], q.searches.map((s) => [s.query, s.times, s.results]), "No searches yet.");
  table("rows", ["nDCG@10 by search", ...modes.map((m) => MODES[m])], (r?.rows ?? []).map((x) => [x.query, ...modes.map((m) => x.modes[m].ndcg.toFixed(2))]), "They appear with the first report.");
  if (working) follow(loadQuality);
}
$("measure").onclick = (e) => busy(e.target, "Starting…", async () => { await api("/quality/report", "POST"); await loadQuality(); });

// Catalog
async function loadCatalog() {
  const c = await api("/catalog");
  const meaning = c.embedded === c.products ? "Search by meaning is ready." : c.embedding ? `Preparing search by meaning: ${c.embedded} of ${c.products} products.` : `Search by meaning stopped at ${c.embedded} of ${c.products} products.`;
  $("catalog-info").textContent = (c.products ? `${c.products} products, ${c.categories} categories, ${c.brands} brands. ${meaning}` : c.importing ? "" : "No catalog yet. Add yours, or load the invented products to try it.") + (c.importing ? " Reading the new file…" : "");
  $("catalog-error").textContent = c.import_error ? `The last file was not used: ${c.import_error}` : "";
  $("catalog-error").hidden = !c.import_error;
  $("embed").hidden = c.embedding || c.embedded === c.products;
  $("remove").hidden = !c.products || c.importing;
  if (c.importing || c.embedding) follow(loadCatalog);
  return c;
}
$("upload").onsubmit = (e) => {
  e.preventDefault();
  const data = new FormData(); data.append("file", $("file").files[0]);
  busy(e.submitter, "Sending the file…", async () => { await api("/catalog", "POST", data); $("file").value = ""; await loadCatalog(); });
};
$("sample").onclick = (e) => { if ($("remove").hidden || confirm("Replace your catalog with invented products?")) busy(e.target, "Loading…", async () => { await api("/catalog/sample", "POST"); await loadCatalog(); return "Try “keep coffee hot” on the Search page."; }); };
$("embed").onclick = (e) => busy(e.target, "Starting…", async () => { await api("/catalog/embeddings", "POST"); await loadCatalog(); });
$("remove").onclick = (e) => { if (confirm("Delete all products, labels, reports and the search history?")) busy(e.target, "Deleting…", async () => { await api("/catalog", "DELETE"); $("results").replaceChildren(); $("about").replaceChildren(); await loadCatalog(); }); };

function follow(load) {
  clearTimeout(timer);
  timer = setTimeout(() => load().catch((e) => { say(e.message, true); follow(load); }), POLL_MS);
}
async function openSearch() {
  if ($("about").childElementCount) return;
  const c = await api("/catalog");
  if (!c.products) location.hash = "#catalog";
  else $("about").replaceChildren(el("p", { className: "soft", textContent: "Type what you need in your own words. Prices, colours, brands and “not” are understood." }));
}
$("form").onsubmit = (e) => { e.preventDefault(); busy(e.submitter, "Searching…", async () => { const problem = await search(); if (problem) throw new Error(problem); }); };

const VIEWS = { search: openSearch, quality: loadQuality, catalog: loadCatalog };
async function route() {
  clearTimeout(timer);
  const name = location.hash.slice(1), view = VIEWS[name] ? name : "search";
  for (const v of Object.keys(VIEWS)) $(`${v}-view`).hidden = v !== view;
  document.querySelectorAll("nav a").forEach((a) => (a.hash === `#${view}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  say("Loading…");
  try { await VIEWS[view](); say(""); } catch (e) { say(e.message, true); }
}
addEventListener("hashchange", route);
showUser().then(route, (e) => say(e.message, true));
