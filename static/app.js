"use strict";
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = n => n.toLocaleString("ja-JP");
let regionName, langName;
try { regionName = new Intl.DisplayNames(["ja"], {type: "region"}); } catch {}
try { langName = new Intl.DisplayNames(["ja"], {type: "language"}); } catch {}
const country = c => { try { return regionName?.of(c) || c; } catch { return c || "?"; } };
const language = l => { try { return langName?.of(l) || l; } catch { return l || "?"; } };
const flag = c => /^[A-Z]{2}$/.test(c || "") ? String.fromCodePoint(...[...c].map(ch => 0x1F1A5 + ch.charCodeAt(0))) : "🏳️";
const WARN_JA = {"suicide or self-harm": "自殺・自傷", "violence or abuse": "暴力・虐待", "hateful language": "ヘイト表現",
  "mental health crises": "精神的危機", "drugs or addiction": "薬物・依存", "sexual content": "性的内容"};
const warnJa = w => WARN_JA[w] || w;
const store = { get(k) { try { return localStorage.getItem(k); } catch { return null; } },
                set(k, v) { try { localStorage.setItem(k, v); } catch {} } };

// ---------- state ----------
const S = { q: "", role: "user", country: [], language: [], warn: [], tag: [], main: false, sort: "",
            sel: null, selIdx: null };
let META = null, items = [], terms = [], more = false, loadingMore = false, cursor = 0;
let searchCtl = null, countCtl = null, convCtl = null, convData = null, hits = [], hitPos = -1;

function readHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  S.q = p.get("q") || ""; S.role = p.get("role") || "user";
  for (const k of ["country", "language", "warn"]) S[k] = (p.get(k) || "").split(",").filter(Boolean);
  S.tag = p.getAll("tag"); S.main = p.get("main") === "1"; S.sort = p.get("sort") || "";
  S.sel = p.get("c"); S.selIdx = p.get("t") ? +p.get("t") : null;
}
function params(withSel) {
  const p = new URLSearchParams();
  if (S.q) p.set("q", S.q);
  if (S.role !== "user") p.set("role", S.role);
  for (const k of ["country", "language", "warn"]) if (S[k].length) p.set(k, S[k].join(","));
  S.tag.forEach(t => p.append("tag", t));
  if (S.main) p.set("main", "1");
  if (S.sort) p.set("sort", S.sort);
  if (withSel && S.sel) { p.set("c", S.sel); if (S.selIdx != null) p.set("t", S.selIdx); }
  return p;
}
const writeHash = () => history.replaceState(null, "", "#" + params(true).toString());

// ---------- api ----------
let pending = 0;
function busy(d) { pending += d; const el = $("#loading"); el.style.width = pending > 0 ? "70%" : "100%"; el.style.opacity = pending > 0 ? 1 : 0;
  if (pending <= 0) setTimeout(() => { if (pending <= 0) el.style.width = 0; }, 300); }
async function api(path, ctl) {
  busy(1);
  try {
    const r = await fetch(path, {signal: ctl?.signal, credentials: "same-origin"});
    if (r.status === 401) { location.reload(); throw new Error("セッションの有効期限が切れました"); }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || `エラー (${r.status})`);
    return j;
  } finally { busy(-1); }
}

// ---------- highlight ----------
function hl(text, ts) {
  if (!ts.length) return esc(text);
  const NOSP = /[฀-໿က-႟ក-៿぀-ヿ㐀-䶿一-鿿豈-﫿가-힯ｦ-ﾟ]/u;
  const re = new RegExp("(" + ts.map(t => {
    const e = t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return [...t].length === 2 && !NOSP.test(t) ? `(?<![\\p{L}\\p{N}])${e}(?![\\p{L}\\p{N}])` : e;
  }).join("|") + ")", "giu");
  return text.split(re).map((part, i) => i % 2 ? `<mark>${esc(part)}</mark>` : esc(part)).join("");
}

// ---------- sidebar ----------
const expanded = {};
function optList(key, rows, label, limit = 10) {
  const f = (document.getElementById("f-" + key)?.value || "").toLowerCase();
  const sel = new Set(S[key]);
  let list = rows.filter(([v]) => !f || (v + " " + label(v)).toLowerCase().includes(f));
  const showAll = expanded[key] || f;
  const extra = list.length - limit;
  list = list.filter(([v], i) => showAll || i < limit || sel.has(v));
  return list.map(([v, n]) => `<button class="opt ${sel.has(v) ? "on" : ""}" data-k="${key}" data-v="${esc(v)}">
      <span class="nm">${key === "country" ? flag(v) + " " : ""}${esc(label(v))}</span><span class="ct">${fmt(n)}</span></button>`).join("")
    + (!f && extra > 0 ? `<button class="more" data-more="${key}">${expanded[key] ? "閉じる" : `他 ${extra} 件を表示`}</button>` : "");
}
function tagList() {
  const q = +(document.getElementById("qsel")?.value || store.get("tv.q") || META.questions[0][0]);
  const f = (document.getElementById("f-tag")?.value || "").toLowerCase();
  const sel = new Set(S.tag);
  const rows = META.tags.filter(r => r[0] === q);
  // tree order: depth-1 by count, then children under parent
  const kids = {};
  rows.forEach(r => { const parent = r[1].split(" › ").slice(0, -1).join(" › "); (kids[parent] ||= []).push(r); });
  const out = [];
  const walk = (p) => (kids[p] || []).forEach(r => { out.push(r); walk(r[1]); });
  walk("");
  return out.filter(r => !f || r[1].toLowerCase().includes(f)).map(([qq, path, depth, n]) => {
    const key = qq + "|" + path, name = path.split(" › ").pop();
    return `<button class="opt d${Math.min(depth, 4)} ${sel.has(key) ? "on" : ""}" data-tag="${esc(key)}" title="${esc(path)}">
      <span class="nm">${esc(name)}</span><span class="ct">${fmt(n)}</span></button>`;
  }).join("");
}
function tagLabel(t) {
  const [q, path] = [t.slice(0, t.indexOf("|")), t.slice(t.indexOf("|") + 1)];
  return path.split(" › ").slice(-1)[0];
}
function renderSide() {
  if (!META) return;
  const chips = [
    ...S.country.map(v => ["country", v, flag(v) + " " + country(v)]),
    ...S.language.map(v => ["language", v, language(v)]),
    ...S.tag.map(v => ["tag", v, "# " + tagLabel(v)]),
    ...S.warn.map(v => ["warn", v, "⚠ " + (v === "__none__" ? "注意ラベルなし" : warnJa(v))]),
  ];
  const keepOpen = id => document.getElementById(id)?.open ?? true;
  const qsel = +(document.getElementById("qsel")?.value || store.get("tv.q") || META.questions[0][0]);
  const focusId = document.activeElement?.id, caret = document.activeElement?.selectionStart;
  const fv = id => esc(document.getElementById(id)?.value || "");
  $("#side").innerHTML = `
    ${chips.length ? `<div class="chips">${chips.map(([k, v, l]) =>
      `<button class="chip" data-rm="${k}" data-v="${esc(v)}" title="解除"><span>${esc(l)}</span><b>×</b></button>`).join("")}
      <button class="clearall" id="clearAll">すべて解除</button></div>` : ""}
    <details class="sec" id="sec-language" ${keepOpen("sec-language") ? "open" : ""}><summary>言語（インタビューの言語） <span class="ct">${META.languages.length}</span></summary>
      <input class="filter" id="f-language" placeholder="言語で絞り込み" value="${fv("f-language")}">
      <div class="opts">${optList("language", META.languages, language, 8)}</div></details>
    <details class="sec" id="sec-country" ${keepOpen("sec-country") ? "open" : ""}><summary>国（回答者の所在地） <span class="ct">${META.countries.length}</span></summary>
      <input class="filter" id="f-country" placeholder="国名・コードで絞り込み" value="${fv("f-country")}">
      <div class="opts">${optList("country", META.countries, country, 8)}</div></details>
    <details class="sec" id="sec-tag" ${keepOpen("sec-tag") ? "open" : ""}><summary>タグ</summary>
      <select class="qsel" id="qsel">${META.questions.map(([q, qu, li]) =>
        `<option value="${q}" ${q === qsel ? "selected" : ""}>${esc(qu)} — ${esc(li)}</option>`).join("")}</select>
      <label class="toggle"><input type="checkbox" id="mainOnly" ${S.main ? "checked" : ""}> main ランクのタグだけ一致させる</label>
      <input class="filter" id="f-tag" placeholder="タグを絞り込み" value="${fv("f-tag")}">
      <div class="opts">${tagList()}</div></details>
    <details class="sec" id="sec-warn" ${keepOpen("sec-warn") ? "open" : ""}><summary>注意ラベル</summary>
      <div class="opts">${optList("warn", [...META.warnings, ["__none__", META.convs - META.warnings.reduce((a, b) => a + b[1], 0)]],
        v => v === "__none__" ? "ラベルなし（概算）" : warnJa(v), 10)}</div></details>
    <div class="help">
      <span class="kbd">/</span> 検索　<span class="kbd">j</span><span class="kbd">k</span> 移動　<span class="kbd">n</span><span class="kbd">N</span> ヒット間移動<br>
      <span class="kbd">r</span> ランダム　<span class="kbd">c</span> ID コピー　<span class="kbd">Esc</span> 解除<br>
      <span style="color:var(--faint)">${fmt(META.convs)} 件 / ${fmt(META.turns)} 発言 · 索引 ${esc(META.built.built || "")}</span>
    </div>
    <div class="credit">
      データ: Anthropic「<a href="https://institute.anthropic.com/your-thoughts-on-ai/" target="_blank" rel="noopener noreferrer">What Half a Million People Want from AI</a>」(2026)
      · <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener noreferrer">CC BY 4.0</a> · 検索用に索引化・整形<br>
      非公式の個人プロジェクトです · <a href="https://github.com/rbstxt/transcripts" target="_blank" rel="noopener noreferrer">ソース</a><br>
      記録に登場する人を特定・連絡しないでください。
    </div>`;
  if (focusId && document.getElementById(focusId)) {
    const el = document.getElementById(focusId); el.focus();
    try { if (caret != null) el.setSelectionRange(caret, caret); } catch {}
  }
}
$("#side").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.more) { expanded[b.dataset.more] = !expanded[b.dataset.more]; return renderSide(); }
  if (b.id === "clearAll") { S.country = []; S.language = []; S.tag = []; S.warn = []; return changed(); }
  if (b.dataset.rm) { const k = b.dataset.rm; S[k] = S[k].filter(x => x !== b.dataset.v); return changed(); }
  if (b.dataset.tag) { toggle("tag", b.dataset.tag); return changed(); }
  if (b.dataset.k) { toggle(b.dataset.k, b.dataset.v); return changed(); }
});
$("#side").addEventListener("input", e => {
  if (e.target.classList.contains("filter")) renderSide();
});
$("#side").addEventListener("change", e => {
  if (e.target.id === "qsel") { store.set("tv.q", e.target.value); const f = $("#f-tag"); if (f) f.value = ""; renderSide(); }
  if (e.target.id === "mainOnly") { S.main = e.target.checked; if (S.tag.length) changed(); else writeHash(); }
});
function toggle(k, v) { S[k] = S[k].includes(v) ? S[k].filter(x => x !== v) : [...S[k], v]; }

// ---------- search ----------
function changed() { S.sort = S.sort === "random" && !S.q ? "random" : ""; renderSide(); writeHash(); search(); }
async function search() {
  searchCtl?.abort(); countCtl?.abort();
  searchCtl = new AbortController(); countCtl = new AbortController();
  const p = params(false);
  $("#list").scrollTop = 0;
  $("#stat").textContent = "検索中…";
  const myCtl = searchCtl;
  let res;
  try { res = await api("/api/search?" + p, myCtl); }
  catch (e) {
    if (e.name === "AbortError") return;
    items = []; more = false;
    $("#list").innerHTML = `<div class="err">${esc(e.message)}</div>`; $("#stat").textContent = ""; return;
  }
  items = res.items; terms = res.terms; more = res.more && S.sort !== "random";
  cursor = items.length ? items[items.length - 1].k : 0;
  renderList(res.ms);
  if (!S.sel && items.length && matchMedia("(min-width: 701px)").matches) select(0, false);
  else if (S.sel) { markSel(); if (!convData || convData.id !== S.sel) openConv(S.sel, S.selIdx); else rehighlight(); }
  api("/api/count?" + p, countCtl).then(r => {
    const label = r.n == null ? `多数の${S.q ? "発言" : "会話"}（件数は省略）`
      : `${fmt(r.n)}${r.capped ? "+" : ""} ${S.q ? "件の発言" : "件の会話"}`;
    $("#stat").textContent = `${label} · ${res.ms}ms`;
    const lh = $("#listCount"); if (lh) lh.textContent = label;
  }).catch(() => {});
}
async function loadMore() {
  if (!more || loadingMore) return;
  loadingMore = true;
  const p = params(false); p.set("after", cursor);
  try {
    const res = await api("/api/search?" + p, searchCtl);
    const start = items.length;
    items = items.concat(res.items); more = res.more;
    cursor = items.length ? items[items.length - 1].k : cursor;
    $("#sentinel")?.insertAdjacentHTML("beforebegin", res.items.map((it, i) => itemHtml(it, start + i)).join(""));
    if (!more) $("#sentinel").textContent = "ここまで";
  } catch {} finally { loadingMore = false; }
}
function itemHtml(it, i) {
  const who = it.role == null ? `<span class="who">${it.n_turns} 発言</span>`
    : `<span class="who ${it.role ? "u" : ""}">#${it.idx} ${it.role ? "回答者" : "インタビュアー"}</span>`;
  return `<button class="item ${S.sel === it.id && (it.idx == null || S.selIdx === it.idx) ? "on" : ""}" data-i="${i}">
    <div class="hd"><span class="fl">${flag(it.country)}</span><span>${esc(country(it.country))}</span>·<span>${esc(language(it.language))}</span>
      ${it.warnings.map(w => `<span class="wbadge">${esc(warnJa(w))}</span>`).join("")}${who}</div>
    <div class="tx" dir="auto">${hl(it.text || "（回答なし）", terms)}</div>
    <div class="id">${esc(it.id)}</div></button>`;
}
function renderList(ms) {
  const L = $("#list");
  if (!items.length) {
    L.innerHTML = `<div class="empty"><h3>見つかりませんでした</h3>語を変えるか、フィルタを外してみてください。${
      S.q && /(^|\s)\S(\s|$)/.test(S.q) ? `<br><small>1 文字の語は全件走査になるため${META?.public ? "使えません" : "遅くなります"}。</small>` : ""}</div>`;
    $("#stat").textContent = `0 件 · ${ms}ms`; return;
  }
  L.innerHTML = `<div class="listhead"><span id="listCount">…</span><span class="spacer"></span>${
    S.sort === "random" ? `<span>ランダム順</span>` : S.q ? "<span>索引順</span>" : ""}</div>`
    + items.map(itemHtml).join("") + `<div class="sentinel" id="sentinel">${more ? "読み込み中…" : "ここまで"}</div>`;
  io.observe($("#sentinel"));
}
const io = new IntersectionObserver(es => es.forEach(e => e.isIntersecting && loadMore()), {root: $("#list"), rootMargin: "600px"});
$("#list").addEventListener("click", e => {
  const b = e.target.closest(".item"); if (b) select(+b.dataset.i, true);
});
let selI = -1;
function select(i, userAction) {
  const it = items[i]; if (!it) return;
  selI = i; S.sel = it.id; S.selIdx = it.idx ?? null;
  markSel(); writeHash();
  if (userAction) document.body.classList.add("reading");
  if (convData && convData.id === it.id) focusTurn(S.selIdx); else openConv(it.id, S.selIdx);
}
function markSel() {
  document.querySelectorAll(".item.on").forEach(x => x.classList.remove("on"));
  const idx = items.findIndex(it => it.id === S.sel && (it.idx == null || it.idx === S.selIdx));
  if (idx >= 0) { selI = idx; const el = document.querySelector(`.item[data-i="${idx}"]`); el?.classList.add("on"); el?.scrollIntoView({block: "nearest"}); }
}

// ---------- reader ----------
function placeholder() {
  $("#reader").innerHTML = `<div class="placeholder"><div><div class="big">❝</div>左のリストから会話を選んでください</div></div>`;
}
async function openConv(id, idx) {
  convCtl?.abort(); convCtl = new AbortController();
  let c;
  try { c = await api("/api/conv/" + encodeURIComponent(id), convCtl); } catch (e) {
    if (e.name !== "AbortError") $("#reader").innerHTML = `<div class="err">${esc(e.message)}</div>`; return;
  }
  convData = c; renderConv(); focusTurn(idx);
}
function renderConv() {
  const c = convData;
  const groups = [];
  c.tags.forEach(t => {
    const key = t.question + "\u0000" + t.list;
    let g = groups.find(g => g.key === key); if (!g) groups.push(g = {key, q: t.question, l: t.list, tags: []});
    g.tags.push(t);
  });
  // show only the deepest tag of each branch ("A" is implied by "A › B")
  groups.forEach(g => { g.tags = g.tags.filter(t => !g.tags.some(o => o.path.startsWith(t.path + " › "))); });
  const qid = Object.fromEntries(META.questions.map(([q, qu, li]) => [qu + "\u0000" + li, q]));
  const tagsOpen = store.get("tv.tagsOpen") !== "0";
  $("#reader").innerHTML = `
    <div class="rhead"><div class="in">
      <button class="iconbtn backbtn" id="backBtn">←</button>
      <div class="ttl"><span class="fl">${flag(c.country)}</span>${esc(country(c.country))}</div>
      <span class="sub">${esc(language(c.language))} · ${c.n_turns} 発言 · 回答 ${fmt(c.user_chars)} 字</span>
      ${c.warnings.map(w => `<span class="wbadge">${esc(warnJa(w))}</span>`).join("")}
      <button class="idc" id="copyId" title="ID をコピー (c)">${esc(c.id)}</button>
      <div class="hitnav" id="hitnav"></div>
    </div></div>
    <div class="rd">
      ${groups.length ? `<details class="tagbox" ${tagsOpen ? "open" : ""} id="tagbox"><summary>▸ タグ ${groups.reduce((a, g) => a + g.tags.length, 0)} 件 <span style="color:var(--faint)">（クリックで絞り込み・色付きは main）</span></summary>
        <div class="grid">${groups.map(g => `<div class="q">${esc(g.q)}<small>${esc(g.l)}</small></div><div>${
          g.tags.map(t => `<button class="tg ${t.main ? "main" : ""}" data-tag="${esc(qid[g.key] + "|" + t.path)}" title="${esc(t.path)}">${esc(t.path)}</button>`).join("")
        }</div>`).join("")}</div></details>` : ""}
      ${c.turns.map(([idx, role, text]) => `<div class="turn ${role ? "u" : "a"}" id="t${idx}" data-idx="${idx}">
        <div class="who"><span>${role ? "回答者" : "インタビュアー"}</span><span>#${idx}</span></div>
        <div class="bub" dir="auto">${hl(text, terms)}</div></div>`).join("")}
    </div>`;
  rehighlight(true);
}
function rehighlight(fresh) {
  if (!convData) return;
  if (!fresh) document.querySelectorAll(".turn").forEach(el => {
    const t = convData.turns.find(x => x[0] === +el.dataset.idx); el.querySelector(".bub").innerHTML = hl(t[2], terms);
  });
  hits = [...document.querySelectorAll(".turn")].filter(el => el.querySelector("mark") &&
    (S.role === "all" || (S.role === "user") === el.classList.contains("u")));
  hits.forEach(el => el.classList.add("hit"));
  renderHitNav();
}
function renderHitNav() {
  const nav = $("#hitnav"); if (!nav) return;
  nav.innerHTML = hits.length ? `<span>${hitPos >= 0 ? hitPos + 1 : "–"} / ${hits.length} ヒット</span>
    <button id="hitPrev" title="前 (N)">↑</button><button id="hitNext" title="次 (n)">↓</button>` : "";
}
function focusTurn(idx) {
  document.querySelectorAll(".turn.cur").forEach(x => x.classList.remove("cur"));
  const el = idx != null && document.getElementById("t" + idx);
  if (el) { el.classList.add("cur"); el.scrollIntoView({block: "center"}); hitPos = hits.indexOf(el); }
  else { $("#reader").scrollTop = 0; hitPos = -1; }
  renderHitNav();
}
function stepHit(d) {
  if (!hits.length) return;
  hitPos = (hitPos + d + hits.length) % hits.length;
  focusTurn(+hits[hitPos].dataset.idx);
}
$("#reader").addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.id === "hitNext") stepHit(1);
  else if (b.id === "hitPrev") stepHit(-1);
  else if (b.id === "copyId") copyId();
  else if (b.id === "backBtn") document.body.classList.remove("reading");
  else if (b.dataset.tag) { if (!S.tag.includes(b.dataset.tag)) S.tag.push(b.dataset.tag); toast("タグで絞り込みました"); changed(); }
});
$("#reader").addEventListener("toggle", e => { if (e.target.id === "tagbox") store.set("tv.tagsOpen", e.target.open ? "1" : "0"); }, true);
function copyId() { if (!convData) return; navigator.clipboard?.writeText(convData.id).then(() => toast("ID をコピーしました")); }
let toastT;
function toast(m) { const t = $("#toast"); t.textContent = m; t.classList.add("show"); clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove("show"), 1400); }

// ---------- top bar ----------
let qT;
$("#q").addEventListener("input", e => {
  clearTimeout(qT);
  qT = setTimeout(() => { S.q = e.target.value.trim(); S.sel = null; S.selIdx = null; if (S.q) S.sort = ""; changed(); }, 280);
});
$("#q").addEventListener("keydown", e => {
  if (e.key === "Enter") { clearTimeout(qT); S.q = e.target.value.trim(); S.sel = null; S.selIdx = null; changed(); }
  if (e.key === "Escape") e.target.blur();
});
$("#role").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  S.role = b.dataset.v; renderRole(); if (S.q) changed(); else writeHash();
});
const renderRole = () => document.querySelectorAll("#role button").forEach(b => b.classList.toggle("on", b.dataset.v === S.role));
$("#randBtn").addEventListener("click", shuffle);
function shuffle() {
  if (S.q) { toast("ランダム順は検索語なしのときに使えます"); return; }
  S.sort = "random"; S.sel = null; writeHash(); search();
}
$("#themeBtn").addEventListener("click", () => {
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  const cur = document.documentElement.dataset.theme || (dark ? "dark" : "light");
  const next = cur === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next; store.set("tv.theme", next);
});
$("#sideBtn").addEventListener("click", () => document.body.classList.toggle("sideopen"));

document.addEventListener("keydown", e => {
  const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName);
  if (e.key === "/" && !typing) { e.preventDefault(); $("#q").focus(); $("#q").select(); return; }
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "j" || e.key === "ArrowDown") { e.preventDefault(); select(Math.min(items.length - 1, selI + 1)); if (selI >= items.length - 5) loadMore(); }
  else if (e.key === "k" || e.key === "ArrowUp") { e.preventDefault(); select(Math.max(0, selI - 1)); }
  else if (e.key === "n") stepHit(1);
  else if (e.key === "N") stepHit(-1);
  else if (e.key === "r") shuffle();
  else if (e.key === "c") copyId();
  else if (e.key === "Escape") { document.body.classList.remove("reading", "sideopen"); }
});

// ---------- boot ----------
(async function boot() {
  const th = store.get("tv.theme"); if (th) document.documentElement.dataset.theme = th;
  readHash();
  $("#q").value = S.q; renderRole(); placeholder();
  try { META = await api("/api/meta"); } catch (e) { $("#list").innerHTML = `<div class="err">サーバーに接続できません: ${esc(e.message)}</div>`; return; }
  renderSide();
  search();
})();
